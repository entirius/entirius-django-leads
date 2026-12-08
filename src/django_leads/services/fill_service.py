# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Audit findings as company attributes (F8): the analysis profile names the attributes it may fill
(`AnalysisProfile.fills_attributes`), the analysis is asked for them and its `attributes` answer fills them.

Each value is cleaned by its attribute's kind (`attribute_service.clean_value`); a refused value is dropped with an
Activity `intel` and never fails the audit. The audit writes a key only when the company holds no value for it or the
value is the audit's own (`Company.attribute_sources`); a person's value stays and the audit's different value is
recorded as a proposal (Activity `intel`, `audit proposes <key>`). The filled values are ordinary attributes: rule
conditions and scoring read them as `attr.<key>`, templates as `{attr[key]}`.
"""

import copy
import json
from typing import Any

from django.db import transaction

from django_leads.enums import ActivityKind, AttributeEntity, AttributeKind
from django_leads.models import AnalysisProfile, AttributeDefinition, Channel, Company
from django_leads.services import activity_service, attribute_service

ANSWER_KEY = "attributes"
PLACEHOLDER = "{attributes_wanted}"
INSTRUCTION = (
    "\n\nAlso answer, under the key `attributes`, the value of each of these company attributes you can tell from "
    "the reports (leave out the ones you cannot): " + PLACEHOLDER
)
KIND_SCHEMAS: dict[str, dict[str, Any]] = {
    AttributeKind.TEXT: {"type": "string"},
    AttributeKind.NUMBER: {"type": ["number", "string"]},
    AttributeKind.BOOL: {"type": "boolean"},
    AttributeKind.DATE: {"type": "string", "description": "YYYY-MM-DD"},
    AttributeKind.URL: {"type": "string"},
}


def check_keys(channel: Channel, keys: list[str]) -> None:
    """Every key names an active company attribute of the channel; raises ValueError."""
    known = attribute_service.active_definitions(channel, AttributeEntity.COMPANY)
    if unknown := sorted(set(keys) - set(known)):
        raise ValueError(f"fills_attributes: not an active company attribute of this channel: {unknown}")


def wanted(profile: AnalysisProfile) -> list[AttributeDefinition]:
    """The profile's attributes that are still active, in the profile's order (a deactivated one is left out)."""
    definitions = attribute_service.active_definitions(profile.channel, AttributeEntity.COMPANY)
    return [definitions[key] for key in profile.fills_attributes if key in definitions]


def prompt_template(profile: AnalysisProfile, definitions: list[AttributeDefinition]) -> str:
    """The profile's prompt; one that asks for attributes but has no `{attributes_wanted}` gets the instruction."""
    if not definitions or PLACEHOLDER in profile.prompt_text:
        return profile.prompt_text
    return profile.prompt_text + INSTRUCTION


def wanted_text(definitions: list[AttributeDefinition]) -> str:
    """`[{key, label, kind, options}]` as JSON: what `{attributes_wanted}` renders to."""
    rows = [
        {"key": row.key, "label": row.label, "kind": row.kind, "options": [o["value"] for o in row.options]}
        for row in definitions
    ]
    return json.dumps(rows, ensure_ascii=False)


def json_schema(profile: AnalysisProfile, definitions: list[AttributeDefinition]) -> dict | None:
    """The profile's output schema with an optional `attributes` object of the wanted keys (typed by kind) added to
    its properties; a schema that defines `attributes` itself, or no schema, is left as it is."""
    schema = profile.json_schema or None
    if not schema or not definitions or ANSWER_KEY in schema.get("properties", {}):
        return schema
    schema = copy.deepcopy(schema)
    properties = {row.key: _kind_schema(row) for row in definitions}
    schema.setdefault("properties", {})[ANSWER_KEY] = {"type": "object", "properties": properties}
    return schema


def _kind_schema(definition: AttributeDefinition) -> dict[str, Any]:
    values = [option["value"] for option in definition.options]
    if definition.kind == AttributeKind.SELECT:
        return {"type": "string", "enum": values}
    if definition.kind == AttributeKind.MULTISELECT:
        return {"type": "array", "items": {"type": "string", "enum": values}}
    return dict(KIND_SCHEMAS[definition.kind])


def apply(company: Company, definitions: list[AttributeDefinition], answer: Any) -> list[str]:
    """Fills the wanted attributes from the analysis' `attributes` answer on the locked row; returns the keys
    written. Never raises on a value: a refused one is dropped (Activity), a person's value is kept (proposal)."""
    if not definitions or not isinstance(answer, dict):
        return []
    cleaned, notes = _clean_all(definitions, answer)
    with transaction.atomic():
        locked = Company.objects.select_for_update().get(pk=company.pk)
        written, proposals = _merge(locked, cleaned)
        if written:
            locked.save(update_fields=["attributes", attribute_service.SOURCES, "modified_at"])
    company.attributes, company.attribute_sources = locked.attributes, locked.attribute_sources
    for message, data in [*notes, *proposals]:
        activity_service.record(company, ActivityKind.INTEL, message, data=data)
    return written


def _clean_all(definitions: list[AttributeDefinition], answer: dict) -> tuple[dict[str, Any], list[tuple]]:
    cleaned, notes = {}, []
    for row in definitions:
        if answer.get(row.key) in (None, "", []):
            continue
        try:
            cleaned[row.key] = attribute_service.clean_value(row.kind, row.options, answer[row.key])
        except ValueError as error:
            notes.append((f"audit attribute dropped: {row.key}", {"key": row.key, "reason": str(error)[:200]}))
    return cleaned, notes


def _merge(company: Company, cleaned: dict[str, Any]) -> tuple[list[str], list[tuple]]:
    """Writes into the instance the values the audit may set; a person's different value yields a proposal."""
    written, proposals = [], []
    attributes, sources = dict(company.attributes), dict(company.attribute_sources)
    for key, value in cleaned.items():
        current = attributes.get(key)
        if current == value:
            continue
        if current is None or sources.get(key) == attribute_service.AUDIT_SOURCE:
            attributes[key], sources[key] = value, attribute_service.AUDIT_SOURCE
            written.append(key)
            continue
        data = {"key": key, "proposed": value, "current": current}
        proposals.append((f"audit proposes {key}", data))
    company.attributes, company.attribute_sources = attributes, sources
    return written, proposals
