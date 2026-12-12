# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Admin API v2 — reports: the funnel, the team activity, the next retention batch."""

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from django_leads.api.admin.views._base import ERROR_RESPONSES, AdminView, parse
from django_leads.schemas.requests import FunnelQuery, TeamActivityQuery
from django_leads.schemas.responses import FunnelResponse, RetentionNextBatchResponse, TeamActivityResponse
from django_leads.services import funnel_service, retention_service, team_report_service

_TAGS = ["Leads Reports"]


class FunnelView(AdminView):
    access_area = "leads.companies"

    @extend_schema(
        tags=_TAGS,
        operation_id="leads_reports_funnel",
        summary="Stage moves, per-stage counts and companies per origin",
        parameters=[
            OpenApiParameter("origin", str, description="Only companies of this origin."),
            OpenApiParameter("date_from", str, description="First day of moves and creations (YYYY-MM-DD)."),
            OpenApiParameter("date_to", str, description="Last day of moves and creations (YYYY-MM-DD)."),
        ],
        responses={200: FunnelResponse, **ERROR_RESPONSES},
    )
    def get(self, request: Request, channel_idx: str) -> Response:
        query = parse(FunnelQuery, request.query_params.dict())
        report = funnel_service.funnel(self.channel(channel_idx), **query.model_dump())
        return Response(FunnelResponse.model_validate(report).model_dump(mode="json"))


class TeamActivityView(AdminView):
    access_area = "leads.settings"  # the owner's report: employees' work per day

    @extend_schema(
        tags=_TAGS,
        operation_id="leads_reports_team_activity",
        summary="What each person did per day: calls, tasks, meetings, handovers to AI, draft reviews",
        description=f"Days in the channel timezone, at most {team_report_service.MAX_DAYS}. Calls are phone tasks done "
        "with an outcome (the card's Log call), `tasks_done` the other tasks done, `meetings` the meeting tasks "
        "created, `handovers_ai` the switches of a company to contact mode ai, `drafts_*` communicator's review of "
        "outbound drafts. A day with nothing has no row; `totals` sums each person's range.",
        parameters=[
            OpenApiParameter("date_from", str, required=True, description="First day (YYYY-MM-DD)."),
            OpenApiParameter("date_to", str, required=True, description="Last day (YYYY-MM-DD), inclusive."),
        ],
        responses={200: TeamActivityResponse, **ERROR_RESPONSES},
    )
    def get(self, request: Request, channel_idx: str) -> Response:
        query = parse(TeamActivityQuery, request.query_params.dict())
        channel = self.channel(channel_idx)
        try:
            report = team_report_service.team_activity(channel, query.date_from, query.date_to)
        except ValueError as error:
            raise ValidationError({"date_to": [str(error)]}) from None
        return Response(TeamActivityResponse.model_validate(report).model_dump(mode="json"))


class RetentionNextBatchView(AdminView):
    access_area = "leads.companies"

    @extend_schema(
        tags=_TAGS,
        operation_id="leads_retention_next_batch",
        summary="The next retention batch: its day and how many contacts and companies it would anonymise",
        description="A dry run, nothing changes. Counted as the data stands now: activity on a company before the "
        "batch takes its contacts off (the company list filter `retention_due=true` shows the companies).",
        responses={200: RetentionNextBatchResponse, **ERROR_RESPONSES},
    )
    def get(self, request: Request, channel_idx: str) -> Response:
        report = retention_service.forecast(self.channel(channel_idx), timezone.now())
        return Response(RetentionNextBatchResponse.model_validate(report).model_dump(mode="json"))
