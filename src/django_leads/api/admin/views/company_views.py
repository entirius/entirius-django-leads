# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Admin API v2 — companies: list, create, detail, patch, stage transition."""

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import transaction
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from django_leads.api.admin.views._base import ERROR_RESPONSES, PAGE_PARAMETERS, AdminView, Conflict, parse
from django_leads.api.admin.views._bulk import SELECTION_DESCRIPTION, run_bulk
from django_leads.api.admin.views.contact_views import contact_rows
from django_leads.api.admin.views.owner_views import owner_or_400
from django_leads.enums import LeadSource
from django_leads.models import Company, Stage
from django_leads.schemas.requests import (
    ATTRIBUTE_PARAM,
    OWNER_FILTER_DESCRIPTION,
    CompanyAttributeBulkRequest,
    CompanyContactModeBulkRequest,
    CompanyCreateRequest,
    CompanyListQuery,
    CompanySampleQuery,
    CompanyUpdateRequest,
    SelectionTokenQuery,
    TransitionRequest,
)
from django_leads.schemas.responses import (
    ActivityResponse,
    CompanyAttributeBulkResponse,
    CompanyContactModeBulkResponse,
    CompanyDetailResponse,
    CompanyListResponse,
    CompanyResponse,
    CompanySampleResponse,
    RuleDrawResponse,
)
from django_leads.services import (
    ab_service,
    attribute_service,
    bulk_service,
    company_service,
    contact_mode_service,
    customer_link_service,
    deal_service,
    lead_type_service,
    owner_service,
    stage_service,
)

_TAGS = ["Leads Companies"]
RECENT_ACTIVITIES = 20


@contextmanager
def unknown_lead_type_as_400() -> Iterator[None]:
    """Also a refused attribute value or filter: 400 on `attributes`."""
    try:
        yield
    except lead_type_service.UnknownLeadType as error:
        raise ValidationError({"lead_type": [str(error)]}) from None
    except attribute_service.InvalidAttribute as error:
        raise ValidationError({"attributes": [str(error)]}) from None


def attribute_filters(request: Request) -> dict[str, str]:
    params = request.query_params
    return {name.removeprefix(ATTRIBUTE_PARAM): params[name] for name in params if name.startswith(ATTRIBUTE_PARAM)}


def row(company: Company) -> CompanyResponse:
    return CompanyResponse.of(company, company_service.first_phone(company))


def detail(company: Company) -> dict:
    contacts = contact_rows(list(company.contacts.select_related("language")))
    activities = [ActivityResponse.model_validate(row) for row in company.activities.all()[:RECENT_ACTIVITIES]]
    body = CompanyDetailResponse(
        **CompanyResponse.of(company, company_service.first_phone(company)).model_dump(),
        contacts=contacts,
        activities=activities,
        deals=deal_service.counts(company),
        customer_name=customer_link_service.find_customer_name(company.customer_uid),
        rule_draws=[RuleDrawResponse.model_validate(draw) for draw in ab_service.draws_of(company)],
    )
    return body.model_dump(mode="json")


LIST_PARAMETERS = [
    OpenApiParameter("stage", str, description="Stage key."),
    OpenApiParameter("search", str, description="Substring of name or domain."),
    OpenApiParameter(
        "sort",
        str,
        description="name, domain, stage_entered_at, last_activity_at, score_points, owner__username; `-` prefix.",
    ),
    OpenApiParameter("lead_type", str, description="Lead type code of the channel, or UNKNOWN."),
    OpenApiParameter("do_not_contact", bool, description="do_not_contact flag."),
    OpenApiParameter("has_reply", bool, description="At least one reply activity (true) or none (false)."),
    OpenApiParameter("origin", str, description="Exact origin."),
    OpenApiParameter("segment", str, description="Score segment S1 … S4."),
    OpenApiParameter("owner", str, description=OWNER_FILTER_DESCRIPTION),
    OpenApiParameter("contact_mode", str, description="phone, ai or personal; comma-separated for any of several."),
    OpenApiParameter("has_phone", bool, description="At least one contact with a phone (true) or none (false)."),
    OpenApiParameter(
        "draft_waiting", bool, description="A rule draft waits for the daily draft quota (true) or none does (false)."
    ),
    OpenApiParameter(
        "retention_due",
        bool,
        description="Has contacts the next retention batch would anonymise (true) or none (false); "
        "activity on a company takes it off.",
    ),
    OpenApiParameter(
        "mine_first",
        bool,
        description="true = the caller's companies first, `sort` orders within each part (no effect without a user).",
    ),
    OpenApiParameter(
        "attr.<key>",
        str,
        description="Exact value of an active company attribute with show_in_list (select, bool or text).",
    ),
]


