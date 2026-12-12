# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Contact mode: who works a company — `phone`, `ai` (automation) or `personal`. The only writer of
`Company.contact_mode`.

Automation (rule actions `request_audit` and `communicate`, rotation, draft retries, sequence follow-ups) acts only on
`ai` companies; a person's deliberate action (hand-written mail, a draft or an audit asked for by hand) works in every
mode. A message is automated unless it was written by hand or its first version was drafted at a person's request
(`automated_ids`; the DRAFT Activity says so in `data.automated`).

Switching to `ai` is the handover: the channel's `contact_mode_ai` rules run for the company in the worker, once the
switch commits — unless the company is not in an open stage, the channel has no such rule, a conversation is in
progress (an unsent outbound message or an active sequence in one of its threads) or a conversation exists (a reply in
one of its threads, or an outbound message sent within `CONVERSATION_RECENT_DAYS`); then only the mode changes and a
person decides. The worker checks the blockers again on the locked row (`stale_handover`). An import creates its `ai`
companies with the same handover once its chunk commits (`hand_over_imported`).
Switching away from `ai` stops the active sequences of the company's threads, withdraws its unsent automated
drafts (their rule runs no longer count for the cooldown) and ends its runs waiting for the draft quota. Every change is one Activity `note` (who, from, to).
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django_communicator.enums import Direction, MessageStatus, SequenceStopReason
from django_communicator.models import Message, Reply, Thread, ThreadSequenceState
from django_communicator.services import message_service, sequence_service

from django_leads.enums import CONTACT_MODE_BLOCK, ActivityKind, ContactMode, RuleTrigger, StageKind
from django_leads.models import Activity, Channel, Company, ImportBatch, RuleRun, StageRule
from django_leads.services import activity_service, draft_quota_service, outreach_service

BULK_LIMIT = 200
WITHDRAW_REASON = "contact mode changed"
HANDOVER_EVENT_PREFIX = "contact_mode_ai:"
# A sent outbound message this recent is a conversation a person should continue: the handover leaves it alone.
CONVERSATION_RECENT_DAYS = 30
# What `recipient_check` answers for an automated message to a company a person works.
REFUSAL_SENTENCE = "a person works the company (contact mode is not ai)"
UNSENT = (
    MessageStatus.DRAFT,
    MessageStatus.REVIEW_REQUIRED,
    MessageStatus.APPROVED,
    MessageStatus.SCHEDULED,
    MessageStatus.SENDING,
)
WITHDRAWABLE = (MessageStatus.DRAFT, MessageStatus.REVIEW_REQUIRED)
# A sequence still able to write a follow-up: running, or paused until a resume date. One filter for stop and check.
ACTIVE_SEQUENCE = Q(stopped_at=None) | Q(stop_reason=SequenceStopReason.PAUSED)


@dataclass
class _Batch:
    """What a bulk switch reads once for all its companies: whether the channel has a handover rule, and the threads
    of the companies (by subject ref; a company without an entry has none)."""

    has_rule: bool | None = None
    threads: dict[str, list[Thread]] | None = field(default=None)


def set_mode(company: Company, mode: str, *, actor: str) -> bool:
    """Writes the mode with its effects on the locked row; the current mode changes nothing (False)."""
    with transaction.atomic():
        locked = Company.objects.select_for_update(of=("self",)).select_related("stage", "channel").get(pk=company.pk)
        changed = _switch(locked, mode, actor)
    company.contact_mode, company.contact_mode_changed_at = locked.contact_mode, locked.contact_mode_changed_at
    return changed


def set_many(channel: Channel, company_ids: list[int], mode: str, *, actor: str) -> int:
    """Bulk change (≤ `BULK_LIMIT` ids, every one a company of the channel, else `ValueError`) with the effects of
    `set_mode` per company; returns how many companies changed mode. The handover rule and the companies' threads
    are read once for the whole batch."""
    if len(company_ids) > BULK_LIMIT:
        raise ValueError(f"at most {BULK_LIMIT} companies at once")
    with transaction.atomic():
        companies = Company.objects.select_for_update(of=("self",)).select_related("stage", "channel")
        locked = list(companies.filter(channel=channel, pk__in=company_ids).order_by("pk"))
        missing = set(company_ids) - {company.pk for company in locked}
        if missing:
            raise ValueError(f"companies not in this channel: {sorted(missing)}")
        batch = _Batch(has_rule=_has_handover_rule(channel.pk), threads=_threads_of(channel, locked))
        return sum(_switch(company, mode, actor, batch) for company in locked)


