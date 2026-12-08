# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""A/B of a `communicate` rule: arms (`[{template_key, weight}]`), the draw per company and the results per arm.

A rule with one arm is a rule with one template (`template_key` = the first arm, kept in step by `normalise`). A
company draws once per rule, at random by weight, and keeps its arm for good (`RuleDraw`); only when its arm was
removed from the rule does it draw again. Results per arm come from communicator's `results_service` over the
messages of the threads the arm's first drafts opened.
"""

import dataclasses
import random
from datetime import date
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Count, QuerySet
from django_communicator.models import Message, MessageTemplate

from django_leads.models import Channel, Company, RuleDraw, StageRule

MAX_ARMS = 5
AB_KEY = "ab"
# The source of every draw; tests replace it with a seeded `random.Random`.
RNG: random.Random = random.Random()  # noqa: S311 — a fair split, not a secret


def arms_of(rule: StageRule) -> list[dict[str, Any]]:
    """The rule's arms; a rule saved before arms existed is its `template_key` alone."""
    if rule.arms:
        return rule.arms
    return [{"template_key": rule.template_key, "weight": 1}] if rule.template_key else []


def normalise(channel: Channel, fields: dict[str, Any]) -> dict[str, Any]:
    """`arms` given: every template must exist in the channel, `template_key` becomes the first arm. Only
    `template_key` given: it becomes the one arm (not checked, as before arms). `arms: None` = not given. Raises
    ValueError."""
    if fields.get("arms") is None:
        fields = {name: value for name, value in fields.items() if name != "arms"}
    if fields.get("arms"):
        check_templates(channel, [arm["template_key"] for arm in fields["arms"]])
        return {**fields, "template_key": fields["arms"][0]["template_key"]}
    if "arms" in fields:
        raise ValueError("arms must not be empty; give template_key for a rule without A/B")
    if "template_key" in fields:
        key = fields["template_key"]
        return {**fields, "arms": [{"template_key": key, "weight": 1}] if key else []}
    return fields


def check_templates(channel: Channel, keys: list[str]) -> None:
    """Every key names a communicator template of the channel (any language or audience)."""
    known = set(MessageTemplate.objects.filter(channel__idx=channel.idx, key__in=keys).values_list("key", flat=True))
    if missing := sorted(set(keys) - known):
        raise ValueError(f"no template in this channel: {missing}")


def pick(arms: list[dict[str, Any]], rng: random.Random) -> str:
    """One template key at random by weight."""
    return rng.choices([arm["template_key"] for arm in arms], weights=[arm["weight"] for arm in arms])[0]


def draw_for(rule: StageRule, company: Company) -> RuleDraw:
    """The company's arm of the rule: the stored draw, else a new one. A draw whose template left the rule is drawn
    again only while it has no draft; a drafted one stays as it is (the results keep their history) and this draft
    takes a fresh pick that is not stored (an unsaved draw). A concurrent first draw keeps the one that committed
    first."""
    arms = arms_of(rule)
    draw = RuleDraw.objects.filter(rule=rule, company=company).first()
    if draw is not None and draw.template_key in {arm["template_key"] for arm in arms}:
        return draw
    template_key = pick(arms, RNG)
    if draw is not None and draw.message_id is not None:
        return RuleDraw(rule=rule, company=company, template_key=template_key)
    if draw is not None:
        draw.template_key, draw.message_id = template_key, None
        draw.save(update_fields=["template_key", "message_id"])
        return draw
    try:
        with transaction.atomic():
            return RuleDraw.objects.create(rule=rule, company=company, template_key=template_key)
    except IntegrityError:
        return RuleDraw.objects.get(rule=rule, company=company)


def attach_message(draw: RuleDraw, message_id: int) -> None:
    """The first draft written with the draw; a later draft (after the cooldown) keeps the first."""
    RuleDraw.objects.filter(pk=draw.pk, message_id__isnull=True).update(message_id=message_id)


def draft_data(rule: StageRule, draw: RuleDraw) -> dict[str, Any]:
    """What the DRAFT Activity carries about the draw (the conversation shows "A/B: <template> (rule <id>)" when
    `arms` > 1)."""
    return {AB_KEY: {"rule_id": rule.pk, "template_key": draw.template_key, "arms": len(arms_of(rule))}}


def draws_of(company: Company) -> QuerySet[RuleDraw]:
    return RuleDraw.objects.filter(company=company).order_by("rule_id")


def results(rule: StageRule, *, date_from: date | None = None, date_to: date | None = None) -> list[dict[str, Any]]:
    """Per arm (the current ones in rule order, then templates drawn before they were removed): its weight (null
    for a removed one), the companies that drew it and got a first draft (by draw day), and communicator's results
    (`results_service.summarize`, dated by send and review day) of the threads its draws ever started."""
    all_draws = RuleDraw.objects.filter(rule=rule)
    counts = {row["template_key"]: row for row in _counts(_in_range(all_draws, date_from, date_to))}
    weights = {arm["template_key"]: arm["weight"] for arm in arms_of(rule)}
    drawn = set(all_draws.values_list("template_key", flat=True).distinct())
    keys = [*weights, *sorted(drawn - set(weights))]
    return [
        {
            "template_key": key,
            "weight": weights.get(key),
            "draws": counts.get(key, {}).get("draws", 0),
            "drafted": counts.get(key, {}).get("drafted", 0),
            **_summary(_messages(all_draws, key), date_from, date_to),
        }
        for key in keys
    ]


def _summary(messages: QuerySet[Message], date_from: date | None, date_to: date | None) -> dict[str, Any]:
    from django_communicator.services import results_service

    rows = results_service.summarize(messages, date_from=date_from, date_to=date_to)
    versions = [{**dataclasses.asdict(row), "counts": _counts_of(row.counts)} for row in rows]
    return {"total": _counts_of(results_service.total(rows)), "versions": versions}


def _counts_of(counts: Any) -> dict[str, Any]:
    """communicator's `Counts` with its computed totals."""
    return {**dataclasses.asdict(counts), "replies_total": counts.replies_total, "reply_rate": counts.reply_rate}


def _in_range(draws: QuerySet[RuleDraw], date_from: date | None, date_to: date | None) -> QuerySet[RuleDraw]:
    if date_from:
        draws = draws.filter(created_at__date__gte=date_from)
    if date_to:
        draws = draws.filter(created_at__date__lte=date_to)
    return draws


def _counts(draws: QuerySet[RuleDraw]) -> QuerySet:
    return draws.values("template_key").annotate(draws=Count("id"), drafted=Count("message_id"))


def _messages(draws: QuerySet[RuleDraw], template_key: str) -> QuerySet[Message]:
    """Every message of the threads the arm's first drafts opened (drafts, their versions, follow-ups)."""
    first = draws.filter(template_key=template_key, message_id__isnull=False).values("message_id")
    threads = Message.objects.filter(pk__in=first).values("thread_id")
    return Message.objects.filter(thread_id__in=threads)
