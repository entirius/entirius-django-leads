# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""django_todo's `describe_refs`: labels and phones of leads' companies and contacts, channel-safe, and refusals."""

import pytest
from django.apps import apps
from django.utils import timezone

from django_leads.enums import LeadSource
from django_leads.models import Channel, Stage
from django_leads.services import company_service, task_ref_service

pytestmark = pytest.mark.django_db
needs_todo = pytest.mark.skipif(not apps.is_installed("django_todo"), reason="django_todo not installed")

MISSING = {"label": "", "phone": "", "exists": False}


def test_companies_and_contacts_are_described_in_one_query_per_kind(shop, django_assert_num_queries):
    marek = shop.contacts.get(first_name="Marek")
    marek.phone = "+48 600 100 200"
    marek.save(update_fields=["phone"])
    ola = shop.contacts.get(email="ola@example-shop-4.test")
    ola.anonymised_at = timezone.now()
    ola.save(update_fields=["anonymised_at"])
    refs = {f"leads.Company:{shop.pk}", f"leads.Contact:{marek.pk}", f"leads.Contact:{ola.pk}", "crm.Lead:1"}

    with django_assert_num_queries(2):
        described = task_ref_service.describe(shop.channel.idx, refs)

    assert described == {
        f"leads.Company:{shop.pk}": {"label": "Example Shop 4", "phone": "", "exists": True},
        f"leads.Contact:{marek.pk}": {"label": "Marek", "phone": "+48 600 100 200", "exists": True},
        f"leads.Contact:{ola.pk}": {"label": "", "phone": "", "exists": True},
    }


def test_malformed_missing_and_other_channel_references_do_not_exist(shop, polish):
    other = Channel.objects.create(idx="other-europe", name="Other", default_language=polish)
    Stage.objects.create(channel=other, key="new", label="New", order=0)
    foreign = company_service.upsert_company(other, {"domain": "inny.pl", "name": "Inny", "source": LeadSource.CSV})[0]
    refs = [
        "leads.Company:None",
        "leads.Company:999999",
        f"leads.Company:{foreign.pk}",
        "leads.Contact:",
        "leads.Contact:1" + "0" * 20,
    ]

    assert task_ref_service.describe(shop.channel.idx, refs) == dict.fromkeys(refs, MISSING)


@needs_todo
def test_todo_refuses_a_missing_company_and_labels_an_existing_one(shop):
    from django_todo.services import ref_service
    from django_todo.services.task_service import FieldError

    with pytest.raises(FieldError) as refused:
        ref_service.check(shop.channel.idx, {"subject_ref": "leads.Company:999999"})
    described = ref_service.check(shop.channel.idx, {"subject_ref": f"leads.Company:{shop.pk}"})

    assert refused.value.field == "subject_ref"
    assert described[f"leads.Company:{shop.pk}"].label == "Example Shop 4"