def hand_over_imported(batch: ImportBatch, companies: list[Company]) -> None:
    """After an import chunk commits: the handover of every company it created in mode `ai` (event
    `contact_mode_ai:import:<batch>:<changed at>`), with one timeline note each. A new company has no thread yet."""
    created = [company for company in companies if company.contact_mode == ContactMode.AI]
    if not created:
        return
    now = timezone.now()
    run = _Batch(has_rule=_has_handover_rule(batch.channel_id), threads={})
    actor = f"import:{batch.pk}"
    with transaction.atomic():
        Company.objects.filter(pk__in=[company.pk for company in created]).update(contact_mode_changed_at=now)
        for company in created:
            company.contact_mode_changed_at = now
            data = {"event": "contact_mode_changed", "from": "", "to": ContactMode.AI, "import_id": batch.pk}
            activity_service.record(company, ActivityKind.NOTE, "contact mode: ai (import)", data=data, actor=actor)
            _hand_over(company, actor, run, event=f"{HANDOVER_EVENT_PREFIX}import:{batch.pk}:{_stamp(company)}")


def automated_ids(company: Company, messages: list[Message]) -> set[int]:
    """Ids of the automated messages among `messages` of the company's threads: a sequence follow-up, or a message
    whose first version leads did not draft at a person's request (a rule or the rotation drafted it, or communicator
    made it itself, like a referral request). A hand-written message (`composed`) never is."""
    candidates = [message for message in messages if not message.composed]
    roots = {message.pk: _root_id(message) for message in candidates if message.sequence_step is None}
    person = _person_drafts(company, set(roots.values()))
    return {message.pk for message in candidates if message.pk not in roots or roots[message.pk] not in person}


def refuses(company: Company, message: Message) -> bool:
    """True when the message is automated and the company is not `ai`."""
    return company.contact_mode != ContactMode.AI and message.pk in automated_ids(company, [message])


def stale_handover(company: Company, event: str) -> str:
    """At worker time, on the locked row: why a queued handover must not run any more — the mode changed again since
    the event (`mode_changed`), or a blocker of `handover_blocker` appeared meanwhile; "" when it may run."""
    if event and not (company.contact_mode_changed_at and event.endswith(_stamp(company))):
        return "mode_changed"
    return handover_blocker(company, _Batch(has_rule=True))


def handover_blocker(company: Company, batch: _Batch | None = None) -> str:
    """Why the switch to `ai` runs no rule: not an open stage, no handover rule, or a conversation a person should
    continue (in progress, or one that exists); "" when the handover may run."""
    batch = batch or _Batch()
    if company.stage.kind != StageKind.OPEN:
        return "stage_not_open"
    has_rule = batch.has_rule if batch.has_rule is not None else _has_handover_rule(company.channel_id)
    if not has_rule:
        return "no_rule"
    threads = _threads(company, batch)
    if not threads:
        return ""
    if _conversation_in_progress(threads):
        return "conversation_in_progress"
    if _conversation_exists(threads):
        return "conversation_exists"
    return ""


def _switch(company: Company, mode: str, actor: str, batch: _Batch | None = None) -> bool:
    previous = company.contact_mode
    if previous == mode:
        return False
    company.contact_mode, company.contact_mode_changed_at = mode, timezone.now()
    company.save(update_fields=["contact_mode", "contact_mode_changed_at", "modified_at"])
    data = {"event": "contact_mode_changed", "from": previous, "to": mode}
    activity_service.record(company, ActivityKind.NOTE, f"contact mode: {previous} -> {mode}", data=data, actor=actor)
    if previous == ContactMode.AI:
        _stop_automation(company, actor, batch)
    if mode == ContactMode.AI:
        _hand_over(company, actor, batch, event=f"{HANDOVER_EVENT_PREFIX}{_stamp(company)}")
    return True


def _stamp(company: Company) -> str:
    return company.contact_mode_changed_at.isoformat()


def _has_handover_rule(channel_id: int) -> bool:
    rules = StageRule.objects.filter(channel_id=channel_id, trigger=RuleTrigger.CONTACT_MODE_AI, is_active=True)
    return rules.exists()


def _threads_of(channel: Channel, companies: list[Company]) -> dict[str, list[Thread]]:
    """The threads of many companies in one query, by subject ref."""
    refs = [outreach_service.subject_ref(company) for company in companies]
    grouped: dict[str, list[Thread]] = {}
    for thread in Thread.objects.filter(channel__idx=channel.idx, subject_ref__in=refs).order_by("pk"):
        grouped.setdefault(thread.subject_ref, []).append(thread)
    return grouped


def _threads(company: Company, batch: _Batch | None = None) -> list[Thread]:
    ref = outreach_service.subject_ref(company)
    if batch is not None and batch.threads is not None:
        return batch.threads.get(ref, [])
    return list(Thread.objects.filter(channel__idx=company.channel.idx, subject_ref=ref).order_by("pk"))


def _stop_automation(company: Company, actor: str, batch: _Batch | None) -> None:
    """Active sequences stop as `manual`; unsent automated drafts are withdrawn (`rejected`, no reviewer) and the
    rule runs that wrote them leave the cooldown; runs waiting for the draft quota end `blocked: contact_mode`. Sent
    mail and a person's drafts are never touched. One Activity when anything stopped."""
    threads = _threads(company, batch)
    stopped = _stop_sequences(threads) if threads else 0
    withdrawn = _withdraw_drafts(company, threads) if threads else 0
    waits = draft_quota_service.end_waits(company, CONTACT_MODE_BLOCK)
    if not (stopped or withdrawn or waits):
        return
    data = {"event": "automation_stopped", "sequences_stopped": stopped, "drafts_withdrawn": withdrawn}
    data["waits_ended"] = waits
    message = f"automation stopped: {stopped} sequences, {withdrawn} drafts withdrawn, {waits} waits ended"
    activity_service.record(company, ActivityKind.NOTE, message, data=data, actor=actor)


