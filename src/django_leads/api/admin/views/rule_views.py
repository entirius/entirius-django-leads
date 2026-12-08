# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Admin API v2 — stage rules (CRUD, A/B arms), their results per arm and their runs (read-only)."""

from django.core.exceptions import ValidationError as DjangoValidationError
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from django_leads.api.admin.views._base import ERROR_RESPONSES, PAGE_PARAMETERS, AdminView, parse
from django_leads.models import StageRule
from django_leads.schemas.requests import RuleRequest, RuleResultsQuery, RuleRunListQuery, RuleUpdateRequest
from django_leads.schemas.responses import (
    RuleListResponse,
    RuleResponse,
    RuleResultsResponse,
    RuleRunListResponse,
    RuleRunResponse,
)
from django_leads.services import ab_service, config_service

_TAGS = ["Leads Rules"]


def dump(rule: StageRule) -> dict:
    return RuleResponse.of(rule).model_dump(mode="json")


def save(rule: StageRule, fields: dict) -> StageRule:
    try:
        return config_service.save_rule(rule, fields)
    except ValueError as error:
        raise ValidationError({"detail": [str(error)]}) from None
    except DjangoValidationError as error:
        raise ValidationError(error.message_dict) from None


class RuleListView(AdminView):
    access_area = "leads.settings"

    @extend_schema(
        tags=_TAGS,
        operation_id="leads_rules_list",
        summary="Rules of the channel in evaluation order",
        responses={200: RuleListResponse, **ERROR_RESPONSES},
    )
    def get(self, request: Request, channel_idx: str) -> Response:
        rules = config_service.list_rules(self.channel(channel_idx))
        return Response({"results": [dump(rule) for rule in rules]})

    @extend_schema(
        tags=_TAGS, summary="Add a rule", request=RuleRequest, responses={201: RuleResponse, **ERROR_RESPONSES}
    )
    def post(self, request: Request, channel_idx: str) -> Response:
        fields = parse(RuleRequest, request.data).model_dump(mode="json")
        rule = save(StageRule(channel=self.channel(channel_idx)), fields)
        return Response(dump(rule), status=201)


class _RuleView(AdminView):
    access_area = "leads.settings"

    def rule(self, channel_idx: str, pk: int) -> StageRule:
        return self.get_in(config_service.list_rules(self.channel(channel_idx)), pk, "Rule")


class RuleDetailView(_RuleView):
    @extend_schema(tags=_TAGS, summary="One rule", responses={200: RuleResponse, **ERROR_RESPONSES})
    def get(self, request: Request, channel_idx: str, pk: int) -> Response:
        return Response(dump(self.rule(channel_idx, pk)))

    @extend_schema(
        tags=_TAGS, summary="Update a rule", request=RuleUpdateRequest, responses={200: RuleResponse, **ERROR_RESPONSES}
    )
    def patch(self, request: Request, channel_idx: str, pk: int) -> Response:
        updates = parse(RuleUpdateRequest, request.data).model_dump(mode="json", exclude_unset=True)
        if any(value is None for field, value in updates.items() if field != "stage_id"):
            raise ValidationError({"detail": ["null is only allowed for stage_id"]})
        return Response(dump(save(self.rule(channel_idx, pk), updates)))

    @extend_schema(tags=_TAGS, summary="Delete a rule and its runs", responses={204: None, **ERROR_RESPONSES})
    def delete(self, request: Request, channel_idx: str, pk: int) -> Response:
        self.rule(channel_idx, pk).delete()
        return Response(status=204)


class RuleResultsView(_RuleView):
    @extend_schema(
        tags=_TAGS,
        operation_id="leads_rule_results",
        summary="Results of a rule per A/B arm",
        description="Per arm (current arms in rule order, then removed arms that were drawn): weight, draws and first "
        "drafts by draw day, and communicator's results per template version of the threads the arm's drafts opened "
        "(sent and replies by send day, rejections by review day). A rule without A/B has one arm. 400 when "
        "date_from is after date_to.",
        parameters=[
            OpenApiParameter("date_from", str, description="First day, YYYY-MM-DD (inclusive)."),
            OpenApiParameter("date_to", str, description="Last day, YYYY-MM-DD (inclusive)."),
        ],
        responses={200: RuleResultsResponse, **ERROR_RESPONSES},
    )
    def get(self, request: Request, channel_idx: str, pk: int) -> Response:
        query = parse(RuleResultsQuery, request.query_params.dict())
        rule = self.rule(channel_idx, pk)
        arms = ab_service.results(rule, date_from=query.date_from, date_to=query.date_to)
        body = RuleResultsResponse(rule_id=rule.pk, date_from=query.date_from, date_to=query.date_to, arms=arms)
        return Response(body.model_dump(mode="json"))


class RuleRunListView(AdminView):
    access_area = "leads.settings"

    @extend_schema(
        tags=_TAGS,
        operation_id="leads_rule_runs_list",
        summary="Rule runs of the channel, newest first",
        parameters=[OpenApiParameter("company", int, description="Company id."), *PAGE_PARAMETERS],
        responses={200: RuleRunListResponse, **ERROR_RESPONSES},
    )
    def get(self, request: Request, channel_idx: str) -> Response:
        query = parse(RuleRunListQuery, request.query_params.dict())
        runs = config_service.list_rule_runs(self.channel(channel_idx), company_id=query.company)
        return self.paginated(request, runs, RuleRunResponse.of)
