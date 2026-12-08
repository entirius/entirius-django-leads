# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Retention: personal data of contacts at inactive companies is pseudonymised — rows are never deleted.

The cadence is per channel (`Channel.retention_batch`). `quarterly` (default): one batch on 1 January, April, July
and October (channel timezone), as of the start of that day; `WARNING_DAYS` before it the channel's notification role
learns how many contacts would go (on the first daily run inside that window), and only a warned batch runs: a quarter
day without its warning (the channel became quarterly that day) waits for the next quarter. A batch the daily run
missed runs within `CATCH_UP_DAYS`. `continuous`: every
daily run, as of its own clock. The due set is always computed from the last activity at batch time, so any activity
on a company before the batch takes its contacts off the list."""

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.db import transaction
from django.db.models import Count, Exists, OuterRef, QuerySet
from django.utils import timezone

from django_leads import settings as leads_settings
from django_leads.enums import ActivityKind, RetentionBatch, StageKind
from django_leads.models import Activity, Channel, Company, Contact
from django_leads.services import (
    activity_service,
    alert_service,
    channel_service,
    erased_address_service,
    follow_up_service,
    task_bridge,
)
from django_leads.services.outreach_service import subject_ref
from django_leads.signals import contact_anonymised
from django_leads.utils.emails import anonymised_address, email_hash

PERSONAL_FIELDS = ("first_name", "last_name", "job_title", "phone")
QUARTER_MONTHS = (1, 4, 7, 10)
WARNING_DAYS = 14
CATCH_UP_DAYS = 7
WARNING_SEVERITY = "medium"
WARNING_SUBJECT = "leads.Retention:{day}"
FAILURE_SUBJECT = "leads.Retention:failed:{day}"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class NextBatch:
    """The next anonymisation of a channel: its day (channel timezone) and the clock its cutoff is computed from."""

    day: date
    as_of: datetime
    cadence: str


def retention_days(channel: Channel) -> int:
    return channel.retention_days or leads_settings.LEADS_RETENTION_DAYS


def select_inactive_contacts(channel: Channel, *, as_of: datetime) -> QuerySet[Contact]:
    """Contacts not yet anonymised at companies of the channel idle since the cutoff (never in a `won` stage),
    without an Activity of their own after it."""
    cutoff = as_of - timedelta(days=retention_days(channel))
    companies = Company.objects.filter(channel=channel, last_activity_at__lt=cutoff).exclude(stage__kind=StageKind.WON)
    recent = Activity.objects.filter(contact=OuterRef("pk"), created_at__gte=cutoff)
    contacts = Contact.objects.filter(company__in=companies, anonymised_at__isnull=True).exclude(Exists(recent))
    return contacts.select_related("company").order_by("pk")


def anonymise_contact(contact: Contact, *, actor: str = "retention", erase_phone: bool = False) -> Contact:
    """Email → token (remembered in `ErasedAddress`), name, job title, phone and attributes cleared; the open "come
    back" task cancelled, the free text of the contact's tasks erased and the contact taken off its deals; Activity `anonymised` with the hash;
    `contact_anonymised` on commit. `erase_phone` (a GDPR erasure only) also remembers the phone, so it never comes
    back through an import or a contact write. The row is re-read under a lock: a contact already anonymised (by a concurrent
    erase or retention run) is returned unchanged, so the Activity and the signal happen once."""
    with transaction.atomic():
        locked = Contact.objects.select_for_update(of=("self",)).select_related("company").get(pk=contact.pk)
        if locked.anonymised_at is None:
            _pseudonymise(locked, actor, erase_phone=erase_phone)
    return locked


def _pseudonymise(contact: Contact, actor: str, *, erase_phone: bool) -> None:
    original, phone = contact.email, contact.phone
    hashed = email_hash(original or f"contact:{contact.pk}")
    contact.email = anonymised_address(original) if original else ""
    for name in PERSONAL_FIELDS:
        setattr(contact, name, "")
    contact.attributes = {}
    contact.anonymised_at = timezone.now()
    contact.save(update_fields=["email", *PERSONAL_FIELDS, "attributes", "anonymised_at", "modified_at"])
    contact.deals.update(contact=None)  # a deal is company data: it stays, without the person
    erased_address_service.remember(original)
    if erase_phone:
        erased_address_service.remember_phone(phone)
    follow_up_service.cancel_resume(contact, follow_up_service.ANONYMISED)
    task_bridge.scrub(contact)
    activity_service.record(
        contact.company, ActivityKind.ANONYMISED, "contact anonymised", contact=contact,
        data={"email_hash": hashed}, actor=actor,
    )  # fmt: skip
    signal_kwargs = {
        "email_hash": hashed,
        "anonymised_email": contact.email,
        "subject_ref": subject_ref(contact.company),
    }
    transaction.on_commit(lambda: contact_anonymised.send(sender=Contact, **signal_kwargs))


def anonymise_inactive(as_of: datetime) -> dict[str, int]:
    """Anonymised contacts per channel idx, now and whatever the cadence (development and tests)."""
    return {channel.idx: _anonymise_channel(channel, as_of) for channel in Channel.objects.order_by("idx")}


def run_scheduled(now: datetime) -> dict[str, int]:
    """The daily run: per channel its cadence (a continuous run, a due quarterly batch, the warning before one);
    anonymised contacts per channel idx. One channel failing is logged and alerted and never stops the others."""
    return {channel.idx: _run_isolated(channel, now) for channel in Channel.objects.order_by("idx")}


def _run_isolated(channel: Channel, now: datetime) -> int:
    try:
        return _run_channel(channel, now)
    except Exception as error:
        logger.exception("leads: retention of channel %s failed", channel.idx)
        day = timezone.localdate(now).isoformat()
        title = f"Retention failed: {type(error).__name__}"
        alert_service.alert_channel(channel, severity="high", subject_ref=FAILURE_SUBJECT.format(day=day), title=title)
        return 0


def next_batch(channel: Channel, now: datetime) -> NextBatch:
    """Quarterly: a pending warned batch (today or missed within `CATCH_UP_DAYS`), else the next quarter day after
    today; continuous: tomorrow's run."""
    today = _local_day(channel, now)
    if channel.retention_batch == RetentionBatch.CONTINUOUS:
        day = today + timedelta(days=1)
    else:
        day = _pending_batch(channel, today) or _next_quarter(today + timedelta(days=1))
    return NextBatch(day=day, as_of=_start_of(channel, day), cadence=channel.retention_batch)


