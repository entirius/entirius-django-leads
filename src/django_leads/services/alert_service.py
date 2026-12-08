# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Soft notifications: a human is asked for attention only when django_notifications is installed."""

import functools
import logging

from django_leads.models import Channel, Company
from django_leads.services import owner_service
from django_leads.settings import LEADS_NOTIFY_ROLE

logger = logging.getLogger(__name__)


@functools.cache
def _notifications_available() -> bool:
    try:
        from django_notifications.services.notify_service import notify  # noqa: F401
    except (ImportError, RuntimeError):
        logger.warning("django_notifications not installed — leads alerts are logged only")
        return False
    return True


def alert(company: Company, *, severity: str, title: str, body: str = "") -> bool:
    """To the company's owner when it has one, else to everyone with the role; True when the notification was
    raised. Never raises: a missing notifications channel is logged."""
    notice = {"subject_ref": f"leads.Company:{company.pk}", "title": title, "body": body}
    return _notify(company.channel, severity, notice, owner_service.alert_recipient_id(company))


def alert_channel(channel: Channel, *, severity: str, subject_ref: str, title: str, body: str = "") -> bool:
    """To everyone with the role (`LEADS_NOTIFY_ROLE`) — news about the channel, not about one company. Never
    raises, like `alert`."""
    return _notify(channel, severity, {"subject_ref": subject_ref, "title": title, "body": body}, None)


def _notify(channel: Channel, severity: str, notice: dict[str, str], user_id: int | None) -> bool:
    if not _notifications_available():
        return False
    from django_notifications.services.notify_service import notify

    try:
        notify(
            channel_idx=channel.idx,
            recipient_role=LEADS_NOTIFY_ROLE,
            severity=severity,
            recipient_user_id=user_id,
            **notice,
        )
    except Exception:
        logger.exception("leads: notification %s failed", notice["subject_ref"])
        return False
    return True
