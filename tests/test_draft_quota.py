# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Daily draft quota (F10), leads side: rule drafts wait when the channel has no room, the drain drafts them best
score first then oldest wait, every check runs again at drain time, the rotation counts, the count is visible."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from django.utils import timezone
from django_communicator.models import Channel as CommunicatorChannel
from django_communicator.models import Message, Reply, SendPolicy, Thread
from django_communicator.services import clock_service

from django_leads.enums import ActivityKind, ClaimState, ContactMode, RuleOutcome, RuleTrigger
from django_leads.models import Activity, Claim, Company, RuleRun, Stage
from django_leads.services import (
    company_service,
    contact_mode_service,
    draft_quota_service,
    rotation_service,
    rule_service,
)
from django_leads.tasks import draft_waiting
from tests.conftest import api_url
from tests.test_pipeline import first_thread, threads  # noqa: F401 — fixture

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("ai_companies")]

WAITING = draft_quota_service.WAITING_DETAIL


@pytest.fixture
def communicate(draft_quota):
    """Every draft takes one slot of the stubbed quota, as communicator counts it."""
    ids = iter(range(900, 1000))

    def draft(**kwargs):
        draft_quota.remaining = max(draft_quota.remaining - 1, 0)
        return SimpleNamespace(pk=next(ids), status="review_required")

    with (
        mock.patch("django_leads.services.outreach_service.communicate", side_effect=draft) as patched,
        mock.patch("django_leads.services.outreach_service.render_legal_footer", return_value="footer"),
        mock.patch("django_leads.services.outreach_service.resolve_clause_set"),
    ):
        yield patched


def lead(channel, name: str, score: int | None = None) -> Company:
    from django_leads.models import Contact

    company = company_service.upsert_company(channel, {"domain": f"{name}.test", "name": name, "source": "csv"})[0]
    company.hooks, company.score_points = [{"challenge": "x"}], score
    company.stage = Stage.objects.get(channel=channel, key="contacted")  # the stage the rules are on
    company.save(update_fields=["hooks", "score_points", "stage"])
    Contact.objects.create(company=company, email=f"anna@{name}.test", is_primary=True, legal_basis="consent")
    return company


def enter(company, rule, event: str = "e1") -> list[RuleRun]:
    return rule_service.evaluate_rules(company, RuleTrigger.STAGE_ENTERED, stage=rule.stage, event=event)


def waits(channel) -> list[str]:
    return [run.company.name for run in draft_quota_service.waiting(channel).select_related("company")]


# --- the wait ------------------------------------------------------------------------------------------------------


def test_drafts_stop_at_the_quota_and_the_rest_waits(channel, make_rule, communicate, draft_quota):
    draft_quota.remaining = 1
    rule = make_rule()
    first, second = lead(channel, "alfa"), lead(channel, "beta")
    assert enter(first, rule)[0].outcome == RuleOutcome.FIRED
    waiting = enter(second, rule)[0]
    assert (waiting.outcome, waiting.detail, waiting.state) == (RuleOutcome.WAITING, WAITING, ClaimState.DONE)
    assert communicate.call_count == 1
    activity = Activity.objects.get(company=second, kind=ActivityKind.RULE)
    assert activity.message == WAITING and activity.data == {"rule_id": rule.pk, "event": "draft_waiting"}
    assert enter(second, rule)[0].pk == waiting.pk  # a redelivered event keeps the wait, no second run


def test_a_waiting_rule_is_the_writer_of_its_event(channel, make_rule, communicate, draft_quota):
    draft_quota.remaining = 0
    first = make_rule(order=0)
    make_rule(order=1, template_key="lead.cold.shop")
    runs = enter(lead(channel, "alfa"), first)
    assert [run.outcome for run in runs] == [RuleOutcome.WAITING, RuleOutcome.SKIPPED]
    assert runs[1].detail == f"skipped: {rule_service.SUPERSEDED}{first.pk}"


def test_only_drafts_ask_the_quota(channel, make_rule, communicate, draft_quota):
    from django_leads.enums import RuleAction

    draft_quota.remaining = 0
    score = make_rule(order=0, action=RuleAction.SCORE)
    make_rule(order=1, action=RuleAction.REQUEST_AUDIT)
    with mock.patch("django_leads.services.intel_service.request_audit_for"):
        runs = enter(lead(channel, "alfa"), score)
    assert [run.outcome for run in runs] == [RuleOutcome.SKIPPED, RuleOutcome.FIRED]  # no scoring profile; audit
    personal = lead(channel, "beta")
    Company.objects.filter(pk=personal.pk).update(contact_mode=ContactMode.PERSONAL)
    personal.refresh_from_db()
    assert enter(personal, make_rule(order=2), "e2")[-1].detail == "blocked: contact_mode"  # the gate comes first
    assert draft_quota.calls == 0


