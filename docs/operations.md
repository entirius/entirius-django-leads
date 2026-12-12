---
title: Operations
description: Day 2 — CSV import and its report, the sweep, GDPR export and erasure, retention, running tasks by hand, monitoring.
---

Install-time facts (apps, settings, queue, beat) are in `install.md`. This page starts after the first channel has
stages.

## Management commands

| Command | Flags | What it does |
|---|---|---|
| `manage.py leads_import_csv` | `--channel <idx>` (required), `--file <path>` (required), `--sync` | Creates a batch (`created_by` = `manage.py`). Without `--sync`: stores the file in `LEADS_IMPORT_TMP_DIR` and queues `django_leads.import_csv` (prints `batch N queued`). With `--sync`: imports in the process and prints `batch N <status>: created= matched= skipped=`. Unknown channel → `CommandError`. |
| `manage.py leads_gdpr` | `--email X` (required) and exactly one of `--export PATH` / `--erase`; `--yes` | Export writes the JSON to `PATH` with mode 0600 and prints the modules. Erase prints one line of counts per module. `--email` is normalised and validated (`CommandError` on blank or malformed). The erase confirmation is asked only on a TTY; without one `--yes` is required. |

## Import

### CSV format

UTF-8 (a BOM is accepted), header row required — the batch fails `missing_header` when no header matches a known
column after stripping surrounding whitespace (`" domain "` matches `domain`); values are then read through that
same stripped mapping, so a padded header never imports empty values. Columns (all optional, unknown ones ignored):
`company_name`, `domain`, `website`, `lead_type` (older files: `company_type`, read when `lead_type` is absent),
`industry`, `first_name`, `last_name`, `email`, `job_title`, `language` (ISO 639-1), `legal_basis` (`consent`,
`legitimate_interest`, `contract`), `phone`, `origin` (free text, ≤ 64; fills only an empty origin).

- The company domain is `domain`, else `website`, else the email host; a free-mail host without `domain`/`website`
  is skipped.
- A row without email and without a name creates or matches only the company — unless it has a `phone`: then it
  creates (or, by the phone, matches) a phone-only contact. Phones match normalised: digits only, a leading `+` or
  `00` kept as the country code (`+48 600-000-001` = `0048600000001`); a number without a country code matches only
  the same spelling.
- A `lead_type` that is not an active lead type of the channel (case-insensitive) imports as `UNKNOWN`, not a skip.
- An email whose token is in `ErasedAddress` skips the whole row — no company, no contact. So does a phone of an
  anonymised contact (stored as a `phone-…` token of the normalised number, never the number), even next to a new
  e-mail.
- `attr.<key>` columns fill company attributes, `contact.attr.<key>` columns contact attributes — read only when the
  key is an active definition of the channel for that entity. Values are normalised like an API value (a
  `multiselect` cell is comma-separated, a `bool` cell `true`/`false`/`yes`/`no`/`1`/`0`); a blank cell sets nothing;
  `required` is not enforced by the import. A matched company or contact gets only the keys it does not hold yet.

`description` (free text) fills the company notes; any other column is reported in `ignored_columns`. A file in
another encoding (cp1250, UTF-16 with BOM), with another separator (`;`, tab, `|`) or an `.xlsx` (first sheet) is read
the same way when its header holds these exact names.

### Column mapping (files with their own headers)

A file named the way people name spreadsheet columns (`Nazwa firmy`, `WWW`, `Adres e-mail`, `Imię i nazwisko`, `NIP`)
goes through `POST imports/preview/`, then `POST imports/` with the confirmed `mapping` (`api.md` § Timeline and
imports). The file is read whole: CSV with the separator sniffed from its first lines and the encoding UTF-8 (BOM),
UTF-16 (BOM) or else cp1250; `.xlsx` through openpyxl, first sheet, the first non-empty row as header, cell values as
a CSV export shows them (`48600100200.0` → `48600100200`, dates ISO). Empty rows are dropped, so report row numbers
count non-empty rows. The mapped file is rewritten as the import's own CSV before it is stored — the queued run and
its report are those of an exact-name file.

The proposal for each column, first match wins:

1. the exact column name (`company_name`, `attr.<key>` of an active definition) — confidence 1.0;
2. a custom field whose key or label is the header — 0.97;
3. a word of `services/import_vocabulary.py` (PL / EN / DE synonyms per field, compared without case, accents,
   spaces, `_`, `-`, a plural `s`) — 0.95; a concept without a built-in field (NIP, REGON, KRS, street, city, postal
   code, country, employees, …) goes to a custom field named like it, else it is ignored as `no_crm_field`;