def _stop_sequences(threads: list[Thread]) -> int:
    states = list(ThreadSequenceState.objects.filter(ACTIVE_SEQUENCE, thread__in=threads).select_related("thread"))
    for state in states:
        sequence_service.stop_sequence(state.thread, SequenceStopReason.MANUAL)
    return len(states)


def _withdraw_drafts(company: Company, threads: list[Thread]) -> int:
    drafts = Message.objects.filter(thread__in=threads, direction=Direction.OUT, status__in=WITHDRAWABLE)
    drafts = list(drafts.order_by("pk"))
    automated = automated_ids(company, drafts)
    withdrawn = [message for message in drafts if message.pk in automated and _withdraw(message)]
    if withdrawn:
        roots = {_root_id(message) for message in withdrawn}
        RuleRun.objects.filter(company=company, message_id__in=roots).update(withdrawn_at=timezone.now())
    return len(withdrawn)


def _withdraw(message: Message) -> bool:
    """A draft changed meanwhile (approved, superseded) is left alone."""
    try:
        message_service.transition(message, MessageStatus.REJECTED, reason=WITHDRAW_REASON)
    except message_service.InvalidTransitionError:
        return False
    return True


def _hand_over(company: Company, actor: str, batch: _Batch | None, *, event: str) -> None:
    """The `contact_mode_ai` rules in the worker once the switch commits (`event` ends with the switch time, so a
    redelivered task runs nothing twice and a task overtaken by another switch runs nothing), or Activity
    `handover skipped: <reason>`."""
    if reason := handover_blocker(company, batch):
        data = {"event": "handover_skipped", "reason": reason}
        activity_service.record(company, ActivityKind.RULE, f"handover skipped: {reason}", data=data, actor=actor)
        return
    from django_leads.tasks import evaluate_rules

    activity_service.record(company, ActivityKind.RULE, "handover started", data={"event": "handover"}, actor=actor)
    trigger = RuleTrigger.CONTACT_MODE_AI.value
    transaction.on_commit(lambda: evaluate_rules.delay(company.pk, trigger, None, event))


def _conversation_in_progress(threads: list[Thread]) -> bool:
    """An unsent outbound message (draft, in review, approved, scheduled, sending) or an active sequence."""
    unsent = Message.objects.filter(thread__in=threads, direction=Direction.OUT, status__in=UNSENT)
    return unsent.exists() or ThreadSequenceState.objects.filter(ACTIVE_SEQUENCE, thread__in=threads).exists()


def conversation_since(company: Company, since: datetime) -> bool:
    """An outbound message created, or a reply received, in one of the company's threads since `since`."""
    threads = _threads(company)
    if not threads:
        return False
    written = Message.objects.filter(thread__in=threads, direction=Direction.OUT, created_at__gte=since)
    return written.exists() or Reply.objects.filter(thread__in=threads, received_at__gte=since).exists()


def _conversation_exists(threads: list[Thread]) -> bool:
    """A reply in any thread, or an outbound message sent within `CONVERSATION_RECENT_DAYS`."""
    since = timezone.now() - timedelta(days=CONVERSATION_RECENT_DAYS)
    sent = Message.objects.filter(thread__in=threads, direction=Direction.OUT, sent_at__gte=since)
    return Reply.objects.filter(thread__in=threads).exists() or sent.exists()


def _root_id(message: Message) -> int:
    """The first version of a reviewed or rewritten draft (`parent` chain)."""
    pk, parent_id = message.pk, message.parent_id
    while parent_id is not None:
        pk, parent_id = Message.objects.filter(pk=parent_id).values_list("pk", "parent_id").get()
    return pk


def _person_drafts(company: Company, message_ids: set[int]) -> set[int]:
    """Of `message_ids`, the drafts leads recorded at a person's request: Activity `draft` with `data.automated`
    false; an Activity written before that flag existed falls back to its actor (not a rule, not the rotation)."""
    if not message_ids:
        return set()
    drafts = Activity.objects.filter(company=company, kind=ActivityKind.DRAFT, data__message_id__in=list(message_ids))
    by_actor = ~Q(data__has_key=outreach_service.AUTOMATED_KEY) & ~Q(
        actor__startswith=outreach_service.RULE_ACTOR_PREFIX
    )
    person = Q(**{f"data__{outreach_service.AUTOMATED_KEY}": False}) | (
        by_actor & ~Q(actor=outreach_service.ROTATION_ACTOR)
    )
    return set(drafts.filter(person).values_list("data__message_id", flat=True))