def test_a_draft_in_flight_holds_its_slot(channel, make_rule, communicate, draft_quota):
    draft_quota.remaining = 1
    rule = make_rule()
    other = lead(channel, "alfa")
    RuleRun.objects.create(rule=rule, company=other, event_key="x", state=ClaimState.CLAIMED)  # another worker
    assert enter(lead(channel, "beta"), rule)[0].outcome == RuleOutcome.WAITING
    RuleRun.objects.filter(event_key="x").update(fired_at=timezone.now() - timedelta(hours=2))  # stale: no slot
    assert enter(lead(channel, "gamma"), rule)[0].outcome == RuleOutcome.FIRED


# --- the drain -----------------------------------------------------------------------------------------------------


def test_the_drain_drafts_best_score_first_then_the_oldest_wait(channel, make_rule, communicate, draft_quota):
    draft_quota.remaining = 0
    rule = make_rule()
    names = [("unscored", None), ("low", 10), ("old-high", 50), ("new-high", 50)]
    for age, (name, score) in enumerate(names):
        run = enter(lead(channel, name, score), rule)[0]
        RuleRun.objects.filter(pk=run.pk).update(fired_at=timezone.now() - timedelta(hours=10 - age))
    assert waits(channel) == ["old-high", "new-high", "low", "unscored"]

    assert draft_quota_service.drain(channel) == 0 and communicate.call_count == 0  # no room: nothing moves
    draft_quota.remaining = 3
    assert draft_quota_service.drain(channel) == 3
    assert waits(channel) == ["unscored"]
    drafted = [call.kwargs["recipient"].email for call in communicate.call_args_list]
    assert drafted == ["anna@old-high.test", "anna@new-high.test", "anna@low.test"]
    resumed = RuleRun.objects.get(company__name="old-high")
    assert resumed.outcome == RuleOutcome.FIRED and resumed.message_id == 900
    assert resumed.fired_at > timezone.now() - timedelta(minutes=1)  # the cooldown starts with the draft


def test_the_task_drains_every_channel(channel, make_rule, communicate, draft_quota):
    draft_quota.remaining = 0
    enter(lead(channel, "alfa"), make_rule())
    draft_quota.remaining = 5
    assert draft_waiting() == 1
    assert not RuleRun.objects.filter(outcome=RuleOutcome.WAITING).exists()


def test_a_broken_channel_does_not_stop_the_drain_of_the_others(channel, make_rule, communicate, draft_quota):
    from django_communicator.services.policy_service import ChannelConfigError

    draft_quota.remaining = 0
    enter(lead(channel, "alfa"), make_rule())
    with mock.patch.object(draft_quota_service, "drain", side_effect=ChannelConfigError("bad timezone")):
        assert draft_quota_service.drain_all() == 0
    assert waits(channel) == ["alfa"]


def wait_for(channel, make_rule, draft_quota, name: str = "alfa"):
    draft_quota.remaining = 0
    rule = make_rule()
    company = lead(channel, name)
    run = enter(company, rule)[0]
    RuleRun.objects.filter(pk=run.pk).update(fired_at=timezone.now() - timedelta(hours=1))
    draft_quota.remaining = 10
    return rule, company, run


def test_the_drain_drops_a_company_that_left_ai_by_any_path(channel, make_rule, communicate, draft_quota):
    _, company, run = wait_for(channel, make_rule, draft_quota)
    Company.objects.filter(pk=company.pk).update(contact_mode=ContactMode.PHONE)  # not through the service
    assert draft_quota_service.drain(channel) == 1
    run.refresh_from_db()
    assert (run.outcome, run.detail) == (RuleOutcome.BLOCKED, "blocked: contact_mode")
    communicate.assert_not_called()


def test_a_switch_away_from_ai_ends_the_wait_at_once(channel, make_rule, communicate, draft_quota):
    _, company, run = wait_for(channel, make_rule, draft_quota)
    contact_mode_service.set_mode(company, ContactMode.PERSONAL, actor="anna")
    run.refresh_from_db()
    assert (run.outcome, run.detail) == (RuleOutcome.BLOCKED, "blocked: contact_mode")
    note = Activity.objects.get(company=company, data__event="automation_stopped")
    assert note.data["waits_ended"] == 1


