# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Response schemas of the leads admin API v2."""

from datetime import date, datetime
from datetime import date as datetime_date  # a field named `date` cannot be annotated `date`
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class StageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Stage id.", examples=[100])
    key: str = Field(description="Slug.", examples=["new"])
    label: str = Field(description="Label.", examples=["New"])
    order: int = Field(description="Position in the pipeline.", examples=[0])
    kind: str = Field(description="open, won, lost or unresponsive.", examples=["open"])
    is_terminal: bool = Field(description="No further stages.", examples=[False])


class StageEventResponse(BaseModel):
    event: str = Field(description="first_sent, reply, reply:<class> or sequence_finished.", examples=["reply"])
    target_stage_key: str | None = Field(description="Stage it moves to; null keeps the stage.", examples=["replied"])
    forward_only: bool = Field(description="Moves only to a stage of a higher order.", examples=[True])
    configured: bool = Field(description="A row exists; false = the event moves nothing.", examples=[True])

    @classmethod
    def of(cls, entry) -> "StageEventResponse":
        key = entry.target_stage.key if entry.target_stage else None
        return cls(
            event=entry.event, target_stage_key=key, forward_only=entry.forward_only, configured=entry.configured
        )


class StageEventListResponse(BaseModel):
    results: list[StageEventResponse] = Field(description="One entry per event.")


class LeadTypeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Lead type id.", examples=[100])
    code: str = Field(description="Upper-case code; what companies and template audiences hold.", examples=["RETAILER"])
    label: str = Field(description="Label.", examples=["Retailer"])
    order: int = Field(description="Display order.", examples=[0])
    is_active: bool = Field(description="Offered, filtered on and guessed.", examples=[True])


class ContactResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Contact id.", examples=[100])
    company_id: int = Field(description="Company id.", examples=[100])
    email: str = Field(description="Email; empty when unknown.", examples=["jan@example-shop-2.test"])
    first_name: str = Field(description="First name.", examples=["Jan"])
    last_name: str = Field(description="Last name.", examples=["Kowalski"])
    job_title: str = Field(description="Job title.", examples=["Owner"])
    phone: str = Field(description="Phone.", examples=[""])
    language: str | None = Field(description="ISO 639-1 code.", examples=["pl"])
    is_primary: bool = Field(description="Primary contact.", examples=[True])
    source: str = Field(description="csv, form, manual or connector.", examples=["csv"])
    legal_basis: str | None = Field(description="GDPR legal basis; null when none.", examples=["consent"])
    opt_out_at: datetime | None = Field(description="Opted out.", examples=[None])
    anonymised_at: datetime | None = Field(description="Anonymised.", examples=[None])
    wrong_person_at: datetime | None = Field(description="Flagged by a wrong-person reply.", examples=[None])
    attributes: dict[str, Any] = Field(description="Contact attribute values by key.", examples=[{"role": "buyer"}])
    mail_block: str = Field(
        description="First reason of the send check (`mailable/`) why the contact cannot be mailed now; empty when "
        "it can.",
        examples=["wrong_person"],
    )

    @classmethod
    def of(cls, contact, mail_block: str) -> "ContactResponse":
        fields = {name: getattr(contact, name) for name in cls.model_fields if name not in ("language", "mail_block")}
        language = contact.language.iso2.lower() if contact.language else None
        return cls.model_validate({**fields, "language": language, "mail_block": mail_block})


class ActivityResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Activity id.", examples=[1])
    company_id: int | None = Field(
        description="Company id; null = an entry about the channel (settings).", examples=[100]
    )
    contact_id: int | None = Field(description="Contact id.", examples=[None])
    deal_id: int | None = Field(description="Deal the entry is about; null = none or deleted.", examples=[None])
    kind: str = Field(description="Activity kind.", examples=["import"])
    message: str = Field(description="Short description.", examples=["import matched"])
    data: dict[str, Any] = Field(description="Structured details.", examples=[{}])
    actor: str = Field(description="Username, system or import:<batch id>.", examples=["system"])
    created_at: datetime = Field(description="Created.", examples=["2026-09-13T12:00:00Z"])


class HistoryEntryResponse(ActivityResponse):
    """An entry of the channel history: the activity plus the names of what it is about."""

    company_name: str | None = Field(description="Company name; null = no company.", examples=["Ogród Sp. z o.o."])
    deal_title: str | None = Field(description="Deal title; null = no deal.", examples=[None])

    @classmethod
    def of(cls, activity) -> "HistoryEntryResponse":
        base = ActivityResponse.model_validate(activity).model_dump()
        company = activity.company if activity.company_id else None
        deal = activity.deal if activity.deal_id else None
        return cls(**base, company_name=company.name if company else None, deal_title=deal.title if deal else None)


class OwnerResponse(BaseModel):
    """A staff user as leads shows one — no e-mail, no roles."""

    id: int = Field(description="User id.", examples=[7])
    username: str = Field(description="Username.", examples=["anna"])
    name: str = Field(description="Full name; empty when the user has none.", examples=["Anna Nowak"])

    @classmethod
    def of(cls, user) -> "OwnerResponse":
        return cls(id=user.pk, username=user.get_username(), name=user.get_full_name())


class OwnerListResponse(BaseModel):
    results: list[OwnerResponse] = Field(description="Active staff users by name, at most 50.")


