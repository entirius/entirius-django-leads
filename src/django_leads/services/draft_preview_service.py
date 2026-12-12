# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""The prompt workbench (S10): a draft preview of one company from the same context a real draft renders with
(`outreach_service.draft_context`: company fields, hooks, attributes, contact attributes, the recipient), on the
template's current or unsaved content. Nothing is saved — no message, no version, no Activity — and it works in every
contact mode; the outreach gate is not asked (the preview sends nothing).

The recipient is the one a rule with the primary strategy would get: the first contact the gate accepts, else the
first contact with an e-mail; a named contact must belong to the company and have an e-mail.
"""

from typing import Any

from django_communicator.models import MessageTemplate
from django_communicator.services import channel_service, preview_service, template_service

from django_leads.models import Company, Contact
from django_leads.services import outreach_service, recipient_service


class PreviewRefused(ValueError):
    """A request that cannot be previewed; `field` names the request field."""

    def __init__(self, field: str, message: str) -> None:
        self.field = field
        super().__init__(message)


def recipient(company: Company, contact_id: int | None) -> Contact:
    if contact_id is not None:
        contact = company.contacts.exclude(email="").filter(pk=contact_id).select_related("language").first()
        if contact is None:
            raise PreviewRefused("contact_id", "no contact with an e-mail in this company")
        return contact
    candidates = recipient_service.candidates(company)
    if not candidates:
        raise PreviewRefused("contact_id", "the company has no contact with an e-mail")
    for contact in candidates:
        contact.company = company
    return next((contact for contact in candidates if recipient_service.eligible(contact)), candidates[0])


def template_of(company: Company, contact: Contact, *, template_id: int | None, template_key: str | None):
    """The edited template (by id, of the company's channel), or the one a draft by `template_key` resolves to."""
    if template_id is not None:
        template = MessageTemplate.objects.filter(pk=template_id, channel__idx=company.channel.idx).first()
        if template is None:
            raise PreviewRefused("template_id", "no template with this id in the channel")
        return template
    try:
        channel = channel_service.get_channel(company.channel.idx)
        language = outreach_service.language_code(company, contact)
        return template_service.resolve(channel, template_key, language, company.lead_type)
    except template_service.NoTemplateError as error:
        raise PreviewRefused("template_key", str(error)) from None


def preview(company: Company, contact: Contact, template, version_fields: dict[str, Any] | None) -> dict[str, Any]:
    """communicator's preview (`subject`, `body_text`, `rendered_prompt`, `model`, `usage`, `cost`) plus which
    company, contact and template it was made for. Raises communicator's `ValidationError`, `RenderError`,
    `ToolboxError`, `DraftOutputError`."""
    context = outreach_service.draft_context(company, contact)
    result = preview_service.generate_preview(template, context, version_fields=version_fields)
    return {**result, "company_id": company.pk, "contact_id": contact.pk, "template_id": template.pk}