4. a synonym as whole words inside a longer header (`Telefon komórkowy służbowy`) — 0.75 (0.55 for a lone `nazwa`,
   `adres`, …);
5. the values (the first 200 non-empty ones, ≥ 80 % must fit): email, website (scheme, `www.` or a path) or domain,
   postal code `00-000`, NIP and REGON with a valid check digit, phone (7–15 digits), an active lead type
   code, a language code — 0.6–0.8. Values that are clearly addresses, sites or phones overrule a free-text header
   (`Kontakt` full of emails is the email column);

The legal basis is never guessed from values: a header word proposes it, otherwise it is the user's choice. An import
takes only a mapping object (`{column: field | "ignore"}`), never a proposal on trust.

Limits (`install.md` § Settings): `LEADS_IMPORT_MAX_ROWS`, `LEADS_IMPORT_MAX_COLUMNS` and, for an `.xlsx`,
`LEADS_IMPORT_MAX_UNPACKED_MB` of its parts once unpacked; they apply to every import endpoint, the exact-name import
included. A file over a limit, and a corrupt sheet, are a 400. The header must be the first non-empty row: a title row
above it becomes the header.

One field takes one column: the user's choice, then the higher confidence, then the earlier column; the others are
ignored as `duplicate_field`. `full_name` is split (`Jan Kowalski` → Jan / Kowalski, `Kowalski, Jan` → Jan /
Kowalski) and gives way to `first_name` / `last_name` columns.

### How a run works

The API writes the upload to `LEADS_IMPORT_TMP_DIR/<batch_id>.csv` and queues a message carrying the batch id only —
no CSV row passes through the broker. Rows are applied in chunks of `LEADS_IMPORT_CHUNK_SIZE`: ≤ 3 selects (erased
addresses, companies, contacts) and bulk writes per chunk, committed in one transaction together with the counters
and `last_row_done`. A retry (`OperationalError`, 3 retries with backoff) resumes after the last committed row. A bulk
write the database rejects is redone row by row in savepoints. The file is deleted once the batch is `done` or
`failed`, and kept across a retry.

### Running first-stage rules (`run_rules`)

`POST imports/` takes the multipart field `run_rules` (`true` / `false`, default `false`) next to `file`;
`leads_import_csv --run-rules` does the same. With it, every company the import **creates** enters its first stage
with `stage_entered` once its chunk commits — one `evaluate_rules` task on `leads_default` per created company, and
from there the first stage's rules (drafts for review). Matched companies fire nothing. The batch shows `run_rules`
and `rules_queued` (= created companies); size the queue and the reviewers for it before importing a large file.
The rules' `request_audit` and `communicate` act only on `ai` companies, so `run_rules` drafts only with
`contact_mode=ai` (below); other companies get `blocked: contact_mode` runs.

### Contact mode of imported companies (`contact_mode`)

