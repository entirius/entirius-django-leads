# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""communicator → leads: timeline, the event → stage map (first send, replies by class, finished sequences),
do-not-contact (reviewer skips, confirmed opt-outs), hard bounces; the outreach gate on draft retries and on every
recipient check (approval, approval lists, delivery); the contact mode on draft retries, recipient checks and
sequence follow-ups (automation reaches only `ai` companies)."""

import logging

from django_communicator.enums import MessageStatus
from django_communicator.services.reply_plan_service import reply_title
from django_communicator.signals import (
    REPLY_ALERTED,
    company_skipped,
    draft_retry_requested,
    follow_up_requested,
    message_bounced,
    message_sent,
    message_skipped,
    optout_confirmed,
    recipient_check,
    reply_received,
    sequence_finished,
)

from django_leads.enums import CONTACT_MODE_BLOCK, ActivityKind, ContactMode, StageEvent
from django_leads.models import Activity
from django_leads.services import (
    activity_service,
    alert_service,
    company_service,
    contact_mode_service,
    contact_service,
    follow_up_service,
    recipient_service,
    sequence_note_service,
    stage_event_service,
)
from django_leads.signals._deferred import after_commit
from django_leads.utils.refs import company_from_ref

logger = logging.getLogger(__name__)

REPLY_EXCERPT = 200
WRONG_PERSON = "wrong_person"
NO_ALERT = "none"
REFERRAL_ALLOWED = frozenset({WRONG_PERSON})
# A recipient check of a message in one of these states is its delivery, not a read of an approval list.
DELIVERY_STATUSES = frozenset({MessageStatus.APPROVED, MessageStatus.SCHEDULED, MessageStatus.SENDING})


def connect() -> None:
    reply_received.connect(handle_reply_received, dispatch_uid="django_leads.handle_reply_received")
    company_skipped.connect(on_company_skipped, dispatch_uid="django_leads.on_company_skipped")
    message_skipped.connect(on_message_skipped, dispatch_uid="django_leads.on_message_skipped")
    message_sent.connect(on_message_sent, dispatch_uid="django_leads.on_message_sent")
    sequence_finished.connect(on_sequence_finished, dispatch_uid="django_leads.on_sequence_finished")
    draft_retry_requested.connect(on_draft_retry_requested, dispatch_uid="django_leads.on_draft_retry_requested")
    optout_confirmed.connect(on_optout_confirmed, dispatch_uid="django_leads.on_optout_confirmed")
    message_bounced.connect(on_message_bounced, dispatch_uid="django_leads.on_message_bounced")
    recipient_check.connect(on_recipient_check, dispatch_uid="django_leads.on_recipient_check")
    follow_up_requested.connect(on_follow_up_requested, dispatch_uid="django_leads.on_follow_up_requested")


def handle_reply_received(sender, thread, reply, **kwargs) -> str | None:
    """Synchronous: communicator sends the signal after its commit and raises its own alert unless a receiver
    answers `REPLY_ALERTED`. A failure is logged and answers None — communicator alerts instead."""
    try:
        return REPLY_ALERTED if record_reply(thread, reply) else None
    except Exception:
        logger.exception("leads: receiver handle_reply_received failed")
        return None


def on_company_skipped(sender, subject_ref, **kwargs) -> None:
    after_commit(lambda: block_company(subject_ref), "on_company_skipped")


def on_message_skipped(sender, message, subject_ref="", reason="", note="", **kwargs) -> None:
    after_commit(lambda: record_rejected(message, subject_ref, reason, note), "on_message_skipped")


def on_message_sent(sender, message, **kwargs) -> None:
    after_commit(lambda: record_sent(message), "on_message_sent")


def on_sequence_finished(sender, thread, **kwargs) -> None:
    after_commit(lambda: finish_sequence(thread), "on_sequence_finished")


def on_optout_confirmed(sender, email, channel_idx, **kwargs) -> None:
    after_commit(
        lambda: contact_service.opt_out_address(email, channel_idx, actor="communicator"), "on_optout_confirmed"
    )


def on_message_bounced(sender, message, hard=False, reason="", **kwargs) -> None:
    if hard:
        after_commit(lambda: record_bounce(message, reason), "on_message_bounced")


def on_draft_retry_requested(sender, message, **kwargs) -> str | None:
    """Synchronous: the reason the outreach gate refuses the thread's contact now (`contact_mode` for an automated
    draft of a company that is not `ai`), None when it may be drafted. A refusal leaves one `blocked: <reason>`
    Activity per draft, like `outreach_service.request_draft`."""
    thread = message.thread
    company = company_from_ref(thread.subject_ref)
    if company is None:
        return None
    contact = company.contacts.filter(email__iexact=thread.recipient_email).first()
    if contact is not None:
        contact.company = company
    reason = recipient_service.block_reason(contact) if contact else "no_contact"
    if not reason and contact_mode_service.refuses(company, message):
        reason = CONTACT_MODE_BLOCK
    if reason:
        record_message_blocked(company, contact, message, reason)
    return reason


def on_recipient_check(sender, message, **kwargs) -> str | None:
    """Synchronous: the sentence the outreach gate refuses the thread's recipient with, None for a thread about no
    company of leads or an address that is no contact of it (unless the company is marked do not contact). An
    automated message to a company that is not `ai` is refused too; a person's message never is. The refusal leaves
    one `blocked: contact_mode` Activity only when the message is on its way out (delivery: approved, scheduled,
    sending) — the approval lists ask on every read and must not write the timeline.

    A referral request (communicator's answer to a `wrong_person` reply asking who the right person is) may still go
    to the wrong person — every other reason refuses it as usual."""
    thread = message.thread
    company = company_from_ref(thread.subject_ref)
    if company is None:
        return None
    allowed = REFERRAL_ALLOWED if getattr(message, "referral_request", False) else frozenset()
    if sentence := recipient_service.refusal_sentence(company, thread.recipient_email, allowed=allowed):
        return sentence
    if not contact_mode_service.refuses(company, message):
        return None
    if message.status in DELIVERY_STATUSES:
        contact = company.contacts.filter(email__iexact=thread.recipient_email).first()
        record_message_blocked(company, contact, message, CONTACT_MODE_BLOCK)
    return contact_mode_service.REFUSAL_SENTENCE


def on_follow_up_requested(sender, thread, step=None, **kwargs) -> str | None:
    """Synchronous, inside communicator's follow-up savepoint (`send_robust`: an exception here skips the follow-up
    for this tick): `contact_mode` refuses a sequence follow-up for a company that is not `ai` (communicator then
    stops the sequence as `blocked`), with one `blocked: contact_mode` Activity. None for an `ai` company or a thread
    about no company of leads."""
    company = company_from_ref(thread.subject_ref)
    if company is None or company.contact_mode == ContactMode.AI:
        return None
    contact = company.contacts.filter(email__iexact=thread.recipient_email).first()
    data = {"event": "follow_up_refused", "thread_id": thread.pk, "step": getattr(step, "number", None)}
    message = f"blocked: {CONTACT_MODE_BLOCK}"
    activity_service.record(company, ActivityKind.BLOCKED, message, contact=contact, data=data)
    return CONTACT_MODE_BLOCK


def record_message_blocked(company, contact, message, reason: str) -> None:
    blocked = Activity.objects.filter(company=company, kind=ActivityKind.BLOCKED, data__message_id=message.pk)
    if blocked.exists():
        return
    data = {"message_id": message.pk}
    activity_service.record(company, ActivityKind.BLOCKED, f"blocked: {reason}", contact=contact, data=data)


def record_reply(thread, reply) -> bool:
    """Timeline with the reply's class, the wrong-person flag, the map, the sequence note, the owner's next step as
    a task, and last an alert of the plan's severity. True when the alert went out."""
    company = company_from_ref(thread.subject_ref)
    if company is None:
        return False
    contact = company.contacts.filter(email__iexact=thread.recipient_email).first()
    intent = reply.intent
    data = {"event": "reply", "thread_id": thread.pk, "reply_id": reply.pk, "class": intent}
    message = f"reply received: {intent}" if intent else "reply received"
    activity_service.record(company, ActivityKind.REPLY, message, contact=contact, data=data)
    if contact is not None and intent == WRONG_PERSON:
        contact_service.flag_wrong_person(contact, actor="system")
    company = stage_event_service.apply(company, stage_event_service.reply_event(intent))
    sequence_note_service.record(company, contact, thread_id=thread.pk, since=reply.received_at, actor="system")
    follow_up_service.on_reply(company, contact, reply)
    return alert_reply(company, reply)