def test_the_drain_drops_a_company_whose_conversation_started(channel, make_rule, communicate, draft_quota):
    _, company, run = wait_for(channel, make_rule, draft_quota)
    mailer = CommunicatorChannel.objects.create(idx=channel.idx, label="Europe")
    thread = Thread.objects.create(
        channel=mailer, subject_ref=f"leads.Company:{company.pk}", recipient_email="anna@alfa.test"
    )
    Reply.objects.create(
        channel=mailer, thread=thread, from_email="anna@alfa.test", kind="reply", matched_by="header",
        inbound_message_id="<r@x>", received_at=timezone.now(),
    )  # fmt: skip
    draft_quota_service.drain(channel)
    run.refresh_from_db()
    assert (run.outcome, run.detail) == (RuleOutcome.SKIPPED, "skipped: conversation_started")
    assert Activity.objects.filter(company=company, message="skipped: conversation_started").exists()


def test_a_conversation_from_before_the_wait_does_not_drop_it(channel, make_rule, communicate, draft_quota):
    _, company, run = wait_for(channel, make_rule, draft_quota)
    mailer = CommunicatorChannel.objects.create(idx=channel.idx, label="Europe")
    thread = Thread.objects.create(
        channel=mailer, subject_ref=f"leads.Company:{company.pk}", recipient_email="anna@alfa.test"
    )
    message = Message.objects.create(thread=thread, status="sent", legal_footer="x")
    Message.objects.filter(pk=message.pk).update(created_at=timezone.now() - timedelta(days=3))
    draft_quota_service.drain(channel)
    run.refresh_from_db()
    assert run.outcome == RuleOutcome.FIRED


def test_the_drain_keeps_one_draft_per_company_and_event(channel, make_rule, communicate, draft_quota):
    rule, company, run = wait_for(channel, make_rule, draft_quota)
    other = make_rule(order=5, template_key="lead.cold.shop")
    RuleRun.objects.create(rule=other, company=company, event_key=run.event_key, outcome=RuleOutcome.FIRED)
    draft_quota_service.drain(channel)
    run.refresh_from_db()
    assert run.detail == f"skipped: {rule_service.SUPERSEDED}{other.pk}"


def test_the_drain_drops_the_run_of_a_switched_off_rule(channel, make_rule, communicate, draft_quota):
    rule, _, run = wait_for(channel, make_rule, draft_quota)
    rule.is_active = False
    rule.save(update_fields=["is_active"])
    draft_quota_service.drain(channel)
    run.refresh_from_db()
    assert (run.outcome, run.detail) == (RuleOutcome.SKIPPED, "skipped: rule inactive")


def test_a_failing_draft_leaves_the_wait_and_the_drain_goes_on(channel, make_rule, communicate, draft_quota):
    _, first, run = wait_for(channel, make_rule, draft_quota)
    communicate.side_effect = [RuntimeError("boom"), SimpleNamespace(pk=5, status="review_required")]
    draft_quota.remaining = 0
    run_b = enter(lead(channel, "beta"), run.rule)[0]
    draft_quota.remaining = 10
    assert draft_quota_service.drain(channel) == 2
    run.refresh_from_db()
    run_b.refresh_from_db()
    assert (run.outcome, run.state, run.detail) == (RuleOutcome.SKIPPED, ClaimState.FAILED, "rule error: RuntimeError")
    assert run_b.outcome == RuleOutcome.FIRED


# --- the rotation --------------------------------------------------------------------------------------------------


def test_the_rotation_waits_for_the_quota_without_a_failure(shop, threads, draft_quota):  # noqa: F811
    draft_quota.remaining = 0
    thread = first_thread(threads, shop)
    assert rotation_service.rotate_thread(thread) is None
    claim = Claim.objects.get(key=f"rotation:{thread.pk}")
    assert (claim.state, claim.detail, claim.failures) == (ClaimState.RETRY, "draft_quota", 0)
    assert Activity.objects.filter(company=shop, message=draft_quota_service.ROTATION_WAITING).exists()
    threads.assert_not_called()
    draft_quota.remaining = 1
    assert rotation_service.rotate_thread(thread).email == "ola@example-shop-4.test"  # due at once, not in 24 h


def test_a_rotation_in_flight_holds_its_slot(channel, shop, make_rule, communicate, draft_quota):
    draft_quota.remaining = 1
    Claim.objects.create(company=shop, key="rotation:77", state=ClaimState.CLAIMED, attempted_at=timezone.now())
    assert enter(lead(channel, "alfa"), make_rule())[0].outcome == RuleOutcome.WAITING


# --- what the CMS sees ---------------------------------------------------------------------------------------------