`POST imports/` takes the multipart field `contact_mode` (`phone`, `ai`, `personal`; default `personal`);
`leads_import_csv --contact-mode` does the same. Companies the import **creates** get it (`ImportBatch.contact_mode`);
a matched company keeps its own mode — change it on the card or in bulk. With `ai`, every company the import created
is handed over once its chunk commits (`concept.md` § Contact mode: Activity `note` "contact mode: ai (import)", the
`contact_mode_ai` rules with event `contact_mode_ai:import:<batch>:<time>`), after the first-stage rules when
`run_rules` is on (one draft per company and trigger still holds per event; the handover's own blockers apply).

### Owner of imported companies (`owner_id`)

`POST imports/` takes the optional multipart field `owner_id` (an active staff user, `GET assignable-users/`); it is
stored on the batch. Companies the import creates get that owner; matched companies get it only while they have
none — an owned company never changes hands through an import, and the import writes no `owner:` note. Without the
field created companies have no owner; assign them later with `POST companies/assign/`.

### Report codes

Skipped rows (`{row, reason}`, at most `LEADS_IMPORT_REPORT_MAX`):

| Reason | Meaning |
|---|---|
| `no_domain_no_email` | neither domain, website nor email |
| `freemail_no_domain` | email on a `LEADS_FREEMAIL_DOMAINS` host, no domain or website |
| `invalid_domain` / `invalid_email` | no registrable domain / email fails validation |
| `invalid_legal_basis` | value outside the `LegalBasis` choices |
| `too_long:<field>` | a value longer than its column |
| `erased_address` | the address was erased or anonymised |
| `conflict` / `invalid_value` | the database rejected the row alone (integrity / data error) |

A bad value in an `attr.<key>` / `contact.attr.<key>` cell never skips the row: only that value is dropped and the
batch counts one warning `bad_attribute:<key>` per row in `warnings` (`{reason: rows}`; the key, never the value; a
skipped row counts none). Optional data does not cost a lead.

Sender brand: the channel defines a `select` company attribute `sender_brand` (setting
`LEADS_SENDER_BRAND_ATTRIBUTE`) whose option values are its mailbox brands (`acme`, `beta`), then fills it by the
column `attr.sender_brand` (or the mapping target of the same name), by hand, or in bulk with
`POST companies/bulk-attribute/`. Filter the list with `attr.sender_brand=acme` (needs `show_in_list`).

Columns the import does not read (unknown names, attribute columns without an active definition) are named once
per batch in `ignored_columns` (each header capped at 64 characters), never in the row report; the rows still
import.

File-level failures end the batch `failed` with `{row: 0, reason}` and never raise: `missing_header`, `csv_error`,
`encoding_error`, `no_stages`, `database_error` (after the last retry), `internal_error`, `missing_file` (the worker
cannot see the upload — shared temp dir missing), `legacy_message` (a message from before the id-only contract),
`stale` (the sweep).

### The sweep

Task `django_leads.fail_stale_import_batches` (beat every 10 minutes) returns `{tmp_files, batches, form_leads}`:

1. Temp CSV files older than 24 h are deleted (file mtime, no database needed).
2. `pending`/`running` batches without progress for `LEADS_IMPORT_STALE_MINUTES` → `failed` (`stale`), file deleted.
   This is also what ends a batch whose final `failed` write hit a database that was still down.
3. contact_forms submissions of the last 24 h, older than that cutoff, with neither a `form` nor a
   `form_import_failed` Activity carrying their `lead_id`, are imported once more. A failure records
   `form_import_failed` on the company of the submission's domain when it exists, otherwise it is only logged.
   Submissions skipped by design (free-mail, unknown channel, erased address) are re-tried by every sweep inside
   those 24 h at no effect.

## Templates: attribute placeholders

The draft context of a communicator template carries the company attributes as `attr` and the contact attributes as
`contact_attr` next to the flat keys (`company_name`, `domain`, `lead_type`, `industry`, `hooks`, …, unchanged).
Communicator renders `str.format` placeholders, so a template writes `{attr[size]}` or `{contact_attr[role]}`. Every
active key is present: a key without a value renders empty, a multiselect as a comma-separated list, a bool as
`True` / `False`. A key that is not defined at all also renders empty in a fresh draft, never as a render failure.
Values the site audit filled (`fills_attributes` of the analysis profile) render the same way.

Try a template before a rule uses it: `POST companies/<id>/draft-preview/` renders it (or an unsaved edit of it) for
one company with the context a real draft gets; `GET companies/sample/?n=3&<filters>` picks companies to try it on.
Nothing is saved and nothing is sent.

## A/B tests and audit-filled attributes

- **A/B:** give a `communicate` rule two to five `arms`. Each company draws once and keeps its arm; removing an arm
  makes only its companies draw again. Compare with `GET rules/<id>/results/?date_from=&date_to=` (draws, drafts and
  communicator's counts per arm). Changing a weight affects only companies that have not drawn yet.
- **One draft per company and trigger:** two `communicate` rules that both match a company on one stage no longer both
  draft; order them so the more specific one comes first (its conditions), the general one after. The second's run
  reads `skipped: superseded_by_rule:<id>`.
- **Daily draft quota:** a big `ai` batch is drafted a day's worth at a time. The quota is communicator's
  (`draft_quota_percent` of the sending cap, default 125 %); runs beyond it read `waiting: draft_quota` and the hourly
  `django_leads.draft_waiting` drafts them best score first. `GET drafts/waiting/` shows the count and today's quota,
  `GET companies/?draft_waiting=true` the companies. Score a batch before switching it to `ai` to control the order.
  A channel with nothing drafted and everything waiting: check its send policy (no policy = cap 0) and the beat entry;
  the drain alerts such a channel once a day (`high`, "Drafts are waiting: the daily draft quota is 0"). A wait ends
  by itself after 14 days (`skipped: wait_expired`) and when a `stage_entered` company left the rule's stage
  (`skipped: stage_changed`).
- **Audit-filled attributes:** list the attribute keys in the analysis profile's `fills_attributes` and, optionally,
  place `{attributes_wanted}` in its prompt. A dropped value (wrong kind or option) is the timeline entry `audit
  attribute dropped: <key>`; a value a person set stays and the timeline shows `audit proposes <key>` — accept it by
  setting the attribute by hand.

## GDPR

| Request | Command | API |
|---|---|---|
| Export (art. 15) | `manage.py leads_gdpr --email X --export out.json` | `POST api/leads/v2/admin/gdpr/export/` `{email}` |
| Erasure (art. 17) | `manage.py leads_gdpr --email X --erase [--yes]` | `POST api/leads/v2/admin/gdpr/erase/` `{email}` |

Export: `{email, generated_at, modules}` from every installed app with a `gdpr` module (leads: `Contact`,
`Company`, `Activity`). Erasure is irreversible and runs in one transaction: a `note` "gdpr erase requested" on every
affected company (actor = user or `manage.py`), then every module's hook. Leads remembers the token even when no
contact matches (so a later import or form cannot re-create the address), anonymises the contacts (their attributes
cleared — contact attributes are personal data and are part of the export) and scrubs their Activities. Company
attributes are company data and stay. After commit `contact_anonymised` makes communicator suppress the token on every channel.

A blank address is refused everywhere — it would match every contact without an email.

## Retention

Task `django_leads.anonymise_inactive` (daily, `QueueOnce`) returns anonymised contacts per channel idx. A contact is
selected when it is not anonymised yet, its company's `last_activity_at` is older than `Channel.retention_days`
(null → `LEADS_RETENTION_DAYS`) — a company with no Activity at all is never picked — the company is not in a `won`
stage, and the contact has no Activity of its own after the cutoff. Shorten or lengthen per channel with
`retention_days` in Django admin.

**Cadence** (`Channel.retention_batch`, Django admin): the daily task follows it per channel.

- `quarterly` (default): one batch on 1 January, 1 April, 1 July and 1 October, as of 00:00 of that day in the
  channel timezone (communicator's channel of the same idx; else `TIME_ZONE`). The first daily run within 14 days
  before it (`WARNING_DAYS`) counts the contacts and companies that would go and notifies the role `LEADS_NOTIFY_ROLE`
  through django_notifications (severity `medium`, subject `leads.Retention:<date>`, title `Retention on <date>: N
  contacts of M companies`); with nothing to anonymise it notifies nobody. Only a warned batch runs: a quarter day
  reached without its warning (the channel became quarterly that very day) waits for the next quarter. A batch the
  beat missed runs on a later daily run within 7 days (`CATCH_UP_DAYS`), still as of its quarter day.
  `Channel.retention_warned_for` / `retention_batch_ran_for` record the batch day warned about and the one that ran.
  A warning django_notifications did not deliver (not installed, no channel) is not recorded: the log has `retention
  warning ... not delivered` and the next daily run tries again; without a delivered warning the batch does not run.
  A channel whose run raises is logged and alerted (`high`, `leads.Retention:failed:<day>`); the other channels run.
- `continuous`: every daily run anonymises as of its own clock, without a warning (the behaviour before F12).

The due set is always computed from `last_activity_at` at batch time: any activity on a company before the batch (a
call logged, a mail, a note) takes its contacts off — nobody has to "save" a company by hand. The CMS shows them with
the company list filter `retention_due=true` and the counts with `GET retention/next-batch/` (a dry run). A two-year
retention is `retention_days = 730` on the channel (configuration, not code).

## Running tasks by hand

| Need | Production shell | Development (`ENVIRONMENT=development`) |
|---|---|---|
| Import without a worker | `leads_import_csv --sync` | `POST test/import-now/` (takes `mapping` too) |
| Evaluate rules now | `rule_service.evaluate_rules(company, trigger, stage=…)` | `POST test/evaluate/` |
| Rotation scan | `tasks.rotate_unresponsive.delay()` | `POST test/rotate-now/` (this channel) |
| The daily retention run at a given clock (cadence, warning, batch) | `tasks.anonymise_inactive.delay(as_of="<ISO>")` | — |
| Anonymise idle contacts now, whatever the cadence | `retention_service.anonymise_inactive(timezone.now())` | `POST test/anonymise-now/` `{as_of}` (every channel) |
| Sweep | `tasks.fail_stale_import_batches.delay()` | — |
| Intel analysis retry | `tasks.retry_failed_analyses.delay()` | `POST test/retry-analyses/` (every channel) |

**After a toolbox outage** analyses ended `analysis failed: <code>`. A transient failure (`ToolboxConnectionError`,
`ToolboxTimeoutError`, HTTP 5xx) leaves its claim `intel:<audit>:<run>` in `retry`; the beat
`retry_failed_analyses` runs it again once `status()` is `configured`, while the audit is still valid (completed or
partially completed, not expired — otherwise the claim fails `audit_invalid`), at most `LEADS_INTEL_RETRY_LIMIT`
times. A success writes `intel analysed` and evaluates the `intel_ready` rules as the first run would have. The
alert fires on the first failure and on the one that ends the retries. Budget, model, schema and auth failures
fail the claim at once. Drafts that failed during the outage are communicator's (`retry_failed_drafts`).

**With the toolbox switched off** (`AI_TOOLBOX_ENABLED = False`) nothing fails and nothing alerts. An analysis is
skipped (`analysis skipped: AI toolbox disabled`, claim `retry`, no failure counted) and `retry_failed_analyses`
runs it once `status()` is `configured`. A rule or a manual `communicate/` with an AI template records
`skipped: AI toolbox disabled` (the rule run is `skipped`, the API answers 503); a rotation waits in `retry` for
`LEADS_ROTATION_RETRY_HOURS`. `ai_pick` falls back to the first eligible contact. Static templates draft as usual.

Rules and rotation request real drafts; with `ai_pick` or an analysis they call the toolbox and spend its budget.

## Monitoring

| Signal | Where | Meaning |
|---|---|---|
| `ImportBatch.status = failed`, `report[row=0].reason` | `GET imports/<id>/`, Django admin | file-level failure; `missing_file` means service and worker do not share `LEADS_IMPORT_TMP_DIR` |
| Activity `analysis failed: <code>` + medium notification | company timeline, notifications | toolbox error (`code`), `no_profile`, `schema` (answer without `hooks` list / `platform` string) |
| Activity `rule error: <class>`, run `skipped` | timeline, `rule-runs/` | unexpected exception in a rule; details in the log (`leads: rule … failed`) |
| run `detail = outcome_unknown` | `rule-runs/` | a worker died mid-call; never retried — decide by hand |
| Activity `skipped: no clause set` / `skipped: no legal basis` | timeline | agreements has no clause set for the basis and language |
| Activity `analysis skipped: AI toolbox disabled` / `skipped: AI toolbox disabled` | timeline | `AI_TOOLBOX_ENABLED` is `False` — deliberate, no action; analyses and rotations resume once it is on |
| Activity `no unresponsive stage` + log `channel … has no unresponsive stage` | timeline, log | add a stage with `kind=unresponsive`; the thread rotates on the next scan |
| Activity `rotation_gave_up` | timeline | `LEADS_ROTATION_MAX_FAILURES` attempts without a draft |
| Activity `legal_basis_conflict` | timeline | an import or form proposed a different basis than the recorded one; resolve with PATCH |
| Log `django_notifications not installed — leads alerts are logged only` | log, once per process | replies and failures raise no notification |
| Log `leads: receiver … failed` | log | a signal receiver raised; the sender was not affected |
| Activity `handover skipped: conversation_exists` / `conversation_in_progress` | timeline | the switch to `ai` found a reply, a mail sent in the last 30 days (`CONVERSATION_RECENT_DAYS`), an unsent message or a running / paused sequence: a person decides whether to write |
| run `waiting: draft_quota`, `GET drafts/waiting/` | `rule-runs/`, the CMS | the daily draft quota is used up; the hourly drain drafts the rest — a count that never falls means no beat entry or a channel without a send policy |
| Log `leads: draining the draft wait of channel … failed` | log | the communicator configuration of the channel is broken (timezone, country); the other channels drain |
| run `skipped: handover mode_changed` | `rule-runs/` | a later mode switch overtook the queued handover — expected after quick switches |
| Activity `audit attribute dropped: <key>` / `audit proposes <key>` | timeline | the analysis answered a value the attribute refuses / a person's value differs |

Prompts and rendered prompts never reach logs, Activity data or API lists.
