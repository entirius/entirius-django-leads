# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from drf_spectacular.utils import extend_schema
from rest_framework.request import Request
from rest_framework.response import Response

from django_leads.api.admin.views._base import ERROR_RESPONSES, AdminView
from django_leads.schemas.responses import DraftWaitingResponse
from django_leads.services import draft_quota_service

_TAGS = ["Leads Companies"]


class DraftWaitingView(AdminView):
    access_area = "leads.companies"

    @extend_schema(
        tags=_TAGS,
        operation_id="leads_drafts_waiting",
        summary="Companies waiting for the daily draft quota, and today's quota",
        description="`waiting` counts the companies whose rule draft waits because the channel used up its daily "
        "draft quota; they are drafted hourly while room remains, best score first, then the oldest wait. `quota` "
        "is communicator's status of today (null without a communicator channel). The list filter "
        "`draft_waiting=true` on `companies/` lists them.",
        responses={200: DraftWaitingResponse, **ERROR_RESPONSES},
    )
    def get(self, request: Request, channel_idx: str) -> Response:
        body = DraftWaitingResponse(**draft_quota_service.status(self.channel(channel_idx)))
        return Response(body.model_dump(mode="json"))
