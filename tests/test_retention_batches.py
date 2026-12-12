# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Retention in quarterly batches (F12): the warning 14 days before, the batch on the quarter day only, the
`retention_due` list filter and the next-batch dry run. The clock is the task's `as_of` (or a patched `now`)."""

from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from django_agreements.enums import LegalBasis
from django_communicator.models import Channel as CommunicatorChannel
from django_notifications.models import Channel as NotificationChannel
from django_notifications.models import Notification

from django_leads.enums import ActivityKind, LeadSource, RetentionBatch
from django_leads.models import Channel, Company, Contact
from django_leads.services import activity_service, alert_service, company_service, retention_service
from django_leads.tasks import anonymise_inactive
from tests.conftest import CHANNEL_IDX, api_url

pytestmark = pytest.mark.django_db

WARSAW = ZoneInfo("Europe/Warsaw")
BATCH = date(2027, 1, 1)
IDLE_SINCE = datetime(2024, 6, 1, tzinfo=WARSAW)


@pytest.fixture
def zones(channel) -> None:
    """The channel's days are Warsaw days (communicator's channel); notifications go to the role."""
    CommunicatorChannel.objects.create(idx=CHANNEL_IDX, label="Default Europe", timezone="Europe/Warsaw")
    NotificationChannel.objects.create(idx=CHANNEL_IDX, label="Default Europe")


@pytest.fixture
def idle(company, zones) -> Contact:
    contact = Contact.objects.create(
        company=company, email="stale@example-stale.test", source=LeadSource.CSV, legal_basis=LegalBasis.CONSENT
    )
    Company.objects.filter(pk=company.pk).update(last_activity_at=IDLE_SINCE)
    return contact


def run_at(day: date, hour: int = 3) -> dict[str, int]:
    return anonymise_inactive(as_of=datetime(day.year, day.month, day.day, hour, tzinfo=WARSAW).isoformat())


def channel_row() -> Channel:
    return Channel.objects.get(idx=CHANNEL_IDX)


def warnings() -> list[str]:
    return list(Notification.objects.order_by("pk").values_list("title", flat=True))


def test_quarterly_is_the_default_cadence(channel):
    assert channel.retention_batch == RetentionBatch.QUARTERLY


def test_the_warning_goes_once_14_days_before_the_batch(idle):
    run_at(BATCH - timedelta(days=15))
    assert warnings() == [] and channel_row().retention_warned_for is None

    run_at(BATCH - timedelta(days=14))
    run_at(BATCH - timedelta(days=13))
    run_at(BATCH - timedelta(days=1))

    assert warnings() == ["Retention on 2027-01-01: 1 contacts of 1 companies"]
    notification = Notification.objects.get()
    assert notification.recipient_role == alert_service.LEADS_NOTIFY_ROLE and notification.recipient_user_id is None
    assert notification.subject_ref == "leads.Retention:2027-01-01"
    assert channel_row().retention_warned_for == BATCH


def test_the_batch_runs_on_the_quarter_day_only(idle):
    run_at(BATCH - timedelta(days=14))
    assert run_at(BATCH - timedelta(days=1)) == {CHANNEL_IDX: 0}
    idle.refresh_from_db()
    assert idle.anonymised_at is None

    assert run_at(BATCH) == {CHANNEL_IDX: 1}
    idle.refresh_from_db()
    assert idle.anonymised_at is not None and channel_row().retention_batch_ran_for == BATCH
    assert run_at(BATCH + timedelta(days=1)) == {CHANNEL_IDX: 0}


def test_the_quarter_day_is_read_in_the_channel_timezone(idle):
    run_at(BATCH - timedelta(days=14))
    late_new_years_eve_utc = datetime(2026, 12, 31, 23, 30, tzinfo=ZoneInfo("UTC"))  # 00:30 on 1 Jan in Warsaw
    assert anonymise_inactive(as_of=late_new_years_eve_utc.isoformat()) == {CHANNEL_IDX: 1}


def test_a_batch_without_its_warning_waits_for_the_next_quarter(idle):
    assert run_at(BATCH) == {CHANNEL_IDX: 0}
    idle.refresh_from_db()
    assert idle.anonymised_at is None and warnings() == []
    assert retention_service.next_batch(channel_row(), datetime(2027, 1, 2, tzinfo=WARSAW)).day == date(2027, 4, 1)


def test_a_missed_batch_runs_within_the_catch_up_days(idle):
    run_at(BATCH - timedelta(days=14))
    assert run_at(BATCH + timedelta(days=retention_service.CATCH_UP_DAYS + 1)) == {CHANNEL_IDX: 0}
    assert run_at(BATCH + timedelta(days=retention_service.CATCH_UP_DAYS)) == {CHANNEL_IDX: 1}


