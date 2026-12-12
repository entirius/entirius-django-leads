# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from django.db import migrations, models


class Migration(migrations.Migration):
    """Contact mode of a company (existing companies become `personal`: automation stops for them until they are
    set to `ai`), the import option and the handover trigger. Both mode columns carry a database default, so a worker
    of the previous release inserting during a rolling deploy does not fail."""

    dependencies = [("django_leads", "0019_import_warnings")]

    operations = [
        migrations.AddField(
            model_name="company",
            name="contact_mode",
            field=models.CharField(
                choices=[("phone", "Phone"), ("ai", "AI"), ("personal", "Personal")],
                db_default="personal",
                default="personal",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="company",
            name="contact_mode_changed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddIndex(
            model_name="company",
            index=models.Index(fields=["channel", "contact_mode"], name="leads_company_channel_mode"),
        ),
        migrations.AddField(
            model_name="importbatch",
            name="contact_mode",
            field=models.CharField(
                choices=[("phone", "Phone"), ("ai", "AI"), ("personal", "Personal")],
                db_default="personal",
                default="personal",
                max_length=16,
            ),
        ),
        migrations.AlterField(
            model_name="stagerule",
            name="trigger",
            field=models.CharField(
                choices=[
                    ("stage_entered", "Stage entered"),
                    ("intel_ready", "Intel ready"),
                    ("contact_mode_ai", "Contact mode became AI"),
                ],
                max_length=16,
            ),
        ),
    ]
