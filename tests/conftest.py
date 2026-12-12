# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
import pytest
from celery import current_app
from django.contrib.auth import get_user_model
from django.db.models.signals import pre_save
from django_agreements.enums import LegalBasis
from django_regional.models import Language
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from django_leads import settings as leads_settings
from django_leads.enums import ContactMode, LeadSource, RuleTrigger, StageEvent, StageKind
from django_leads.models import Channel, Company, Contact, LeadType, Stage, StageEventRule, StageRule
from django_leads.services import company_service

CHANNEL_IDX = "default-europe"


@pytest.fixture(autouse=True)
def eager_celery():
    """Tasks run in-process — no broker in the module suite."""
    current_app.conf.task_always_eager = True
    yield
    current_app.conf.task_always_eager = False


@pytest.fixture(autouse=True)
def import_tmp_dir(tmp_path, monkeypatch):
    """Uploads land in the test's own directory, never in the shared system temp dir."""
    directory = tmp_path / "imports"
    monkeypatch.setattr(leads_settings, "LEADS_IMPORT_TMP_DIR", str(directory))
    return directory


@pytest.fixture
def ai_companies():
    """Companies the test saves one by one are created in contact mode `ai` (automation works them) — for suites
    about automation; the import's bulk insert is not covered (name the batch's mode instead)."""

    def to_ai(sender, instance: Company, **kwargs) -> None:
        if instance._state.adding:
            instance.contact_mode = ContactMode.AI

    pre_save.connect(to_ai, sender=Company, dispatch_uid="tests.ai_companies")
    yield
    pre_save.disconnect(sender=Company, dispatch_uid="tests.ai_companies")


@pytest.fixture
def polish(db) -> Language:
    return Language.objects.get_or_create(
        iso2="pl", defaults={"iso3": "pol", "name_en": "Polish", "name_pl": "Polski"}
    )[0]


@pytest.fixture
def channel(polish) -> Channel:
    channel = Channel.objects.create(idx=CHANNEL_IDX, name="Default Europe", default_language=polish)
    Stage.objects.create(channel=channel, key="new", label="New", order=0)
    Stage.objects.create(channel=channel, key="contacted", label="Contacted", order=10)
    Stage.objects.create(channel=channel, key="won", label="Won", order=20, kind=StageKind.WON, is_terminal=True)
    replied = Stage.objects.create(channel=channel, key="replied", label="Replied", order=30)
    StageEventRule.objects.create(channel=channel, event=StageEvent.REPLY, target_stage=replied, forward_only=False)
    Stage.objects.create(
        channel=channel, key="unresponsive", label="Unresponsive", order=40, kind=StageKind.UNRESPONSIVE
    )
    for order, (code, label) in enumerate(
        [("MANUFACTURER", "Manufacturer"), ("WHOLESALE", "Wholesale"), ("RETAILER", "Retailer")]
    ):
        LeadType.objects.create(channel=channel, code=code, label=label, order=order * 10)
    return channel


@pytest.fixture
def company(channel) -> Company:
    return company_service.upsert_company(channel, {"domain": "ogrod.pl", "name": "", "source": LeadSource.CSV})[0]


def _client_for(username: str, **flags) -> APIClient:
    user = get_user_model().objects.create_user(username=username, **flags)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
    return client


@pytest.fixture
def admin_api(db) -> APIClient:
    return _client_for("operator", is_staff=True)


@pytest.fixture
def customer_api(db) -> APIClient:
    return _client_for("customer")


def api_url(path: str) -> str:
    return f"/api/leads/v2/admin/{CHANNEL_IDX}/{path}"


@pytest.fixture
def shop(channel) -> Company:
    """A company with hooks and three contacts: primary with email, a second with email, one without."""
    company = company_service.upsert_company(
        channel, {"domain": "example-shop-4.test", "name": "Example Shop 4", "source": LeadSource.CSV}
    )[0]
    company.hooks = [{"challenge": "slow pages", "business_cost": "lost carts"}]
    company.save(update_fields=["hooks"])
    basis = LegalBasis.LEGITIMATE_INTEREST
    Contact.objects.create(company=company, email="piotr@example-shop-4.test", is_primary=True, legal_basis=basis)
    Contact.objects.create(company=company, email="ola@example-shop-4.test", legal_basis=basis)
    Contact.objects.create(company=company, email="", first_name="Marek", legal_basis=basis)
    return company


@pytest.fixture
def make_rule(channel):
    def make(**fields) -> StageRule:
        defaults = {"trigger": RuleTrigger.STAGE_ENTERED, "template_key": "lead.cold.b2b"}
        if fields.get("trigger", RuleTrigger.STAGE_ENTERED) == RuleTrigger.STAGE_ENTERED:
            defaults["stage"] = Stage.objects.get(channel=channel, key="contacted")
        return StageRule.objects.create(channel=channel, **{**defaults, **fields})

    return make


class DraftQuota:
    """Stands in for communicator's `remaining_today`: room for every draft unless a test sets `remaining`
    (`calls` counts the asks). `quota_status` stays communicator's."""

    def __init__(self) -> None:
        self.remaining, self.calls = 1_000_000, 0

    def remaining_today(self, channel_idx: str) -> int:
        self.calls += 1
        return self.remaining


@pytest.fixture(autouse=True)
def draft_quota(monkeypatch) -> DraftQuota:
    from django_leads.services import draft_quota_service

    stub = DraftQuota()
    monkeypatch.setattr(draft_quota_service.communicator_quota, "remaining_today", stub.remaining_today)
    return stub
