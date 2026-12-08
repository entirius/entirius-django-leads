# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from django.db import models


class RuleDraw(models.Model):
    """The A/B arm a `communicate` rule drew for a company: drawn once by weight and never again for that rule and
    company (`ab_service.draw_for`); `message_id` is the first draft written with it."""

    rule = models.ForeignKey("django_leads.StageRule", on_delete=models.CASCADE, related_name="draws")
    company = models.ForeignKey("django_leads.Company", on_delete=models.CASCADE, related_name="rule_draws")
    template_key = models.CharField(max_length=128)
    message_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [models.UniqueConstraint(fields=["rule", "company"], name="leads_ruledraw_rule_company_uniq")]
        indexes = [models.Index(fields=["rule", "template_key"], name="leads_ruledraw_rule_template")]

    def __str__(self) -> str:
        return f"{self.rule_id}:{self.company_id}:{self.template_key}"