class CompanyAttributeBulkResponse(BaseModel):
    updated: int = Field(description="Companies whose attribute changed.", examples=[3])
    skipped: int = Field(
        description="Selected companies that did not change (already so, or deleted meanwhile).", examples=[1]
    )
    failed: list[int] = Field(
        default_factory=list,
        description="By filter: ids of a chunk that failed after an earlier one committed (not changed; try again).",
        examples=[[]],
    )


class CompanyContactModeBulkResponse(BaseModel):
    updated: int = Field(description="Companies whose contact mode changed.", examples=[3])
    skipped: int = Field(
        description="Selected companies that did not change (already so, or deleted meanwhile).", examples=[1]
    )
    failed: list[int] = Field(
        default_factory=list,
        description="By filter: ids of a chunk that failed after an earlier one committed (not changed; try again).",
        examples=[[]],
    )


class OwnerAssignResponse(BaseModel):
    updated: int = Field(description="Companies whose owner changed.", examples=[3])
    skipped: int = Field(
        description="Selected companies that did not change (already so, or deleted meanwhile).", examples=[1]
    )
    failed: list[int] = Field(
        default_factory=list,
        description="By filter: ids of a chunk that failed after an earlier one committed (not changed; try again).",
        examples=[[]],
    )


class CompanyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Company id.", examples=[100])
    name: str = Field(description="Name.", examples=["Example Shop"])
    domain: str = Field(description="Registrable domain.", examples=["example-shop-2.test"])
    website: str = Field(description="Website.", examples=[""])
    lead_type: str = Field(description="Lead type code of the channel, or UNKNOWN.", examples=["RETAILER"])
    industry: str = Field(description="Industry.", examples=[""])
    description: str = Field(description="Description.", examples=[""])
    platform: str = Field(description="Shop platform.", examples=[""])
    hooks: list[Any] = Field(description="Outreach hooks (read-only).", examples=[[]])
    stage: StageResponse = Field(description="Current stage.")
    stage_entered_at: datetime = Field(description="Entered the current stage.", examples=["2026-09-13T12:00:00Z"])
    source: str = Field(description="csv, form, manual or connector.", examples=["csv"])
    external_ref: str = Field(description="External reference.", examples=[""])
    do_not_contact: bool = Field(description="Never contact.", examples=[False])
    customer_uid: str | None = Field(description="Linked customer uid (read-only).", examples=[None])
    rotation_count: int = Field(description="Contact rotations.", examples=[0])
    last_activity_at: datetime | None = Field(description="Last timeline entry.", examples=[None])
    origin: str = Field(description="Where the lead came from.", examples=["fair"])
    attributes: dict[str, Any] = Field(description="Company attribute values by key.", examples=[{"size": "micro"}])
    attribute_sources: dict[str, str] = Field(
        description='{key: "audit"} for an attribute the audit analysis filled; a key absent = a person\'s value.',
        examples=[{"shop_speed": "audit"}],
    )
    score_points: int | None = Field(description="Points of the last scoring; null = never scored.", examples=[45])
    score_segment: str = Field(description="S1 (best) … S4 of the last scoring; empty = never scored.", examples=["S2"])
    scored_at: datetime | None = Field(description="Last scored.", examples=[None])
    owner: OwnerResponse | None = Field(description="Owner; null = none.", examples=[None])
    contact_mode: str = Field(
        description="Who works the company: phone, ai (automation acts only on these) or personal.", examples=["ai"]
    )
    contact_mode_changed_at: datetime | None = Field(
        description="Last change of the contact mode; null = never changed.", examples=[None]
    )
    phone: str = Field(
        description="A phone to call: the primary contact's, else the oldest contact's with one; empty = none.",
        examples=["+48 600 000 000"],
    )

    @classmethod
    def of(cls, company, phone: str = "") -> "CompanyResponse":
        related = ("stage", "customer_uid", "owner", "phone")
        fields = {name: getattr(company, name) for name in cls.model_fields if name not in related}
        uid = str(company.customer_uid) if company.customer_uid else None
        owner = OwnerResponse.of(company.owner) if company.owner_id else None
        values = {"stage": company.stage, "customer_uid": uid, "owner": owner, "phone": phone}
        return cls.model_validate({**fields, **values})


class DealCounts(BaseModel):
    open: int = Field(description="Open deals.", examples=[1])
    won: int = Field(description="Won deals.", examples=[0])
    lost: int = Field(description="Lost deals.", examples=[0])


class RuleDrawResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    rule_id: int = Field(description="The communicate rule.", examples=[100])
    template_key: str = Field(description="The arm (template) drawn for the company.", examples=["lead.cold.speed"])
    message_id: int | None = Field(description="First draft written with it; null = none yet.", examples=[7])
    created_at: datetime = Field(description="Drawn.", examples=["2026-12-08T12:00:00Z"])


class CompanyDetailResponse(CompanyResponse):
    deals: DealCounts = Field(description="Deals of the company per stage kind.")
    rule_draws: list[RuleDrawResponse] = Field(
        default_factory=list, description="The A/B arm each communicate rule drew for the company (once per rule)."
    )
    contacts: list[ContactResponse] = Field(description="Contacts of the company.")
    activities: list[ActivityResponse] = Field(description="Last 20 timeline entries, newest first.")
    customer_name: str = Field(
        default="", description="Name of the linked customer; empty without accounts.", examples=["Jan Kowalski"]
    )


class ImportColumnMappingEntry(BaseModel):
    column: str = Field(description="Column of the file.", examples=["Nazwa firmy"])
    field: str = Field(description="Field key it went to, or ignore.", examples=["company_name"])
    label: str | None = Field(description="English label of the field; null for ignore.", examples=["Company name"])


class ImportBatchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Batch id.", examples=[1])
    source: str = Field(description="Source.", examples=["csv"])
    filename: str = Field(description="Uploaded file name.", examples=["leads.csv"])
    status: str = Field(description="pending, running, done or failed.", examples=["done"])
    created_count: int = Field(description="Rows that created a company.", examples=[8])
    matched_count: int = Field(description="Rows that matched a company.", examples=[1])
    skipped_count: int = Field(description="Rows skipped.", examples=[3])
    warnings: dict[str, int] = Field(
        default_factory=dict,
        description="Values dropped while the row was imported, rows per reason (`bad_attribute:<key>`).",
        examples=[{"bad_attribute:sender_brand": 2}],
    )
    row_count: int = Field(description="Data rows processed so far.", examples=[12])
    size_bytes: int = Field(description="Uploaded file size.", examples=[1024])
    created_by: str = Field(description="Uploader.", examples=["admin"])
    created_at: datetime = Field(description="Uploaded.", examples=["2026-09-13T12:00:00Z"])
    run_rules: bool = Field(description="Created companies enter their first stage with its rules.", examples=[False])
    owner_id: int | None = Field(description="Owner given to created and unowned matched companies.", examples=[None])
    contact_mode: str = Field(description="Contact mode of created companies (phone, ai or personal).", examples=["ai"])
    rules_queued: int = Field(
        default=0, description="Rule evaluations queued: one per created company with run_rules.", examples=[0]
    )
    ignored_columns: list[str] = Field(
        description="Header names of the file that were not imported.", examples=[["fax", "notes_old"]]
    )
    automation_started_count: int = Field(
        description="Companies of the batch whose first-stage rules ran; 0 when run_rules is off.", examples=[0]
    )
    column_mapping: list[ImportColumnMappingEntry] = Field(
        default_factory=list,
        description="Which column went to which field, in file order; [] for an exact-name import (no mapping).",
    )

    @classmethod
    def of(cls, batch) -> "ImportBatchResponse":
        response = cls.model_validate(batch)
        response.rules_queued = batch.created_count if batch.run_rules else 0
        return response


class ImportReportEntry(BaseModel):
    row: int = Field(description="CSV line number (header = 1); 0 for a file-level failure.", examples=[2])
    reason: str = Field(description="Skip reason or file-level error code.", examples=["no_domain_no_email"])


class ImportBatchDetailResponse(ImportBatchResponse):
    report: list[ImportReportEntry] = Field(
        description="Skipped rows (row number and reason code, no row values), capped at LEADS_IMPORT_REPORT_MAX."
    )


class _Page(BaseModel):
    count: int = Field(description="Total matching rows.", examples=[1])
    next: str | None = Field(description="Next page URL.", examples=[None])
    previous: str | None = Field(description="Previous page URL.", examples=[None])


class CompanyListResponse(_Page):
    results: list[CompanyResponse] = Field(description="Companies of the page.")
    selection_token: str | None = Field(
        default=None,
        description="Only with `selection_token=1`: a fingerprint of every matching company (for a bulk action's "
        "`expected_token`); null over 5000 companies.",
        examples=["9f86d081884c7d659a2feaa0c55ad015"],
    )


class ContactListResponse(_Page):
    results: list[ContactResponse] = Field(description="Contacts of the page.")


class StageListResponse(BaseModel):
    results: list[StageResponse] = Field(description="Stages in pipeline order.")


class LeadTypeListResponse(BaseModel):
    results: list[LeadTypeResponse] = Field(
        description="Lead types in display order (UNKNOWN is built in, never listed)."
    )


class ActivityListResponse(_Page):
    results: list[HistoryEntryResponse] = Field(description="History entries, newest first.")


class ActivityActorsResponse(BaseModel):
    results: list[str] = Field(description="Every actor of the channel's history, sorted.", examples=[["manager"]])


class ImportFieldResponse(BaseModel):
    key: str = Field(
        description="Field key of a mapping: built-in, attr.<key> or contact.attr.<key>.", examples=["email"]
    )
    label: str = Field(description="English label (built-in) or the custom field's own label.", examples=["Email"])
    entity: str = Field(description="company or contact.", examples=["contact"])
    custom: bool = Field(description="A custom field (attribute definition) of the channel.", examples=[False])
    kind: str = Field(description="text for built-in fields, the attribute kind for custom ones.", examples=["text"])


class ImportColumnProposal(BaseModel):
    name: str = Field(
        description="Column name (the mapping key); unique, empty header = 'Column <n>'.", examples=["WWW"]
    )
    index: int = Field(description="Position in the file, from 0.", examples=[1])
    field: str = Field(description="Proposed field key, or ignore.", examples=["website"])
    confidence: float = Field(description="0..1.", examples=[0.95])
    level: str = Field(description="certain, check or unrecognised.", examples=["certain"])
    source: str = Field(description="exact, header, custom_field, content, user or none.", examples=["header"])
    reason: str | None = Field(
        description="Why ignored: unrecognised, duplicate_field, no_crm_field, empty_column or user.", examples=[None]
    )
    concept: str | None = Field(
        description="Recognised idea without a built-in field (tax_id, regon, krs, street, city, postal_code, "
        "country, region, address, employees, revenue, linkedin).",
        examples=[None],
    )
    conflict_with: str | None = Field(
        default=None, description="With duplicate_field: the column that kept the field.", examples=[None]
    )
    samples: list[str] = Field(description="Up to 5 distinct non-empty values.", examples=[["https://alfa.pl"]])


