# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import django.db.models.deletion
from django.db import migrations, models


def single_arm(apps, schema_editor) -> None:
    """Every rule with a template gets it as its one arm (weight 1): the same template as before, no A/B."""
    StageRule = apps.get_model("django_leads", "StageRule")
    rules = list(StageRule.objects.exclude(template_key=""))
    for rule in rules:
        rule.arms = [{"template_key": rule.template_key, "weight": 1}]
    StageRule.objects.bulk_update(rules, ["arms"], batch_size=500)


class Migration(migrations.Migration):
    """A/B arms of a rule and the draw per company (F6), the draft of a rule run and its withdrawal (cooldown), the
    attributes an analysis profile may fill and the source of a company attribute value (F8)."""

    dependencies = [("django_leads", "0020_contact_mode")]

    operations = [
        migrations.AddField(
            model_name="analysisprofile",
            name="fills_attributes",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="company",
            name="attribute_sources",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="rulerun",
            name="message_id",
            field=models.BigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="rulerun",
            name="withdrawn_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="stagerule",
            name="arms",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.RunPython(single_arm, migrations.RunPython.noop),
        migrations.CreateModel(
            name="RuleDraw",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("template_key", models.CharField(max_length=128)),
                ("message_id", models.BigIntegerField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "company",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="rule_draws",
                        to="django_leads.company",
                    ),
                ),
                (
                    "rule",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="draws", to="django_leads.stagerule"
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at", "-id"],
                "indexes": [models.Index(fields=["rule", "template_key"], name="leads_ruledraw_rule_template")],
                "constraints": [
                    models.UniqueConstraint(fields=("rule", "company"), name="leads_ruledraw_rule_company_uniq")
                ],
            },
        ),
    ]
