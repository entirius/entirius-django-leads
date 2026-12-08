# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""The team activity report (F13): per person and channel-local day — calls, tasks, meetings, handovers to AI and
communicator's draft reviews."""

from datetime import date, datetime
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from django.apps import apps
from django.contrib.auth import get_user_model
from django_communicator.models import Channel as CommunicatorChannel

from django_leads.enums import ActivityKind, ContactMode
from django_leads.models import Activity
from django_leads.services import contact_mode_service, team_report_service
from tests.conftest import CHANNEL_IDX, api_url

pytestmark = pytest.mark.django_db
needs_todo = pytest.mark.skipif(not apps.is_installed("django_todo"), reason="django_todo not installed")

WARSAW = ZoneInfo("Europe/Warsaw")
UTC = ZoneInfo("UTC")
REPORT = "reports/team-activity/"
ZERO = {**dict.fromkeys(team_report_service.COUNTS, 0), "calls_by_result": {}}
DRAFTS = "django_leads.services.team_report_service.review_stats_service.per_person_day"


@pytest.fixture
def warsaw(channel) -> None:
    CommunicatorChannel.objects.create(idx=CHANNEL_IDX, label="Default Europe", timezone="Europe/Warsaw")


@pytest.fixture
def anna(db):
    return get_user_model().objects.create_user(username="anna", first_name="Anna", last_name="Nowak", is_staff=True)


def task(company, kind: str, *, by: str, at: datetime, outcome: str | None = None, result: str = ""):
    """A task of the company created by `by` at `at`; with an outcome it is closed done by `by` at `at`."""
    from django_todo.models import Task
    from django_todo.services import task_service

    created = task_service.create(
        channel_idx=CHANNEL_IDX, subject_ref=f"leads.Company:{company.pk}", subject_label="Shop", kind=kind,
        title=kind, created_by=by,
    )  # fmt: skip
    if outcome is not None:
        task_service.close(created, outcome=outcome, actor=by, result=result)
    Task.objects.filter(pk=created.pk).update(created_at=at, **({"done_at": at} if outcome is not None else {}))
    return created


def report(admin_api, date_from: str = "2026-12-01", date_to: str = "2026-12-07"):
    return admin_api.get(api_url(REPORT), {"date_from": date_from, "date_to": date_to})


@needs_todo
def test_calls_tasks_and_meetings_per_person_and_local_day(admin_api, warsaw, company, anna):
    late = datetime(2026, 12, 1, 23, 30, tzinfo=UTC)  # 00:30 on 2 December in Warsaw
    task(company, "phone", by="anna", at=late, outcome="no answer")
    task(company, "phone", by="anna", at=late, outcome="")
    task(company, "todo", by="anna", at=late, outcome="sent the offer")
    task(company, "meeting", by="anna", at=late)
    task(company, "phone", by="reply", at=late, outcome="system actors are no person")
    task(company, "phone", by="anna", at=datetime(2026, 12, 8, 9, tzinfo=WARSAW), outcome="out of range")
    with mock.patch(DRAFTS, return_value={}):
        body = report(admin_api).json()
    assert body["timezone"] == "Europe/Warsaw"
    assert body["rows"] == [
        {
            **ZERO,
            "user_id": anna.pk,
            "user": "Anna Nowak",
            "day": "2026-12-02",
            "calls": 1,
            "tasks_done": 2,
            "meetings": 1,
        }
    ]
    assert body["totals"] == [
        {**ZERO, "user_id": anna.pk, "user": "Anna Nowak", "calls": 1, "tasks_done": 2, "meetings": 1}
    ]


def test_handovers_to_ai_by_the_person_who_switched(admin_api, warsaw, company, shop, anna):
    contact_mode_service.set_mode(company, ContactMode.AI, actor="anna")
    contact_mode_service.set_mode(shop, ContactMode.PHONE, actor="anna")
    contact_mode_service.set_many(company.channel, [shop.pk], ContactMode.AI, actor="anna")
    Activity.objects.filter(kind=ActivityKind.NOTE).update(created_at=datetime(2026, 12, 3, 12, tzinfo=WARSAW))
    with mock.patch(DRAFTS, return_value={}):
        rows = report(admin_api).json()["rows"]
    assert [(row["day"], row["handovers_ai"]) for row in rows] == [("2026-12-03", 2)]


