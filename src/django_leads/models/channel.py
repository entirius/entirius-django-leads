# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from django.db import models
from django_utils.models.base_model import BaseModel

from django_leads.enums import RetentionBatch


class ChannelManager(models.Manager):
    def get_by_natural_key(self, idx: str) -> "Channel":
        return self.get(idx=idx)


class Channel(BaseModel):
    """Pattern 2 scoping channel — own model, never auto-created from signals."""

    idx = models.CharField(max_length=128, unique=True)
    name = models.CharField(max_length=128, default="", blank=True)
    default_language = models.ForeignKey(
        "django_regional.Language",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="leads_default_channels",
    )
    languages = models.ManyToManyField("django_regional.Language", blank=True, related_name="leads_channels")
    retention_days = models.PositiveIntegerField(null=True, blank=True)
    # Quarterly: idle contacts go in one batch on 1 Jan / Apr / Jul / Oct after a warning 14 days before;
    # continuous: every daily run.
    retention_batch = models.CharField(max_length=16, choices=RetentionBatch.choices, default=RetentionBatch.QUARTERLY)
    # The batch date whose warning went out, and the batch date that ran (written by `retention_service` only).
    retention_warned_for = models.DateField(null=True, blank=True, editable=False)
    retention_batch_ran_for = models.DateField(null=True, blank=True, editable=False)
    # Days until a "come back" task per reply class (`not_now`, `out_of_office`); a missing key = the default.
    resume_days = models.JSONField(default=dict, blank=True)
    # Pre-fills the currency of a new deal.
    default_currency = models.ForeignKey(
        "django_regional.Currency", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    objects = ChannelManager()

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.idx

    def natural_key(self) -> tuple[str]:
        return (self.idx,)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.default_language and not self.languages.filter(pk=self.default_language_id).exists():
            self.languages.add(self.default_language)
