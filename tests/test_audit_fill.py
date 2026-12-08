# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Audit findings as company fields (F8): the profile names the attributes, the analysis is asked for them, values
are validated by kind, a person's value is never overwritten, and conditions and templates read the result."""

from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone
from django_siteintel.models import Audit, Report

from django_leads.enums import ActivityKind, RuleOutcome, RuleTrigger
from django_leads.models import Activity, AnalysisProfile, Company
from django_leads.services import attribute_service, company_service, intel_service, outreach_service
from tests.conftest import api_url
from tests.test_pipeline import ANALYSIS, completion, toolbox  # noqa: F401 — fixture

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("ai_companies")]

SCHEMA = {"type": "object", "properties": {"hooks": {"type": "array"}, "platform": {"type": "string"}}}


@pytest.fixture
def speed(channel):
    options = [{"value": "slow", "label": "Slow"}, {"value": "fast", "label": "Fast"}]
    fields = {"entity": "company", "key": "shop_speed", "label": "Shop speed", "kind": "select", "options": options}
    return attribute_service.create_definition(channel, fields)


@pytest.fixture
def visits(channel):
    fields = {"entity": "company", "key": "visits", "label": "Visits", "kind": "number"}
    return attribute_service.create_definition(channel, fields)


@pytest.fixture
def profile(channel, speed, visits) -> AnalysisProfile:
    return AnalysisProfile.objects.create(
        channel=channel, prompt_text="{company_name}", json_schema=SCHEMA, model="fake",
        fills_attributes=["shop_speed", "visits"],
    )  # fmt: skip


@pytest.fixture
def audit(shop) -> Audit:
    audit = Audit.objects.create(
        domain="example-shop-4.test", url="https://example-shop-4.test/", channel_idx=shop.channel.idx,
        requested_by="test", expires_at=timezone.now() + timedelta(days=30), status="completed",
    )  # fmt: skip
    Report.objects.create(audit=audit, source="lighthouse", status="completed", processed={"performance": 41})
    return audit


def analyse(toolbox, audit, attributes: dict, run: str = "1") -> None:  # noqa: F811
    toolbox.complete.return_value = completion({**ANALYSIS, "attributes": attributes})
    intel_service.analyse_audit(str(audit.pk), ["lighthouse"], run_id=run)


def intel(company) -> list[Activity]:
    return list(Activity.objects.filter(company=company, kind=ActivityKind.INTEL).order_by("pk"))


def test_the_analysis_is_asked_for_the_profiles_attributes(shop, profile, audit, toolbox):  # noqa: F811
    analyse(toolbox, audit, {})
    request = toolbox.complete.call_args.args[0]
    prompt = request.messages[1].content
    assert '"key": "shop_speed"' in prompt and '"options": ["slow", "fast"]' in prompt
    wanted = request.json_schema["properties"]["attributes"]["properties"]
    assert wanted["shop_speed"] == {"type": "string", "enum": ["slow", "fast"]}
    assert wanted["visits"] == {"type": ["number", "string"]}
    assert profile.json_schema == SCHEMA  # the stored schema is not changed


def test_a_profile_without_attributes_sends_the_request_as_before(shop, profile, audit, toolbox):  # noqa: F811
    AnalysisProfile.objects.filter(pk=profile.pk).update(fills_attributes=[])
    analyse(toolbox, audit, {"shop_speed": "slow"})
    request = toolbox.complete.call_args.args[0]
    assert request.json_schema == SCHEMA and request.messages[1].content.endswith("</company_data>")
    shop.refresh_from_db()
    assert "shop_speed" not in shop.attributes


def test_findings_fill_the_attributes_and_a_bad_value_is_dropped(shop, profile, audit, toolbox):  # noqa: F811
    analyse(toolbox, audit, {"shop_speed": "slow", "visits": "many", "unknown": "x"})
    shop.refresh_from_db()
    assert shop.attributes == {"shop_speed": "slow"} and shop.attribute_sources == {"shop_speed": "audit"}
    messages = [activity.message for activity in intel(shop)]
    assert messages == ["audit attribute dropped: visits", "intel analysed"]
    assert intel(shop)[-1].data["attributes"] == ["shop_speed"]