class CompanyListView(AdminView):
    access_area = "leads.companies"

    @extend_schema(
        tags=_TAGS,
        operation_id="leads_companies_list",
        summary="Companies of the channel",
        parameters=[
            *LIST_PARAMETERS,
            *PAGE_PARAMETERS,
            OpenApiParameter(
                "selection_token",
                bool,
                description="true = also `selection_token`, the fingerprint of every matching company (for a bulk "
                "action's `expected_token`).",
            ),
        ],
        responses={200: CompanyListResponse, **ERROR_RESPONSES},
    )
    def get(self, request: Request, channel_idx: str) -> Response:
        params = request.query_params.dict()
        query, token = parse(CompanyListQuery, params), parse(SelectionTokenQuery, params)
        with unknown_lead_type_as_400():
            companies = company_service.list_companies(
                self.channel(channel_idx),
                **query.model_dump(),
                attributes=attribute_filters(request),
                user_id=request.user.pk,
            )
        response = self.paginated(request, companies, row)
        if token.selection_token:
            response.data["selection_token"] = bulk_service.selection_token(companies)
        return response

    @extend_schema(
        tags=_TAGS,
        summary="Create a company by hand",
        description="The domain is stored registrable; an existing domain in the channel is a 409. Without "
        "`owner_id` the requesting user owns the company when they can own companies. `contact_mode` defaults to "
        "personal; ai starts the handover (the `contact_mode_ai` rules).",
        request=CompanyCreateRequest,
        responses={201: CompanyDetailResponse, **ERROR_RESPONSES, 409: None},
    )
    def post(self, request: Request, channel_idx: str) -> Response:
        body = parse(CompanyCreateRequest, request.data)
        named = "owner_id" in body.model_fields_set
        owner = owner_or_400(body.owner_id) if named else owner_service.default_owner(request.user)
        values = {**body.model_dump(mode="json", exclude={"owner_id", "contact_mode"}), "source": LeadSource.MANUAL}
        actor = request.user.username
        try:
            with unknown_lead_type_as_400(), transaction.atomic():
                company = company_service.create_company(self.channel(channel_idx), values, actor=actor)
                owner_service.set_owner(company, owner, actor=actor)
                contact_mode_service.set_mode(company, body.contact_mode, actor=actor)
        except company_service.CompanyExists as error:
            raise Conflict(str(error), code="domain_exists") from None
        except stage_service.NoStages as error:
            raise Conflict(str(error), code="no_stages") from None
        return Response(detail(company), status=201)


class CompanySampleView(AdminView):
    access_area = "leads.companies"

    @extend_schema(
        tags=_TAGS,
        operation_id="leads_companies_sample",
        summary="Companies drawn at random within the list filters",
        description="For the prompt workbench: `n` (1-5, default 3) companies at random among those the list "
        "filters select (the list's parameters; sort and paging are ignored). Fewer when fewer match.",
        parameters=[OpenApiParameter("n", int, description="How many, 1-5 (default 3)."), *LIST_PARAMETERS],
        responses={200: CompanySampleResponse, **ERROR_RESPONSES},
    )
    def get(self, request: Request, channel_idx: str) -> Response:
        query = parse(CompanySampleQuery, request.query_params.dict())
        filters = query.model_dump(exclude={"n"})
        with unknown_lead_type_as_400():
            companies = company_service.list_companies(
                self.channel(channel_idx), **filters, attributes=attribute_filters(request), user_id=request.user.pk
            )
        return Response({"results": company_service.sample(companies, query.n)})


class CompanyAttributeBulkView(AdminView):
    access_area = "leads.companies"

    @extend_schema(
        tags=_TAGS,
        summary="Set or clear one attribute of many companies",
        description="`key` must be an active company attribute and `value` is cleaned by its kind (null or blank "
        "clears the key; a required key cannot be cleared). `updated` counts the companies whose value changed."
        + SELECTION_DESCRIPTION,
        request=CompanyAttributeBulkRequest,
        responses={200: CompanyAttributeBulkResponse, **ERROR_RESPONSES, 409: None},
    )
    def post(self, request: Request, channel_idx: str) -> Response:
        body = parse(CompanyAttributeBulkRequest, request.data)
        channel = self.channel(channel_idx)

        def write(ids: list[int]) -> int:
            return company_service.set_attribute_many(channel, ids, body.key, body.value)

        with unknown_lead_type_as_400():
            result = run_bulk(request, channel, body, write)
        body_out = CompanyAttributeBulkResponse(updated=result.updated, skipped=result.skipped, failed=result.failed)
        return Response(body_out.model_dump(mode="json"))