class ImportPreviewRow(BaseModel):
    row: int = Field(description="Row number in the file (header = 1, empty rows not counted).", examples=[2])
    values: dict[str, str] = Field(description="Non-empty values by field key after the mapping.")
    skip_reason: str | None = Field(description="Reason code the import would skip the row with.", examples=[None])


class ImportWarning(BaseModel):
    code: str = Field(description="no_company_key or no_company_name.", examples=["no_company_name"])
    message: str = Field(description="English explanation.")


class ImportPreviewResponse(BaseModel):
    filename: str = Field(description="Uploaded file name.", examples=["baza.xlsx"])
    format: str = Field(description="csv or xlsx.", examples=["xlsx"])
    encoding: str | None = Field(description="CSV: utf-8, utf-8-sig, utf-16 or cp1250.", examples=[None])
    delimiter: str | None = Field(description="CSV: the detected separator.", examples=[None])
    sheet: str | None = Field(description="xlsx: the sheet read (the first).", examples=["Arkusz1"])
    row_count: int = Field(description="Non-empty data rows.", examples=[128])
    columns: list[ImportColumnProposal] = Field(description="One entry per column, in file order.")
    rows: list[ImportPreviewRow] = Field(description="The first 5 data rows after the mapping.")
    warnings: list[ImportWarning] = Field(description="What would make the import skip or degrade rows.")
    fields: list[ImportFieldResponse] = Field(
        description="The fields a column can go to (built-in ones in display order, then the channel's active custom fields; `ignore` is not listed)."
    )


class ImportBatchListResponse(_Page):
    results: list[ImportBatchResponse] = Field(description="Batches, newest first.")


class RuleArmResponse(BaseModel):
    template_key: str = Field(description="Communicator template.", examples=["lead.cold.b2b"])
    weight: int = Field(description="Relative weight of the draw.", examples=[1])


class RuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Rule id.", examples=[100])
    trigger: str = Field(description="stage_entered, intel_ready or contact_mode_ai.", examples=["stage_entered"])
    stage_id: int | None = Field(description="Stage id.", examples=[102])
    action: str = Field(description="request_audit, communicate or score.", examples=["communicate"])
    template_key: str = Field(description="Communicator template.", examples=["lead.cold.b2b"])
    contact_strategy: str = Field(description="primary or ai_pick.", examples=["primary"])
    require_hooks: bool = Field(description="Skip companies without hooks.", examples=[True])
    require_email: bool = Field(description="Skip companies without a contact email.", examples=[True])
    cooldown_hours: int = Field(description="No re-run within.", examples=[24])
    is_active: bool = Field(description="Evaluated at all.", examples=[True])
    order: int = Field(description="Evaluation order.", examples=[0])
    conditions: list[dict[str, Any]] = Field(
        description="All must hold: {field, op, value}.", examples=[[{"field": "attr.size", "op": "eq", "value": "s"}]]
    )
    arms: list[RuleArmResponse] = Field(
        description="Templates a communicate rule draws from, with weights; one arm = no A/B; [] for other actions.",
        examples=[[{"template_key": "lead.cold.b2b", "weight": 1}]],
    )

    @classmethod
    def of(cls, rule) -> "RuleResponse":
        from django_leads.services import ab_service

        fields = {name: getattr(rule, name) for name in cls.model_fields if name != "arms"}
        return cls.model_validate({**fields, "arms": ab_service.arms_of(rule)})


class RuleListResponse(BaseModel):
    results: list[RuleResponse] = Field(description="Rules in evaluation order.")


class RuleRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Run id.", examples=[1])
    rule_id: int = Field(description="Rule id.", examples=[100])
    company_id: int = Field(description="Company id.", examples=[102])
    fired_at: datetime = Field(description="Evaluated.", examples=["2026-09-13T12:00:00Z"])
    outcome: str = Field(description="fired, skipped, blocked or cooldown; empty while claimed.", examples=["fired"])
    detail: str = Field(description="Short reason.", examples=["message 7 review_required"])
    company_name: str = Field(description="Name of the company; empty when it has none.", examples=["Example Shop"])
    message_id: int | None = Field(description="Communicator message the run drafted; null = none.", examples=[7])
    withdrawn_at: datetime | None = Field(
        description="A switch away from ai withdrew the run's draft (it no longer counts for the cooldown).",
        examples=[None],
    )

    @classmethod
    def of(cls, run) -> "RuleRunResponse":
        fields = {name: getattr(run, name) for name in cls.model_fields if name != "company_name"}
        return cls.model_validate({**fields, "company_name": run.company.name})


class RuleRunListResponse(_Page):
    results: list[RuleRunResponse] = Field(description="Runs, newest first.")


