# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.
"""Daily draft quota (F10): rule run outcome `waiting` and a partial index for the drain (oldest wait first).

The index is built `CONCURRENTLY` on PostgreSQL (no write lock on a large rule run table during a deploy), so the
migration is not atomic; other databases (the sqlite test run) build it the plain way."""

from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class AddIndexConcurrentlyOnPostgres(AddIndexConcurrently):
    def database_forwards(self, app_label, schema_editor, from_state, to_state) -> None:
        if schema_editor.connection.vendor == "postgresql":
            super().database_forwards(app_label, schema_editor, from_state, to_state)
        else:
            migrations.AddIndex.database_forwards(self, app_label, schema_editor, from_state, to_state)

    def database_backwards(self, app_label, schema_editor, from_state, to_state) -> None:
        if schema_editor.connection.vendor == "postgresql":
            super().database_backwards(app_label, schema_editor, from_state, to_state)
        else:
            migrations.AddIndex.database_backwards(self, app_label, schema_editor, from_state, to_state)


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("django_leads", "0022_retention_batches"),
    ]

    operations = [
        migrations.AlterField(
            model_name="rulerun",
            name="outcome",
            field=models.CharField(
                blank=True,
                choices=[
                    ("fired", "Fired"),
                    ("skipped", "Skipped"),
                    ("blocked", "Blocked"),
                    ("cooldown", "Cooldown"),
                    ("waiting", "Waiting"),
                ],
                default="",
                max_length=16,
            ),
        ),
        AddIndexConcurrentlyOnPostgres(
            model_name="rulerun",
            index=models.Index(
                condition=models.Q(("outcome", "waiting")), fields=["fired_at"], name="leads_rulerun_waiting"
            ),
        ),
    ]
