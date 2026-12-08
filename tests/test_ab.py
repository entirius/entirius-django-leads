# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""One draft per company and trigger (F7) and A/B in a rule (F6): the first drafting communicate rule wins, a rule
draws its arm per company once and for good, arms are validated and migrated, results come per arm."""

import importlib
import random
from collections import Counter
from types import SimpleNamespace
from unittest import mock

import pytest
from django.apps import apps
from django.utils import timezone
from django_communicator.models import Channel as CommunicatorChannel
from django_communicator.models import Message, MessageTemplate, Reply, Thread
from django_communicator.services import template_service

from django_leads.enums import ActivityKind, RuleAction, RuleTrigger
from django_leads.models import Activity, RuleDraw, RuleRun, StageRule
from django_leads.services import ab_service, rule_service
from tests.conftest import api_url

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("ai_companies")]

A, B = "lead.cold.speed", "lead.cold.price"


@pytest.fixture
def communicate():
    """Every draft gets the next message id."""
    ids = iter(range(700, 800))
    with (
        mock.patch(
            "django_leads.services.outreach_service.communicate",
            side_effect=lambda **kwargs: SimpleNamespace(pk=next(ids), status="review_required"),
        ) as patched,
        mock.patch("django_leads.services.outreach_service.render_legal_footer", return_value="footer"),
        mock.patch("django_leads.services.outreach_service.resolve_clause_set"),
    ):
        yield patched


@pytest.fixture
def seeded(monkeypatch):
    monkeypatch.setattr(ab_service, "RNG", random.Random(7))  # noqa: S311


@pytest.fixture
def mailer(channel) -> CommunicatorChannel:
    return CommunicatorChannel.objects.create(
        idx=channel.idx, label="Europe", default_language=channel.default_language
    )


def template(mailer, key: str) -> MessageTemplate:
    fields = {"key": key, "kind": "static", "language": mailer.default_language, "subject": "Hi", "body": "Hello"}
    return template_service.save_template(MessageTemplate(channel=mailer, **fields))


def evaluate(company, rule, event: str):
    return rule_service.evaluate_rules(company, RuleTrigger.STAGE_ENTERED, stage=rule.stage, event=event)


# --- F7 one draft per company and trigger -------------------------------------------------------------------------


def test_the_first_drafting_rule_writes_and_later_ones_are_recorded_as_superseded(shop, make_rule, communicate):
    first = make_rule(order=0)
    second = make_rule(order=1, template_key="lead.cold.shop")
    runs = evaluate(shop, first, "e1")
    assert [(run.rule_id, run.outcome) for run in runs] == [(first.pk, "fired"), (second.pk, "skipped")]
    assert runs[1].detail == f"skipped: superseded_by_rule:{first.pk}"
    skipped = Activity.objects.get(company=shop, kind=ActivityKind.SKIPPED)
    assert skipped.message == f"skipped: superseded_by_rule:{first.pk}" and skipped.data == {"rule_id": second.pk}
    assert communicate.call_count == 1


def test_a_rule_that_wrote_nothing_does_not_supersede_the_next(shop, make_rule, communicate):
    shop.hooks = []
    shop.save(update_fields=["hooks"])
    strict = make_rule(order=0)  # require_hooks: skipped, no draft
    lenient = make_rule(order=1, require_hooks=False, template_key="lead.cold.shop")
    runs = evaluate(shop, strict, "e1")
    assert [(run.rule_id, run.outcome) for run in runs] == [(strict.pk, "skipped"), (lenient.pk, "fired")]


def test_audit_and_score_rules_are_not_superseded(shop, make_rule, communicate):
    first = make_rule(order=0)
    audit = make_rule(order=1, action=RuleAction.REQUEST_AUDIT)
    score = make_rule(order=2, action=RuleAction.SCORE)
    with (
        mock.patch("django_leads.services.intel_service.request_audit_for") as audit_call,
        mock.patch.object(rule_service.scoring_service, "score_and_record") as score_call,
    ):
        score_call.return_value = SimpleNamespace(segment="S1", points=10)
        runs = evaluate(shop, first, "e1")
    assert [run.outcome for run in runs] == ["fired", "fired", "fired"]
    audit_call.assert_called_once()
    score_call.assert_called_once()
    assert [run.rule_id for run in runs] == [first.pk, audit.pk, score.pk]


def test_the_contact_mode_gate_comes_before_the_supersede(shop, make_rule, communicate):
    from django_leads.models import Company

    Company.objects.filter(pk=shop.pk).update(contact_mode="personal")
    shop.refresh_from_db()
    first, _ = make_rule(order=0), make_rule(order=1, template_key="lead.cold.shop")
    assert [run.detail for run in evaluate(shop, first, "e1")] == ["blocked: contact_mode", "blocked: contact_mode"]


def test_a_redelivered_event_keeps_the_winner(shop, make_rule, communicate):
    first = make_rule(order=0)
    make_rule(order=1, template_key="lead.cold.shop")
    evaluate(shop, first, "e1")
    RuleRun.objects.filter(rule__order=1).delete()  # the worker died between the two rules
    again = evaluate(shop, first, "e1")
    assert [run.outcome for run in again] == ["fired", "skipped"] and communicate.call_count == 1


# --- F6 the draw ---------------------------------------------------------------------------------------------------


def test_the_draw_follows_the_weights():
    rng = random.Random(42)  # noqa: S311
    arms = [{"template_key": A, "weight": 3}, {"template_key": B, "weight": 1}]
    counts = Counter(ab_service.pick(arms, rng) for _ in range(4000))
    assert 0.72 < counts[A] / 4000 < 0.78


def test_a_company_keeps_its_arm_and_the_draft_carries_it(shop, make_rule, communicate, seeded):
    rule = make_rule(cooldown_hours=0, arms=[{"template_key": A, "weight": 1}, {"template_key": B, "weight": 1}])
    evaluate(shop, rule, "e1")
    drawn = RuleDraw.objects.get(rule=rule, company=shop)
    for event in ("e2", "e3", "e4"):
        evaluate(shop, rule, event)
    used = {call.kwargs["template_key"] for call in communicate.call_args_list}
    assert used == {drawn.template_key} and RuleDraw.objects.count() == 1
    drawn.refresh_from_db()
    assert drawn.message_id == 700  # the first draft, never a later one
    activity = Activity.objects.filter(company=shop, kind=ActivityKind.DRAFT).first()
    assert activity.data["ab"] == {"rule_id": rule.pk, "template_key": drawn.template_key, "arms": 2}
    assert activity.data["template_key"] == drawn.template_key
    assert RuleRun.objects.filter(rule=rule).order_by("pk").first().message_id == 700


def test_a_removed_arm_redraws_only_a_draw_without_a_draft(shop, company, make_rule, communicate, seeded):
    rule = make_rule(cooldown_hours=0, arms=[{"template_key": A, "weight": 1}])
    evaluate(shop, rule, "e1")
    RuleDraw.objects.create(rule=rule, company=company, template_key=A)  # drawn, never drafted
    StageRule.objects.filter(pk=rule.pk).update(arms=[{"template_key": B, "weight": 1}], template_key=B)
    rule.refresh_from_db()
    evaluate(shop, rule, "e2")
    drafted = RuleDraw.objects.get(company=shop)
    assert (drafted.template_key, drafted.message_id) == (A, 700)  # the results keep their history
    assert [call.kwargs["template_key"] for call in communicate.call_args_list] == [A, B]  # a fresh pick
    assert (
        ab_service.draw_for(rule, company).template_key == B and RuleDraw.objects.get(company=company).template_key == B
    )


def test_a_rule_saved_before_arms_uses_its_template(shop, make_rule, communicate):
    rule = make_rule(template_key="lead.cold.b2b", arms=[])
    evaluate(shop, rule, "e1")
    assert communicate.call_args.kwargs["template_key"] == "lead.cold.b2b"


def test_the_migration_gives_every_rule_its_template_as_one_arm(channel, make_rule):
    with_template = make_rule(template_key="lead.cold.b2b", arms=[])
    audit = make_rule(action=RuleAction.REQUEST_AUDIT, template_key="", arms=[])
    migration = importlib.import_module("django_leads.migrations.0021_rule_arms_draws_attribute_fills")
    migration.single_arm(apps, None)
    with_template.refresh_from_db()
    audit.refresh_from_db()
    assert with_template.arms == [{"template_key": "lead.cold.b2b", "weight": 1}] and audit.arms == []


def test_the_company_detail_lists_its_draws(admin_api, shop, make_rule, communicate, seeded):
    rule = make_rule(arms=[{"template_key": A, "weight": 1}, {"template_key": B, "weight": 1}])
    evaluate(shop, rule, "e1")
    draws = admin_api.get(api_url(f"companies/{shop.pk}/")).json()["rule_draws"]
    assert [(d["rule_id"], d["message_id"]) for d in draws] == [(rule.pk, 700)]


# --- F6 API --------------------------------------------------------------------------------------------------------


def rule_body(channel, **fields) -> dict:
    from django_leads.models import Stage

    stage = Stage.objects.get(channel=channel, key="contacted")
    return {"trigger": "stage_entered", "stage_id": stage.pk, **fields}


def test_a_rule_with_arms_keeps_its_template_key_in_step(admin_api, channel, mailer):
    template(mailer, A), template(mailer, B)
    arms = [{"template_key": B, "weight": 3}, {"template_key": A, "weight": 1}]
    created = admin_api.post(api_url("rules/"), rule_body(channel, arms=arms), "json")
    assert created.status_code == 201, created.json()
    assert created.json()["arms"] == arms and created.json()["template_key"] == B
    url = api_url(f"rules/{created.json()['id']}/")
    single = admin_api.patch(url, {"template_key": A}, "json").json()
    assert single["arms"] == [{"template_key": A, "weight": 1}] and single["template_key"] == A


def test_a_rule_without_arms_answers_one(admin_api, channel):
    created = admin_api.post(api_url("rules/"), rule_body(channel, template_key="lead.cold.b2b"), "json").json()
    assert created["arms"] == [{"template_key": "lead.cold.b2b", "weight": 1}]


@pytest.mark.parametrize(
    ("arms", "field"),
    [
        ([{"template_key": A, "weight": 0}], "arms"),
        ([{"template_key": f"k{n}", "weight": 1} for n in range(6)], "arms"),
        ([{"template_key": A, "weight": 1}, {"template_key": A, "weight": 2}], "arms"),
        ([], "arms"),
        ([{"template_key": "lead.missing", "weight": 1}], "detail"),
    ],
)
def test_arms_are_validated(admin_api, channel, mailer, arms, field):
    template(mailer, A)
    response = admin_api.post(api_url("rules/"), rule_body(channel, arms=arms), "json")
    assert response.status_code == 400
    assert any(item["field"].startswith(field) for item in response.json()["details"]), response.json()


def test_null_arms_are_refused_on_patch(admin_api, channel):
    created = admin_api.post(api_url("rules/"), rule_body(channel, template_key="lead.cold.b2b"), "json").json()
    assert admin_api.patch(api_url(f"rules/{created['id']}/"), {"arms": None}, "json").status_code == 400


# --- F6 results per arm --------------------------------------------------------------------------------------------


def sent_message(mailer, company, version, *, reply: bool) -> Message:
    thread = Thread.objects.create(
        channel=mailer, subject_ref=f"leads.Company:{company.pk}", recipient_email=f"x{company.pk}@a.test"
    )
    message = Message.objects.create(
        thread=thread, status="sent", sent_at=timezone.now(), template_version=version, legal_footer="x"
    )
    if reply:
        Reply.objects.create(
            channel=mailer, thread=thread, message=message, from_email=thread.recipient_email, kind="reply",
            matched_by="header", inbound_message_id=f"<{message.pk}@x>", received_at=timezone.now(),
            intent="interested",
        )  # fmt: skip
    return message


def test_results_come_per_arm(admin_api, channel, mailer, make_rule):
    from django_leads.services import company_service

    speed, price = template(mailer, A), template(mailer, B)
    rule = make_rule(arms=[{"template_key": A, "weight": 1}, {"template_key": B, "weight": 1}])
    for n, (key, version, reply) in enumerate(
        [(A, speed.current_version, True), (A, speed.current_version, False), (B, price.current_version, False)]
    ):
        company = company_service.upsert_company(channel, {"domain": f"c{n}.test", "name": "", "source": "csv"})[0]
        message = sent_message(mailer, company, version, reply=reply)
        RuleDraw.objects.create(rule=rule, company=company, template_key=key, message_id=message.pk)
    RuleDraw.objects.create(rule=rule, company=company_service.upsert_company(
        channel, {"domain": "gone.test", "name": "", "source": "csv"})[0], template_key="lead.cold.gone")  # fmt: skip

    body = admin_api.get(api_url(f"rules/{rule.pk}/results/")).json()

    arms = {arm["template_key"]: arm for arm in body["arms"]}
    assert list(arms) == [A, B, "lead.cold.gone"] and arms["lead.cold.gone"]["weight"] is None
    assert (arms[A]["draws"], arms[A]["drafted"], arms[A]["total"]["sent"], arms[A]["total"]["replied"]) == (2, 2, 2, 1)
    assert arms[A]["total"]["replies"] == {"interested": 1} and arms[A]["total"]["reply_rate"] == 50.0
    assert arms[A]["versions"][0]["version_number"] == 1
    assert (arms[B]["total"]["sent"], arms[B]["total"]["replied"]) == (1, 0)
    assert arms["lead.cold.gone"]["drafted"] == 0 and arms["lead.cold.gone"]["versions"] == []


def test_results_refuse_a_reversed_range(admin_api, make_rule):
    rule = make_rule()
    url = api_url(f"rules/{rule.pk}/results/?date_from=2026-12-08&date_to=2026-12-01")
    assert admin_api.get(url).status_code == 400
    assert admin_api.get(api_url(f"rules/{rule.pk}/results/?date_from=2026-12-01")).status_code == 200