def test_activity_before_the_batch_keeps_the_contacts(idle, company):
    run_at(BATCH - timedelta(days=14))
    activity_service.record(company, ActivityKind.NOTE, "called them")
    assert run_at(BATCH) == {CHANNEL_IDX: 0}
    idle.refresh_from_db()
    assert idle.anonymised_at is None


def test_nothing_to_anonymise_warns_nobody_but_counts_as_warned(company, zones):
    run_at(BATCH - timedelta(days=14))
    assert warnings() == [] and channel_row().retention_warned_for == BATCH


def test_continuous_runs_every_day_without_a_warning(idle, channel):
    Channel.objects.filter(pk=channel.pk).update(retention_batch=RetentionBatch.CONTINUOUS)
    assert run_at(date(2026, 12, 9)) == {CHANNEL_IDX: 1}
    assert warnings() == []


def test_next_batch_quarterly_and_continuous(channel, zones):
    now = datetime(2026, 12, 8, 10, tzinfo=WARSAW)
    batch = retention_service.next_batch(channel, now)
    assert (batch.day, batch.as_of, batch.cadence) == (BATCH, datetime(2027, 1, 1, tzinfo=WARSAW), "quarterly")
    assert retention_service.next_batch(channel, datetime(2027, 1, 1, 9, tzinfo=WARSAW)).day == date(2027, 4, 1)
    channel.retention_batch = RetentionBatch.CONTINUOUS
    assert retention_service.next_batch(channel, now).day == date(2026, 12, 9)


# --- API ------------------------------------------------------------------------------------------------------------


def at(moment: datetime):
    return mock.patch("django.utils.timezone.now", return_value=moment)


def test_the_list_filter_shows_the_companies_of_the_next_batch(admin_api, idle, company, channel):
    fresh = company_service.upsert_company(channel, {"domain": "fresh.test", "name": "Fresh", "source": "manual"})[0]
    Contact.objects.create(
        company=fresh, email="a@fresh.test", source=LeadSource.MANUAL, legal_basis=LegalBasis.CONSENT
    )
    now = datetime(2026, 12, 18, 10, tzinfo=WARSAW)
    with at(now):
        due = admin_api.get(api_url("companies/"), {"retention_due": "true"}).json()["results"]
        kept = admin_api.get(api_url("companies/"), {"retention_due": "false"}).json()["results"]
    assert [row["id"] for row in due] == [company.pk] and [row["id"] for row in kept] == [fresh.pk]

    activity_service.record(company, ActivityKind.NOTE, "called them")
    assert not admin_api.get(api_url("companies/"), {"retention_due": "true"}).json()["results"]


def test_next_batch_endpoint_is_a_dry_run(admin_api, idle):
    with at(datetime(2026, 12, 8, 10, tzinfo=WARSAW)):
        response = admin_api.get(api_url("retention/next-batch/"))
    assert response.status_code == 200
    assert response.json() == {
        "date": "2027-01-01",
        "cadence": "quarterly",
        "retention_days": 180,
        "contacts": 1,
        "companies": 1,
    }
    idle.refresh_from_db()
    assert idle.anonymised_at is None


def test_next_batch_endpoint_needs_staff(customer_api, channel):
    assert customer_api.get(api_url("retention/next-batch/")).status_code in (401, 403)


def test_the_development_action_anonymises_whatever_the_cadence(admin_api, idle):
    response = admin_api.post(api_url("test/anonymise-now/"), {}, format="json")
    assert response.status_code == 200 and response.json()["anonymised"] == {CHANNEL_IDX: 1}


def test_an_undelivered_warning_is_tried_again_and_the_batch_waits_for_it(idle):
    with mock.patch.object(alert_service, "alert_channel", return_value=False):
        run_at(BATCH - timedelta(days=14))
    assert channel_row().retention_warned_for is None  # not marked: tried again the next day
    run_at(BATCH - timedelta(days=13))
    assert channel_row().retention_warned_for == BATCH and len(warnings()) == 1


def test_one_failing_channel_does_not_stop_the_daily_run(idle, polish):
    Channel.objects.create(idx="aaa-first", name="First", default_language=polish)
    real = retention_service._run_channel

    def run(channel, now):
        if channel.idx == "aaa-first":
            raise RuntimeError("boom")
        return real(channel, now)

    with (
        mock.patch.object(retention_service, "_run_channel", side_effect=run),
        mock.patch.object(alert_service, "alert_channel", return_value=True) as alerted,
    ):
        counts = retention_service.run_scheduled(datetime(2027, 1, 1, 3, tzinfo=WARSAW))
    assert counts["aaa-first"] == 0 and CHANNEL_IDX in counts
    assert alerted.call_args.kwargs["title"] == "Retention failed: RuntimeError"
