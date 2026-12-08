# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Stage rules: conditions in a fixed order, a RuleRun per evaluation, cooldown per (rule, company).

Three phases per rule: (a) under the company row lock the company is re-read, the conditions checked and the run
written — `claimed` when outreach follows; (b) recipient pick (toolbox) among gate-eligible contacts outside any
transaction, then `request_draft` (its own short transaction: gate on locked rows + draft); (c) the run completed. A
redelivered evaluation of the same event finds its run and pays nothing again.

One draft per company and event: of the `communicate` rules of one evaluation only the first (in rule order) that
drafts — or is still drafting — writes; every later one whose checks pass is skipped `superseded_by_rule:<id>`.
`request_audit` and `score` rules are not affected. A `communicate` rule draws its A/B arm per company
(`ab_service`).

Daily draft quota: a run that would draft while the channel has no room left (`draft_quota_service.has_room`) waits
(outcome `waiting`, Activity `rule` "waiting: draft_quota") and counts as the evaluation's writer; the drain resumes
it (`resume_waiting`) with every check again on the locked row, plus a conversation started during the wait.
"""

import logging
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django_communicator.services.policy_service import ChannelConfigError
from django_utils.toolbox import ToolboxDisabledError

from django_leads.enums import (
    CONTACT_MODE_BLOCK,
    ActivityKind,
    ClaimState,
    ContactMode,
    RuleAction,
    RuleOutcome,
    RuleTrigger,
)
from django_leads.models import Company, RuleRun, Stage, StageRule
from django_leads.services import (
    activity_service,
    claim_service,
    condition_service,
    draft_quota_service,
    fact_service,
    scoring_service,
)

logger = logging.getLogger(__name__)

# The reason of a `communicate` run that stood down for an earlier one of the same evaluation: `…<rule id>`.
SUPERSEDED = "superseded_by_rule:"


def evaluate_rules(company: Company, trigger: str, *, stage: Stage | None = None, event: str = "") -> list[RuleRun]:
    """`event` identifies the trigger occurrence (claim key with rule and company); empty = no dedupe."""
    rules = StageRule.objects.filter(channel_id=company.channel_id, trigger=trigger, is_active=True)
    if trigger == RuleTrigger.STAGE_ENTERED:
        rules = rules.filter(stage=stage)
    runs, writer = [], None
    for rule in rules.order_by("order", "id"):
        run = _run(rule, company, event, writer)
        writer = writer or _writer(rule, run)
        runs.append(run)
    return runs


def _writer(rule: StageRule, run: RuleRun) -> int | None:
    """The rule id when this `communicate` run drafted (or is drafting in another worker, or waits for the draft
    quota): later ones stand down."""
    drafting = run.outcome in (RuleOutcome.FIRED, RuleOutcome.WAITING) or run.state == ClaimState.CLAIMED
    return rule.pk if rule.action == RuleAction.COMMUNICATE and drafting else None


def _run(rule: StageRule, company: Company, event: str, writer: int | None = None) -> RuleRun:
    """Never raises: an unexpected error is logged and becomes Activity `rule` plus a skipped run."""
    run = None
    try:
        run, created = _claim(rule, company, event, writer)
        if created and run.state == ClaimState.CLAIMED:
            _complete(run, *_outreach(rule, run.company))
        return run
    except Exception as error:
        logger.exception("leads: rule %s failed for company %s", rule.pk, company.pk)
        message = f"rule error: {type(error).__name__}"
        activity_service.record(company, ActivityKind.RULE, message, data={"rule_id": rule.pk})
        if run is None:
            return _create_run(rule, company, event, RuleOutcome.SKIPPED, message)
        return _complete(run, RuleOutcome.SKIPPED, message, state=ClaimState.FAILED)


def _claim(rule: StageRule, company: Company, event: str, writer: int | None) -> tuple[RuleRun, bool]:
    with transaction.atomic():
        locked = Company.objects.select_for_update().get(pk=company.pk)
        existing = _existing_run(rule, locked, event)
        if existing is not None:
            return existing, False
        outcome, detail = _check(rule, locked, Pending(event=event, writer=writer))
        if outcome is None and not draft_quota_service.has_room(locked.channel):
            outcome, detail = _wait(rule, locked)
        run = _create_run(rule, locked, event, outcome, detail)
        return run, True


def _wait(rule: StageRule, company: Company) -> tuple[str, str]:
    detail = draft_quota_service.WAITING_DETAIL
    data = {"rule_id": rule.pk, "event": "draft_waiting"}
    activity_service.record(company, ActivityKind.RULE, detail, data=data, actor=f"rule:{rule.pk}")
    return RuleOutcome.WAITING, detail


def resume_waiting(run: RuleRun) -> bool:
    """One drain step: the waiting run is checked again and drafts, or leaves the wait with its reason (run and
    Activity). False = no room left: the run keeps waiting and the drain of the channel stops. A broken communicator
    configuration raises (the drain of the channel stops); any other error ends the run like `_run` does."""
    try:
        resumed = _resume_claim(run)
        if resumed is not None and resumed.state == ClaimState.CLAIMED:
            _complete(resumed, *_outreach(resumed.rule, resumed.company))
        return resumed is not None
    except ChannelConfigError:
        raise
    except Exception as error:
        logger.exception("leads: waiting rule run %s failed", run.pk)
        message = f"rule error: {type(error).__name__}"
        activity_service.record(run.company, ActivityKind.RULE, message, data={"rule_id": run.rule_id})
        _complete(run, RuleOutcome.SKIPPED, message, state=ClaimState.FAILED)
        return True


def _resume_claim(run: RuleRun) -> RuleRun | None:
    """On the locked company row: the run claimed again (`claimed`), dropped (`done` with a reason), or None when
    there is no room. A run another drain took meanwhile comes back as it was (`done`: nothing follows)."""
    with transaction.atomic():
        company = Company.objects.select_for_update().get(pk=run.company_id)
        current = RuleRun.objects.select_for_update().filter(pk=run.pk, outcome=RuleOutcome.WAITING).first()
        if current is None:
            return run
        outcome, detail = _recheck(run.rule, company, current)
        if outcome is None and not draft_quota_service.has_room(company.channel):
            return None
        current.outcome, current.detail = outcome or "", detail[:255]
        current.state = ClaimState.CLAIMED if outcome is None else ClaimState.DONE
        if outcome is None:
            current.fired_at = timezone.now()  # the cooldown starts with the draft, not with the wait
        current.save(update_fields=["outcome", "detail", "state", "fired_at"])
        current.rule, current.company = run.rule, company
        return current


def _recheck(rule: StageRule, company: Company, run: RuleRun) -> tuple[str | None, str]:
    """A wait older than `MAX_WAIT_DAYS`, a rule switched off meanwhile, a `stage_entered` run whose company left
    that stage (or entered it again: another event), then the checks of a fresh evaluation (contact mode, one draft
    per event, cooldown, conditions, …) and a conversation started during the wait (an outbound message or a reply
    since `fired_at`)."""
    from django_leads.services import contact_mode_service

    if run.fired_at < timezone.now() - timedelta(days=draft_quota_service.MAX_WAIT_DAYS):
        return _stop(company, rule, RuleOutcome.SKIPPED, ActivityKind.SKIPPED, "skipped: wait_expired")
    if not rule.is_active:
        return _stop(company, rule, RuleOutcome.SKIPPED, ActivityKind.SKIPPED, "skipped: rule inactive")
    if rule.trigger == RuleTrigger.STAGE_ENTERED and not _in_entered_stage(company, rule, run.event_key):
        return _stop(company, rule, RuleOutcome.SKIPPED, ActivityKind.SKIPPED, "skipped: stage_changed")
    outcome, detail = _check(rule, company, Pending(event=run.event_key, writer=_drafted_meanwhile(run)))
    if outcome is None and contact_mode_service.conversation_since(company, run.fired_at):
        return _stop(company, rule, RuleOutcome.SKIPPED, ActivityKind.SKIPPED, "skipped: conversation_started")
    return outcome, detail


def _in_entered_stage(company: Company, rule: StageRule, event: str) -> bool:
    """Still in the rule's stage, and (for an evaluation with an event) still the same entry into it."""
    if company.stage_id != rule.stage_id:
        return False
    entry = f"stage:{rule.stage_id}:{company.stage_entered_at.isoformat()}"
    return not event.startswith("stage:") or event == entry


