# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""django_todo → leads timeline (soft: connected only when django_todo is installed).

A task about a company or a deal of this module shows in the company's history: created by a person, done with its outcome,
cancelled, reopened. Tasks leads creates itself write no "created" activity — the reply activity already says why.
A phone task done (any result) counts as contact: a company still in the channel's lowest open stage moves where a
first sent mail moves it (the `first_sent` row of the event → stage map), with its stage timeline entry.
"""

from django_leads.enums import ActivityKind, StageEvent, StageKind
from django_leads.models import Company, Deal, Stage
from django_leads.services import activity_service, stage_event_service, task_bridge
from django_leads.signals._deferred import after_commit
from django_leads.utils.refs import company_from_ref, contact_from_ref, deal_from_ref


def connect() -> bool:
    """Connect the receivers when django_todo is installed; `False` otherwise."""
    if not task_bridge.available():
        return False
    from django_todo.signals import task_closed, task_created, task_reopened

    task_created.connect(on_task_created, dispatch_uid="django_leads.on_task_created")
    task_closed.connect(on_task_closed, dispatch_uid="django_leads.on_task_closed")
    task_reopened.connect(on_task_reopened, dispatch_uid="django_leads.on_task_reopened")
    connect_describe_refs()
    return True


def on_task_created(sender, task, **kwargs) -> None:
    if task.source.startswith(task_bridge.SOURCE_PREFIX):
        return
    created = {"event": "task_created"}
    after_commit(lambda: record_task(task, f"task: {task.title}", task.created_by, created), "on_task_created")


def on_task_closed(sender, task, **kwargs) -> None:
    after_commit(lambda: record_closed(task), "on_task_closed")


def on_task_reopened(sender, task, **kwargs) -> None:
    reopened = {"event": "task_reopened"}
    after_commit(lambda: record_task(task, f"reopened: {task.title}", "system", reopened), "on_task_reopened")


def record_closed(task) -> None:
    """Re-read first: a task scrubbed in the closing transaction (anonymisation) carries no personal text here."""
    from django_todo.enums import Status

    task.refresh_from_db()
    if task.status != Status.DONE:
        cancelled = {"event": "task_cancelled", **({"reason": task.outcome} if task.outcome else {})}
        record_task(task, f"cancelled: {task.title}", task.done_by, cancelled)
    else:
        result = getattr(task, "result", "")  # django_todo 0.2.0: the call result of a phone task
        done = {"event": "task_done", **({"outcome": task.outcome} if task.outcome else {})}
        done |= {"result": result} if result else {}
        text = f"done: {task.title} — {task.outcome}" if task.outcome else f"done: {task.title}"
        record_task(task, text, task.done_by, done)
    if task.status == Status.DONE:
        count_call_as_contact(task)


def count_call_as_contact(task) -> None:
    """A done phone task on a company of the task's channel still in its lowest open stage applies `first_sent`."""
    from django_todo.enums import Kind

    company, _ = subject_of(task.subject_ref)
    if task.kind != Kind.PHONE or company is None or company.channel.idx != task.channel_idx:
        return
    lowest = Stage.objects.filter(channel_id=company.channel_id, kind=StageKind.OPEN).order_by("order", "pk").first()
    if lowest is not None and company.stage_id == lowest.pk:
        stage_event_service.apply(company, StageEvent.FIRST_SENT)


def record_task(task, message: str, actor: str, extra: dict) -> None:
    """Activity `task` on the referenced company of the task's channel — for a deal, its company with the deal set;
    any other subject is ignored."""
    company, deal = subject_of(task.subject_ref)
    if company is None or company.channel.idx != task.channel_idx:
        return
    contact = contact_from_ref(company, task.contact_ref)
    data = {"task_id": task.pk, "title": task.title, "kind": task.kind, "status": task.status, **extra}
    activity_service.record(
        company, ActivityKind.TASK, message, contact=contact, deal=deal, data=data, actor=actor or "system"
    )


def subject_of(subject_ref: str) -> tuple[Company | None, Deal | None]:
    deal = deal_from_ref(subject_ref)
    return (deal.company, deal) if deal else (company_from_ref(subject_ref), None)


def connect_describe_refs() -> None:
    """Labels, phones and existence of leads' references for django_todo's lists and its create check."""
    from django_todo.signals import describe_refs

    describe_refs.connect(on_describe_refs, dispatch_uid="django_leads.on_describe_refs")


def on_describe_refs(sender, channel_idx: str, refs: set[str], **kwargs) -> dict[str, dict]:
    from django_leads.services import task_ref_service

    return task_ref_service.describe(channel_idx, refs)
