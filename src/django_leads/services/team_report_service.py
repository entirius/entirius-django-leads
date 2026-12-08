# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""The team activity report: per person and channel-local day, what each one did in the CRM.

- `calls`, `tasks_done`, `meetings`: django_todo tasks of the channel (`task_bridge.team_counts`); `calls_by_result`:
  done phone tasks per call result (`task_bridge.call_results`; a call without a result counts in `calls` only).
- `handovers_ai`: contact mode switched to `ai` by the person (Activity `contact_mode_changed` to `ai`, the card and
  the bulk change alike; an import's handover has no person).
- `drafts_*`: communicator's review counts (`review_stats_service.per_person_day`).

Tasks and history carry a username, communicator a user id; both meet on the user. Actors that are no user (rules,
imports, `system`) are left out, so is a user id no longer in the user table. A day with nothing has no row.
About ten aggregate queries whatever the range or the team.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django_communicator.models import Channel as CommunicatorChannel
from django_communicator.services import review_stats_service

from django_leads.enums import ActivityKind, ContactMode
from django_leads.models import Activity, Channel
from django_leads.services import channel_service, owner_service, task_bridge

MAX_DAYS = 92
COUNTS = (
    "calls",
    "tasks_done",
    "meetings",
    "handovers_ai",
    "drafts_accepted",
    "drafts_edited",
    "drafts_rejected",
    "drafts_escalated",
)
BY_RESULT = "calls_by_result"
DRAFTS_PREFIX = "drafts_"
CONTACT_MODE_CHANGED = "contact_mode_changed"

Span = tuple[datetime, datetime]


def team_activity(channel: Channel, date_from: date, date_to: date) -> dict:
    """`{date_from, date_to, timezone, rows, totals}`; `ValueError` for a range over `MAX_DAYS` days or backwards."""
    if not 0 <= (date_to - date_from).days < MAX_DAYS:
        raise ValueError(f"the range runs forward and spans at most {MAX_DAYS} days")
    zone = channel_service.zone(channel)
    span = (_midnight(date_from, zone), _midnight(date_to + timedelta(days=1), zone))
    by_name = task_bridge.team_counts(channel.idx, span, zone)
    for key, results in task_bridge.call_results(channel.idx, span, zone).items():
        by_name.setdefault(key, {})[BY_RESULT] = results
    for key, count in _handovers(channel, span, zone).items():
        by_name.setdefault(key, {})["handovers_ai"] = count
    by_id = _drafts(channel, date_from, date_to)
    rows = _rows(by_name, by_id)
    return {
        "date_from": date_from,
        "date_to": date_to,
        "timezone": zone.key,
        "rows": rows,
        "totals": _totals(rows),
    }


def _handovers(channel: Channel, span: Span, zone: ZoneInfo) -> dict[tuple[str, date], int]:
    switches = Activity.objects.filter(
        channel=channel,
        kind=ActivityKind.NOTE,
        data__event=CONTACT_MODE_CHANGED,
        data__to=ContactMode.AI.value,
        created_at__gte=span[0],
        created_at__lt=span[1],
    )
    rows = switches.annotate(day=TruncDate("created_at", tzinfo=zone)).order_by().values("actor", "day")
    return {(actor, day): count for actor, day, count in rows.annotate(n=Count("pk")).values_list("actor", "day", "n")}


def _drafts(channel: Channel, date_from: date, date_to: date) -> dict[tuple[int, date], dict[str, int]]:
    """Review counts with the report's keys; a channel communicator does not know has none."""
    try:
        counts = review_stats_service.per_person_day(channel.idx, date_from, date_to)
    except CommunicatorChannel.DoesNotExist:
        return {}
    return {key: {f"{DRAFTS_PREFIX}{name}": n for name, n in values.items()} for key, values in counts.items()}


def _rows(by_name: dict[tuple[str, date], dict], by_id: dict[tuple[int, date], dict]) -> list[dict]:
    names = {name for name, _ in by_name}
    ids = {user_id for user_id, _ in by_id}
    users = list(get_user_model().objects.filter(Q(username__in=names) | Q(pk__in=ids)))
    id_of = {user.get_username(): user.pk for user in users}
    merged: dict[tuple[int, date], dict[str, int]] = {}
    for (name, day), counts in by_name.items():
        if name in id_of:
            merged.setdefault((id_of[name], day), {}).update(counts)
    for key, counts in by_id.items():
        merged.setdefault(key, {}).update(counts)
    label = {user.pk: owner_service.person_name(user) for user in users}
    rows = [_row(user_id, label[user_id], day, counts) for (user_id, day), counts in merged.items() if user_id in label]
    return sorted(rows, key=lambda row: (row["user"].lower(), row["user_id"], row["day"]))


def _row(user_id: int, user: str, day: date, counts: dict) -> dict:
    row = {"user_id": user_id, "user": user, "day": day, **{name: counts.get(name, 0) for name in COUNTS}}
    return {**row, BY_RESULT: dict(counts.get(BY_RESULT, {}))}


def _totals(rows: list[dict]) -> list[dict]:
    """One row per person in the order of `rows`: the sums of every count."""
    totals: dict[int, dict] = {}
    for row in rows:
        person = {"user_id": row["user_id"], "user": row["user"], **dict.fromkeys(COUNTS, 0), BY_RESULT: {}}
        total = totals.setdefault(row["user_id"], person)
        for name in COUNTS:
            total[name] += row[name]
        for result, count in row[BY_RESULT].items():
            total[BY_RESULT][result] = total[BY_RESULT].get(result, 0) + count
    return list(totals.values())


def _midnight(day: date, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=zone)
