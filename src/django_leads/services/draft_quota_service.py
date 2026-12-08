# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Daily quota of automated drafts (F10), leads side: communicator counts the quota
(`django_communicator.services.draft_quota_service`), leads paces its automated drafts by it.

A `communicate` rule run that would draft for an `ai` company while no room is left waits (`RuleRun` outcome
`waiting`) instead; a drain (beat task `django_leads.draft_waiting`) drafts the waiting runs while room remains, best
score first (never scored last), then the oldest wait. The rotation counts too (it writes a first draft to a new
contact) but waits in its own claim (`retry`, `draft_quota`) for the next rotation scan.

Room = communicator's `remaining_today` minus the drafts leads is writing right now (claimed rule runs and rotation
claims that have no message yet). The check runs under the leads channel row lock inside the transaction that writes
the claim, so two workers never take the last slot twice. Lock order: company, then channel. A channel without a
communicator channel has no quota here (the draft path reports the missing channel).
"""

import logging
from typing import Any

from django.core.cache import cache
from django.db.models import F, QuerySet
from django.utils import timezone
from django_communicator.models import Channel as CommunicatorChannel
from django_communicator.services import draft_quota_service as communicator_quota

from django_leads.enums import ClaimState, RuleAction, RuleOutcome
from django_leads.models import Channel, Claim, Company, RuleRun
from django_leads.services import alert_service, claim_service

logger = logging.getLogger(__name__)

DRAFT_QUOTA = "draft_quota"
WAITING_DETAIL = f"waiting: {DRAFT_QUOTA}"
ROTATION_WAITING = f"rotation waiting: {DRAFT_QUOTA}"
STALLED_SUBJECT = "leads.DraftQuota:{day}"
STALLED_CACHE_KEY = "leads:draft-quota-stalled:{channel}:{day}"
# A run waiting longer is dropped at the drain (`skipped: wait_expired`): the moment it was meant for has passed.
MAX_WAIT_DAYS = 14


def has_room(channel: Channel) -> bool:
    """Inside the caller's transaction: locks the channel row (released at commit, after the claim is written)."""
    Channel.objects.select_for_update().filter(pk=channel.pk).first()
    try:
        remaining = communicator_quota.remaining_today(channel.idx)
    except CommunicatorChannel.DoesNotExist:
        return True
    return remaining - _in_flight(channel) > 0


def _in_flight(channel: Channel) -> int:
    since = claim_service.stale_before()
    runs = RuleRun.objects.filter(
        company__channel=channel,
        rule__action=RuleAction.COMMUNICATE,
        state=ClaimState.CLAIMED,
        message_id__isnull=True,
        fired_at__gte=since,
    )
    rotations = Claim.objects.filter(
        company__channel=channel, key__startswith="rotation:", state=ClaimState.CLAIMED, attempted_at__gte=since
    )
    return runs.count() + rotations.count()


def waiting(channel: Channel) -> QuerySet[RuleRun]:
    """The waiting runs of the channel in drain order: best score first (never scored last), then the oldest wait."""
    runs = RuleRun.objects.filter(company__channel=channel, outcome=RuleOutcome.WAITING)
    return runs.order_by(F("company__score_points").desc(nulls_last=True), "fired_at", "pk")


def status(channel: Channel) -> dict[str, Any]:
    """`waiting` = companies with a waiting run; `quota` = communicator's `quota_status` (null without a communicator
    channel)."""
    count = waiting(channel).order_by().values("company_id").distinct().count()
    try:
        quota = communicator_quota.quota_status(channel.idx)
    except CommunicatorChannel.DoesNotExist:
        quota = None
    return {"waiting": count, "quota": quota}


def drain(channel: Channel) -> int:
    """Drafts waiting runs while room remains; returns how many runs left the wait (drafted or dropped)."""
    from django_leads.services import rule_service

    handled = 0
    while (run := waiting(channel).select_related("rule", "company").first()) is not None:
        if not rule_service.resume_waiting(run):
            break
        handled += 1
    return handled


def drain_all() -> int:
    """Every channel with a waiting run; one channel failing (a bad communicator configuration) never stops the rest."""
    channels = Channel.objects.filter(companies__rule_runs__outcome=RuleOutcome.WAITING).distinct().order_by("pk")
    return sum(_drain_isolated(channel) for channel in channels)


def _drain_isolated(channel: Channel) -> int:
    try:
        alert_if_stalled(channel)
        return drain(channel)
    except Exception:
        logger.exception("leads: draining the draft wait of channel %s failed", channel.idx)
        return 0


def alert_if_stalled(channel: Channel) -> bool:
    """Runs wait and the quota of the day is 0 although the day is open (or no cap at all: no send policy, every
    mailbox paused): one channel alert per day, so a missing send policy is noticed. True when alerted."""
    try:
        quota = communicator_quota.quota_status(channel.idx)
    except CommunicatorChannel.DoesNotExist:
        return False
    if quota["quota"] or not (quota["open_day"] or quota["cap"] == 0):
        return False
    day = timezone.localdate().isoformat()
    if not cache.add(STALLED_CACHE_KEY.format(channel=channel.idx, day=day), True, timeout=2 * 24 * 3600):
        return False
    title = "Drafts are waiting: the daily draft quota is 0"
    body = (
        f"Sending cap {quota['cap']}, quota {quota['percent']} %: no automated draft can be written today. Check the "
        "communicator send policy of the channel (no policy = cap 0) and its mailboxes."
    )
    subject = STALLED_SUBJECT.format(day=day)
    return alert_service.alert_channel(channel, severity="high", subject_ref=subject, title=title, body=body)


def end_waits(company: Company, reason: str) -> int:
    """The company's waiting runs end `blocked` with `reason` (a switch away from `ai`); returns how many."""
    runs = RuleRun.objects.filter(company=company, outcome=RuleOutcome.WAITING)
    return runs.update(outcome=RuleOutcome.BLOCKED, detail=f"blocked: {reason}")
