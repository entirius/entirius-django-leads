# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Request schemas of the leads admin API v2."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django_agreements.enums import LegalBasis
from django_communicator.schemas.requests import UnsavedVersionRequest
from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    HttpUrl,
    ValidationInfo,
    field_validator,
    model_validator,
)

from django_leads.enums import (
    UNKNOWN_LEAD_TYPE,
    AttributeEntity,
    AttributeKind,
    ConditionOp,
    ContactMode,
    ContactStrategy,
    DealStageKind,
    RecurringPeriod,
    RuleAction,
    RuleTrigger,
    ScoreSegment,
    StageKind,
)
from django_leads.services.ab_service import MAX_ARMS
from django_leads.services.bulk_service import BY_FILTER_LIMIT, CHUNK_SIZE
from django_leads.services.company_service import SAMPLE_MAX, SORT_FIELDS
from django_leads.services.deal_service import SORT_FIELDS as DEAL_SORT_FIELDS
from django_leads.utils.domains import registrable_domain

# Format only — whether a code is an active lead type of the channel is the service's call (`lead_type_service`).
LEAD_TYPE_PATTERN = r"^[A-Z0-9_]+$"
ATTRIBUTE_KEY_PATTERN = r"^[a-z][a-z0-9_]*$"
OWNER_FILTER_PATTERN = r"^(me|none|[0-9]{1,9})?$"
# The default user model's primary key is a 32-bit integer.
USER_ID_MAX = 2_147_483_647
OWNER_FILTER_DESCRIPTION = "me = the caller's companies, none = without an owner, a user id; blank = any."
ATTRIBUTES_DESCRIPTION = (
    "Custom attribute values by key (active definitions of the channel); on update a partial patch, null removes a key."
)
CONTACT_MODE_DESCRIPTION = "Who works the company: phone, ai (automation acts only on these) or personal."
TRIGGER_DESCRIPTION = "stage_entered, intel_ready or contact_mode_ai (the handover: the contact mode became ai)."
# Query parameters `attr.<key>` of the company list are its attribute filters.
ATTRIBUTE_PARAM = "attr."
# The list's paging keys, accepted and ignored in a bulk filter (the CMS sends the list's query as it is).
FILTER_IGNORED_KEYS = frozenset({"page", "page_size", "selection_token"})


def comma_list(value: object) -> object:
    """A query parameter `a,b` as a list; blank parts are dropped."""
    return [part for part in value.split(",") if part] if isinstance(value, str) else value


class CompanyListQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    stage: str = Field(default="", max_length=64, description="Stage key filter.", examples=["new"])
    search: str = Field(default="", max_length=253, description="Substring of name or domain.", examples=["shop"])
    sort: str = Field(
        default="name",
        description="name, domain, stage_entered_at, last_activity_at, score_points or owner__username; `-` for "
        "descending.",
    )
    lead_type: str = Field(
        default="",
        max_length=32,
        pattern=r"^[A-Z0-9_]*$",
        description="Lead type code filter (an active lead type of the channel, or UNKNOWN); blank = any.",
        examples=["RETAILER"],
    )
    do_not_contact: bool | None = Field(default=None, description="do_not_contact flag filter.")
    has_reply: bool | None = Field(default=None, description="At least one reply activity (true) or none (false).")
    origin: str = Field(default="", max_length=64, description="Exact origin filter; blank = any.", examples=["fair"])
    segment: ScoreSegment | None = Field(default=None, description="Score segment filter (S1 best … S4).")
    owner: str = Field(default="", pattern=OWNER_FILTER_PATTERN, description=OWNER_FILTER_DESCRIPTION, examples=["me"])
    mine_first: bool = Field(
        default=False, description="The caller's own companies first, then the rest; `sort` orders within each part."
    )
    contact_mode: Annotated[list[ContactMode], BeforeValidator(comma_list)] = Field(
        default_factory=list, description="Contact modes, comma-separated (any of them); blank = any.", examples=["ai"]
    )
    has_phone: bool | None = Field(default=None, description="At least one contact with a phone (true) or none.")
    draft_waiting: bool | None = Field(
        default=None, description="A rule draft waits for the daily draft quota (true) or none does (false)."
    )
    retention_due: bool | None = Field(
        default=None,
        description="Has contacts the next retention batch would anonymise (true) or none (false), as the data stands.",
    )

    @field_validator("sort")
    @classmethod
    def sort_in_allowlist(cls, value: str) -> str:
        if value.lstrip("-") not in SORT_FIELDS:
            raise ValueError(f"sort must be one of {sorted(SORT_FIELDS)} (optionally prefixed with -)")
        return value


class CompanyCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: str = Field(min_length=1, max_length=253, description="Domain or URL; stored registrable.")
    name: str = Field(default="", max_length=255, description="Company name; the domain when empty.")
    website: HttpUrl | None = Field(default=None, description="Website URL.")
    lead_type: str = Field(
        default=UNKNOWN_LEAD_TYPE, max_length=32, pattern=LEAD_TYPE_PATTERN, description="Lead type code."
    )
    industry: str = Field(default="", max_length=128, description="Industry.")
    attributes: dict[str, Any] = Field(default_factory=dict, description=ATTRIBUTES_DESCRIPTION)
    owner_id: int | None = Field(
        ge=1,
        le=USER_ID_MAX,
        default=None,
        description="Owner (an assignable user); absent = the requesting user, null = no owner.",
    )
    contact_mode: ContactMode = Field(default=ContactMode.PERSONAL, description=CONTACT_MODE_DESCRIPTION)

    @field_validator("domain")
    @classmethod
    def domain_is_registrable(cls, value: str) -> str:
        return registrable_domain(value)


class CompanyUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=255, description="Company name.")
    website: HttpUrl | None = Field(default=None, description="Website URL.")
    lead_type: str | None = Field(default=None, max_length=32, pattern=LEAD_TYPE_PATTERN, description="Lead type code.")
    industry: str | None = Field(default=None, max_length=128, description="Industry.")
    description: str | None = Field(default=None, description="Free-text description.")
    do_not_contact: bool | None = Field(default=None, description="Never contact this company.")
    external_ref: str | None = Field(default=None, max_length=128, description="Reference in an external system.")
    origin: str | None = Field(default=None, max_length=64, description="Where the lead came from.")
    attributes: dict[str, Any] | None = Field(default=None, description=ATTRIBUTES_DESCRIPTION)
    owner_id: int | None = Field(
        ge=1, le=USER_ID_MAX, default=None, description="Owner (an assignable user); null clears the owner."
    )
    contact_mode: ContactMode | None = Field(
        default=None, description=f"{CONTACT_MODE_DESCRIPTION} To ai = the handover; away from ai stops automation."
    )


class TransitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage_key: str = Field(min_length=1, max_length=64, description="Target stage key.", examples=["contacted"])


class ContactListQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    company: int | None = Field(default=None, description="Company id filter.", examples=[101])


CONSENT_REF_DESCRIPTION = "Where consent was given (document, call, form); required when legal_basis is consent."


def require_consent_ref(request: BaseModel) -> BaseModel:
    """`consent` from an operator always says where it was given."""
    if request.legal_basis == LegalBasis.CONSENT and not (request.consent_ref or "").strip():
        raise ValueError("consent_ref is required when legal_basis is consent")
    return request


class ContactCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_id: int = Field(description="Company of the contact.", examples=[101])
    email: EmailStr | None = Field(default=None, description="Email; immutable once set.")
    first_name: str = Field(default="", max_length=128, description="First name.")
    last_name: str = Field(default="", max_length=128, description="Last name.")
    job_title: str = Field(default="", max_length=128, description="Job title.")
    phone: str = Field(default="", max_length=32, description="Phone.")
    language: str | None = Field(default=None, min_length=2, max_length=2, description="ISO 639-1 code.")
    is_primary: bool = Field(default=False, description="Primary contact of the company.")
    legal_basis: LegalBasis | None = Field(default=None, description="GDPR legal basis.")
    consent_ref: str | None = Field(default=None, max_length=255, description=CONSENT_REF_DESCRIPTION)
    attributes: dict[str, Any] | None = Field(default=None, description=ATTRIBUTES_DESCRIPTION)

    _consent_needs_ref = model_validator(mode="after")(require_consent_ref)


class ContactUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr | None = Field(default=None, description="Email; only while the contact has none.")
    first_name: str | None = Field(default=None, max_length=128, description="First name.")
    last_name: str | None = Field(default=None, max_length=128, description="Last name.")
    job_title: str | None = Field(default=None, max_length=128, description="Job title.")
    phone: str | None = Field(default=None, max_length=32, description="Phone.")
    language: str | None = Field(default=None, min_length=2, max_length=2, description="ISO 639-1 code.")
    is_primary: bool | None = Field(default=None, description="Primary contact of the company.")
    legal_basis: LegalBasis | None = Field(default=None, description="GDPR legal basis.")
    consent_ref: str | None = Field(default=None, max_length=255, description=CONSENT_REF_DESCRIPTION)
    attributes: dict[str, Any] | None = Field(default=None, description=ATTRIBUTES_DESCRIPTION)

    _consent_needs_ref = model_validator(mode="after")(require_consent_ref)


class StageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=64, pattern=r"^[-a-zA-Z0-9_]+$", description="Slug.", examples=["new"])
    label: str = Field(min_length=1, max_length=128, description="Label.", examples=["New"])
    order: int = Field(default=0, ge=0, le=32767, description="Position in the pipeline.")
    kind: StageKind = Field(default=StageKind.OPEN, description="open, won, lost or unresponsive.")
    is_terminal: bool = Field(default=False, description="No further stages after this one.")


class StageUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[-a-zA-Z0-9_]+$", description="Slug.")
    label: str | None = Field(default=None, min_length=1, max_length=128, description="Label.")
    order: int | None = Field(default=None, ge=0, le=32767, description="Position in the pipeline.")
    kind: StageKind | None = Field(default=None, description="open, won, lost or unresponsive.")
    is_terminal: bool | None = Field(default=None, description="No further stages after this one.")


class StageEventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_stage_key: str | None = Field(
        min_length=1, max_length=64, description="Stage the event moves to; null keeps the stage.", examples=["replied"]
    )
    forward_only: bool = Field(default=True, description="Move only to a stage of a higher order.")


class LeadTypeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(
        min_length=1, max_length=32, pattern=LEAD_TYPE_PATTERN, description="Upper-case code.", examples=["RETAILER"]
    )
    label: str = Field(min_length=1, max_length=128, description="Label.", examples=["Retailer"])
    order: int = Field(default=0, ge=0, le=32767, description="Display order.")
    is_active: bool = Field(default=True, description="Offered, filtered on and guessed.")


class LeadTypeUpdateRequest(BaseModel):
    """The code is fixed after create — companies and communicator templates hold it."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, min_length=1, max_length=128, description="Label.")
    order: int | None = Field(default=None, ge=0, le=32767, description="Display order.")
    is_active: bool | None = Field(default=None, description="Offered, filtered on and guessed.")


def date_to_not_before_from(value: date | None, info: ValidationInfo) -> date | None:
    """Field validator of `date_to`: a range runs forward; one day (`date_from == date_to`) is valid."""
    date_from = info.data.get("date_from")
    if value is not None and date_from is not None and value < date_from:
        raise ValueError("date_to must not be before date_from")
    return value


class ActivityListQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    company: int | None = Field(default=None, description="Company id filter.", examples=[101])
    actor: str = Field(
        default="",
        max_length=128,
        description="A person of `activities/actors/`; `import:` = every import batch.",
        examples=["anna"],
    )
    kind: str = Field(
        default="",
        max_length=512,
        pattern=r"^[a-z_,]*$",
        description="Activity kinds, comma-separated; blank = every kind.",
        examples=["task,deal"],
    )
    date_from: date | None = Field(default=None, description="First day, included (server time zone).")
    date_to: date | None = Field(default=None, description="Last day, included (server time zone).")

    _range_runs_forward = field_validator("date_to")(date_to_not_before_from)

    @property
    def kinds(self) -> list[str]:
        return [kind for kind in self.kind.split(",") if kind]


class AttributeOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(min_length=1, max_length=64, description="Stored value.", examples=["micro"])
    label: str = Field(min_length=1, max_length=128, description="Label.", examples=["Micro (1-9)"])


class AttributeDefinitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity: AttributeEntity = Field(description="company, contact or deal.", examples=["company"])
    key: str = Field(min_length=1, max_length=48, pattern=ATTRIBUTE_KEY_PATTERN, description="Slug.", examples=["size"])
    label: str = Field(min_length=1, max_length=128, description="Label.", examples=["Company size"])
    kind: AttributeKind = Field(description="text, number, bool, date, select, multiselect or url.")
    options: list[AttributeOption] = Field(default_factory=list, description="Choices; required for the select kinds.")
    required: bool = Field(default=False, description="A value is required on create and may not be removed.")
    order: int = Field(default=0, ge=0, le=32767, description="Display order.")
    show_in_list: bool = Field(default=False, description="Shown and filterable in the company list.")
    is_active: bool = Field(default=True, description="Accepted in values, conditions, imports and templates.")


class AttributeDefinitionUpdateRequest(BaseModel):
    """Entity and key are fixed after create; the kind only while no value is stored."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, min_length=1, max_length=128, description="Label.")
    kind: AttributeKind | None = Field(default=None, description="Refused (409) once a value is stored.")
    options: list[AttributeOption] | None = Field(default=None, description="Choices of the select kinds.")
    required: bool | None = Field(default=None, description="Required on create and on a patch touching the key.")
    order: int | None = Field(default=None, ge=0, le=32767, description="Display order.")
    show_in_list: bool | None = Field(default=None, description="Shown and filterable in the company list.")
    is_active: bool | None = Field(default=None, description="Accepted in values, conditions, imports and templates.")


class FieldListQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    entity: Literal["company", "deal"] = Field(
        default="company", description="company = facts of rules and scoring; deal = the active deal attributes."
    )


class AttributeListQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    entity: AttributeEntity | None = Field(default=None, description="Only definitions of this entity.")


class Condition(BaseModel):
    """Shape only — whether the field exists and takes the op is the service's call (`condition_service`)."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1, max_length=64, description="A fact name from `fields/`.", examples=["attr.size"])
    op: ConditionOp = Field(description="eq, ne, in, contains, gte, lte or empty.", examples=["eq"])
    value: Any = Field(default=None, description="Compared value; a list for in, a bool for empty (default true).")


class ScoringRule(Condition):
    points: int = Field(ge=-1000, le=1000, description="Added when the condition holds.", examples=[30])
    label: str = Field(default="", max_length=128, description="Reason shown in the timeline.", examples=["Retailer"])


class Disqualifier(Condition):
    label: str = Field(default="", max_length=128, description="Reason shown in the timeline.", examples=["Too small"])


class Thresholds(BaseModel):
    model_config = ConfigDict(extra="forbid")

    S: int = Field(description="Points from which a company is S3.", examples=[20])
    M: int = Field(description="Points from which a company is S2.", examples=[40])
    L: int = Field(description="Points from which a company is S1.", examples=[70])


class ScoringProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(
        default="leads.scoring", min_length=1, max_length=64, pattern=r"^[-a-zA-Z0-9_.]+$", description="Profile key."
    )
    thresholds: Thresholds = Field(description="S <= M <= L.")
    rules: list[ScoringRule] = Field(default_factory=list, description="Points per matching condition.")
    disqualifiers: list[Disqualifier] = Field(default_factory=list, description="A match forces S4.")
    is_active: bool = Field(default=True, description="The first active profile by key is used.")


class ScoringProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[-a-zA-Z0-9_.]+$")
    thresholds: Thresholds | None = Field(default=None, description="S <= M <= L.")
    rules: list[ScoringRule] | None = Field(default=None, description="Points per matching condition.")
    disqualifiers: list[Disqualifier] | None = Field(default=None, description="A match forces S4.")
    is_active: bool | None = Field(default=None, description="The first active profile by key is used.")


class RuleArm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template_key: str = Field(min_length=1, max_length=128, description="Communicator template of the channel.")
    weight: int = Field(ge=1, le=1000, description="Relative weight of the draw.", examples=[50])


def unique_arms(arms: list[RuleArm] | None) -> list[RuleArm] | None:
    """Field validator of `arms`: one arm per template."""
    keys = [arm.template_key for arm in arms or []]
    if len(set(keys)) != len(keys):
        raise ValueError("each template may appear in one arm only")
    return arms


ARMS_DESCRIPTION = (
    f"A/B of a communicate rule: 1-{MAX_ARMS} templates with weights, drawn once per company. Given, it replaces "
    "the arms and template_key becomes the first arm's; omitted, template_key alone is the one arm."
)


class RuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trigger: RuleTrigger = Field(description=TRIGGER_DESCRIPTION, examples=["stage_entered"])
    stage_id: int | None = Field(default=None, description="Stage; required for stage_entered.", examples=[102])
    action: RuleAction = Field(default=RuleAction.COMMUNICATE, description="request_audit, communicate or score.")
    template_key: str = Field(default="", max_length=128, description="Communicator template; for communicate.")
    contact_strategy: ContactStrategy = Field(default=ContactStrategy.PRIMARY, description="primary or ai_pick.")
    require_hooks: bool = Field(default=True, description="Skip companies without hooks.")
    require_email: bool = Field(default=True, description="Skip companies without a contact email.")
    cooldown_hours: int = Field(default=24, ge=0, le=8760, description="No re-run for the company within.")
    is_active: bool = Field(default=True, description="Evaluated at all.")
    order: int = Field(default=0, ge=0, le=32767, description="Evaluation order.")
    conditions: list[Condition] = Field(default_factory=list, description="All must hold, else the run is skipped.")
    arms: list[RuleArm] | None = Field(default=None, min_length=1, max_length=MAX_ARMS, description=ARMS_DESCRIPTION)

    _one_arm_per_template = field_validator("arms")(unique_arms)


class RuleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trigger: RuleTrigger | None = Field(default=None, description=TRIGGER_DESCRIPTION)
    stage_id: int | None = Field(default=None, description="Stage; null clears it.", examples=[102])
    action: RuleAction | None = Field(default=None, description="request_audit, communicate or score.")
    template_key: str | None = Field(default=None, max_length=128, description="Communicator template.")
    contact_strategy: ContactStrategy | None = Field(default=None, description="primary or ai_pick.")
    require_hooks: bool | None = Field(default=None, description="Skip companies without hooks.")
    require_email: bool | None = Field(default=None, description="Skip companies without a contact email.")
    cooldown_hours: int | None = Field(default=None, ge=0, le=8760, description="No re-run within.")
    is_active: bool | None = Field(default=None, description="Evaluated at all.")
    order: int | None = Field(default=None, ge=0, le=32767, description="Evaluation order.")
    conditions: list[Condition] | None = Field(default=None, description="All must hold, else the run is skipped.")
    arms: list[RuleArm] | None = Field(default=None, min_length=1, max_length=MAX_ARMS, description=ARMS_DESCRIPTION)

    _one_arm_per_template = field_validator("arms")(unique_arms)


class RuleResultsQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    date_from: date | None = Field(default=None, description="First day (inclusive, server time zone).")
    date_to: date | None = Field(default=None, description="Last day (inclusive, server time zone).")

    _range_runs_forward = field_validator("date_to")(date_to_not_before_from)


class RuleRunListQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    company: int | None = Field(default=None, description="Company id filter.", examples=[102])


class ProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=64, pattern=r"^[-a-zA-Z0-9_.]+$", description="Profile key.")
    prompt_text: str = Field(min_length=1, description="Prompt with placeholders.")
    json_schema: dict = Field(default_factory=dict, description="Output JSON schema.")
    model: str = Field(min_length=1, max_length=128, description="Toolbox model.", examples=["fake-chat"])


class ProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[-a-zA-Z0-9_.]+$")
    prompt_text: str | None = Field(default=None, min_length=1, description="Prompt with placeholders.")
    json_schema: dict | None = Field(default=None, description="Output JSON schema.")
    model: str | None = Field(default=None, min_length=1, max_length=128, description="Toolbox model.")


FILLS_DESCRIPTION = (
    "Keys of active company attributes the analysis may fill from its `attributes` answer (a person's value is "
    "never overwritten)."
)


class AnalysisProfileRequest(ProfileRequest):
    is_active: bool = Field(default=True, description="Used by the analysis.")
    fills_attributes: list[Annotated[str, Field(pattern=ATTRIBUTE_KEY_PATTERN, max_length=48)]] = Field(
        default_factory=list, max_length=50, description=FILLS_DESCRIPTION, examples=[["shop_speed"]]
    )


class AnalysisProfileUpdateRequest(ProfileUpdateRequest):
    is_active: bool | None = Field(default=None, description="Used by the analysis.")
    fills_attributes: list[Annotated[str, Field(pattern=ATTRIBUTE_KEY_PATTERN, max_length=48)]] | None = Field(
        default=None, max_length=50, description=FILLS_DESCRIPTION
    )


class UploadOptions(BaseModel):
    """Multipart fields next to `file`."""

    model_config = ConfigDict(extra="ignore")

    run_rules: bool = Field(default=False, description="Created companies enter their first stage with its rules.")
    owner_id: int | None = Field(
        ge=1,
        le=USER_ID_MAX,
        default=None,
        description="Owner of created companies and of matched ones without an owner; absent = none.",
    )
    mapping: str | None = Field(
        default=None,
        description='JSON object {"<file column>": "<field key>" | "ignore"} (columns left out are ignored); '
        "absent = the exact-name import.",
    )
    contact_mode: ContactMode = Field(
        default=ContactMode.PERSONAL,
        description="Contact mode of created companies; matched companies keep theirs.",
    )


class AssignableUserQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    search: str = Field(default="", max_length=150, description="Substring of username or name.", examples=["anna"])


def query_value(value: object) -> str:
    """A JSON value of an attribute filter as the query string would carry it."""
    return str(value).lower() if isinstance(value, bool) else str(value)


class CompanyFilter(CompanyListQuery):
    """The company list's filter parameters as one object — query-string values or JSON types; `attr.<key>` keys are
    the attribute filters, null values and the paging keys are ignored, any other unknown key is a 400 (a typo must
    never widen a bulk action). Sort and `mine_first` are accepted and do not matter."""

    model_config = ConfigDict(extra="forbid")

    attributes: dict[str, str] = Field(
        default_factory=dict,
        description="Attribute filters by key; filled from the `attr.<key>` keys of the object.",
        examples=[{"shop_engine": "magento"}],
    )

    @model_validator(mode="before")
    @classmethod
    def split_attribute_keys(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        given = {key: value for key, value in data.items() if value is not None and key not in FILTER_IGNORED_KEYS}
        attributes = {
            key.removeprefix(ATTRIBUTE_PARAM): query_value(value)
            for key, value in given.items()
            if key.startswith(ATTRIBUTE_PARAM)
        }
        rest = {key: value for key, value in given.items() if not key.startswith(ATTRIBUTE_PARAM)}
        return {**rest, "attributes": attributes} if attributes else rest


class CompanySelection(BaseModel):
    """The companies of a bulk action: `company_ids`, or `filter` with `expected_count` (the count the list showed;
    another count now is a 409 and nothing changes)."""

    model_config = ConfigDict(extra="forbid")

    company_ids: list[int] | None = Field(
        default=None,
        min_length=1,
        max_length=CHUNK_SIZE,
        description="Companies of the channel, at most 200; or `filter`.",
        examples=[[1]],
    )
    filter: CompanyFilter | None = Field(
        default=None,
        description=f"The company list's filter parameters (`GET companies/`); at most {BY_FILTER_LIMIT} companies.",
        examples=[{"owner": "none", "contact_mode": "phone", "attr.shop_engine": "magento"}],
    )
    expected_count: int | None = Field(
        default=None,
        ge=0,
        le=BY_FILTER_LIMIT,
        description="With `filter`: the number of companies the list showed (its `count`).",
        examples=[340],
    )
    expected_token: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{32}$",
        description="Optional, with `filter`: the list's `selection_token`; other companies now is a 409.",
        examples=["9f86d081884c7d659a2feaa0c55ad015"],
    )

    @model_validator(mode="after")
    def one_selection(self) -> "CompanySelection":
        if (self.company_ids is None) == (self.filter is None):
            raise ValueError("give company_ids or filter")
        if (self.filter is None) != (self.expected_count is None):
            raise ValueError("expected_count goes with filter, and only with it")
        if self.expected_token is not None and self.filter is None:
            raise ValueError("expected_token goes with filter, and only with it")
        return self


class SelectionTokenQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    selection_token: bool = Field(default=False, description="Also return the selection's fingerprint.")


class OwnerAssignRequest(CompanySelection):
    owner_id: int | None = Field(
        ge=1, le=USER_ID_MAX, description="Owner (an assignable user); null clears the owner.", examples=[7]
    )


class CompanyAttributeBulkRequest(CompanySelection):
    key: str = Field(
        max_length=64, pattern=ATTRIBUTE_KEY_PATTERN, description="Active company attribute.", examples=["sender_brand"]
    )
    value: Any = Field(
        description="Value cleaned by the attribute's kind; null or blank clears the key.", examples=["acme"]
    )


class CompanyContactModeBulkRequest(CompanySelection):
    contact_mode: ContactMode = Field(description=CONTACT_MODE_DESCRIPTION, examples=["ai"])


class FunnelQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    origin: str = Field(default="", max_length=64, description="Only companies of this origin; blank = all.")
    date_from: date | None = Field(default=None, description="First day (inclusive).", examples=["2026-11-01"])
    date_to: date | None = Field(default=None, description="Last day (inclusive).", examples=["2026-11-30"])

    _range_runs_forward = field_validator("date_to")(date_to_not_before_from)


class TeamActivityQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    date_from: date = Field(description="First day (inclusive, channel timezone).", examples=["2026-12-01"])
    date_to: date = Field(description="Last day (inclusive); at most 92 days from date_from.", examples=["2026-12-07"])

    _range_runs_forward = field_validator("date_to")(date_to_not_before_from)


class CommunicateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template_key: str = Field(
        min_length=1, max_length=128, description="Communicator template.", examples=["lead.cold.b2b"]
    )
    contact_id: int = Field(description="Contact of the company.", examples=[102])


class DraftPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template_id: int | None = Field(
        default=None, ge=1, description="The template being edited (one language and audience variant).", examples=[7]
    )
    template_key: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Or a template key, resolved like a real draft (the contact's language, the company's lead type).",
        examples=["lead.cold.b2b"],
    )
    contact_id: int | None = Field(
        default=None, ge=1, description="Contact of the company with an e-mail; omitted: the one a draft would get."
    )
    version: UnsavedVersionRequest | None = Field(
        default=None, description="Unsaved content to draft on (subject, body, json_schema, model); nothing is saved."
    )

    @model_validator(mode="after")
    def one_template(self) -> "DraftPreviewRequest":
        if (self.template_id is None) == (self.template_key is None):
            raise ValueError("give template_id or template_key")
        return self


class CompanySampleQuery(CompanyListQuery):
    n: int = Field(default=3, ge=1, le=SAMPLE_MAX, description=f"How many companies, 1-{SAMPLE_MAX}.")


class DevEvaluateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_id: int = Field(description="Company id.", examples=[102])
    trigger: RuleTrigger = Field(description=TRIGGER_DESCRIPTION)
    stage_key: str | None = Field(default=None, max_length=64, description="Stage; default the company's stage.")


class DevAnonymiseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of: AwareDatetime | None = Field(
        default=None, description="Clock of the retention run; now when omitted.", examples=["2026-09-15T06:00:00Z"]
    )


class ComposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contact_id: int = Field(description="Contact of the company.", examples=[102])
    subject: str = Field(min_length=1, max_length=255, description="Subject.", examples=["Our call on Tuesday"])
    body: str = Field(
        min_length=1, description="Plain-text body; the legal footer is added.", examples=["Hello Ola, …"]
    )
    reply_id: int | None = Field(
        default=None, description="A reply of a thread of this company the message answers.", examples=[31]
    )

    @field_validator("subject", "body")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


def _decimal_string(value: object) -> object:
    """Amounts travel as decimal strings ("12000.00"); a JSON number would pass through a float."""
    if value is not None and not isinstance(value, str):
        raise ValueError('must be a decimal string, e.g. "12000.00"')
    return value


Money = Annotated[Decimal, BeforeValidator(_decimal_string), Field(max_digits=14, decimal_places=2)]
CURRENCY_PATTERN = r"^[A-Z]{3}$"
DEAL_STAGE_KEY_PATTERN = r"^[-a-zA-Z0-9_]+$"
MONEY_DESCRIPTION = "Decimal string with at most 2 decimals; null = none. Needs a currency."


class DealStageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(
        min_length=1, max_length=64, pattern=DEAL_STAGE_KEY_PATTERN, description="Slug.", examples=["offer"]
    )
    label: str = Field(min_length=1, max_length=128, description="Label.", examples=["Offer sent"])
    order: int = Field(default=0, ge=0, le=32767, description="Position in the pipeline.")
    kind: DealStageKind = Field(default=DealStageKind.OPEN, description="open, won or lost.")


class DealStageUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=DEAL_STAGE_KEY_PATTERN, description="Slug."
    )
    label: str | None = Field(default=None, min_length=1, max_length=128, description="Label.")
    order: int | None = Field(default=None, ge=0, le=32767, description="Position in the pipeline.")
    kind: DealStageKind | None = Field(
        default=None, description="open, won or lost; fixed while the stage holds deals."
    )


class DealListQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    stage: str = Field(default="", max_length=64, description="Deal stage key.", examples=["offer"])
    kind: DealStageKind | None = Field(default=None, description="open, won or lost.")
    owner: str = Field(default="", pattern=OWNER_FILTER_PATTERN, description=OWNER_FILTER_DESCRIPTION, examples=["me"])
    company: int | None = Field(default=None, ge=1, description="Company id.")
    search: str = Field(
        default="", max_length=255, description="Substring of the title or the company's name or domain."
    )
    close_from: date | None = Field(default=None, description="Expected close date on or after.")
    close_to: date | None = Field(default=None, description="Expected close date on or before.")
    archived: bool = Field(default=False, description="true = only archived deals; false = only the others.")
    sort: str = Field(
        default="-created",
        description="expected_close_date, stage_entered_at, value_one_off, value_recurring or created; `-` for "
        "descending; empty values last.",
    )

    @field_validator("sort")
    @classmethod
    def sort_in_allowlist(cls, value: str) -> str:
        if value.lstrip("-") not in DEAL_SORT_FIELDS:
            raise ValueError(f"sort must be one of {sorted(DEAL_SORT_FIELDS)} (optionally prefixed with -)")
        return value


class DealBoardQuery(BaseModel):
    model_config = ConfigDict(extra="ignore")

    owner: str = Field(default="", pattern=OWNER_FILTER_PATTERN, description=OWNER_FILTER_DESCRIPTION, examples=["me"])


class DealCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_id: int = Field(ge=1, description="The company of the channel the deal is on.", examples=[100])
    title: str = Field(
        min_length=1, max_length=255, description="What is sold; no personal data.", examples=["Shop audit"]
    )
    contact_id: int | None = Field(default=None, ge=1, description="A contact of the company.")
    owner_id: int | None = Field(
        ge=1,
        le=USER_ID_MAX,
        default=None,
        description="Owner (an assignable user); absent = the company's owner, else the requesting user; null = none.",
    )
    value_one_off: Money | None = Field(default=None, description=MONEY_DESCRIPTION, examples=["12000.00"])
    value_recurring: Money | None = Field(default=None, description=MONEY_DESCRIPTION, examples=["500.00"])
    recurring_period: RecurringPeriod = Field(default=RecurringPeriod.MONTH, description="month or year.")
    currency: str | None = Field(
        default=None, pattern=CURRENCY_PATTERN, description="ISO 4217; absent = the channel default.", examples=["PLN"]
    )
    expected_close_date: date | None = Field(default=None, description="Expected close date.")
    attributes: dict[str, Any] = Field(default_factory=dict, description=ATTRIBUTES_DESCRIPTION)


class DealUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=255, description="What is sold; no personal data.")
    contact_id: int | None = Field(default=None, ge=1, description="A contact of the company; null clears it.")
    owner_id: int | None = Field(
        ge=1, le=USER_ID_MAX, default=None, description="Owner (an assignable user); null clears the owner."
    )
    value_one_off: Money | None = Field(default=None, description=MONEY_DESCRIPTION, examples=["12000.00"])
    value_recurring: Money | None = Field(default=None, description=MONEY_DESCRIPTION, examples=["500.00"])
    recurring_period: RecurringPeriod | None = Field(default=None, description="month or year.")
    currency: str | None = Field(default=None, pattern=CURRENCY_PATTERN, description="ISO 4217; null clears it.")
    expected_close_date: date | None = Field(default=None, description="Expected close date; null clears it.")
    attributes: dict[str, Any] | None = Field(default=None, description=ATTRIBUTES_DESCRIPTION)


class DealTransitionRequest(BaseModel):
    """Name the target stage by `stage_key`, or by `kind` = its first stage of that kind."""

    model_config = ConfigDict(extra="forbid")

    stage_key: str | None = Field(default=None, min_length=1, max_length=64, description="Target deal stage key.")
    kind: DealStageKind | None = Field(default=None, description="open, won or lost: the first stage of the kind.")
    lost_reason: str = Field(default="", max_length=255, description="Required for a lost stage; no personal data.")

    @model_validator(mode="after")
    def one_target(self) -> "DealTransitionRequest":
        if (self.stage_key is None) == (self.kind is None):
            raise ValueError("give exactly one of stage_key or kind")
        return self


class ResumeDays(BaseModel):
    model_config = ConfigDict(extra="forbid")

    not_now: int | None = Field(
        default=None, ge=1, le=365, description='Days until "Come back" after not now; null = 30.', examples=[30]
    )
    out_of_office: int | None = Field(
        default=None, ge=1, le=365, description="Days until \"Try again\" after an absence without a return date; "
        "null = 7.", examples=[7],
    )  # fmt: skip


class ChannelSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_currency: str | None = Field(
        default=None, pattern=CURRENCY_PATTERN, description="ISO 4217 of new deals; null clears it.", examples=["PLN"]
    )
    resume_days: ResumeDays | None = Field(
        default=None,
        description="Replaces the channel's values; a key left out or null uses the default, null resets all.",
    )


class GdprRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=254, description="Address of the data subject.", examples=["jan@example-shop-2.test"])

    @field_validator("email")
    @classmethod
    def email_is_valid(cls, value: str) -> str:
        """Django's validator: reserved test domains (`.test`) stay accepted, unlike `EmailStr`."""
        try:
            validate_email(value.strip())
        except DjangoValidationError:
            raise ValueError("not a valid email address") from None
        return value.strip()
