# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

from django.db import migrations, models


class Migration(migrations.Migration):
    """Retention in quarterly batches with a warning (F12): the cadence per channel, the batch day warned about and
    the batch day that ran. Existing channels become quarterly; `continuous` keeps the daily run."""

    dependencies = [
        ("django_leads", "0021_rule_arms_draws_attribute_fills"),
    ]

    operations = [
        migrations.AddField(
            model_name="channel",
            name="retention_batch",
            field=models.CharField(
                choices=[("quarterly", "Quarterly"), ("continuous", "Continuous")], default="quarterly", max_length=16
            ),
        ),
        migrations.AddField(
            model_name="channel",
            name="retention_batch_ran_for",
            field=models.DateField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="channel",
            name="retention_warned_for",
            field=models.DateField(blank=True, editable=False, null=True),
        ),
    ]