def _drafted_meanwhile(run: RuleRun) -> int | None:
    """Another `communicate` rule that drafted (or is drafting) for the same company and event."""
    if not run.event_key:
        return None
    others = RuleRun.objects.filter(
        company_id=run.company_id, event_key=run.event_key, rule__action=RuleAction.COMMUNICATE
    ).exclude(pk=run.pk)
    drafting = others.filter(Q(outcome=RuleOutcome.FIRED) | Q(state=ClaimState.CLAIMED)).first()
    return drafting.rule_id if drafting else None


def _existing_run(rule: StageRule, company: Company, event: str) -> RuleRun | None:
    run = RuleRun.objects.filter(rule=rule, company=company, event_key=event).first() if event else None
    if run is not None and run.state == ClaimState.CLAIMED and run.fired_at < claim_service.stale_before():
        _complete(run, RuleOutcome.SKIPPED, claim_service.OUTCOME_UNKNOWN, state=ClaimState.FAILED)
    return run


def _create_run(rule: StageRule, company: Company, event: str, outcome: str | None, detail: str) -> RuleRun:
    state = ClaimState.CLAIMED if outcome is None else ClaimState.DONE
    fields = {"outcome": outcome or "", "detail": detail[:255], "state": state, "event_key": event}
    return RuleRun.objects.create(rule=rule, company=company, **fields)


