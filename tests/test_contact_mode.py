# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Contact mode (F1): automation acts only on `ai` companies, a person's action works in every mode; the handover to
`ai`, the stop away from it, a deal switches to `personal`; where the mode is set (create, card, bulk, import) and
read (list filter, facts). Phone work (F3): the `has_phone` filter, the list phone, `phones_count`, phone-only rows."""

from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django_communicator import signals as communicator_signals
from django_communicator.models import Channel as CommunicatorChannel
from django_communicator.models import Message, Reply, Sequence, Thread, ThreadSequenceState
from django_siteintel.models import Audit, Report

from django_leads.enums import ActivityKind, ContactMode, RuleAction, RuleOutcome, RuleTrigger
from django_leads.models import Activity, AnalysisProfile, Company, Contact, ImportBatch, RuleRun, Stage
from django_leads.services import (
    company_service,
    contact_mode_service,
    contact_service,
    fact_service,
    form_service,
    import_service,
    intel_service,
    outreach_service,
    retention_service,
    rotation_service,
    rule_service,
)
from django_leads.signals import communicator_receivers
from tests.conftest import api_url
from tests.test_deals import open_deal, pipeline  # noqa: F401 — fixture
from tests.test_import import HEADER
from tests.test_pipeline import ANALYSIS, completion, toolbox  # noqa: F401 — fixture

pytestmark = pytest.mark.django_db

PIOTR = "piotr@example-shop-4.test"


@pytest.fixture
def communicate():
    message = SimpleNamespace(pk=7, status="review_required")
    with (
        mock.patch("django_leads.services.outreach_service.communicate", return_value=message) as patched,
        mock.patch("django_leads.services.outreach_service.render_legal_footer", return_value="footer"),
        mock.patch("django_leads.services.outreach_service.resolve_clause_set"),
    ):
        yield patched


@pytest.fixture
def mailer(channel) -> CommunicatorChannel:
    return CommunicatorChannel.objects.create(idx=channel.idx, label="Europe")


def set_mode(company: Company, mode: str) -> Company:
    Company.objects.filter(pk=company.pk).update(contact_mode=mode)
    company.refresh_from_db()
    return company


def messages(company: Company, kind: str) -> list[str]:
    return list(Activity.objects.filter(company=company, kind=kind).values_list("message", flat=True))


def thread(mailer, company: Company, email: str = PIOTR) -> Thread:
    return Thread.objects.create(channel=mailer, subject_ref=f"leads.Company:{company.pk}", recipient_email=email)


def draft(thread: Thread, actor: str = "", **fields) -> Message:
    """A draft of the thread; with an `actor`, recorded by leads as drafted for that actor."""
    fields = {"status": "review_required", "legal_footer": "Seller.", "subject": "Hello", **fields}
    message = Message.objects.create(thread=thread, **fields)
    if actor:
        company = Company.objects.get(pk=thread.subject_ref.split(":")[1])
        data = {"message_id": message.pk}
        Activity.objects.create(
            company=company, channel=company.channel, kind=ActivityKind.DRAFT, data=data, actor=actor
        )
    return message


# --- defaults ------------------------------------------------------------------------------------------------------


def test_a_company_from_a_form_or_an_import_row_is_personal(channel, company):
    assert company.contact_mode == ContactMode.PERSONAL and company.contact_mode_changed_at is None


def test_manual_create_defaults_to_personal_and_ai_starts_the_handover(admin_api, channel):
    personal = admin_api.post(api_url("companies/"), {"domain": "a-shop.test"}, "json").json()
    assert personal["contact_mode"] == "personal" and personal["contact_mode_changed_at"] is None

    created = admin_api.post(api_url("companies/"), {"domain": "b-shop.test", "contact_mode": "ai"}, "json").json()

    company = Company.objects.get(pk=created["id"])
    assert created["contact_mode"] == "ai" and company.contact_mode == ContactMode.AI
    assert messages(company, ActivityKind.RULE) == ["handover skipped: no_rule"]


# --- the gate of automation ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [ContactMode.PERSONAL, ContactMode.PHONE])
@pytest.mark.parametrize("action", [RuleAction.COMMUNICATE, RuleAction.REQUEST_AUDIT])
def test_rule_actions_never_reach_a_company_a_person_works(shop, make_rule, communicate, mode, action):
    set_mode(shop, mode)
    rule = make_rule(action=action)
    with mock.patch("django_leads.services.intel_service.request_audit_for") as audit:
        runs = rule_service.evaluate_rules(shop, RuleTrigger.STAGE_ENTERED, stage=rule.stage, event="e1")
    assert [(run.outcome, run.detail) for run in runs] == [(RuleOutcome.BLOCKED, "blocked: contact_mode")]
    assert messages(shop, ActivityKind.BLOCKED) == ["blocked: contact_mode"]
    communicate.assert_not_called()
    audit.assert_not_called()


def test_rule_actions_reach_an_ai_company(shop, make_rule, communicate):
    set_mode(shop, ContactMode.AI)
    runs = rule_service.evaluate_rules(shop, RuleTrigger.STAGE_ENTERED, stage=make_rule().stage)
    assert [run.outcome for run in runs] == [RuleOutcome.FIRED]
    communicate.assert_called_once()


def test_score_runs_in_every_mode(shop, make_rule):
    rule = make_rule(action=RuleAction.SCORE)
    with mock.patch.object(rule_service.scoring_service, "score_and_record") as score:
        score.return_value = SimpleNamespace(segment="S2", points=40)
        runs = rule_service.evaluate_rules(shop, RuleTrigger.STAGE_ENTERED, stage=rule.stage)
    assert [run.outcome for run in runs] == [RuleOutcome.FIRED]


def test_an_automated_draft_request_is_refused_but_a_persons_is_not(shop, communicate):
    contact = shop.contacts.get(email=PIOTR)
    refused = outreach_service.request_draft(shop, contact, "lead.cold.b2b", actor="rule:1")
    rotated = outreach_service.request_draft(shop, contact, "lead.cold.b2b", actor=outreach_service.ROTATION_ACTOR)
    assert refused == rotated == outreach_service.Blocked("contact_mode")
    communicate.assert_not_called()

    assert outreach_service.request_draft(shop, contact, "lead.cold.b2b", actor="anna").pk == 7


def test_the_manual_endpoints_work_on_a_personal_company(shop, communicate, admin_api):
    contact = shop.contacts.get(email=PIOTR)
    body = {"template_key": "lead.cold.b2b", "contact_id": contact.pk}
    assert admin_api.post(api_url(f"companies/{shop.pk}/communicate/"), body).status_code == 201
    audit = SimpleNamespace(pk="a1", status="pending")
    with mock.patch("django_leads.services.intel_service.request_audit", return_value=audit):
        assert admin_api.post(api_url(f"companies/{shop.pk}/request-audit/")).status_code == 202


def test_rotation_never_reaches_a_personal_company(mailer, shop, communicate):
    finished = thread(mailer, shop)
    assert rotation_service.rotate_thread(finished) is None
    assert messages(shop, ActivityKind.BLOCKED) == ["blocked: contact_mode"]
    assert shop.claims.get().detail == "contact_mode"
    assert rotation_service.rotate_thread(finished) is None and messages(shop, ActivityKind.BLOCKED) == [
        "blocked: contact_mode"
    ]
    communicate.assert_not_called()


# --- communicator's checks: approval, delivery, draft retries, follow-ups -----------------------------------------


@pytest.mark.parametrize(
    ("actor", "fields", "refused"),
    [
        ("rule:3", {}, True),
        (outreach_service.ROTATION_ACTOR, {}, True),
        ("", {}, True),  # communicator's own draft (a referral request)
        ("", {"sequence_step": 1}, True),
        ("anna", {}, False),
        ("", {"composed": True}, False),
    ],
)
def test_recipient_check_refuses_automated_messages_of_a_personal_company(mailer, shop, actor, fields, refused):
    message = draft(thread(mailer, shop), actor, **fields)
    answer = communicator_receivers.on_recipient_check(Message, message)
    assert answer == (contact_mode_service.REFUSAL_SENTENCE if refused else None)
    assert messages(shop, ActivityKind.BLOCKED) == []  # a draft in review: an approval list reads, nothing is written
    Message.objects.filter(pk=message.pk).update(status="approved")
    message.refresh_from_db()
    for _ in range(2):
        communicator_receivers.on_recipient_check(Message, message)
    assert messages(shop, ActivityKind.BLOCKED) == (["blocked: contact_mode"] if refused else [])


def test_a_reviewers_edit_keeps_the_origin_of_the_first_version(mailer, shop):
    person = draft(thread(mailer, shop), "anna", status="superseded")
    edited = Message.objects.create(thread=person.thread, parent=person, status="review_required", legal_footer="x")
    assert communicator_receivers.on_recipient_check(Message, edited) is None


def test_recipient_check_accepts_every_message_of_an_ai_company(mailer, shop):
    set_mode(shop, ContactMode.AI)
    assert communicator_receivers.on_recipient_check(Message, draft(thread(mailer, shop), "rule:3")) is None


def test_draft_retry_of_an_automated_draft_is_refused_for_a_personal_company(mailer, shop):
    automated = draft(thread(mailer, shop), "rule:3", status="failed")
    person = draft(thread(mailer, shop, "ola@example-shop-4.test"), "anna", status="failed")
    assert communicator_receivers.on_draft_retry_requested(Message, automated) == "contact_mode"
    assert communicator_receivers.on_draft_retry_requested(Message, person) is None
    set_mode(shop, ContactMode.AI)
    assert communicator_receivers.on_draft_retry_requested(Message, automated) is None


def test_follow_up_requested_refuses_a_company_that_is_not_ai(mailer, shop):
    running = thread(mailer, shop)
    step = SimpleNamespace(number=2)
    answers = communicator_signals.follow_up_requested.send(sender=Thread, thread=running, step=step)
    assert [answer for _, answer in answers if answer] == ["contact_mode"]
    blocked = Activity.objects.get(company=shop, kind=ActivityKind.BLOCKED)
    assert blocked.data == {"event": "follow_up_refused", "thread_id": running.pk, "step": 2}

    set_mode(shop, ContactMode.AI)
    answers = communicator_signals.follow_up_requested.send(sender=Thread, thread=running, step=step)
    assert not [answer for _, answer in answers if answer]


def test_follow_up_requested_ignores_threads_of_other_modules(mailer):
    other = Thread.objects.create(channel=mailer, subject_ref="other.Subject:1", recipient_email=PIOTR)
    assert communicator_receivers.on_follow_up_requested(Thread, other, step=None) is None


# --- switching the mode --------------------------------------------------------------------------------------------


def test_every_change_is_a_timeline_note_and_the_same_mode_is_no_change(shop):
    assert contact_mode_service.set_mode(shop, ContactMode.PHONE, actor="anna")
    assert not contact_mode_service.set_mode(shop, ContactMode.PHONE, actor="anna")
    note = Activity.objects.get(company=shop, kind=ActivityKind.NOTE)
    assert (note.message, note.actor) == ("contact mode: personal -> phone", "anna")
    assert note.data == {"event": "contact_mode_changed", "from": "personal", "to": "phone"}
    shop.refresh_from_db()
    assert shop.contact_mode == ContactMode.PHONE and shop.contact_mode_changed_at is not None


def handover_rule(make_rule, **fields):
    return make_rule(trigger=RuleTrigger.CONTACT_MODE_AI, stage=None, **fields)


def test_switch_to_ai_runs_the_handover_rules_once_it_commits(
    shop, make_rule, communicate, django_capture_on_commit_callbacks
):
    rule = handover_rule(make_rule)
    with django_capture_on_commit_callbacks(execute=True):
        contact_mode_service.set_mode(shop, ContactMode.AI, actor="anna")
    run = RuleRun.objects.get(rule=rule)
    assert run.outcome == RuleOutcome.FIRED and run.event_key.startswith(contact_mode_service.HANDOVER_EVENT_PREFIX)
    assert messages(shop, ActivityKind.RULE) == ["handover started"]
    communicate.assert_called_once()


def test_the_handover_works_from_any_open_stage(shop, make_rule, communicate, django_capture_on_commit_callbacks):
    handover_rule(make_rule)
    Company.objects.filter(pk=shop.pk).update(stage=Stage.objects.get(key="replied"))
    with django_capture_on_commit_callbacks(execute=True):
        contact_mode_service.set_mode(shop, ContactMode.AI, actor="anna")
    communicate.assert_called_once()


@pytest.mark.parametrize("blocker", ["stage_not_open", "no_rule", "conversation_in_progress"])
def test_the_handover_is_skipped_with_its_reason(
    mailer, shop, make_rule, communicate, django_capture_on_commit_callbacks, blocker
):
    if blocker != "no_rule":
        handover_rule(make_rule)
    if blocker == "stage_not_open":
        Company.objects.filter(pk=shop.pk).update(stage=Stage.objects.get(key="won"))
    if blocker == "conversation_in_progress":
        draft(thread(mailer, shop), "anna")
    with django_capture_on_commit_callbacks(execute=True):
        contact_mode_service.set_mode(shop, ContactMode.AI, actor="anna")
    assert messages(shop, ActivityKind.RULE) == [f"handover skipped: {blocker}"]
    assert not RuleRun.objects.exists()
    communicate.assert_not_called()


@pytest.fixture
def real_drafts(mailer):
    """`communicate()` writes a real draft (review_required) in a new thread of the company, so the switch away
    from `ai` really withdraws it."""

    def write(**kwargs) -> Message:
        new = Thread.objects.create(
            channel=mailer, subject_ref=kwargs["subject_ref"], recipient_email=kwargs["recipient"].email
        )
        return Message.objects.create(thread=new, status="review_required", legal_footer="Seller.", subject="Hi")

    with (
        mock.patch("django_leads.services.outreach_service.communicate", side_effect=write) as patched,
        mock.patch("django_leads.services.outreach_service.render_legal_footer", return_value="footer"),
        mock.patch("django_leads.services.outreach_service.resolve_clause_set"),
    ):
        yield patched


def test_ai_personal_ai_within_the_cooldown_drafts_again_after_the_withdrawal(
    shop, make_rule, real_drafts, django_capture_on_commit_callbacks
):
    handover_rule(make_rule)
    for mode in (ContactMode.AI, ContactMode.PERSONAL, ContactMode.AI):
        with django_capture_on_commit_callbacks(execute=True):
            contact_mode_service.set_mode(shop, mode, actor="anna")
    assert real_drafts.call_count == 2
    first, second = RuleRun.objects.order_by("pk")
    assert (first.outcome, second.outcome) == (RuleOutcome.FIRED, RuleOutcome.FIRED)
    assert first.withdrawn_at is not None and second.withdrawn_at is None
    assert Message.objects.get(pk=first.message_id).status == "rejected"
    assert Message.objects.get(pk=second.message_id).status == "review_required"


def test_a_draft_that_was_not_withdrawn_keeps_the_cooldown(shop, make_rule, real_drafts):
    set_mode(shop, ContactMode.AI)
    rule = make_rule()
    rule_service.evaluate_rules(shop, RuleTrigger.STAGE_ENTERED, stage=rule.stage, event="e1")
    again = rule_service.evaluate_rules(shop, RuleTrigger.STAGE_ENTERED, stage=rule.stage, event="e2")
    assert again[0].outcome == RuleOutcome.COOLDOWN
    RuleRun.objects.filter(outcome=RuleOutcome.FIRED).update(withdrawn_at=timezone.now())
    third = rule_service.evaluate_rules(shop, RuleTrigger.STAGE_ENTERED, stage=rule.stage, event="e3")
    assert third[0].outcome == RuleOutcome.FIRED


@pytest.fixture
def fresh_audit(shop) -> Audit:
    audit = Audit.objects.create(
        domain="example-shop-4.test", url="https://example-shop-4.test/", channel_idx=shop.channel.idx,
        requested_by="test", expires_at=timezone.now() + timedelta(days=30), status="completed",
    )  # fmt: skip
    Report.objects.create(audit=audit, source="lighthouse", status="completed", processed={"performance": 41})
    AnalysisProfile.objects.create(channel=shop.channel, prompt_text="{company_name}", json_schema={}, model="fake")
    return audit


def test_the_handover_drafts_through_a_fresh_audit_that_already_fired_its_rules(
    shop,
    make_rule,
    communicate,
    toolbox,  # noqa: F811
    fresh_audit,
    django_capture_on_commit_callbacks,
):
    """A personal company audited before: its `intel_ready` run was refused. After the switch the reused audit is
    analysed again and its `intel_ready` rules run for the new mode."""
    toolbox.complete.return_value = completion(ANALYSIS)
    handover_rule(make_rule, action=RuleAction.REQUEST_AUDIT)
    communicate_rule = make_rule(trigger=RuleTrigger.INTEL_READY, stage=None)
    intel_service.analyse_audit(str(fresh_audit.pk), ["lighthouse"])
    assert RuleRun.objects.get(rule=communicate_rule).detail == "blocked: contact_mode"

    with django_capture_on_commit_callbacks(execute=True):
        contact_mode_service.set_mode(shop, ContactMode.AI, actor="anna")

    fired = RuleRun.objects.filter(rule=communicate_rule, outcome=RuleOutcome.FIRED).get()
    assert fired.event_key.startswith(f"audit:{fresh_audit.pk}:")
    assert Audit.objects.count() == 1
    communicate.assert_called_once()


def test_switch_away_from_ai_stops_sequences_and_withdraws_only_unsent_automated_drafts(mailer, shop):
    set_mode(shop, ContactMode.AI)
    first, second = thread(mailer, shop), thread(mailer, shop, "ola@example-shop-4.test")
    sequence = Sequence.objects.create(channel=mailer, key="follow")
    ThreadSequenceState.objects.create(thread=first, sequence=sequence)
    automated, person = draft(first, "rule:3"), draft(second, "anna")
    sent = draft(first, "rule:3", status="sent")
    approved = draft(second, "rule:3", status="approved")

    contact_mode_service.set_mode(shop, ContactMode.PERSONAL, actor="anna")

    statuses = {m.pk: m.status for m in Message.objects.all()}
    assert statuses == {
        automated.pk: "rejected",
        person.pk: "review_required",
        sent.pk: "sent",
        approved.pk: "approved",
    }
    assert Message.objects.get(pk=automated.pk).reject_reason == contact_mode_service.WITHDRAW_REASON
    state = ThreadSequenceState.objects.get()
    assert state.stopped_at is not None and state.stop_reason == "manual"
    stopped = Activity.objects.get(company=shop, data__event="automation_stopped")
    expected = {"event": "automation_stopped", "sequences_stopped": 1, "drafts_withdrawn": 1, "waits_ended": 0}
    assert stopped.data == expected
    # the approved automated message is refused at delivery by the recipient check
    assert communicator_receivers.on_recipient_check(Message, approved) == contact_mode_service.REFUSAL_SENTENCE


def test_opening_a_deal_switches_the_company_to_personal(admin_api, shop, pipeline):  # noqa: F811
    set_mode(shop, ContactMode.AI)
    open_deal(admin_api, shop)
    shop.refresh_from_db()
    assert shop.contact_mode == ContactMode.PERSONAL
    assert Activity.objects.filter(company=shop, data__event="contact_mode_changed", actor="operator").exists()


# --- setting the mode: card, bulk, import --------------------------------------------------------------------------


def test_the_card_patch_sets_the_mode_and_refuses_null(admin_api, shop):
    response = admin_api.patch(api_url(f"companies/{shop.pk}/"), {"contact_mode": "phone"}, "json")
    assert response.status_code == 200 and response.json()["contact_mode"] == "phone"
    assert admin_api.patch(api_url(f"companies/{shop.pk}/"), {"contact_mode": None}, "json").status_code == 400
    assert admin_api.patch(api_url(f"companies/{shop.pk}/"), {"contact_mode": "robot"}, "json").status_code == 400


def test_bulk_change_by_ids(admin_api, channel, shop, company):
    set_mode(company, ContactMode.PHONE)
    body = {"company_ids": [shop.pk, company.pk], "contact_mode": "phone"}
    response = admin_api.post(api_url("companies/bulk-contact-mode/"), body, "json")
    assert response.status_code == 200 and response.json() == {"updated": 1, "skipped": 1, "failed": []}
    shop.refresh_from_db()
    assert shop.contact_mode == ContactMode.PHONE


@pytest.mark.parametrize("ids", [[999999], list(range(1, 202))])
def test_bulk_change_refuses_a_foreign_company_or_too_many(admin_api, shop, ids):
    body = {"company_ids": [shop.pk, *ids], "contact_mode": "ai"}
    assert admin_api.post(api_url("companies/bulk-contact-mode/"), body, "json").status_code == 400
    shop.refresh_from_db()
    assert shop.contact_mode == ContactMode.PERSONAL


def test_bulk_service_limit(channel):
    with pytest.raises(ValueError, match="at most 200"):
        contact_mode_service.set_many(channel, list(range(1, 202)), ContactMode.AI, actor="anna")


ROWS = "\n".join([HEADER, "A,a-shop.test,,,,Ann,A,ann@a-shop.test,,pl,,", "B,ogrod.pl,,,,,,,,,,"])


def test_import_creates_companies_in_the_batch_mode_and_matched_ones_keep_theirs(channel, company):
    batch = import_service.create_batch(channel, "leads.csv", len(ROWS), "test", contact_mode=ContactMode.AI)
    import_service.run_content(batch, ROWS)
    assert Company.objects.get(domain="a-shop.test").contact_mode == ContactMode.AI
    company.refresh_from_db()
    assert company.contact_mode == ContactMode.PERSONAL


def test_import_mode_defaults_to_personal_and_reaches_the_slow_path(channel):
    batch = import_service.create_batch(channel, "leads.csv", len(ROWS), "test")
    assert batch.contact_mode == ContactMode.PERSONAL
    ai = import_service.create_batch(channel, "leads.csv", len(ROWS), "test", contact_mode=ContactMode.AI)
    import_service._apply_alone(ai, 2, {"domain": "c-shop.test", "name": "C", "source": "csv"}, None)
    assert Company.objects.get(domain="c-shop.test").contact_mode == ContactMode.AI


def test_the_upload_option_names_the_mode(admin_api, channel):
    from django.core.files.uploadedfile import SimpleUploadedFile

    body = {"file": SimpleUploadedFile("leads.csv", ROWS.encode()), "contact_mode": "phone"}
    with mock.patch("django_leads.api.admin.views.import_views.enqueue_import"):
        response = admin_api.post(api_url("imports/"), body, format="multipart")
    assert response.status_code == 202 and response.json()["contact_mode"] == "phone"
    assert ImportBatch.objects.get().contact_mode == ContactMode.PHONE


# --- list filters and facts ----------------------------------------------------------------------------------------


def listed(admin_api, query: str) -> dict[str, dict]:
    response = admin_api.get(api_url(f"companies/?{query}"))
    assert response.status_code == 200, response.json()
    return {row["domain"]: row for row in response.json()["results"]}


def test_list_filter_by_contact_mode_takes_several(admin_api, shop, company):
    set_mode(shop, ContactMode.AI)
    assert set(listed(admin_api, "contact_mode=ai")) == {shop.domain}
    assert set(listed(admin_api, "contact_mode=ai,personal")) == {shop.domain, company.domain}
    assert listed(admin_api, "contact_mode=ai")[shop.domain]["contact_mode"] == "ai"
    assert admin_api.get(api_url("companies/?contact_mode=robot")).status_code == 400


def test_has_phone_filter_and_the_list_phone(admin_api, shop, company):
    Contact.objects.create(company=shop, email="", first_name="Call", phone="+48 600 000 001")
    Contact.objects.filter(company=shop, email=PIOTR).update(phone="+48 600 000 002")
    Contact.objects.create(company=company, email="", first_name="Old", phone="", anonymised_at=timezone.now())
    with_phone = listed(admin_api, "has_phone=true")
    assert set(with_phone) == {shop.domain} and with_phone[shop.domain]["phone"] == "+48 600 000 002"
    assert set(listed(admin_api, "has_phone=false")) == {company.domain}
    assert listed(admin_api, "")[company.domain]["phone"] == ""
    detail = admin_api.get(api_url(f"companies/{shop.pk}/")).json()
    assert detail["phone"] == "+48 600 000 002" and "+48 600 000 001" in [c["phone"] for c in detail["contacts"]]
    contacts = admin_api.get(api_url(f"contacts/?company={shop.pk}")).json()["results"]
    assert {c["phone"] for c in contacts} >= {"+48 600 000 001", "+48 600 000 002"}


def test_the_list_phone_costs_no_query_per_company(admin_api, channel, shop, company):
    def queries() -> int:
        with CaptureQueriesContext(connection) as captured:
            listed(admin_api, "")
        return len(captured)

    before = queries()
    for n in range(3):
        extra = company_service.upsert_company(channel, {"domain": f"x{n}-shop.test", "source": "csv"})[0]
        Contact.objects.create(company=extra, email="", first_name="Call", phone=f"+48 600 000 00{n}")
    assert queries() == before


def test_contact_mode_and_phones_count_are_facts(shop):
    Contact.objects.create(company=shop, email="", first_name="Call", phone="+48 600 000 001")
    facts = fact_service.facts(set_mode(shop, ContactMode.PHONE))
    assert facts["contact_mode"] == "phone" and facts["phones_count"] == 1
    fields = fact_service.field_map(shop.channel)
    assert fields["phones_count"]["kind"] == "number"
    assert [option["value"] for option in fields["contact_mode"]["options"]] == ["phone", "ai", "personal"]


def test_a_rule_condition_on_the_contact_mode_is_accepted(admin_api, channel):
    body = {
        "trigger": "contact_mode_ai",
        "action": "request_audit",
        "conditions": [
            {"field": "contact_mode", "op": "eq", "value": "ai"},
            {"field": "phones_count", "op": "gte", "value": 1},
        ],
    }
    response = admin_api.post(api_url("rules/"), body, "json")
    assert response.status_code == 201, response.json()
    assert response.json()["trigger"] == "contact_mode_ai" and response.json()["stage_id"] is None


# --- phone-only contacts on import ---------------------------------------------------------------------------------


def test_a_row_with_only_a_phone_creates_a_contact_once(channel):
    rows = "\n".join([HEADER, "A,a-shop.test,,,,,,,,,,+48 600 000 001", "A,a-shop.test,,,,,,,,,,+48 600 000 002"])
    for _ in range(2):
        batch = import_service.create_batch(channel, "leads.csv", len(rows), "test")
        import_service.run_content(batch, rows)
    phones = Contact.objects.filter(company__domain="a-shop.test").values_list("phone", "email", "first_name")
    assert sorted(phones) == [("+48 600 000 001", "", ""), ("+48 600 000 002", "", "")]


def test_a_phone_only_contact_is_matched_by_its_phone_on_the_slow_path(company):
    from django_leads.services import contact_service

    row = {"email": "", "first_name": "", "last_name": "", "phone": "+48 600 000 001", "source": "csv"}
    first, created = contact_service.upsert_contact(company, row)
    other, other_created = contact_service.upsert_contact(company, {**row, "phone": "+48 600 000 002"})
    again, again_created = contact_service.upsert_contact(company, row)
    assert created and other_created and not again_created and again == first != other


# --- review fixes: import handover, conversations, worker re-check, automated flag, bulk, phones ------------------


def test_an_ai_import_hands_over_every_created_company_after_its_chunk_commits(
    channel, company, make_rule, communicate, django_capture_on_commit_callbacks
):
    handover_rule(make_rule, require_hooks=False)
    rows = "\n".join(
        [HEADER, "A,a-shop.test,,,,Ann,A,ann@a-shop.test,,pl,legitimate_interest,", "B,ogrod.pl,,,,,,,,,,"]
    )
    batch = import_service.create_batch(channel, "leads.csv", len(rows), "test", contact_mode=ContactMode.AI)
    with django_capture_on_commit_callbacks(execute=True):
        import_service.run_content(batch, rows)
    created = Company.objects.get(domain="a-shop.test")
    assert created.contact_mode == ContactMode.AI and created.contact_mode_changed_at is not None
    run = RuleRun.objects.get(company=created)
    expected = f"contact_mode_ai:import:{batch.pk}:{created.contact_mode_changed_at.isoformat()}"
    assert run.event_key == expected and run.outcome == RuleOutcome.FIRED
    assert messages(created, ActivityKind.NOTE) == ["contact mode: ai (import)"]
    assert not RuleRun.objects.filter(company=company).exists()  # matched: keeps its mode, no handover


def test_a_personal_import_and_a_form_lead_hand_nothing_over(
    channel, make_rule, communicate, django_capture_on_commit_callbacks
):
    from tests.test_services import fake_lead

    handover_rule(make_rule)
    with django_capture_on_commit_callbacks(execute=True):
        batch = import_service.create_batch(channel, "leads.csv", len(ROWS), "test")
        import_service.run_content(batch, ROWS)
        form_service.import_form_lead(fake_lead(1, "jan@race-shop.pl"), channel.idx)
    modes = dict(Company.objects.values_list("domain", "contact_mode"))
    assert modes == {"a-shop.test": "personal", "ogrod.pl": "personal", "race-shop.pl": "personal"}
    assert not RuleRun.objects.exists()


def reply_in(conversation: Thread) -> None:
    Reply.objects.create(
        channel=conversation.channel, thread=conversation, from_email=conversation.recipient_email, kind="reply",
        matched_by="header", inbound_message_id="<r@x>", received_at=timezone.now(),
    )  # fmt: skip


@pytest.mark.parametrize(
    ("history", "blocker"),
    [("reply", "conversation_exists"), ("sent_recently", "conversation_exists"), ("sent_long_ago", None)],
)
def test_the_handover_leaves_an_existing_conversation_to_a_person(
    mailer, shop, make_rule, communicate, django_capture_on_commit_callbacks, history, blocker
):
    handover_rule(make_rule)
    conversation = thread(mailer, shop)
    days = {"reply": 90, "sent_recently": 10, "sent_long_ago": contact_mode_service.CONVERSATION_RECENT_DAYS + 1}
    draft(conversation, "anna", status="sent", sent_at=timezone.now() - timedelta(days=days[history]))
    if history == "reply":
        reply_in(conversation)
    with django_capture_on_commit_callbacks(execute=True):
        contact_mode_service.set_mode(shop, ContactMode.AI, actor="anna")
    if blocker:
        assert messages(shop, ActivityKind.RULE) == [f"handover skipped: {blocker}"]
        communicate.assert_not_called()
    else:
        communicate.assert_called_once()


def test_a_paused_sequence_is_a_conversation_in_progress(mailer, shop, make_rule, communicate):
    handover_rule(make_rule)
    sequence = Sequence.objects.create(channel=mailer, key="follow")
    paused = {"stopped_at": timezone.now(), "stop_reason": "paused"}
    ThreadSequenceState.objects.create(thread=thread(mailer, shop), sequence=sequence, **paused)
    contact_mode_service.set_mode(shop, ContactMode.AI, actor="anna")
    assert messages(shop, ActivityKind.RULE) == ["handover skipped: conversation_in_progress"]


def test_the_worker_skips_a_handover_overtaken_by_another_switch(shop, make_rule, communicate):
    rule = handover_rule(make_rule)
    set_mode(shop, ContactMode.AI)
    Company.objects.filter(pk=shop.pk).update(contact_mode_changed_at=timezone.now())
    shop.refresh_from_db()
    stale = f"contact_mode_ai:{(shop.contact_mode_changed_at - timedelta(minutes=1)).isoformat()}"
    runs = rule_service.evaluate_rules(shop, RuleTrigger.CONTACT_MODE_AI, event=stale)
    assert [(run.rule_id, run.outcome, run.detail) for run in runs] == [
        (rule.pk, RuleOutcome.SKIPPED, "skipped: handover mode_changed")
    ]
    communicate.assert_not_called()


def test_the_worker_skips_a_handover_when_a_person_wrote_meanwhile(mailer, shop, make_rule, communicate):
    handover_rule(make_rule)
    set_mode(shop, ContactMode.AI)
    Company.objects.filter(pk=shop.pk).update(contact_mode_changed_at=timezone.now())
    shop.refresh_from_db()
    draft(thread(mailer, shop), "anna")  # after the switch, before the worker
    event = f"contact_mode_ai:{shop.contact_mode_changed_at.isoformat()}"
    runs = rule_service.evaluate_rules(shop, RuleTrigger.CONTACT_MODE_AI, event=event)
    assert runs[0].detail == "skipped: handover conversation_in_progress"
    communicate.assert_not_called()


def test_a_failing_follow_up_receiver_raises_to_communicator(mailer, shop):
    """communicator sends `follow_up_requested` robustly in a savepoint; leads no longer swallows its own errors."""
    with mock.patch.object(communicator_receivers, "company_from_ref", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            communicator_receivers.on_follow_up_requested(Thread, thread(mailer, shop), step=None)


def test_the_draft_activity_says_whether_it_is_automated(shop, communicate):
    set_mode(shop, ContactMode.AI)
    contact = shop.contacts.get(is_primary=True)
    outreach_service.request_draft(shop, contact, "lead.cold.b2b", actor="rule:3")
    outreach_service.request_draft(shop, contact, "lead.cold.b2b", actor="anna")
    flags = Activity.objects.filter(company=shop, kind=ActivityKind.DRAFT).order_by("pk")
    assert [(a.actor, a.data["automated"]) for a in flags] == [("rule:3", True), ("anna", False)]


def test_the_automated_flag_wins_over_the_actor_and_old_activities_fall_back_to_it(mailer, shop):
    conversation = thread(mailer, shop)
    flagged, legacy = draft(conversation), draft(conversation, "rule:3")
    Activity.objects.create(
        company=shop, channel=shop.channel, kind=ActivityKind.DRAFT, actor="rule:3",
        data={"message_id": flagged.pk, "automated": False},
    )  # fmt: skip
    assert contact_mode_service.automated_ids(shop, [flagged, legacy]) == {legacy.pk}


def test_both_contact_mode_columns_have_a_database_default():
    for model in (Company, ImportBatch):
        assert model._meta.get_field("contact_mode").db_default == ContactMode.PERSONAL


def test_a_bulk_switch_to_ai_reads_the_rule_once_and_queues_a_handover_per_company_after_commit(
    channel, shop, company, make_rule, django_capture_on_commit_callbacks
):
    handover_rule(make_rule)
    with (
        mock.patch.object(
            contact_mode_service, "_has_handover_rule", wraps=contact_mode_service._has_handover_rule
        ) as rule_reads,
        mock.patch("django_leads.tasks.evaluate_rules.delay") as delay,
    ):
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            contact_mode_service.set_many(channel, [shop.pk, company.pk], ContactMode.AI, actor="anna")
        delay.assert_not_called()
        for callback in callbacks:
            callback()
    assert rule_reads.call_count == 1
    assert sorted(call.args[0] for call in delay.call_args_list) == sorted([shop.pk, company.pk])


def test_a_bulk_switch_away_stops_the_sequences_of_every_company(mailer, channel, shop, company):
    sequence = Sequence.objects.create(channel=mailer, key="follow")
    for row in (shop, company):
        set_mode(row, ContactMode.AI)
        ThreadSequenceState.objects.create(thread=thread(mailer, row, f"x@{row.domain}"), sequence=sequence)
    contact_mode_service.set_many(channel, [shop.pk, company.pk], ContactMode.PHONE, actor="anna")
    assert set(ThreadSequenceState.objects.values_list("stop_reason", flat=True)) == {"manual"}


def test_phone_only_rows_match_whatever_the_phone_spelling(channel):
    rows = "\n".join([HEADER, "A,a-shop.test,,,,,,,,,,+48 600-000-001", "A,a-shop.test,,,,,,,,,,0048600000001"])
    for _ in range(2):
        batch = import_service.create_batch(channel, "leads.csv", len(rows), "test")
        import_service.run_content(batch, rows)
    assert Contact.objects.filter(company__domain="a-shop.test").count() == 1
    company = Company.objects.get(domain="a-shop.test")
    row = {"email": "", "first_name": "", "last_name": "", "phone": "+48600000001", "source": "csv"}
    assert contact_service.upsert_contact(company, row)[1] is False


def test_only_a_gdpr_erasure_remembers_a_phone_and_it_blocks_only_the_contact(channel):
    import hashlib

    from django_leads.gdpr.hooks import gdpr_erase
    from django_leads.models import ErasedAddress
    from django_leads.utils.phones import phone_token

    rows = "\n".join([HEADER, "A,a-shop.test,,,,Ann,A,ann@a-shop.test,,,,+48 600 000 001"])
    import_service.run_content(import_service.create_batch(channel, "leads.csv", len(rows), "test"), rows)
    retention_service.anonymise_contact(Contact.objects.get(email="ann@a-shop.test"))
    assert not ErasedAddress.objects.filter(token__startswith="phone-").exists()  # noqa: S106 — retention forgets no phone

    other = "\n".join([HEADER, "B,b-shop.test,,,,Bob,B,bob@b-shop.test,,,,+48 600 000 002"])
    import_service.run_content(import_service.create_batch(channel, "leads.csv", len(other), "test"), other)
    gdpr_erase("bob@b-shop.test")
    token = phone_token("+48600000002")
    assert ErasedAddress.objects.filter(token=token).exists() and "48600000002" not in token
    assert token[6:] != hashlib.sha256(b"+48600000002").hexdigest()[:32]  # keyed, not a plain hash

    again = import_service.create_batch(channel, "leads.csv", len(other), "test")
    import_service.run_content(again, "\n".join([HEADER, "C,c-shop.test,,,,Cid,C,cid@c-shop.test,,,,0048600000002"]))
    again.refresh_from_db()
    assert Company.objects.filter(domain="c-shop.test").exists()  # the company stays
    assert not Contact.objects.filter(company__domain="c-shop.test").exists()  # the contact does not
    assert again.warnings == {"erased_phone": 1} and again.report == []