def test_the_waiting_count_and_the_list_filter(admin_api, channel, make_rule, communicate, draft_quota):
    draft_quota.remaining = 0
    rule = make_rule()
    alfa = lead(channel, "alfa")
    enter(alfa, rule, "e1")
    enter(alfa, rule, "e2")  # a second wait of the same company counts once
    enter(lead(channel, "beta"), rule)
    lead(channel, "gamma")

    body = admin_api.get(api_url("drafts/waiting/")).json()
    assert body == {"waiting": 2, "quota": None}  # no communicator channel: no quota
    names = [row["name"] for row in admin_api.get(api_url("companies/?draft_waiting=true")).json()["results"]]
    assert names == ["alfa", "beta"]
    others = admin_api.get(api_url("companies/?draft_waiting=false")).json()["results"]
    assert [row["name"] for row in others] == ["gamma"]


def test_the_quota_is_communicators_of_the_channel_day(admin_api, channel, monkeypatch):
    mailer = CommunicatorChannel.objects.create(idx=channel.idx, label="Europe", timezone="Europe/Warsaw")
    SendPolicy.objects.create(channel=mailer, daily_cap=4, business_days_only=False)
    frozen = datetime(2026, 12, 9, 0, 30, tzinfo=UTC)  # 01:30 in Warsaw: a new local day
    clock_service.set_override(mailer, frozen)
    thread = Thread.objects.create(channel=mailer, subject_ref="leads.Company:1", recipient_email="a@b.test")
    offset = clock_service.offset_for(mailer)  # created_at is wall clock; the quota reads it on the channel clock
    today, yesterday = (Message.objects.create(thread=thread, legal_footer="x", automated=True) for _ in range(2))
    Message.objects.filter(pk=today.pk).update(created_at=frozen - timedelta(minutes=10) - offset)
    Message.objects.filter(pk=yesterday.pk).update(created_at=frozen - timedelta(hours=2) - offset)  # 23:30, yesterday
    try:
        body = admin_api.get(api_url("drafts/waiting/")).json()
    finally:
        clock_service.set_override(mailer, None)
    quota = {"cap": 4, "open_day": True, "percent": 125, "quota": 5, "used": 1, "remaining": 4}
    assert body == {"waiting": 0, "quota": quota}


def test_the_waiting_count_needs_the_companies_area(customer_api, channel):
    assert customer_api.get(api_url("drafts/waiting/")).status_code == 403


# --- round 2: stale waits, the stalled-quota alert, areas, the migration -------------------------------------------


@pytest.mark.parametrize("change", ["stage_changed", "wait_expired"])
def test_a_wait_that_lost_its_moment_is_dropped(channel, make_rule, communicate, draft_quota, change):
    _, company, run = wait_for(channel, make_rule, draft_quota)
    if change == "stage_changed":
        Company.objects.filter(pk=company.pk).update(stage=Stage.objects.get(channel=channel, key="replied"))
    else:
        RuleRun.objects.filter(pk=run.pk).update(fired_at=timezone.now() - timedelta(days=15))
    draft_quota_service.drain(channel)
    run.refresh_from_db()
    assert (run.outcome, run.detail) == (RuleOutcome.SKIPPED, f"skipped: {change}")
    communicate.assert_not_called()


def test_runs_waiting_on_a_zero_quota_alert_the_channel_once_a_day(channel, make_rule, communicate, draft_quota):
    from django.core.cache import cache

    from django_leads.services import alert_service

    cache.clear()
    CommunicatorChannel.objects.create(idx=channel.idx, label="Europe")  # no send policy: cap 0
    draft_quota.remaining = 0
    enter(lead(channel, "alfa"), make_rule())
    with mock.patch.object(alert_service, "alert_channel", return_value=True) as alerted:
        draft_quota_service.drain_all()
        draft_quota_service.drain_all()
    assert alerted.call_count == 1 and alerted.call_args.kwargs["severity"] == "high"


def test_settings_areas_guard_the_workbench_and_the_team_report():
    from django_leads.api.admin.views.company_action_views import CompanyDraftPreviewView
    from django_leads.api.admin.views.company_views import CompanySampleView
    from django_leads.api.admin.views.report_views import TeamActivityView

    assert CompanyDraftPreviewView.access_area == TeamActivityView.access_area == "leads.settings"
    assert CompanySampleView.access_area == "leads.companies"


def test_the_waiting_index_is_built_concurrently():
    import importlib

    migration = importlib.import_module("django_leads.migrations.0023_draft_quota_wait").Migration
    assert migration.atomic is False
    assert type(migration.operations[1]).__name__ == "AddIndexConcurrentlyOnPostgres"