def _complete(
    run: RuleRun, outcome: str, detail: str, message_id: int | None = None, *, state: str = ClaimState.DONE
) -> RuleRun:
    run.outcome, run.detail, run.state, run.message_id = outcome, detail[:255], state, message_id
    run.save(update_fields=["outcome", "detail", "state", "message_id"])
    return run


@dataclass(frozen=True)
class Pending:
    """What one evaluation knows besides the rule: its event, and the `communicate` rule that already drafts."""

    event: str = ""
    writer: int | None = None


def _check(rule: StageRule, company: Company, pending: Pending) -> tuple[str | None, str]:
    """Checks in a fixed order on the locked row (do not contact, cooldown, conditions, action, contact mode, an
    earlier drafting rule, a handover overtaken meanwhile); `None` outcome = outreach follows outside the lock.
    `score` runs in every contact mode, the other actions only for an `ai` company."""
    from django_leads.services import contact_mode_service, intel_service

    if company.do_not_contact:
        return _stop(company, rule, RuleOutcome.BLOCKED, ActivityKind.BLOCKED, "blocked: do_not_contact")
    if _in_cooldown(rule, company):
        return _stop(company, rule, RuleOutcome.COOLDOWN, ActivityKind.RULE, "rule cooldown")
    if failed := _failing_condition(rule, company):
        return _stop(company, rule, RuleOutcome.SKIPPED, ActivityKind.SKIPPED, f"skipped: condition {failed['field']}")
    if rule.action == RuleAction.SCORE:
        return _score(rule, company)
    if company.contact_mode != ContactMode.AI:
        return _stop(company, rule, RuleOutcome.BLOCKED, ActivityKind.BLOCKED, f"blocked: {CONTACT_MODE_BLOCK}")
    if rule.action == RuleAction.COMMUNICATE and pending.writer:
        return _stop(company, rule, RuleOutcome.SKIPPED, ActivityKind.SKIPPED, f"skipped: {SUPERSEDED}{pending.writer}")
    stale = rule.trigger == RuleTrigger.CONTACT_MODE_AI and contact_mode_service.stale_handover(company, pending.event)
    if stale:
        return _stop(company, rule, RuleOutcome.SKIPPED, ActivityKind.SKIPPED, f"skipped: handover {stale}")
    if rule.action == RuleAction.REQUEST_AUDIT:
        intel_service.request_audit_for(company, actor=f"rule:{rule.pk}")
        return RuleOutcome.FIRED, "audit requested"
    return _outreach_check(rule, company)