def alert_reply(company, reply) -> bool:
    """`Reply from <company> — <class words>` (`— Needs review` for a flagged reply without a class) to the owner, else
    the role; nothing for a plan without an alert."""
    severity = (reply.plan_applied or {}).get("notify") or "high"
    if severity == NO_ALERT:
        return False
    body = (reply.body_text or "")[:REPLY_EXCERPT]
    return alert_service.alert(company, severity=severity, title=reply_title(company.name, reply), body=body)


def block_company(subject_ref: str) -> None:
    company = company_from_ref(subject_ref)
    if company is None:
        return
    company_service.set_do_not_contact(company, True, actor="reviewer")
    activity_service.record(company, ActivityKind.BLOCKED, "skipped by reviewer")


def record_rejected(message, subject_ref: str, reason: str, note: str) -> None:
    """Activity `skipped` with the reviewer's reason code and note, so the company history says why a draft went."""
    company = company_from_ref(subject_ref or message.thread.subject_ref)
    if company is None:
        return
    text = f"draft rejected: {reason}" if reason else "draft rejected"
    data = {"message_id": message.pk, "reason": reason, "note": note}
    activity_service.record(company, ActivityKind.SKIPPED, text, data=data)


def record_sent(message) -> None:
    """Activity `sent`; the company's first one applies `first_sent`."""
    company = company_from_ref(message.thread.subject_ref)
    if company is None:
        return
    first = not company.activities.filter(kind=ActivityKind.SENT).exists()
    contact = company.contacts.filter(email__iexact=message.thread.recipient_email).first()
    activity_service.record(
        company, ActivityKind.SENT, "message sent", contact=contact, data={"message_id": message.pk}
    )
    if first:
        stage_event_service.apply(company, StageEvent.FIRST_SENT)


def finish_sequence(thread) -> None:
    """The optional stage move of `sequence_finished`, then the rotation (which ignores other modules' subjects)."""
    from django_leads.tasks import rotate_thread

    if company := company_from_ref(thread.subject_ref):
        stage_event_service.apply(company, StageEvent.SEQUENCE_FINISHED)
    rotate_thread.delay(thread.pk)


def record_bounce(message, reason: str) -> None:
    company = company_from_ref(message.thread.subject_ref)
    if company is None:
        return
    contact = company.contacts.filter(email__iexact=message.thread.recipient_email).first()
    data = {"message_id": message.pk, "reason": reason}
    activity_service.record(company, ActivityKind.NOTE, "address invalid: hard bounce", contact=contact, data=data)