class ProfileResponse(BaseModel):
    """List shape — the prompt is never listed."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Profile id.", examples=[100])
    key: str = Field(description="Profile key.", examples=["leads.analysis"])
    model: str = Field(description="Toolbox model.", examples=["fake-chat"])


class ProfileDetailResponse(ProfileResponse):
    prompt_text: str = Field(description="Prompt with placeholders.", examples=["..."])
    json_schema: dict[str, Any] = Field(description="Output JSON schema.", examples=[{}])


class AnalysisProfileResponse(ProfileResponse):
    is_active: bool = Field(description="Used by the analysis.", examples=[True])
    fills_attributes: list[str] = Field(
        description="Company attribute keys the analysis may fill.", examples=[["shop_speed"]]
    )


class AnalysisProfileDetailResponse(ProfileDetailResponse):
    is_active: bool = Field(description="Used by the analysis.", examples=[True])
    fills_attributes: list[str] = Field(
        description="Company attribute keys the analysis may fill.", examples=[["shop_speed"]]
    )


class ProfileListResponse(BaseModel):
    results: list[ProfileResponse] = Field(description="Profiles of the channel.")


class AnalysisProfileListResponse(BaseModel):
    results: list[AnalysisProfileResponse] = Field(description="Profiles of the channel.")


class DraftResponse(BaseModel):
    message_id: int = Field(description="Communicator message id.", examples=[7])
    status: str = Field(description="Message status.", examples=["review_required"])


class ChannelSettingsResponse(BaseModel):
    idx: str = Field(description="Channel idx.", examples=["example-store"])
    name: str = Field(description="Channel name.", examples=["Default Europe"])
    default_currency: str | None = Field(description="ISO 4217 of new deals; null = none.", examples=["PLN"])
    resume_days: dict[str, int] = Field(
        description="Effective days until a follow-up task per reply class (not_now, out_of_office).",
        examples=[{"not_now": 30, "out_of_office": 7}],
    )


class AuditRequestedResponse(BaseModel):
    audit_id: str = Field(description="siteintel audit id.", examples=["6f1c..."])
    status: str = Field(description="Audit status.", examples=["pending"])


class CustomerLinkResponse(BaseModel):
    customer_uid: str = Field(description="Linked customer uid.", examples=["0b8f..."])


class RuleResultCounts(BaseModel):
    sent: int = Field(description="Delivered in the range (by send day).", examples=[40])
    replied: int = Field(description="Sent messages with at least one human reply.", examples=[3])
    replies: dict[str, int] = Field(
        description="Human replies by class; unclassified = none.", examples=[{"interested": 2}]
    )
    replies_total: int = Field(description="All human replies.", examples=[3])
    reply_rate: float | None = Field(description="replied / sent, percent; null when nothing was sent.", examples=[7.5])
    rejected: int = Field(description="Drafts a reviewer rejected or skipped (by review day).", examples=[5])
    reject_reasons: dict[str, int] = Field(description="Rejections by reason; blank = none given.", examples=[{"": 5}])
    bounces: int = Field(description="Hard bounces of sent messages.", examples=[0])
    optouts: int = Field(description="Suspected opt-out replies.", examples=[0])


class RuleVersionResult(BaseModel):
    template_id: int = Field(description="Communicator template (language and audience variant).", examples=[7])
    template_key: str = Field(description="Template key.", examples=["lead.cold.b2b"])
    language: str = Field(description="ISO 639-1, lower case.", examples=["pl"])
    audience: str = Field(description="Audience (lead type) of the variant; blank = every audience.", examples=[""])
    version_id: int = Field(description="Template version id.", examples=[12])
    version_number: int = Field(description="Version number.", examples=[3])
    counts: RuleResultCounts = Field(description="Counts of the version.")


class RuleArmResult(BaseModel):
    template_key: str = Field(description="The arm (template key).", examples=["lead.cold.b2b"])
    weight: int | None = Field(description="Weight now; null = the arm was removed from the rule.", examples=[1])
    draws: int = Field(description="Companies that drew the arm in the range (by draw day).", examples=[50])
    drafted: int = Field(description="Of those, companies with a first draft.", examples=[48])
    total: RuleResultCounts = Field(description="Every template version of the arm's threads added up.")
    versions: list[RuleVersionResult] = Field(
        description="Per template version of the arm's threads (follow-ups under their step's template)."
    )


class RuleResultsResponse(BaseModel):
    rule_id: int = Field(description="Rule id.", examples=[100])
    date_from: date | None = Field(description="First day, inclusive.", examples=["2026-12-01"])
    date_to: date | None = Field(description="Last day, inclusive.", examples=[None])
    arms: list[RuleArmResult] = Field(description="Current arms in rule order, then removed arms that were drawn.")


class CompanyDraftPreviewResponse(BaseModel):
    company_id: int = Field(description="Company of the preview.", examples=[100])
    contact_id: int = Field(description="Recipient whose values were used.", examples=[102])
    template_id: int = Field(description="Communicator template previewed.", examples=[7])
    subject: str = Field(description="Generated or rendered subject.", examples=["Quick question"])
    body_text: str = Field(description="Generated or rendered body.", examples=["Hello, ..."])
    rendered_prompt: str = Field(description="Prompt sent (ai_prompt); empty for static.", examples=[""])
    model: str = Field(description="Model used; empty for static.", examples=["fake-chat"])
    usage: dict[str, Any] = Field(
        description="Usage as the toolbox reports it (input_tokens, output_tokens, cost); {} for static.",
        examples=[{"input_tokens": 120, "output_tokens": 80, "cost": "0.000220"}],
    )
    cost: str | None = Field(
        description="Cost of the call (decimal string, toolbox currency); null for static or when not reported.",
        examples=["0.000220"],
    )


class CompanySampleItem(BaseModel):
    id: int = Field(description="Company id.", examples=[100])
    name: str = Field(description="Name.", examples=["Example Shop"])
    domain: str = Field(description="Registrable domain.", examples=["example-shop-2.test"])


class CompanySampleResponse(BaseModel):
    results: list[CompanySampleItem] = Field(description="Companies drawn at random within the filters (≤ n).")


class DevEvaluateResponse(BaseModel):
    runs: list[RuleRunResponse] = Field(description="Runs of this evaluation, in rule order.")


class DevRotateResponse(BaseModel):
    rotated: int = Field(description="Threads that rotated or parked a company.", examples=[1])


class DevRetryAnalysesResponse(BaseModel):
    recovered: int = Field(description="Analyses that succeeded on retry.", examples=[1])
    failed: int = Field(description="Analyses whose retry failed again.", examples=[0])


class DevAnonymiseResponse(BaseModel):
    anonymised: dict[str, int] = Field(
        description="Anonymised contacts per channel idx.", examples=[{"example-store": 1}]
    )


class LegalBasisState(BaseModel):
    value: str | None = Field(description="GDPR legal basis; null when none.", examples=["legitimate_interest"])
    source: str | None = Field(description="admin, import or form; null when never recorded.", examples=["import"])
    set_at: datetime | None = Field(description="When it was recorded.", examples=["2026-11-01T10:00:00Z"])


class SuppressionRow(BaseModel):
    id: int = Field(description="Suppression id.", examples=[3])
    kind: str = Field(description="email, domain or email_token.", examples=["email"])
    source: str = Field(description="Who suppressed it.", examples=["manual"])
    reason: str = Field(description="Free text.", examples=[""])
    scope: str = Field(description="channel or install.", examples=["channel"])
    created_at: datetime = Field(description="Created.", examples=["2026-11-01T10:00:00Z"])


class AddressStatusState(BaseModel):
    status: str = Field(description="unknown, valid, risky or invalid.", examples=["invalid"])
    reason: str = Field(description="Why.", examples=["hard_bounce"])
    verified_at: datetime | None = Field(description="Checked.", examples=[None])


class CommunicatorAnswer(BaseModel):
    email: str = Field(description="Normalised address.", examples=["jan@example-shop-2.test"])
    refusal: str | None = Field(description="suppressed, address_invalid or null.", examples=[None])
    suppressions: list[SuppressionRow] = Field(description="Matching suppression rows.")
    address_status: AddressStatusState | None = Field(description="What communicator knows of the address.")


class RetentionState(BaseModel):
    days: int = Field(description="Idle days before anonymisation.", examples=[180])
    due_at: datetime | None = Field(description="Anonymised after, unless active again.", examples=[None])
    exempt_won: bool = Field(description="The company sits in a won stage: never anonymised.", examples=[False])


class MailableResponse(BaseModel):
    eligible: bool = Field(description="The outreach gate lets a draft go to the contact.", examples=[False])
    reasons: list[str] = Field(description="Every refusal, in gate order.", examples=[["opted_out", "suppressed"]])
    legal_basis: LegalBasisState = Field(description="Legal basis and where it came from.")
    communicator: CommunicatorAnswer | None = Field(description="Suppression answer; null without an email.")
    retention: RetentionState = Field(description="Retention clock of the company.")


class FunnelTransition(BaseModel):
    from_stage: str = Field(description="Stage key left.", examples=["new"])
    to_stage: str = Field(description="Stage key entered.", examples=["contacted"])
    count: int = Field(description="Moves.", examples=[12])
    mean_seconds: float | None = Field(description="Mean time in the source stage.", examples=[86400.0])


class FunnelStage(BaseModel):
    key: str = Field(description="Stage key.", examples=["contacted"])
    label: str = Field(description="Label.", examples=["Contacted"])
    current: int = Field(description="Companies in the stage now.", examples=[4])
    entered: int = Field(
        description="Moves into the stage in the period plus the companies created in the period that started there.",
        examples=[12],
    )
    left: int = Field(description="Moves out of the stage in the period.", examples=[8])
    mean_seconds: float | None = Field(description="Mean time in the stage of the moves out.", examples=[3600.0])


class FunnelOrigin(BaseModel):
    origin: str = Field(description="Origin; empty = none recorded.", examples=["fair"])
    companies: int = Field(description="Companies created in the period.", examples=[20])


class FunnelResponse(BaseModel):
    transitions: list[FunnelTransition] = Field(description="Stage moves in the period, most frequent first.")
    stages: list[FunnelStage] = Field(description="Every stage in pipeline order.")
    origins: list[FunnelOrigin] = Field(description="Companies per origin, most first.")


class TeamActivityCounts(BaseModel):
    user_id: int = Field(description="User id.", examples=[7])
    user: str = Field(description="Full name, else the username.", examples=["Anna Nowak"])
    calls: int = Field(description="Calls logged: phone tasks done with an outcome.", examples=[12])
    calls_by_result: dict[str, int] = Field(
        default_factory=dict,
        description="Done phone tasks per call result (not_answered, answered, call_back, wrong_number, "
        "not_interested, meeting_booked); a result with none is absent.",
        examples=[{"answered": 4, "not_answered": 7, "meeting_booked": 1}],
    )
    tasks_done: int = Field(description="Other tasks done (calls not included).", examples=[3])
    meetings: int = Field(description="Meeting tasks created.", examples=[1])
    handovers_ai: int = Field(description="Companies switched to contact mode ai.", examples=[20])
    drafts_accepted: int = Field(description="Drafts accepted in review.", examples=[15])
    drafts_edited: int = Field(description="Draft versions edited by hand in review.", examples=[4])
    drafts_rejected: int = Field(description="Drafts rejected in review.", examples=[2])
    drafts_escalated: int = Field(description="Drafts escalated to another person.", examples=[1])


class TeamActivityRow(TeamActivityCounts):
    day: date = Field(description="Day in the channel timezone.", examples=["2026-12-07"])


class TeamActivityResponse(BaseModel):
    date_from: date = Field(description="First day of the range.", examples=["2026-12-01"])
    date_to: date = Field(description="Last day of the range.", examples=["2026-12-07"])
    timezone: str = Field(description="Timezone the days are read in.", examples=["Europe/Warsaw"])
    rows: list[TeamActivityRow] = Field(description="Per person and day with any count; by name, then day.")
    totals: list[TeamActivityCounts] = Field(description="Per person: the sums over the range, by name.")


class RetentionNextBatchResponse(BaseModel):
    date: datetime_date = Field(
        description="Day of the next anonymisation (channel timezone).", examples=["2027-01-01"]
    )
    cadence: str = Field(description="quarterly or continuous.", examples=["quarterly"])
    retention_days: int = Field(description="Days of inactivity after which contacts go.", examples=[730])
    contacts: int = Field(description="Contacts it would anonymise, as the data stands now.", examples=[42])
    companies: int = Field(description="Companies those contacts belong to.", examples=[17])


class GdprExportResponse(BaseModel):
    email: str = Field(description="Normalised address of the data subject.", examples=["jan@example-shop-2.test"])
    generated_at: datetime = Field(description="When the export was built.", examples=["2026-09-14T06:00:00Z"])
    modules: dict[str, dict[str, Any]] = Field(
        description="App name → rows keyed by model name; apps without GDPR hooks are absent.",
        examples=[{"django_leads": {"Contact": [], "Company": [], "Activity": []}}],
    )


class GdprEraseResponse(BaseModel):
    modules: dict[str, dict[str, int]] = Field(
        description="App name → rows touched per kind.", examples=[{"django_leads": {"contacts": 1, "activities": 4}}]
    )


class AttributeDefinitionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Definition id.", examples=[100])
    entity: str = Field(description="company, contact or deal.", examples=["company"])
    key: str = Field(description="Slug; the key in `attributes`, `attr.<key>` as a fact.", examples=["size"])
    label: str = Field(description="Label.", examples=["Company size"])
    kind: str = Field(description="text, number, bool, date, select, multiselect or url.", examples=["select"])
    options: list[dict[str, str]] = Field(
        description="Choices {value, label}.", examples=[[{"value": "s", "label": "S"}]]
    )
    required: bool = Field(description="Required on create and on a patch touching the key.", examples=[False])
    order: int = Field(description="Display order.", examples=[0])
    show_in_list: bool = Field(description="Shown and filterable in the company list.", examples=[True])
    is_active: bool = Field(description="Accepted in values, conditions, imports and templates.", examples=[True])


class AttributeDefinitionListResponse(BaseModel):
    results: list[AttributeDefinitionResponse] = Field(description="Definitions by entity, then display order.")


class FieldResponse(BaseModel):
    name: str = Field(description="Fact name: a built-in or attr.<key>.", examples=["attr.size"])
    kind: str = Field(description="Kind; decides the ops a condition may use.", examples=["select"])
    label: str = Field(description="Label.", examples=["Company size"])
    options: list[dict[str, str]] = Field(description="Choices {value, label} of select facts.", examples=[[]])


class FieldListResponse(BaseModel):
    results: list[FieldResponse] = Field(
        description="Built-in facts, then active company attributes; with entity=deal the active deal attributes."
    )


class ScoringProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Profile id.", examples=[100])
    key: str = Field(description="Profile key.", examples=["leads.scoring"])
    thresholds: dict[str, int] = Field(description="S <= M <= L.", examples=[{"S": 20, "M": 40, "L": 70}])
    rules: list[dict[str, Any]] = Field(description="{field, op, value, points, label}.", examples=[[]])
    disqualifiers: list[dict[str, Any]] = Field(description="{field, op, value, label}.", examples=[[]])
    is_active: bool = Field(description="The first active profile by key is used.", examples=[True])


class ScoringProfileListResponse(BaseModel):
    results: list[ScoringProfileResponse] = Field(description="Profiles by key.")


class ScoreReason(BaseModel):
    field: str = Field(description="Fact the rule named.", examples=["lead_type"])
    kind: str = Field(description="rule or disqualifier.", examples=["rule"])
    points: int = Field(description="Points it added (0 for a disqualifier).", examples=[30])
    label: str = Field(description="Label of the rule.", examples=["Retailer"])


class ScoreResponse(BaseModel):
    segment: str = Field(description="S1 (best) … S4.", examples=["S2"])
    points: int = Field(description="Sum of the matching rules.", examples=[45])
    disqualified: bool = Field(description="A disqualifier matched (S4).", examples=[False])
    reasons: list[str] = Field(description="Reasons as text.", examples=[["Retailer: +30"]])
    reasons_structured: list[ScoreReason] = Field(description="Reasons as data.")
    profile_id: int | None = Field(description="Profile used.", examples=[100])


class DealStageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Deal stage id.", examples=[10])
    key: str = Field(description="Slug.", examples=["offer"])
    label: str = Field(description="Label.", examples=["Offer sent"])
    order: int = Field(description="Position in the pipeline.", examples=[10])
    kind: str = Field(description="open, won or lost.", examples=["open"])


class DealStageListResponse(BaseModel):
    results: list[DealStageResponse] = Field(description="Deal stages in pipeline order.")


class DealStageSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str = Field(description="Slug.", examples=["offer"])
    label: str = Field(description="Label.", examples=["Offer sent"])
    kind: str = Field(description="open, won or lost.", examples=["open"])


class DealCompany(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Company id.", examples=[100])
    name: str = Field(description="Name.", examples=["Example Shop"])
    domain: str = Field(description="Registrable domain.", examples=["example-shop-2.test"])


class DealContact(BaseModel):
    id: int = Field(description="Contact id.", examples=[100])
    name: str = Field(description="Full name; the email when the contact has no name.", examples=["Jan Kowalski"])


def _money(value) -> str | None:
    return None if value is None else format(value, "f")


class DealResponse(BaseModel):
    id: int = Field(description="Deal id.", examples=[7])
    title: str = Field(description="What is sold.", examples=["Shop audit"])
    company: DealCompany = Field(description="The company.")
    contact: DealContact | None = Field(description="Contact; null = none.", examples=[None])
    owner: OwnerResponse | None = Field(description="Owner; null = none.", examples=[None])
    stage: DealStageSummary = Field(description="Current deal stage.")
    stage_entered_at: datetime = Field(description="Entered the current stage.", examples=["2026-11-13T12:00:00Z"])
    value_one_off: str | None = Field(description="One-off value, decimal string.", examples=["12000.00"])
    value_recurring: str | None = Field(description="Recurring value per period, decimal string.", examples=["500.00"])
    recurring_period: str = Field(description="month or year.", examples=["month"])
    currency: str | None = Field(description="ISO 4217; null = none.", examples=["PLN"])
    expected_close_date: date | None = Field(description="Expected close date.", examples=["2026-12-31"])
    closed_at: datetime | None = Field(description="Entered a won or lost stage; null = open.", examples=[None])
    lost_reason: str = Field(description="Why it was lost; empty unless lost.", examples=[""])
    archived_at: datetime | None = Field(
        description="Archived (out of the lists and the board); null = not archived.", examples=[None]
    )
    attributes: dict[str, Any] = Field(description="Deal attribute values by key.", examples=[{}])
    open_tasks: int = Field(description="Open tasks about the deal; 0 without the todo module.", examples=[1])
    subject_ref: str = Field(description="Reference for a task about the deal.", examples=["leads.Deal:7"])
    subject_label: str = Field(description="Label for a task about the deal.", examples=["Example Shop — Shop audit"])
    created_by: str = Field(description="Who opened it.", examples=["anna"])
    created_at: datetime = Field(description="Opened.", examples=["2026-11-13T12:00:00Z"])
    modified_at: datetime = Field(description="Last change.", examples=["2026-11-13T12:00:00Z"])

    @classmethod
    def of(cls, deal, *, open_tasks: int, subject_ref: str, subject_label: str) -> "DealResponse":
        """`deal` with company, contact, owner, stage and currency joined."""
        contact = deal.contact
        return cls(
            id=deal.pk, title=deal.title, company=DealCompany.model_validate(deal.company),
            contact=DealContact(id=contact.pk, name=_contact_name(contact)) if contact else None,
            owner=OwnerResponse.of(deal.owner) if deal.owner_id else None,
            stage=DealStageSummary.model_validate(deal.stage), stage_entered_at=deal.stage_entered_at,
            value_one_off=_money(deal.value_one_off), value_recurring=_money(deal.value_recurring),
            recurring_period=deal.recurring_period, currency=deal.currency.iso3 if deal.currency_id else None,
            expected_close_date=deal.expected_close_date, closed_at=deal.closed_at, lost_reason=deal.lost_reason,
            archived_at=deal.archived_at, attributes=deal.attributes, open_tasks=open_tasks, subject_ref=subject_ref,
            subject_label=subject_label,
            created_by=deal.created_by, created_at=deal.created_at, modified_at=deal.modified_at,
        )  # fmt: skip


def _contact_name(contact) -> str:
    return f"{contact.first_name} {contact.last_name}".strip() or contact.email


class DealListResponse(_Page):
    results: list[DealResponse] = Field(description="Deals of the page.")


class DealTotal(BaseModel):
    currency: str = Field(description="ISO 4217.", examples=["PLN"])
    one_off: str = Field(description="Sum of one-off values, decimal string.", examples=["24000.00"])
    recurring: str = Field(
        description="Sum of recurring values per month (a yearly value counts as a twelfth), decimal string.",
        examples=["1000.00"],
    )


class DealBoardColumn(BaseModel):
    stage: DealStageResponse = Field(description="The deal stage.")
    count: int = Field(description="Deals in the stage.", examples=[3])
    totals: list[DealTotal] = Field(description="Totals per currency; never added across currencies.")
    deals: list[DealResponse] = Field(description="The first 25 deals, longest in the stage first.")


class DealBoardResponse(BaseModel):
    results: list[DealBoardColumn] = Field(description="One column per deal stage in pipeline order.")


class DraftQuotaStatus(BaseModel):
    cap: int = Field(description="Today's sending cap of the channel (communicator).", examples=[40])
    open_day: bool = Field(
        description="Today is a sending day of the channel; with quota 0 on an open day the channel is alerted.",
        examples=[True],
    )
    percent: int = Field(description="Draft quota as a percentage of the cap.", examples=[125])
    quota: int = Field(description="Automated first drafts allowed today: floor(cap × percent / 100).", examples=[50])
    used: int = Field(description="Automated first drafts created today.", examples=[50])
    remaining: int = Field(description="quota − used, never below 0.", examples=[0])


class DraftWaitingResponse(BaseModel):
    waiting: int = Field(description="Companies with a rule draft waiting for the daily draft quota.", examples=[120])
    quota: DraftQuotaStatus | None = Field(description="communicator's quota of today; null = no communicator channel.")
