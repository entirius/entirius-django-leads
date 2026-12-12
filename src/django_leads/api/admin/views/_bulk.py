# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""The selection of the company bulk actions — by ids or by the list filter — and its error shapes."""

from collections.abc import Callable

from rest_framework.exceptions import ValidationError
from rest_framework.request import Request

from django_leads.api.admin.views._base import Conflict
from django_leads.models import Channel
from django_leads.schemas.requests import CompanySelection
from django_leads.services import attribute_service, bulk_service, lead_type_service

SELECTION_DESCRIPTION = (
    f" Companies by `company_ids` (at most {bulk_service.CHUNK_SIZE}, every one of the channel), or by `filter` (the "
    f"parameters of `GET companies/`, at most {bulk_service.BY_FILTER_LIMIT}) with `expected_count`, the count the "
    "list showed: another count now is a 409 `count_changed` and nothing changes; optionally `expected_token`, the "
    "`selection_token` of the list (`GET companies/?…&selection_token=1`): other companies now is a 409 "
    f"`selection_changed`. By filter the work runs in chunks of {bulk_service.CHUNK_SIZE}, each its own transaction; "
    "a chunk failing after another committed does not stop the rest: its ids are in `failed`. `skipped` counts the "
    "selected companies that did not change (`failed` not included)."
)


def run_bulk(
    request: Request, channel: Channel, body: CompanySelection, write: Callable[[list[int]], int]
) -> bulk_service.BulkResult:
    """`InvalidFilter` → 400 on `filter`; `CountChanged` → 409; a refused attribute or lead type of the writer goes
    to the caller's handler; any other `ValueError` of the writer → 400 on the selection."""
    field = "company_ids" if body.company_ids is not None else "filter"
    try:
        return bulk_service.apply(channel, selection(request, body), write)
    except bulk_service.CountChanged as error:
        raise Conflict(str(error), code="count_changed") from None
    except bulk_service.SelectionChanged as error:
        raise Conflict(str(error), code="selection_changed") from None
    except bulk_service.InvalidFilter as error:
        raise ValidationError({"filter": [str(error)]}) from None
    except (attribute_service.InvalidAttribute, lead_type_service.UnknownLeadType):
        raise
    except ValueError as error:
        raise ValidationError({field: [str(error)]}) from None


def selection(request: Request, body: CompanySelection) -> bulk_service.Selection:
    if body.filter is None:
        return bulk_service.Selection(company_ids=body.company_ids)
    filters = body.filter.model_dump(exclude={"attributes"})
    return bulk_service.Selection(
        filters=filters,
        attributes=body.filter.attributes,
        expected_count=body.expected_count,
        expected_token=body.expected_token,
        user_id=request.user.pk,
    )
