# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""What django_todo shows for leads' references (its `describe_refs` signal): `leads.Company:<id>` and
`leads.Contact:<id>` of one channel, one query per kind. A reference with a leads prefix and no valid id, or one
missing in the channel, answers `exists: False`; an anonymised contact answers without name or phone."""

from collections.abc import Iterable
from typing import Any

from django_leads.models import Company, Contact

COMPANY_PREFIX = "leads.Company:"
CONTACT_PREFIX = "leads.Contact:"
# Postgres bigint: a longer id cannot exist and must not reach the query.
MAX_ID = 2**63 - 1
MISSING = {"label": "", "phone": "", "exists": False}


def describe(channel_idx: str, refs: Iterable[str]) -> dict[str, dict[str, Any]]:
    """`{ref: {"label", "phone", "exists"}}` for the company and contact references among `refs`."""
    refs = list(refs)
    return {
        **_companies(channel_idx, _ids(refs, COMPANY_PREFIX)),
        **_contacts(channel_idx, _ids(refs, CONTACT_PREFIX)),
    }


def _ids(refs: list[str], prefix: str) -> dict[str, int | None]:
    return {ref: _id(ref.removeprefix(prefix)) for ref in refs if ref.startswith(prefix)}


def _id(raw: str) -> int | None:
    if not (raw.isascii() and raw.isdigit()) or int(raw) > MAX_ID:
        return None
    return int(raw)


def _companies(channel_idx: str, ids: dict[str, int | None]) -> dict[str, dict[str, Any]]:
    wanted = {pk for pk in ids.values() if pk is not None}
    if not wanted:
        return dict.fromkeys(ids, MISSING)
    found = Company.objects.filter(channel__idx=channel_idx, pk__in=wanted).only("pk", "name", "domain").in_bulk()
    return {ref: _company(found.get(pk)) for ref, pk in ids.items()}


def _company(company: Company | None) -> dict[str, Any]:
    if company is None:
        return MISSING
    return {"label": company.name or company.domain, "phone": "", "exists": True}


def _contacts(channel_idx: str, ids: dict[str, int | None]) -> dict[str, dict[str, Any]]:
    wanted = {pk for pk in ids.values() if pk is not None}
    if not wanted:
        return dict.fromkeys(ids, MISSING)
    fields = ("pk", "first_name", "last_name", "email", "phone", "anonymised_at")
    found = Contact.objects.filter(company__channel__idx=channel_idx, pk__in=wanted).only(*fields).in_bulk()
    return {ref: _contact(found.get(pk)) for ref, pk in ids.items()}


def _contact(contact: Contact | None) -> dict[str, Any]:
    if contact is None:
        return MISSING
    if contact.anonymised_at is not None:
        return {"label": "", "phone": "", "exists": True}
    name = f"{contact.first_name} {contact.last_name}".strip()
    return {"label": name or contact.email, "phone": contact.phone, "exists": True}
