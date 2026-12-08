# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Development-only endpoints for BDD: synchronous CSV import, rule evaluation, rotation scan, retention run and
intel analysis retry.

404 outside `ENVIRONMENT == "development"`.
"""

from django.conf import settings
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import NotFound
from rest_framework.parsers import MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response

from django_leads.api.admin.views._base import ERROR_RESPONSES, AdminView, parse
from django_leads.api.admin.views.import_views import UPLOAD_SCHEMA, prepared_upload
from django_leads.enums import RuleTrigger
from django_leads.models import Company, Stage
from django_leads.schemas.requests import DevAnonymiseRequest, DevEvaluateRequest, UploadOptions
from django_leads.schemas.responses import (
    DevAnonymiseResponse,
    DevEvaluateResponse,
    DevRetryAnalysesResponse,
    DevRotateResponse,
    ImportBatchDetailResponse,
    RuleRunResponse,
)
from django_leads.services import import_service, intel_service, retention_service, rotation_service, rule_service

_TAGS = ["Leads (development)"]


def is_development() -> bool:
    return getattr(settings, "ENVIRONMENT", "") == "development"


class DevelopmentView(AdminView):
    """Answers 404 outside `ENVIRONMENT == "development"`, even when a host mounts the URL."""

    access_area = "platform.devtools"

    def initial(self, request: Request, *args, **kwargs) -> None:
        if not is_development():
            raise NotFound()
        super().initial(request, *args, **kwargs)


class DevEvaluateView(DevelopmentView):
    @extend_schema(
        tags=_TAGS,
        summary="Evaluate the rules of a trigger now (development only)",
        request=DevEvaluateRequest,
        responses={200: DevEvaluateResponse, **ERROR_RESPONSES},
    )
    def post(self, request: Request, channel_idx: str) -> Response:
        body = parse(DevEvaluateRequest, request.data)
        channel = self.channel(channel_idx)
        company = self.get_in(
            Company.objects.filter(channel=channel).select_related("channel"), body.company_id, "Company"
        )
        stage = company.stage
        if body.stage_key:
            stage = Stage.objects.filter(channel=channel, key=body.stage_key).first()
            if stage is None:
                raise NotFound("Stage not found.")
        runs = rule_service.evaluate_rules(
            company, body.trigger, stage=stage if body.trigger == RuleTrigger.STAGE_ENTERED else None
        )
        return Response(DevEvaluateResponse(runs=[RuleRunResponse.of(run) for run in runs]).model_dump(mode="json"))


class DevRotateNowView(DevelopmentView):
    @extend_schema(
        tags=_TAGS,
        summary="Run the daily rotation scan of this channel now (development only)",
        request=None,
        responses={200: DevRotateResponse, **ERROR_RESPONSES},
    )
    def post(self, request: Request, channel_idx: str) -> Response:
        rotated = rotation_service.rotate_unresponsive(self.channel(channel_idx).idx)
        return Response(DevRotateResponse(rotated=rotated).model_dump())


class DevImportNowView(DevelopmentView):
    """The upload runs in this process — no worker, so no shared `LEADS_IMPORT_TMP_DIR` is needed."""

    parser_classes = [MultiPartParser]

    @extend_schema(
        tags=_TAGS,
        summary="Upload a CSV and import it now (development only)",
        request=UPLOAD_SCHEMA,
        responses={200: ImportBatchDetailResponse, **ERROR_RESPONSES},
    )
    def post(self, request: Request, channel_idx: str) -> Response:
        channel = self.channel(channel_idx)
        filename, size_bytes, prepared = prepared_upload(request, channel, request.data.get("mapping"))
        options = parse(UploadOptions, request.data.dict())
        batch = import_service.create_batch(
            channel,
            filename,
            size_bytes,
            request.user.username,
            column_mapping=prepared.column_mapping,
            ignored_columns=prepared.ignored_columns,
            contact_mode=options.contact_mode,
        )
        batch = import_service.run_content(batch, prepared.content)
        return Response(ImportBatchDetailResponse.of(batch).model_dump(mode="json"))


class DevAnonymiseNowView(DevelopmentView):
    @extend_schema(
        tags=_TAGS,
        summary="Anonymise idle contacts now, whatever the cadence (development only)",
        description="Every channel, in this process, without waiting for a quarterly batch; `as_of` moves the clock "
        "the retention cutoff is computed from.",
        request=DevAnonymiseRequest,
        responses={200: DevAnonymiseResponse, **ERROR_RESPONSES},
    )
    def post(self, request: Request, channel_idx: str) -> Response:
        body = parse(DevAnonymiseRequest, request.data)
        self.channel(channel_idx)
        counts = retention_service.anonymise_inactive(body.as_of or timezone.now())
        return Response(DevAnonymiseResponse(anonymised=counts).model_dump())


class DevRetryAnalysesView(DevelopmentView):
    @extend_schema(
        tags=_TAGS,
        summary="Run the intel analysis retry now (development only)",
        description="Every channel, in this process; nothing is retried while the toolbox status is not `configured`.",
        request=None,
        responses={200: DevRetryAnalysesResponse, **ERROR_RESPONSES},
    )
    def post(self, request: Request, channel_idx: str) -> Response:
        self.channel(channel_idx)
        counts = intel_service.retry_failed_analyses()
        return Response(DevRetryAnalysesResponse(**counts).model_dump())