class CompanyContactModeBulkView(AdminView):
    access_area = "leads.companies"

    @extend_schema(
        tags=_TAGS,
        summary="Set the contact mode of many companies",
        description="Each change is a timeline note with the effects of a single change (to ai: the handover; away "
        "from ai: sequences stopped, unsent automated drafts withdrawn). `updated` counts the companies whose mode "
        "changed." + SELECTION_DESCRIPTION,
        request=CompanyContactModeBulkRequest,
        responses={200: CompanyContactModeBulkResponse, **ERROR_RESPONSES, 409: None},
    )
    def post(self, request: Request, channel_idx: str) -> Response:
        body = parse(CompanyContactModeBulkRequest, request.data)
        channel = self.channel(channel_idx)
        actor = request.user.username

        def write(ids: list[int]) -> int:
            return contact_mode_service.set_many(channel, ids, body.contact_mode, actor=actor)

        result = run_bulk(request, channel, body, write)
        body_out = CompanyContactModeBulkResponse(updated=result.updated, skipped=result.skipped, failed=result.failed)
        return Response(body_out.model_dump(mode="json"))


class CompanyDetailView(AdminView):
    access_area = "leads.companies"

    def company(self, channel_idx: str, pk: int) -> Company:
        companies = Company.objects.filter(channel=self.channel(channel_idx)).select_related("stage", "owner")
        return self.get_in(companies, pk, "Company")

    @extend_schema(
        tags=_TAGS,
        summary="One company with contacts, its last 20 activities and deal counts",
        responses={200: CompanyDetailResponse, **ERROR_RESPONSES},
    )
    def get(self, request: Request, channel_idx: str, pk: int) -> Response:
        return Response(detail(self.company(channel_idx, pk)))

    @extend_schema(
        tags=_TAGS,
        summary="Update editable company fields",
        description="Stage, domain, hooks, score and customer link are not editable here; `attributes` is merged "
        "(null removes a key); `owner_id` sets the owner (null clears it). Turning do_not_contact on suppresses the company's domain in communicator; turning it off removes that suppression. `contact_mode` to ai "
        "starts the handover; away from ai stops the company's sequences and withdraws its unsent automated drafts.",
        request=CompanyUpdateRequest,
        responses={200: CompanyDetailResponse, **ERROR_RESPONSES},
    )
    def patch(self, request: Request, channel_idx: str, pk: int) -> Response:
        updates = parse(CompanyUpdateRequest, request.data).model_dump(mode="json", exclude_unset=True)
        updates = {field: "" if value is None and field == "website" else value for field, value in updates.items()}
        owner_given, owner_id = "owner_id" in updates, updates.pop("owner_id", None)
        if None in updates.values():  # `attributes: null` included — remove keys inside the patch instead
            raise ValidationError({"detail": ["null is only allowed for website and owner_id"]})
        do_not_contact = updates.pop("do_not_contact", None)
        contact_mode = updates.pop("contact_mode", None)
        actor = request.user.username
        owner = owner_or_400(owner_id)
        with unknown_lead_type_as_400(), transaction.atomic():
            company = company_service.update_company(self.company(channel_idx, pk), updates)
            if owner_given:
                owner_service.set_owner(company, owner, actor=actor)
            if do_not_contact is not None:
                company_service.set_do_not_contact(company, do_not_contact, actor=actor)
            if contact_mode is not None:
                contact_mode_service.set_mode(company, contact_mode, actor=actor)
        return Response(detail(company))


class CompanyTransitionView(AdminView):
    access_area = "leads.companies"

    @extend_schema(
        tags=_TAGS,
        summary="Move a company to another stage",
        request=TransitionRequest,
        responses={200: CompanyDetailResponse, **ERROR_RESPONSES},
    )
    def post(self, request: Request, channel_idx: str, pk: int) -> Response:
        body = parse(TransitionRequest, request.data)
        channel = self.channel(channel_idx)
        company = self.get_in(Company.objects.filter(channel=channel).select_related("stage", "owner"), pk, "Company")
        stage = Stage.objects.filter(channel=channel, key=body.stage_key).first()
        if stage is None:
            raise NotFound("Stage not found.")
        company = stage_service.transition_stage(company, stage, actor=request.user.username)
        return Response(detail(company))