def test_a_persons_value_is_kept_and_the_finding_proposed(admin_api, shop, profile, audit, toolbox):  # noqa: F811
    response = admin_api.patch(api_url(f"companies/{shop.pk}/"), {"attributes": {"shop_speed": "fast"}}, "json")
    assert response.status_code == 200 and response.json()["attribute_sources"] == {}
    analyse(toolbox, audit, {"shop_speed": "slow"})
    shop.refresh_from_db()
    assert shop.attributes == {"shop_speed": "fast"} and shop.attribute_sources == {}
    proposal = next(activity for activity in intel(shop) if activity.message == "audit proposes shop_speed")
    assert proposal.data == {"key": "shop_speed", "proposed": "slow", "current": "fast"}


def test_a_later_audit_replaces_its_own_value_until_a_person_sets_one(shop, profile, audit, toolbox):  # noqa: F811
    analyse(toolbox, audit, {"shop_speed": "slow"}, run="1")
    analyse(toolbox, audit, {"shop_speed": "fast"}, run="2")
    shop.refresh_from_db()
    assert shop.attributes["shop_speed"] == "fast"
    company_service.set_attribute_many(shop.channel, [shop.pk], "shop_speed", "slow")
    analyse(toolbox, audit, {"shop_speed": "fast"}, run="3")
    shop.refresh_from_db()
    assert shop.attributes["shop_speed"] == "slow" and shop.attribute_sources == {}


def test_a_filled_attribute_steers_a_rule_and_reaches_the_template(
    shop,
    profile,
    audit,
    toolbox,  # noqa: F811
    make_rule,
):
    condition = [{"field": "attr.shop_speed", "op": "eq", "value": "slow"}]
    rule = make_rule(trigger=RuleTrigger.INTEL_READY, stage=None, conditions=condition)
    with (
        mock.patch("django_leads.services.outreach_service.communicate") as communicate,
        mock.patch("django_leads.services.outreach_service.render_legal_footer", return_value="footer"),
        mock.patch("django_leads.services.outreach_service.resolve_clause_set"),
    ):
        communicate.return_value = mock.Mock(pk=7, status="review_required")
        analyse(toolbox, audit, {"shop_speed": "slow"})
    assert rule.runs.get().outcome == RuleOutcome.FIRED
    assert communicate.call_args.kwargs["context"]["attr"]["shop_speed"] == "slow"
    company = Company.objects.get(pk=shop.pk)
    assert outreach_service.draft_context(company, company.contacts.first())["attr"]["shop_speed"] == "slow"


def test_a_condition_on_the_filled_attribute_fails_without_it(shop, profile, audit, toolbox, make_rule):  # noqa: F811
    condition = [{"field": "attr.shop_speed", "op": "eq", "value": "slow"}]
    rule = make_rule(trigger=RuleTrigger.INTEL_READY, stage=None, conditions=condition)
    analyse(toolbox, audit, {"shop_speed": "fast"})
    assert rule.runs.get().detail == "skipped: condition attr.shop_speed"


def test_the_profile_api_names_and_validates_the_attributes(admin_api, channel, speed):
    body = {"key": "leads.analysis", "prompt_text": "{company_name}", "model": "fake", "fills_attributes": ["nope"]}
    refused = admin_api.post(api_url("analysis-profiles/"), body, "json")
    assert refused.status_code == 400
    created = admin_api.post(api_url("analysis-profiles/"), {**body, "fills_attributes": ["shop_speed"]}, "json")
    assert created.status_code == 201 and created.json()["fills_attributes"] == ["shop_speed"]
    listed = admin_api.get(api_url("analysis-profiles/")).json()["results"][0]
    assert listed["fills_attributes"] == ["shop_speed"]
    url = api_url(f"analysis-profiles/{created.json()['id']}/")
    assert admin_api.patch(url, {"fills_attributes": []}, "json").json()["fills_attributes"] == []