def _outreach_check(rule: StageRule, company: Company) -> tuple[str | None, str]:
    from django_leads.services import recipient_service

    if rule.require_hooks and not company.hooks:
        return _stop(company, rule, RuleOutcome.SKIPPED, ActivityKind.SKIPPED, "skipped: no hooks")
    if rule.require_email and not recipient_service.candidates(company):
        return _stop(company, rule, RuleOutcome.SKIPPED, ActivityKind.SKIPPED, "skipped: no email")
    return None, "claimed"


def _failing_condition(rule: StageRule, company: Company) -> dict | None:
    """All conditions must hold; a failing one skips the rule (no cooldown starts)."""
    if not rule.conditions:
        return None
    fields = fact_service.field_map(company.channel)
    return condition_service.first_failing(rule.conditions, fact_service.facts(company), fields)


def _score(rule: StageRule, company: Company) -> tuple[str, str]:
    try:
        result = scoring_service.score_and_record(company, actor=f"rule:{rule.pk}")
    except scoring_service.NoScoringProfile:
        return _stop(company, rule, RuleOutcome.SKIPPED, ActivityKind.SKIPPED, "skipped: no scoring profile")
    return RuleOutcome.FIRED, f"score {result.segment} ({result.points} points)"


def _outreach(rule: StageRule, company: Company) -> tuple[str, str] | tuple[str, str, int]:
    """No lock held: the pick may call the toolbox; `request_draft` takes the outreach gate on locked rows. The
    template is the company's A/B arm of the rule (drawn once); a draft is the third element."""
    from django_leads.services import ab_service, outreach_service, recipient_service

    contact, _ = recipient_service.pick_recipient(company, rule)
    if contact is None:
        return _stop(company, rule, RuleOutcome.BLOCKED, ActivityKind.BLOCKED, "blocked: no_eligible_contact")
    draw = ab_service.draw_for(rule, company)
    extra = ab_service.draft_data(rule, draw)
    try:
        result = outreach_service.request_draft(
            company, contact, draw.template_key, actor=f"rule:{rule.pk}", extra=extra
        )
    except ToolboxDisabledError:  # the activity is recorded; a skipped run starts no cooldown
        return RuleOutcome.SKIPPED, outreach_service.SKIPPED_TOOLBOX_DISABLED
    if isinstance(result, outreach_service.Blocked):
        return RuleOutcome.BLOCKED, f"blocked: {result.reason}"
    if result is None:
        return RuleOutcome.SKIPPED, "no draft"
    ab_service.attach_message(draw, result.pk)
    return RuleOutcome.FIRED, f"message {result.pk} {result.status}", result.pk


def _in_cooldown(rule: StageRule, company: Company) -> bool:
    """Only fired runs and runs still in flight count — skipped, blocked and cooldown runs never do, nor a run whose
    draft a switch away from `ai` withdrew."""
    since = timezone.now() - timedelta(hours=rule.cooldown_hours)
    runs = RuleRun.objects.filter(rule=rule, company=company, fired_at__gt=since, withdrawn_at__isnull=True)
    return runs.filter(Q(outcome=RuleOutcome.FIRED) | Q(state=ClaimState.CLAIMED)).exists()


def _stop(company: Company, rule: StageRule, outcome: str, kind: str, message: str) -> tuple[str, str]:
    activity_service.record(company, kind, message, data={"rule_id": rule.pk}, actor=f"rule:{rule.pk}")
    return outcome, message
