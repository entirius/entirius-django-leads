# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Bulk actions on companies (owner, attribute, contact mode): by explicit ids, or by the company list's filter.

By filter, the list's own queryset (`company_service.list_companies`) selects the companies, at most
`BY_FILTER_LIMIT`; the count must equal the one the person saw (`expected_count`), else `CountChanged`, and with
`expected_token` the selection fingerprint too (`selection_token` of the list: a hash of the sorted ids), else
`SelectionChanged` — then nothing is written. The writer then runs per chunk of `CHUNK_SIZE` ids, each chunk its own
transaction; a company deleted after the selection is skipped. An error before any chunk committed is raised (nothing
changed); after one, the chunk's ids are reported in `failed` and the next chunks still run — never an error after a
partial commit. The writers keep their own effects (timeline notes, handover, stop of automation).
"""

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from django.db import transaction

from django_leads.models import Channel, Company
from django_leads.services import attribute_service, company_service, lead_type_service

BY_FILTER_LIMIT = 5000
# Not above the id limit of any bulk writer (`owner_service.ASSIGN_LIMIT`, `company_service.ATTRIBUTE_BULK_LIMIT`,
# `contact_mode_service.BULK_LIMIT`).
CHUNK_SIZE = 200

logger = logging.getLogger(__name__)


class CountChanged(Exception):
    """The filter selects another number of companies than the person saw."""

    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(f"{actual} companies match the filter now, not {expected}")
        self.expected, self.actual = expected, actual


class SelectionChanged(Exception):
    """The filter selects other companies than the ones the person saw (`expected_token`)."""


class InvalidFilter(ValueError):
    """The filter is refused (an unknown lead type, a key that is no list filter) or selects more than
    `BY_FILTER_LIMIT` companies."""


@dataclass(frozen=True)
class Selection:
    """Either `company_ids`, or `filters` (the list's parameters, `attributes` its `attr.<key>` filters) with the
    count the person saw; `user_id` resolves `owner=me`."""

    company_ids: list[int] | None = None
    filters: dict | None = None
    attributes: dict[str, str] = field(default_factory=dict)
    expected_count: int | None = None
    expected_token: str | None = None
    user_id: int | None = None


@dataclass(frozen=True)
class BulkResult:
    updated: int
    skipped: int
    failed: list[int] = field(default_factory=list)


def apply(channel: Channel, selection: Selection, write: Callable[[list[int]], int]) -> BulkResult:
    """`write(ids)` changes the companies and returns how many changed; `skipped` = selected but not changed. By ids
    the writer's own checks hold (every id of the channel, its limit)."""
    if selection.company_ids is not None:
        ids = list(dict.fromkeys(selection.company_ids))
        updated = write(ids)
        return BulkResult(updated=updated, skipped=len(ids) - updated)
    ids = select_ids(channel, selection)
    updated, failed = 0, []
    for start in range(0, len(ids), CHUNK_SIZE):
        chunk = ids[start : start + CHUNK_SIZE]
        try:
            updated += _write_chunk(channel, chunk, write)
        except Exception:
            if not start:
                raise  # nothing committed yet: the caller's error, nothing changed
            logger.exception("leads: bulk chunk of %s companies failed in channel %s", len(chunk), channel.idx)
            failed.extend(chunk)
    return BulkResult(updated=updated, skipped=len(ids) - updated - len(failed), failed=failed)


def fingerprint(ids: list[int]) -> str:
    """The selection token of a set of company ids (order-free)."""
    return hashlib.sha256(",".join(map(str, sorted(ids))).encode()).hexdigest()[:32]


def selection_token(companies) -> str | None:
    """The token of a list result (a `list_companies` queryset); None over `BY_FILTER_LIMIT` companies."""
    ids = list(companies.order_by("pk").values_list("pk", flat=True)[: BY_FILTER_LIMIT + 1])
    return None if len(ids) > BY_FILTER_LIMIT else fingerprint(ids)


def select_ids(channel: Channel, selection: Selection) -> list[int]:
    """Ids the list filter selects now; `InvalidFilter` for what the list refuses or over the limit,
    `CountChanged` when the count differs from `expected_count`, `SelectionChanged` when the ids differ from
    `expected_token`."""
    try:
        companies = company_service.list_companies(
            channel, **(selection.filters or {}), attributes=selection.attributes, user_id=selection.user_id
        )
    except (lead_type_service.UnknownLeadType, attribute_service.InvalidAttribute) as error:
        raise InvalidFilter(str(error)) from None
    ids = list(companies.order_by("pk").values_list("pk", flat=True)[: BY_FILTER_LIMIT + 1])
    if len(ids) > BY_FILTER_LIMIT:
        raise InvalidFilter(f"the filter selects more than {BY_FILTER_LIMIT} companies; narrow it")
    if len(ids) != selection.expected_count:
        raise CountChanged(selection.expected_count, len(ids))
    if selection.expected_token is not None and fingerprint(ids) != selection.expected_token:
        raise SelectionChanged("the filter selects other companies than the list showed")
    return ids


def _write_chunk(channel: Channel, ids: list[int], write: Callable[[list[int]], int]) -> int:
    with transaction.atomic():
        present = list(Company.objects.filter(channel=channel, pk__in=ids).values_list("pk", flat=True))
        return write(present) if present else 0
