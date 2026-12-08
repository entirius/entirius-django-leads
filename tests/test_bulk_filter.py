# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Bulk actions by the list filter (00015 T2): owner, attribute and contact mode for every company the filter of
`GET companies/` selects, with the count the person saw; chunks; the same effects as by ids."""

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from django_leads.enums import ActivityKind, AttributeKind, ContactMode, LeadSource
from django_leads.models import Activity, Company, Stage
from django_leads.services import attribute_service, bulk_service
from tests.conftest import api_url

pytestmark = pytest.mark.django_db

ASSIGN = "companies/assign/"
ATTRIBUTE = "companies/bulk-attribute/"
CONTACT_MODE = "companies/bulk-contact-mode/"


def new_company(channel, domain: str, **fields) -> Company:
    return Company.objects.create(
        channel=channel,
        name=domain,
        domain=domain,
        stage=Stage.objects.get(channel=channel, key="new"),
        stage_entered_at=timezone.now(),
        source=LeadSource.MANUAL,
        **fields,
    )


@pytest.fixture
def fair(channel) -> list[Company]:
    """Three companies of origin `fair` and one from the web."""
    new_company(channel, "web.test", origin="web")
    return [new_company(channel, f"fair-{n}.test", origin="fair") for n in range(3)]


@pytest.fixture
def anna(db):
    return get_user_model().objects.create_user(username="anna", is_staff=True)


def post(admin_api, path: str, body: dict):
    return admin_api.post(api_url(path), body, format="json")


def by_filter(filters: dict, count: int, **extra) -> dict:
    return {"filter": filters, "expected_count": count, **extra}


# --- owner ----------------------------------------------------------------------------------------------------------


def test_assign_by_filter_sets_every_matching_company(admin_api, channel, fair, anna):
    new_company(channel, "fair-owned.test", origin="fair", owner=anna)
    response = post(admin_api, ASSIGN, by_filter({"origin": "fair"}, 4, owner_id=anna.pk))
    assert response.status_code == 200 and response.json() == {"updated": 3, "skipped": 1, "failed": []}
    assert set(Company.objects.filter(owner=anna).values_list("origin", flat=True)) == {"fair"}
    assert Company.objects.get(domain="web.test").owner_id is None
    assert Activity.objects.filter(kind=ActivityKind.NOTE, message="owner: anna").count() == 3


def test_a_changed_count_is_409_and_changes_nothing(admin_api, fair, anna):
    response = post(admin_api, ASSIGN, by_filter({"origin": "fair"}, 2, owner_id=anna.pk))
    assert response.status_code == 409
    assert "3 companies match the filter now, not 2" in str(response.json())
    assert not Company.objects.filter(owner=anna).exists()


def test_owner_me_in_the_filter_is_the_caller(admin_api, channel, fair, anna):
    me = get_user_model().objects.get(username="operator")
    Company.objects.filter(pk=fair[0].pk).update(owner=me)
    response = post(admin_api, ASSIGN, by_filter({"owner": "me"}, 1, owner_id=anna.pk))
    assert response.json() == {"updated": 1, "skipped": 0, "failed": []}
    fair[0].refresh_from_db()
    assert fair[0].owner_id == anna.pk


def test_the_list_query_is_accepted_as_it_is(admin_api, fair, anna):
    """Query-string values, paging keys and nulls: what the CMS holds for the list."""
    filters = {"origin": "fair", "has_reply": "false", "page": "2", "page_size": "20", "stage": None, "sort": "-name"}
    assert post(admin_api, ASSIGN, by_filter(filters, 3, owner_id=anna.pk)).json() == {
        "updated": 3,
        "skipped": 0,
        "failed": [],
    }


@pytest.mark.parametrize(
    "body",
    [
        {"owner_id": None},
        {"company_ids": [1], "filter": {}, "expected_count": 1, "owner_id": None},
        {"filter": {"origin": "fair"}, "owner_id": None},
        {"company_ids": [1], "expected_count": 1, "owner_id": None},
        {"filter": {"orgin": "fair"}, "expected_count": 3, "owner_id": None},
        {"filter": {"origin": "fair"}, "expected_count": bulk_service.BY_FILTER_LIMIT + 1, "owner_id": None},
    ],
)
def test_a_selection_is_ids_or_a_known_filter_with_its_count(admin_api, fair, body):
    assert post(admin_api, ASSIGN, body).status_code == 400


def test_a_filter_the_list_refuses_is_400_on_filter(admin_api, fair):
    response = post(admin_api, ASSIGN, by_filter({"lead_type": "NOPE"}, 0, owner_id=None))
    assert response.status_code == 400 and "filter" in str(response.json())


def test_over_the_limit_is_400(admin_api, fair, monkeypatch):
    monkeypatch.setattr(bulk_service, "BY_FILTER_LIMIT", 2)
    response = post(admin_api, ASSIGN, by_filter({"origin": "fair"}, 3, owner_id=None))
    assert response.status_code == 400 and "more than 2" in str(response.json())


def test_the_work_runs_in_chunks(channel, fair, monkeypatch):
    monkeypatch.setattr(bulk_service, "CHUNK_SIZE", 2)
    chunks = []

    def write(ids: list[int]) -> int:
        chunks.append(ids)
        return len(ids)

    selection = bulk_service.Selection(filters={"origin": "fair"}, expected_count=3)
    result = bulk_service.apply(channel, selection, write)
    assert [len(chunk) for chunk in chunks] == [2, 1] and result == bulk_service.BulkResult(updated=3, skipped=0)


def test_a_company_deleted_after_the_selection_is_skipped(channel, fair, monkeypatch):
    selected = bulk_service.select_ids
    monkeypatch.setattr(
        bulk_service, "select_ids", lambda *args: [*selected(*args), 999_999]
    )  # one id gone since the count
    selection = bulk_service.Selection(filters={"origin": "fair"}, expected_count=3)
    result = bulk_service.apply(channel, selection, lambda ids: len(ids))
    assert result == bulk_service.BulkResult(updated=3, skipped=1)


def test_the_chunk_is_within_every_writers_limit():
    from django_leads.services import company_service, contact_mode_service, owner_service

    limits = (owner_service.ASSIGN_LIMIT, company_service.ATTRIBUTE_BULK_LIMIT, contact_mode_service.BULK_LIMIT)
    assert bulk_service.CHUNK_SIZE <= min(limits)


# --- attribute ------------------------------------------------------------------------------------------------------


def test_attribute_by_filter_with_an_attribute_filter(admin_api, channel, fair):
    attribute_service.create_definition(
        channel,
        {
            "entity": "company",
            "key": "shop_engine",
            "label": "Shop engine",
            "kind": AttributeKind.TEXT,
            "show_in_list": True,
        },
    )
    attribute_service.create_definition(channel, {"entity": "company", "key": "note", "label": "N", "kind": "text"})
    Company.objects.filter(pk__in=[fair[0].pk, fair[1].pk]).update(attributes={"shop_engine": "magento"})
    body = by_filter({"attr.shop_engine": "magento"}, 2, key="note", value="checked")
    assert post(admin_api, ATTRIBUTE, body).json() == {"updated": 2, "skipped": 0, "failed": []}
    assert Company.objects.filter(attributes__note="checked").count() == 2


def test_attribute_by_filter_refuses_a_bad_value_like_by_ids(admin_api, channel, fair):
    attribute_service.create_definition(channel, {"entity": "company", "key": "n", "label": "N", "kind": "number"})
    response = post(admin_api, ATTRIBUTE, by_filter({"origin": "fair"}, 3, key="n", value="many"))
    assert response.status_code == 400 and "n: must be a number" in str(response.json())


# --- contact mode ---------------------------------------------------------------------------------------------------


def test_contact_mode_by_filter_has_the_effects_of_a_single_change(admin_api, fair):
    response = post(
        admin_api, CONTACT_MODE, by_filter({"origin": "fair", "contact_mode": "personal"}, 3, contact_mode="ai")
    )
    assert response.json() == {"updated": 3, "skipped": 0, "failed": []}
    assert set(Company.objects.filter(origin="fair").values_list("contact_mode", flat=True)) == {ContactMode.AI}
    notes = Activity.objects.filter(data__event="contact_mode_changed", data__to="ai")
    assert notes.count() == 3 and set(notes.values_list("actor", flat=True)) == {"operator"}
    assert Activity.objects.filter(kind=ActivityKind.RULE, message="handover skipped: no_rule").count() == 3


# --- selection fingerprint, partial failure, ordered locks ---------------------------------------------------------


def test_the_selection_token_guards_a_bulk_action_by_filter(admin_api, channel, fair, anna):
    listed = admin_api.get(api_url("companies/?origin=fair&selection_token=1")).json()
    assert "selection_token" not in admin_api.get(api_url("companies/?origin=fair")).json()
    token = listed["selection_token"]
    Company.objects.filter(domain="fair-0.test").update(origin="web")
    new_company(channel, "fair-new.test", origin="fair")  # same count, other companies
    stale = post(admin_api, ASSIGN, by_filter({"origin": "fair"}, 3, owner_id=anna.pk, expected_token=token))
    assert stale.status_code == 409 and stale.json()["error"] == "SELECTION_CHANGED"
    fresh = admin_api.get(api_url("companies/?origin=fair&selection_token=1")).json()["selection_token"]
    body = by_filter({"origin": "fair"}, 3, owner_id=anna.pk, expected_token=fresh)
    assert post(admin_api, ASSIGN, body).json() == {"updated": 3, "skipped": 0, "failed": []}


def test_a_chunk_failing_after_a_commit_is_reported_and_the_rest_runs(channel, fair, monkeypatch):
    monkeypatch.setattr(bulk_service, "CHUNK_SIZE", 1)
    calls = []

    def write(ids: list[int]) -> int:
        calls.append(ids)
        if len(calls) == 2:
            raise RuntimeError("database hiccup")
        return len(ids)

    selection = bulk_service.Selection(filters={"origin": "fair"}, expected_count=3)
    result = bulk_service.apply(channel, selection, write)
    assert result == bulk_service.BulkResult(updated=2, skipped=0, failed=calls[1]) and len(calls) == 3
    with pytest.raises(RuntimeError):  # the first chunk: nothing committed, the caller's error
        bulk_service.apply(channel, selection, lambda ids: (_ for _ in ()).throw(RuntimeError("bad")))


def test_bulk_writers_lock_rows_in_id_order(channel, fair, anna):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from django_leads.services import company_service, owner_service

    attribute_service.create_definition(channel, {"entity": "company", "key": "size", "label": "S", "kind": "text"})
    ids = [company.pk for company in fair]
    with CaptureQueriesContext(connection) as queries:
        owner_service.assign(channel, ids, anna, actor="x")
        company_service.set_attribute_many(channel, ids, "size", "big")
    locks = [query["sql"] for query in queries if "FOR UPDATE" in query["sql"]]
    assert locks and all("ORDER BY" in sql for sql in locks)