def test_draft_reviews_come_from_communicator_by_user_id(admin_api, warsaw, anna):
    piotr = get_user_model().objects.create_user(username="piotr", is_staff=True)
    reviews = {
        (anna.pk, date(2026, 12, 4)): {"accepted": 5, "edited": 2, "rejected": 1, "escalated": 0},
        (piotr.pk, date(2026, 12, 4)): {"accepted": 0, "edited": 0, "rejected": 0, "escalated": 3},
        (piotr.pk, date(2026, 12, 5)): {"accepted": 1, "edited": 0, "rejected": 0, "escalated": 0},
    }
    with mock.patch(DRAFTS, return_value=reviews) as drafts:
        body = report(admin_api).json()
    drafts.assert_called_once_with(CHANNEL_IDX, date(2026, 12, 1), date(2026, 12, 7))
    assert [(row["user"], row["day"], row["drafts_accepted"], row["drafts_escalated"]) for row in body["rows"]] == [
        ("Anna Nowak", "2026-12-04", 5, 0),
        ("piotr", "2026-12-04", 0, 3),
        ("piotr", "2026-12-05", 1, 0),
    ]
    assert body["totals"][1] == {
        **ZERO,
        "user_id": piotr.pk,
        "user": "piotr",
        "drafts_accepted": 1,
        "drafts_escalated": 3,
    }


def test_the_real_communicator_counts_answer_on_an_empty_channel(admin_api, warsaw):
    body = report(admin_api).json()
    assert body["rows"] == [] and body["totals"] == []


def test_a_channel_communicator_does_not_know_has_no_draft_counts(admin_api, channel):
    assert report(admin_api).json()["rows"] == []


@pytest.mark.parametrize(
    "params",
    [
        {"date_from": "2026-12-07", "date_to": "2026-12-01"},
        {"date_from": "2026-09-01", "date_to": "2026-12-02"},
        {"date_from": "2026-12-01"},
        {},
    ],
)
def test_the_range_is_required_forward_and_at_most_92_days(admin_api, channel, params):
    assert admin_api.get(api_url(REPORT), params).status_code == 400


def test_92_days_are_allowed(admin_api, warsaw):
    assert report(admin_api, "2026-09-01", "2026-12-01").status_code == 200


def test_the_report_needs_staff(customer_api, channel):
    assert customer_api.get(api_url(REPORT), {"date_from": "2026-12-01", "date_to": "2026-12-01"}).status_code in (
        401,
        403,
    )


@needs_todo
def test_few_queries_whatever_the_team(admin_api, warsaw, company, anna, django_assert_max_num_queries):
    for name in ("b1", "b2", "b3"):
        get_user_model().objects.create_user(username=name, is_staff=True)
        task(company, "phone", by=name, at=datetime(2026, 12, 2, 9, tzinfo=WARSAW), outcome="ok")
    channel = company.channel
    with django_assert_max_num_queries(12):
        rows = team_report_service.team_activity(channel, date(2026, 12, 1), date(2026, 12, 7))["rows"]
    assert len(rows) == 3


@needs_todo
def test_calls_are_counted_by_result(admin_api, warsaw, company, anna):
    day = datetime(2026, 12, 2, 9, tzinfo=WARSAW)
    task(company, "phone", by="anna", at=day, outcome="rang", result="not_answered")
    task(company, "phone", by="anna", at=day, outcome="", result="not_answered")  # no note: still a call
    task(company, "phone", by="anna", at=day, outcome="talked", result="meeting_booked")
    with mock.patch(DRAFTS, return_value={}):
        body = report(admin_api).json()
    assert body["rows"][0]["calls"] == 3
    assert body["rows"][0]["calls_by_result"] == {"not_answered": 2, "meeting_booked": 1}
    assert body["totals"][0]["calls_by_result"] == {"not_answered": 2, "meeting_booked": 1}


@needs_todo
def test_a_logged_call_moves_a_new_company_like_a_first_mail(
    channel, company, shop, django_capture_on_commit_callbacks
):
    from django_todo.services import task_service

    from django_leads.models import Stage, StageEventRule

    contacted = Stage.objects.get(channel=channel, key="contacted")
    StageEventRule.objects.create(channel=channel, event="first_sent", target_stage=contacted)
    shop.stage = contacted
    shop.save(update_fields=["stage"])
    moves = {row.pk: row.activities.filter(kind=ActivityKind.STAGE).count() for row in (company, shop)}
    for target in (company, shop):  # company is New, shop already Contacted
        created = task_service.create(
            channel_idx=CHANNEL_IDX, subject_ref=f"leads.Company:{target.pk}", subject_label="x", kind="phone",
            title="call", created_by="anna",
        )  # fmt: skip
        with django_capture_on_commit_callbacks(execute=True):
            task_service.close(created, outcome="", actor="anna", result="not_answered")
    company.refresh_from_db()
    assert company.stage == contacted
    after = {row.pk: row.activities.filter(kind=ActivityKind.STAGE).count() for row in (company, shop)}
    assert after == {company.pk: moves[company.pk] + 1, shop.pk: moves[shop.pk]}  # the timeline entry, once
