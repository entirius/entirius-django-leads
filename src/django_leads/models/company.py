# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django_utils.models.base_model import BaseModel

from django_leads.enums import UNKNOWN_LEAD_TYPE, ContactMode, LeadSource


class Company(BaseModel):
    """A prospect company; `(channel, domain)` is the dedup key — domain is always the registrable domain."""

    channel = models.ForeignKey("django_leads.Channel", on_delete=models.CASCADE, related_name="companies")
    name = models.CharField(max_length=255)
    domain = models.CharField(max_length=253)
    website = models.URLField(blank=True, default="")
    # The code of a `LeadType` of the channel (no FK: import, AI guess and filters work with strings)
    lead_type = models.CharField(max_length=32, default=UNKNOWN_LEAD_TYPE)
    industry = models.CharField(max_length=128, blank=True, default="")
    description = models.TextField(blank=True, default="")
    platform = models.CharField(max_length=64, blank=True, default="")
    hooks = models.JSONField(default=list, blank=True)
    stage = models.ForeignKey("django_leads.Stage", on_delete=models.PROTECT, related_name="companies")
    stage_entered_at = models.DateTimeField()
    source = models.CharField(max_length=16, choices=LeadSource.choices)
    external_ref = models.CharField(max_length=128, blank=True, default="")
    do_not_contact = models.BooleanField(default=False)
    customer_uid = models.UUIDField(null=True, blank=True)
    rotation_count = models.PositiveSmallIntegerField(default=0)
    last_activity_at = models.DateTimeField(null=True, blank=True)
    # Where the lead came from (free text: a fair, a list, a campaign); the funnel report groups by it.
    origin = models.CharField(max_length=64, blank=True, default="")
    # Values of the channel's company `AttributeDefinition`s — written only through `attribute_service`.
    attributes = models.JSONField(default=dict, blank=True)
    # `{key: "audit"}` for an attribute the audit analysis filled; a key absent = a person's (or an import's) value,
    # which the audit never overwrites. Written only through `attribute_service`.
    attribute_sources = models.JSONField(default=dict, blank=True)
    # The last `scoring_service.score_and_record` result; null / empty = never scored.
    score_points = models.IntegerField(null=True, blank=True)
    score_segment = models.CharField(max_length=2, blank=True, default="")
    scored_at = models.DateTimeField(null=True, blank=True)
    # The salesperson of the company — written only through `owner_service`; alerts and drafts follow it.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # Who works the company; automation acts only on `ai` — written only through `contact_mode_service`.
    # `db_default` too: a worker of the previous release inserting during a rolling deploy does not name the column.
    contact_mode = models.CharField(
        max_length=16, choices=ContactMode.choices, default=ContactMode.PERSONAL, db_default=ContactMode.PERSONAL
    )
    # The last change of `contact_mode`; null = never changed since create or import.
    contact_mode_changed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name_plural = "companies"
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["channel", "domain"], name="leads_company_channel_domain_uniq")]
        indexes = [
            models.Index(fields=["channel", "stage"], name="leads_company_channel_stage"),
            models.Index(fields=["channel", "owner"], name="leads_company_channel_owner"),
            models.Index(fields=["channel", "contact_mode"], name="leads_company_channel_mode"),
            # The list filter `attr.<key>=<value>` is a containment (`@>`) lookup, which this index serves.
            GinIndex(fields=["attributes"], name="leads_company_attributes_gin"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.domain})"