def due_contacts(channel: Channel, now: datetime) -> QuerySet[Contact]:
    """The contacts the next batch would anonymise, as the data stands now."""
    return select_inactive_contacts(channel, as_of=next_batch(channel, now).as_of)


def forecast(channel: Channel, now: datetime) -> dict:
    """`{date, cadence, retention_days, contacts, companies}` of the next batch — two counts in one query."""
    batch = next_batch(channel, now)
    counts = _counts(select_inactive_contacts(channel, as_of=batch.as_of))
    return {"date": batch.day, "cadence": batch.cadence, "retention_days": retention_days(channel), **counts}


def _counts(contacts: QuerySet[Contact]) -> dict[str, int]:
    return contacts.order_by().aggregate(contacts=Count("pk"), companies=Count("company", distinct=True))


def _run_channel(channel: Channel, now: datetime) -> int:
    if channel.retention_batch == RetentionBatch.CONTINUOUS:
        return _anonymise_channel(channel, now)
    today = _local_day(channel, now)
    anonymised = _run_pending_batch(channel, today)
    _warn_if_due(channel, today)
    return anonymised


def _run_pending_batch(channel: Channel, today: date) -> int:
    day = _pending_batch(channel, today)
    if day is None:
        return 0
    anonymised = _anonymise_channel(channel, _start_of(channel, day))
    Channel.objects.filter(pk=channel.pk).update(retention_batch_ran_for=day)
    channel.retention_batch_ran_for = day
    return anonymised


def _warn_if_due(channel: Channel, today: date) -> None:
    """Once per batch, inside the `WARNING_DAYS` before it: the batch is marked warned only when the notification was
    delivered (or there is nothing to anonymise); an undelivered warning is logged and tried again the next day, and
    a batch never warned never runs."""
    day = _next_quarter(today + timedelta(days=1))
    if (day - today).days > WARNING_DAYS or channel.retention_warned_for == day:
        return
    counts = _counts(select_inactive_contacts(channel, as_of=_start_of(channel, day)))
    if counts["contacts"] and not _notify(channel, day, counts):
        logger.error("leads: retention warning of channel %s for %s not delivered; retried tomorrow", channel.idx, day)
        return
    Channel.objects.filter(pk=channel.pk).update(retention_warned_for=day)
    channel.retention_warned_for = day


def _notify(channel: Channel, day: date, counts: dict[str, int]) -> bool:
    title = f"Retention on {day.isoformat()}: {counts['contacts']} contacts of {counts['companies']} companies"
    body = (
        f"Contacts of companies idle for {retention_days(channel)} days are anonymised on {day.isoformat()}. "
        "Any activity on a company before then keeps its contacts; the company list filter retention_due shows them."
    )
    subject = WARNING_SUBJECT.format(day=day.isoformat())
    return alert_service.alert_channel(channel, severity=WARNING_SEVERITY, subject_ref=subject, title=title, body=body)


def _pending_batch(channel: Channel, today: date) -> date | None:
    """The latest quarter day up to today, when it was warned, has not run and is at most `CATCH_UP_DAYS` old."""
    month = max(month for month in QUARTER_MONTHS if month <= today.month)
    day = date(today.year, month, 1)
    if (today - day).days > CATCH_UP_DAYS or channel.retention_batch_ran_for == day:
        return None
    return day if channel.retention_warned_for == day else None


def _next_quarter(start: date) -> date:
    return next(_quarter_days(start))


def _quarter_days(start: date) -> Iterator[date]:
    """Quarter days on or after `start`, in order."""
    year = start.year
    while True:
        yield from (date(year, month, 1) for month in QUARTER_MONTHS if date(year, month, 1) >= start)
        year += 1


def _local_day(channel: Channel, now: datetime) -> date:
    return now.astimezone(channel_service.zone(channel)).date()


def _start_of(channel: Channel, day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=channel_service.zone(channel))


def _anonymise_channel(channel: Channel, as_of: datetime) -> int:
    contacts = list(select_inactive_contacts(channel, as_of=as_of))
    for contact in contacts:
        anonymise_contact(contact)
    return len(contacts)
