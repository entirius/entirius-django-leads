# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Prompt workbench, leads part (F9): a draft preview from the real draft context on unsaved content, nothing saved;
companies drawn at random within the list filters."""

from types import SimpleNamespace
from unittest import mock

import pytest
from django_communicator.models import Channel as CommunicatorChannel
from django_communicator.models import Message, MessageTemplate, MessageTemplateVersion
from django_communicator.services import template_service
from django_utils.toolbox import ToolboxDisabledError

from django_leads.enums import ContactMode
from django_leads.models import Activity, Company, Contact, RuleRun
from django_leads.services import attribute_service, company_service, outreach_service
from tests.conftest import api_url

pytestmark = pytest.mark.django_db

BODY = "Hi {first_name} at {company_name} ({website}), {attr[size]} shop, {email}"


@pytest.fixture
def mailer(channel) -> CommunicatorChannel:
    return CommunicatorChannel.objects.create(
        idx=channel.idx, label="Europe", default_language=channel.default_language
    )


@pytest.fixture
def static(mailer) -> MessageTemplate:
    fields = {"key": "lead.cold.b2b", "kind": "static", "language": mailer.default_language, "subject": "Hello"}
    return template_service.save_template(MessageTemplate(channel=mailer, body=BODY, **fields))


@pytest.fixture
def sized(channel, shop) -> Company:
    attribute_service.create_definition(channel, {"entity": "company", "key": "size", "label": "Size", "kind": "text"})
    company_service.update_company(shop, {"attributes": {"size": "small"}})
    Contact.objects.filter(email="piotr@example-shop-4.test").update(first_name="Piotr")
    return shop


def preview(admin_api, company, **body):
    return admin_api.post(api_url(f"companies/{company.pk}/draft-preview/"), body, "json")


def saved_nothing(company) -> bool:
    return not Message.objects.exists() and not Activity.objects.filter(company=company, kind="draft").exists()


def test_the_preview_renders_the_real_draft_context(admin_api, sized, static):
    response = preview(admin_api, sized, template_id=static.pk)
    assert response.status_code == 200, response.json()
    body = response.json()
    assert (
        body["body_text"] == "Hi Piotr at Example Shop 4 (example-shop-4.test), small shop, piotr@example-shop-4.test"
    )
    assert body["contact_id"] == sized.contacts.get(is_primary=True).pk and body["template_id"] == static.pk
    assert body["cost"] is None and body["usage"] == {}
    assert sized.contact_mode == ContactMode.PERSONAL  # works whatever the mode
    assert saved_nothing(sized)


def test_the_context_equals_the_one_a_real_draft_sends(admin_api, sized, static):
    contact = sized.contacts.get(is_primary=True)
    with (
        mock.patch("django_leads.services.outreach_service.communicate") as communicate,
        mock.patch("django_leads.services.outreach_service.render_legal_footer", return_value="footer"),
        mock.patch("django_leads.services.outreach_service.resolve_clause_set"),
    ):
        communicate.return_value = SimpleNamespace(pk=7, status="review_required")
        outreach_service.request_draft(sized, contact, "lead.cold.b2b", actor="anna")
    real = communicate.call_args.kwargs
    assert real["automated"] is False  # a person's draft never eats the automated quota
    with mock.patch("django_leads.services.draft_preview_service.preview_service.generate_preview") as generate:
        generate.return_value = {"subject": "", "body_text": "", "rendered_prompt": "", "model": "", "usage": {}}
        generate.return_value["cost"] = None
        assert preview(admin_api, sized, template_key="lead.cold.b2b").status_code == 200
    context = generate.call_args.args[1]
    recipient = real["recipient"]
    names = {"first_name": recipient.first_name, "last_name": recipient.last_name, "email": recipient.email}
    assert context == {**real["context"], **names}  # what communicate() renders with
    assert generate.call_args.kwargs == {"version_fields": None}


def test_unsaved_content_is_used_and_no_version_is_written(admin_api, sized, static):
    versions = MessageTemplateVersion.objects.count()
    response = preview(admin_api, sized, template_id=static.pk, version={"body": "Dear {company_name}"})
    assert response.json()["body_text"] == "Dear Example Shop 4"
    static.refresh_from_db()
    assert MessageTemplateVersion.objects.count() == versions and static.body == BODY
    assert saved_nothing(sized)


def test_a_named_contact_is_the_recipient(admin_api, sized, static):
    ola = sized.contacts.get(email="ola@example-shop-4.test")
    body = preview(admin_api, sized, template_id=static.pk, contact_id=ola.pk).json()
    assert body["contact_id"] == ola.pk and body["body_text"].endswith("ola@example-shop-4.test")


@pytest.mark.parametrize(
    ("request_body", "field"),
    [
        ({"template_id": 999999}, "template_id"),
        ({"template_key": "lead.missing"}, "template_key"),
        ({"template_key": "lead.cold.b2b", "template_id": 1}, None),  # a body-level error: no field
        ({}, None),
        ({"version": {"body": "Hi {nope}"}}, "context"),
        ({"version": {"model": "fake-chat"}}, "version"),
    ],
)
def test_refusals_name_their_field(admin_api, sized, static, request_body, field):
    if "version" in request_body:
        request_body = {**request_body, "template_id": static.pk}
    response = preview(admin_api, sized, **request_body)
    assert response.status_code == 400, response.json()
    fields = [item["field"] for item in response.json()["details"]]
    assert any(name == field if field is None else (name or "").startswith(field) for name in fields), fields
    if field == "context":
        assert "nope" in str(response.json())


def test_a_company_without_an_email_contact_is_a_400(admin_api, company, static):
    Contact.objects.create(company=company, email="", first_name="Marek", phone="+48 600 000 001")
    response = preview(admin_api, company, template_id=static.pk)
    assert response.status_code == 400
    assert "no contact with an e-mail" in str(response.json())
    foreign = preview(admin_api, company, template_id=static.pk, contact_id=999999)
    assert foreign.status_code == 400


def test_a_toolbox_error_keeps_its_status(admin_api, sized, static):
    path = "django_leads.services.draft_preview_service.preview_service.generate_preview"
    with mock.patch(path, side_effect=ToolboxDisabledError()):
        assert preview(admin_api, sized, template_id=static.pk).status_code == 503


def test_the_preview_needs_the_companies_area(customer_api, sized, static):
    assert preview(customer_api, sized, template_id=static.pk).status_code == 403
    assert customer_api.get(api_url("companies/sample/")).status_code == 403


def test_preview_sends_nothing_through_a_rule(admin_api, sized, static):
    preview(admin_api, sized, template_id=static.pk)
    assert not RuleRun.objects.exists()


# --- sample --------------------------------------------------------------------------------------------------------


def make_companies(channel, count: int, mode: str) -> list[Company]:
    rows = [{"domain": f"{mode}-{n}.test", "name": f"{mode} {n}", "source": "csv"} for n in range(count)]
    companies = [company_service.upsert_company(channel, row)[0] for row in rows]
    Company.objects.filter(pk__in=[c.pk for c in companies]).update(contact_mode=mode)
    return companies


def test_the_sample_draws_within_the_filters(admin_api, channel):
    ai = {c.pk for c in make_companies(channel, 6, "ai")}
    make_companies(channel, 6, "phone")
    for _ in range(5):
        body = admin_api.get(api_url("companies/sample/?n=3&contact_mode=ai")).json()
        assert len(body["results"]) == 3 and {row["id"] for row in body["results"]} <= ai
        assert set(body["results"][0]) == {"id", "name", "domain"}
    assert len(admin_api.get(api_url("companies/sample/")).json()["results"]) == 3
    assert len(admin_api.get(api_url("companies/sample/?n=5&search=ai-1")).json()["results"]) == 1


@pytest.mark.parametrize("n", ["0", "6", "x"])
def test_the_sample_size_is_one_to_five(admin_api, channel, n):
    assert admin_api.get(api_url(f"companies/sample/?n={n}")).status_code == 400


def test_the_sample_refuses_an_unknown_lead_type(admin_api, channel):
    assert admin_api.get(api_url("companies/sample/?lead_type=NOPE")).status_code == 400
