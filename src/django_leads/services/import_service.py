# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""CSV import: rows are normalised, deduplicated and written chunk by chunk (≤ 3 selects + bulk writes each: erased
addresses, companies, contacts).

Lifecycle: every chunk commits atomically together with the batch counters and `last_row_done`, so a retry
resumes after the last committed row. A row the bulk write rejects is retried alone in a savepoint and skipped
with a reason code; any other error fails the batch with an error code — a run never leaves it `running`.
The CSV is never stored: the report keeps row numbers and reason codes only."""

import csv
import itertools
import logging
import os
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from django.contrib.auth.models import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import DatabaseError, DataError, IntegrityError, OperationalError, transaction
from django.db.models import F, Model, Q
from django_agreements.enums import LegalBasis
from django_regional.models import Language

from django_leads import settings as leads_settings
from django_leads.connectors.base import ImportFailed
from django_leads.connectors.csv import (  # noqa: F401 — `parse_rows` kept importable here
    ATTRIBUTE_PREFIXES,
    COLUMN_ALIASES,
    CSV_COLUMNS,
    CsvConnector,
    parse_rows,
)
from django_leads.enums import UNKNOWN_LEAD_TYPE, ActivityKind, AttributeEntity, ContactMode, ImportStatus, LeadSource
from django_leads.models import Activity, AttributeDefinition, Channel, Company, Contact, ImportBatch, Stage
from django_leads.services import (
    activity_service,
    attribute_service,
    company_service,
    contact_mode_service,
    contact_service,
    erased_address_service,
    lead_type_service,
    owner_service,
    stage_service,
)
from django_leads.signals import stage_entered
from django_leads.utils.domains import email_domain, registrable_domain
from django_leads.utils.emails import normalize_email
from django_leads.utils.phones import normalize_phone

logger = logging.getLogger(__name__)

HEADER_MAX_LENGTH = 64
BAD_ATTRIBUTE = "bad_attribute"
ERROR_CODES = {csv.Error: "csv_error", UnicodeDecodeError: "encoding_error", stage_service.NoStages: "no_stages"}


class SkipRow(ValueError):
    """The row is not imported; the message is the report reason code."""


@dataclass
class Lookups:
    """Per-batch data fetched once, outside the chunk query budget."""

    stage: Stage
    languages: dict[str, Language]
    lead_types: frozenset[str]
    company_attributes: dict[str, AttributeDefinition] = field(default_factory=dict)
    contact_attributes: dict[str, AttributeDefinition] = field(default_factory=dict)


def create_batch(
    channel: Channel,
    filename: str,
    size_bytes: int,
    created_by: str,
    *,
    run_rules: bool = False,
    owner: AbstractBaseUser | None = None,
    column_mapping: list[dict] | None = None,
    ignored_columns: list[str] | None = None,
    contact_mode: str = ContactMode.PERSONAL,
) -> ImportBatch:
    """`owner` (an assignable user, `owner_service.resolve_owner`) goes to created and to unowned matched companies;
    `contact_mode` only to created ones (a matched company keeps its mode).
    An import with a column mapping notes it and its ignored columns here; the run then finds no unknown header."""
    return ImportBatch.objects.create(
        channel=channel,
        filename=filename,
        size_bytes=size_bytes,
        created_by=created_by,
        run_rules=run_rules,
        owner=owner,
        column_mapping=column_mapping or [],
        ignored_columns=ignored_columns or [],
        contact_mode=contact_mode,
    )


def announce_created(batch: ImportBatch, companies: list[Company]) -> None:
    """Once the chunk commits: with `run_rules`, every created company enters its first stage (`stage_entered`); a
    batch in contact mode `ai` hands every created company over (`contact_mode_ai` rules, like a switch to `ai`). A
    rolled-back chunk or savepoint discards the callbacks, so nothing fires for rows that were not written."""
    if not companies:
        return
    if batch.run_rules:
        transaction.on_commit(lambda: _enter_first_stage(batch, companies))
    if batch.contact_mode == ContactMode.AI:
        transaction.on_commit(lambda: contact_mode_service.hand_over_imported(batch, companies))


def _enter_first_stage(batch: ImportBatch, companies: list[Company]) -> None:
    for company in companies:
        stage_entered.send(sender=Company, company=company, stage=company.stage)
    started = F("automation_started_count") + len(companies)
    ImportBatch.objects.filter(pk=batch.pk).update(automation_started_count=started)
    batch.automation_started_count += len(companies)


def build_lookups(channel: Channel) -> Lookups:
    languages = {language.iso2.lower(): language for language in Language.objects.all()}
    return Lookups(
        stage=stage_service.first_stage(channel),
        languages=languages,
        lead_types=lead_type_service.active_codes(channel),
        company_attributes=attribute_service.active_definitions(channel, AttributeEntity.COMPANY),
        contact_attributes=attribute_service.active_definitions(channel, AttributeEntity.CONTACT),
    )


def upload_path(batch_id: int) -> Path:
    return Path(leads_settings.LEADS_IMPORT_TMP_DIR) / f"{batch_id}.csv"


def store_upload(batch_id: int, content: str) -> Path:
    """Write the upload to `<LEADS_IMPORT_TMP_DIR>/<batch_id>.csv`, readable by the owner only."""
    path = upload_path(batch_id)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(descriptor, "w", encoding="utf-8") as file:
        file.write(content)
    return path


def run_content(batch: ImportBatch, content: str) -> ImportBatch:
    """Synchronous run of an uploaded text through its temp file, deleted whatever the outcome."""
    path = store_upload(batch.pk, content)
    try:
        return run_file(batch, path)
    finally:
        path.unlink(missing_ok=True)


def run_upload(batch_id: int, *, legacy: bool = False) -> ImportBatch:
    """The queued run: the stored upload of the batch, deleted once the batch is done or failed. A message from
    before the id-only contract (`legacy`) fails the batch without touching its content. Only `OperationalError`
    propagates — the file stays for the retry."""
    batch = ImportBatch.objects.select_related("channel").get(pk=batch_id)
    path = upload_path(batch_id)
    finished = batch.status in (ImportStatus.DONE, ImportStatus.FAILED)
    if not finished and (legacy or not path.exists()):
        fail_batch(batch, "legacy_message" if legacy else "missing_file")
    elif not finished:
        run_file(batch, path)
    path.unlink(missing_ok=True)
    return batch


def give_up(batch_id: int, code: str) -> None:
    """After the last retry: fail the batch and drop its file. When the database is still down the batch is left
    to `sweep_service.fail_stale_batches`."""
    upload_path(batch_id).unlink(missing_ok=True)
    try:
        fail_batch(ImportBatch.objects.get(pk=batch_id), code)
    except DatabaseError:
        logger.error("leads: import batch %s not marked failed (%s), left for the stale sweep", batch_id, code)


def run_file(batch: ImportBatch, path: Path) -> ImportBatch:
    """Apply the file; a finished batch is left alone. Only `OperationalError` propagates (task retry)."""
    if batch.status in (ImportStatus.DONE, ImportStatus.FAILED):
        return batch
    batch.status = ImportStatus.RUNNING
    batch.save(update_fields=["status", "modified_at"])
    try:
        connector = CsvConnector(path)
        note_ignored_headers(batch, connector.header())
        candidates = connector.fetch_candidates(batch.channel)
        apply_rows(batch, (asdict(candidate) for candidate in candidates))
    except OperationalError:
        raise
    except Exception as error:
        logger.warning("leads: import batch %s failed (%s)", batch.pk, type(error).__name__)
        return fail_batch(batch, error_code(error))
    batch.status = ImportStatus.DONE
    batch.save(update_fields=["status", "modified_at"])
    return batch


def note_ignored_headers(batch: ImportBatch, header: list[str]) -> None:
    """Every column the import does not read, once per batch, in `ignored_columns` (each name capped at 64
    characters); the row report stays about rows. Attribute columns count as read only for active definitions of the
    channel. A retry finds the names of its first attempt and adds none."""
    if batch.ignored_columns:
        return
    known = {*CSV_COLUMNS, *COLUMN_ALIASES.values(), *_attribute_headers(batch.channel)}
    names = dict.fromkeys(name[:HEADER_MAX_LENGTH] for name in header if name and name not in known)
    ignored = list(names)[: leads_settings.LEADS_IMPORT_REPORT_MAX]
    if not ignored:
        return
    batch.ignored_columns = ignored
    batch.save(update_fields=["ignored_columns", "modified_at"])


def _attribute_headers(channel: Channel) -> list[str]:
    entities = {"attributes": AttributeEntity.COMPANY, "contact_attributes": AttributeEntity.CONTACT}
    return [
        f"{prefix}{key}"
        for prefix, target in ATTRIBUTE_PREFIXES.items()
        for key in attribute_service.active_definitions(channel, entities[target])
    ]


def apply_rows(batch: ImportBatch, rows: Iterable[dict[str, str]]) -> None:
    lookups = build_lookups(batch.channel)
    pending = ((line, row) for line, row in enumerate(rows, start=2) if line > batch.last_row_done)
    while chunk := list(itertools.islice(pending, leads_settings.LEADS_IMPORT_CHUNK_SIZE)):
        with transaction.atomic():
            apply_chunk(batch, chunk, lookups)


def error_code(error: Exception) -> str:
    if isinstance(error, ImportFailed):
        return str(error)
    return next((code for kind, code in ERROR_CODES.items() if isinstance(error, kind)), "internal_error")


def fail_batch(batch: ImportBatch, code: str) -> ImportBatch:
    """Counters and report as last committed, plus the file-level entry `{row: 0, reason: code}`."""
    batch.refresh_from_db()
    batch.status = ImportStatus.FAILED
    batch.report.append({"row": 0, "reason": code})
    batch.save(update_fields=["status", "report", "modified_at"])
    return batch


def apply_chunk(batch: ImportBatch, rows: list[tuple[int, dict[str, str]]], lookups: Lookups) -> None:
    """Upsert one chunk of `(line number, row)` in bulk; rows the database rejects are redone one by one."""
    writer = _ChunkWriter(batch, lookups)
    prepared = writer.prepare(rows)
    writer.prefetch(prepared)
    for line, company_row, contact_row in prepared:
        writer.apply(line, company_row, contact_row)
    try:
        with transaction.atomic():
            writer.flush()
    except (DataError, IntegrityError):
        writer.outcomes = [_apply_alone(batch, *row) for row in prepared]
    outcomes = [*writer.skipped, *writer.outcomes]
    _count_warnings(batch, outcomes, writer.warned)
    save_progress(batch, outcomes, rows[-1][0])


def _count_warnings(batch: ImportBatch, outcomes: list[tuple[int, str, str]], warned: dict[int, list[str]]) -> None:
    """`batch.warnings[reason]` += 1 for every warning of a row that was imported (a skipped row counts none)."""
    for line, action, _ in outcomes:
        for reason in warned.get(line, []) if action != "skipped" else []:
            batch.warnings[reason] = batch.warnings.get(reason, 0) + 1


def save_progress(batch: ImportBatch, outcomes: list[tuple[int, str, str]], last_line: int) -> None:
    """One batch update per chunk: counters, resume point and — only when a row was skipped — the capped report."""
    for _, action, _ in outcomes:
        setattr(batch, f"{action}_count", getattr(batch, f"{action}_count") + 1)
    room = max(leads_settings.LEADS_IMPORT_REPORT_MAX - len(batch.report), 0)
    skipped = [{"row": line, "reason": reason} for line, action, reason in outcomes if action == "skipped"]
    batch.report.extend(skipped[:room])
    batch.last_row_done, batch.row_count = last_line, last_line - 1
    fields = [
        "created_count",
        "matched_count",
        "skipped_count",
        "warnings",
        "last_row_done",
        "row_count",
        "modified_at",
    ]
    batch.save(update_fields=[*fields, "report"] if skipped[:room] else fields)


def normalise_row(
    raw: dict[str, str], lookups: Lookups, warnings: list[str] | None = None
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """`(company row, contact row or None)`; raises `SkipRow` with the report reason. A lead type that is not an
    active one of the channel reads as `UNKNOWN` — never a skip; a bad attribute cell is left out and its reason
    (`bad_attribute:<key>`) appended to `warnings`."""
    warnings = [] if warnings is None else warnings
    email = _row_email(raw)
    legal_basis = raw["legal_basis"].lower() or None
    if legal_basis and legal_basis not in LegalBasis.values:
        raise SkipRow("invalid_legal_basis")
    company = {
        "domain": _row_domain(raw, email),
        "name": raw["company_name"],
        "website": raw["website"],
        "lead_type": _row_lead_type(raw, lookups.lead_types),
        "industry": raw["industry"],
        "origin": raw["origin"],
        "description": raw.get("description", ""),
        "source": LeadSource.CSV,
        "attributes": _row_attributes(raw.get("attributes") or {}, lookups.company_attributes, warnings),
    }
    _check_lengths(Company, company)
    if not (email or raw["first_name"] or raw["last_name"] or raw["phone"]):
        return company, None
    return company, _contact_row(raw, email, legal_basis, lookups, warnings)


def _row_attributes(
    cells: dict[str, str], definitions: dict[str, AttributeDefinition], warnings: list[str]
) -> dict[str, Any]:
    """Cells of active definitions, cleaned; blank cells and other keys are left out. A bad value is dropped and
    `bad_attribute:<key>` (the key, never the value) goes to `warnings` — an optional field never drops a row."""
    values = {}
    for key, cell in cells.items():
        definition = definitions.get(key)
        if definition is None or not cell:
            continue
        try:
            values[key] = attribute_service.clean_value(definition.kind, definition.options, cell)
        except ValueError:
            warnings.append(f"{BAD_ATTRIBUTE}:{key}")
    return {key: value for key, value in values.items() if value is not None}


def _row_lead_type(raw: dict[str, str], lead_types: frozenset[str]) -> str:
    code = raw["lead_type"].upper()
    return code if code in lead_types else UNKNOWN_LEAD_TYPE


def _contact_row(
    raw: dict[str, str], email: str, legal_basis: str | None, lookups: Lookups, warnings: list[str]
) -> dict:
    """A contact without email is kept when it has a name (L-08) or a phone."""
    contact = {key: raw[key] for key in ("first_name", "last_name", "job_title", "phone")}
    _check_lengths(Contact, {**contact, "email": email})
    language = lookups.languages.get(raw["language"].lower())
    attributes = _row_attributes(raw.get("contact_attributes") or {}, lookups.contact_attributes, warnings)
    fields = {"email": email, "language": language, "legal_basis": legal_basis, "attributes": attributes}
    return {**contact, **fields, "source": LeadSource.CSV}


def _row_email(raw: dict[str, str]) -> str:
    email = normalize_email(raw["email"])
    if not email:
        return ""
    try:
        validate_email(email)
    except ValidationError:
        raise SkipRow("invalid_email") from None
    return email


def _row_domain(raw: dict[str, str], email: str) -> str:
    source = raw["domain"] or raw["website"]
    if not source and not email:
        raise SkipRow("no_domain_no_email")
    try:
        domain = registrable_domain(source) if source else email_domain(email)
    except ValueError:
        raise SkipRow("invalid_domain") from None
    if not source and domain in leads_settings.LEADS_FREEMAIL_DOMAINS:
        raise SkipRow("freemail_no_domain")
    return domain


def _check_lengths(model: type[Model], values: dict[str, Any]) -> None:
    """A value longer than its column is a skipped row (`too_long:<field>`), never a database error."""
    for name, value in values.items():
        limit = model._meta.get_field(name).max_length
        if isinstance(value, str) and limit and len(value) > limit:
            raise SkipRow(f"too_long:{name}")


def contact_key(domain: str, email: str, first_name: str, last_name: str, phone: str = "") -> tuple[str, str]:
    """Dedup key within a chunk: the email, the name for a contact without email, the phone (normalised) for one with
    neither."""
    if email:
        return domain, email
    if first_name or last_name:
        return domain, f"name:{first_name.casefold()} {last_name.casefold()}"
    return domain, f"phone:{normalize_phone(phone)}"


def _apply_alone(batch: ImportBatch, line: int, company_row: dict, contact_row: dict | None) -> tuple[int, str, str]:
    """The slow path of one row, in its own savepoint through the race-safe upserts."""
    try:
        with transaction.atomic():
            return _upsert_row(batch, line, company_row, contact_row)
    except DataError:
        return line, "skipped", "invalid_value"
    except IntegrityError:
        return line, "skipped", "conflict"
    except erased_address_service.AddressErased:
        return line, "skipped", erased_address_service.SKIP_REASON


def _upsert_row(batch: ImportBatch, line: int, company_row: dict, contact_row: dict | None) -> tuple[int, str, str]:
    company_row = {**company_row, company_service.CONTACT_MODE: batch.contact_mode}
    company, created = company_service.upsert_company(batch.channel, company_row)
    if owner_service.adopt(company, batch.owner_id):
        company.save(update_fields=[owner_service.OWNER, "modified_at"])
    if created:
        announce_created(batch, [company])
    contact = contact_service.upsert_contact(company, contact_row)[0] if contact_row else None
    message, data = "import created" if created else "import matched", {"row": line}
    activities = [
        Activity(
            company=company,
            contact=contact,
            kind=ActivityKind.IMPORT,
            message=message,
            data=data,
            actor=f"import:{batch.pk}",
        )
    ]
    basis = contact_row and contact_row["legal_basis"]
    if basis and (activity := _propose_basis(batch, line, contact, basis)):
        contact.save(update_fields=["legal_basis", "modified_at"])
        activities.append(activity)
    activity_service.record_many(activities)
    return line, "created" if created else "matched", ""


def _propose_basis(batch: ImportBatch, line: int, contact: Contact, basis: str) -> Activity | None:
    ref = f"import:{batch.pk}:{line}"
    return contact_service.propose_legal_basis(
        contact, basis, source="import", consent_ref=ref, actor=f"import:{batch.pk}"
    )


@dataclass
class _ChunkWriter:
    batch: ImportBatch
    lookups: Lookups
    companies: dict[str, Company] = field(default_factory=dict)
    contacts: dict[tuple[str, str], Contact] = field(default_factory=dict)
    new: list[Any] = field(default_factory=list)
    dirty: list[Any] = field(default_factory=list)
    activities: list[Activity] = field(default_factory=list)
    outcomes: list[tuple[int, str, str]] = field(default_factory=list)
    skipped: list[tuple[int, str, str]] = field(default_factory=list)
    warned: dict[int, list[str]] = field(default_factory=dict)

    @property
    def actor(self) -> str:
        return f"import:{self.batch.pk}"

    def prepare(self, rows: list[tuple[int, dict[str, str]]]) -> list[tuple[int, dict, dict | None]]:
        prepared = []
        for line, raw in rows:
            warnings: list[str] = []
            try:
                prepared.append((line, *normalise_row(raw, self.lookups, warnings)))
                self.warned[line] = warnings
            except SkipRow as reason:
                self.skipped.append((line, "skipped", str(reason)))
        return self._without_erased(prepared)

    def _without_erased(self, prepared: list[tuple[int, dict, dict | None]]) -> list[tuple[int, dict, dict | None]]:
        """A row whose email was erased or anonymised is skipped whole — no company, no contact; a row whose phone was
        erased (a GDPR erasure) keeps its company without the contact, warning `erased_phone` (one select)."""
        contacts = [contact_row for _, _, contact_row in prepared if contact_row]
        erased, phones = erased_address_service.erased_contacts(
            [row["email"] for row in contacts], [row["phone"] for row in contacts]
        )
        kept = []
        for line, company_row, contact_row in prepared:
            if contact_row and contact_row["email"] in erased:
                self.skipped.append((line, "skipped", erased_address_service.SKIP_REASON))
            elif contact_row and normalize_phone(contact_row["phone"]) in phones:
                self.warned.setdefault(line, []).append(erased_address_service.PHONE_WARNING)
                kept.append((line, company_row, None))
            else:
                kept.append((line, company_row, contact_row))
        return kept

    def prefetch(self, prepared: list[tuple[int, dict, dict | None]]) -> None:
        """The chunk's two selects: existing companies by domain, their contacts by email (or without one). Both are
        locked (company first, the module's lock order) — the chunk writes their `attributes` JSON back whole."""
        domains = {company_row["domain"] for _, company_row, _ in prepared}
        emails = {contact_row["email"] for _, _, contact_row in prepared if contact_row}
        existing = Company.objects.select_for_update().filter(channel=self.batch.channel, domain__in=domains)
        self.companies = {company.domain: company for company in existing}
        by_id = {company.pk: company for company in self.companies.values()}
        by_email = Q(email__in=emails - {""}) | Q(email="")
        contacts = Contact.objects.select_for_update().filter(by_email, company__in=list(by_id))
        found = contacts if by_id and emails else []
        self.contacts = {
            contact_key(by_id[c.company_id].domain, c.email, c.first_name, c.last_name, c.phone): c for c in found
        }

    def apply(self, line: int, company_row: dict, contact_row: dict | None) -> None:
        company, created = self._company(company_row)
        filled = [] if created else self._fill(company, company_row, company_service.FILL_FIELDS)
        if owner_service.adopt(company, self.batch.owner_id):
            self._mark_dirty(company)  # a created company is in `new`, never dirty
        contact = self._contact(company, contact_row, filled) if contact_row else None
        message = "import created" if created else "import matched"
        data = {"row": line, "filled": filled}
        self.activities.append(
            Activity(
                company=company, contact=contact, kind=ActivityKind.IMPORT, message=message, data=data, actor=self.actor
            )
        )
        if contact_row and contact_row["legal_basis"]:
            self._basis(line, contact, contact_row["legal_basis"])
        self.outcomes.append((line, "created" if created else "matched", ""))

    def flush(self) -> None:
        self._write(Company, (*company_service.FILL_FIELDS, "attributes", owner_service.OWNER))
        self._write(Contact, (*contact_service.FILL_FIELDS, "legal_basis", "attributes"))
        activity_service.record_many(self.activities)
        announce_created(self.batch, [instance for instance in self.new if isinstance(instance, Company)])

    def _company(self, row: dict) -> tuple[Company, bool]:
        company = self.companies.get(row["domain"])
        if company is not None:
            return company, False
        row = {**row, company_service.CONTACT_MODE: self.batch.contact_mode}
        company = company_service.build_company(self.batch.channel, row, self.lookups.stage)
        self.companies[row["domain"]] = company
        self.new.append(company)
        return company, True

    def _contact(self, company: Company, row: dict, filled: list[str]) -> Contact:
        key = contact_key(company.domain, row["email"], row["first_name"], row["last_name"], row["phone"])
        contact = self.contacts.get(key)
        if contact is None:
            contact = self.contacts[key] = contact_service.build_contact(company, row)
            self.new.append(contact)
            return contact
        filled.extend(self._fill(contact, row, contact_service.FILL_FIELDS))
        return contact

    def _basis(self, line: int, contact: Contact, basis: str) -> None:
        activity = _propose_basis(self.batch, line, contact, basis)
        if activity is None:
            return
        self.activities.append(activity)
        if activity.kind == ActivityKind.LEGAL_BASIS and contact.pk and contact not in self.dirty:
            self.dirty.append(contact)

    def _fill(self, instance: Any, row: dict, fields: tuple[str, ...]) -> list[str]:
        filled = company_service.fill_empty(instance, row, fields)
        if filled:
            self._mark_dirty(instance)
        return filled

    def _mark_dirty(self, instance: Any) -> None:
        if instance.pk and instance not in self.dirty:
            self.dirty.append(instance)

    def _write(self, model: type, fields: tuple[str, ...]) -> None:
        created = [instance for instance in self.new if isinstance(instance, model)]
        changed = [instance for instance in self.dirty if isinstance(instance, model)]
        if created:
            model.objects.bulk_create(created)
        if changed:
            model.objects.bulk_update(changed, fields)
