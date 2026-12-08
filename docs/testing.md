---
title: Testing
description: Which test file covers what, and the BDD and e2e suites in the entirius-zeno harness.
---

## Module suite

`make test` — pytest + pytest-django, one `tests/settings.py`: `DATABASE_URL` when set (CI, zeno),
else sqlite in memory (CI runs PostgreSQL). The import query ceiling is exact only on PostgreSQL: in the
entirius-zeno harness run
`make module-test MODULE=entirius-django-leads` (the same suite inside the service container).
Nothing leaves the process: `ToolboxClient` is patched in the services that call it, and `communicate()`
(with the agreements footer) is patched where a test only needs the call. `ENVIRONMENT = "development"` routes the `test/` endpoints.
Every test has room in the daily draft quota (the autouse `draft_quota` fixture stubs communicator's
`remaining_today`; set `draft_quota.remaining` to pace). Companies are `personal` by default; the suites about automation (`test_rules`, `test_pipeline`, `test_conditions`,
`test_import_rules`, `test_recipient_check`, `test_referral_request`, `test_rules_api`) use the `ai_companies` fixture
(companies saved one by one are created `ai`) and their imports name `contact_mode=ai`.

`tests/test_openapi.py` fails on any schema warning; run it after touching a view or schema. `docs/openapi.yaml` is
exported from the service (`manage.py spectacular`) and filtered to `/api/leads/` — regenerate it with the API.

| File | Covers |
|---|---|
| `test_normalisers.py` | registrable domain (`.test`, no network), email normalisation |
| `test_services.py` | upserts fill empty only, first stage, whitelists, `transition_stage` timeline + signal on commit only, stage in use, consent without ref, concurrent form submissions → one company |
| `test_import.py` | report counts and dedup, skip reasons, overlong values, file-level failures, resume without replay, no CSV retained, capped report, legal-basis proposal and conflict, bulk-write fallback, 5 000 rows with a query ceiling, the command |
| `test_import_mapping.py` | U17 column mapping: PL / EN / DE header words, concepts without a field, values (email, domain, website, phone, NIP, postal code), custom fields, conflicts and `full_name`, cp1250 + `;`, UTF-8 / UTF-16, xlsx, file errors, the C9 file `name,domain,email`, queued import with `column_mapping`, unchanged exact-name import, bad mappings, preview rows and warnings, `mapping=auto` refused, legal basis never proposed from values, file limits (rows, columns, unpacked size, far cells, corrupt sheet) |
| `test_import_transport.py` | id-only task message, temp files deleted, `legacy_message`, sweep of temp files and stale batches, DB down on the final write |
| `test_bridge.py` | form lead → contact after commit, no consent, no lead creation rule, consent string values, free-mail and unknown channel, idempotent retry, broker down, sweep retry and `form_import_failed`, erased address |
| `test_rules.py` | primary draft, no email, `do_not_contact` before `communicate()`, cooldown, `require_email`, gate refusals of manual communicate, zero hooks, request-audit rule, rule errors, missing clause set, toolbox switched off (manual communicate 503, rule `skipped` without cooldown) |
| `test_contact_mode.py` | contact mode: defaults (form, import, manual create), the gate on rule actions per mode, `score` in every mode, automated vs person drafts, manual endpoints in every mode, rotation, `recipient_check` / `draft_retry_requested` / `follow_up_requested` by message origin, reviewer edits keep the origin, timeline note, handover (rules after commit, any open stage, skip reasons, cooldown, through a reused fresh audit), switch away (sequences stopped, only unsent automated drafts withdrawn), deal → personal, card / bulk / import / upload option; `contact_mode` and `has_phone` list filters, list phone without a query per company, `contact_mode` and `phones_count` facts, a `contact_mode_ai` rule with conditions, phone-only import rows; review fixes: `ai` → `personal` → `ai` inside the cooldown drafts again after the real withdrawal, `recipient_check` writes nothing on a read, an `ai` import hands over its created companies after commit, `conversation_exists` (reply, sent 10 / 31 days ago), paused sequence in progress, stale handover in the worker (`mode_changed`, a person wrote), follow-up receiver errors propagate, the `automated` flag over the actor, `db_default`, bulk reads the rule once and queues per company after commit, bulk away stops sequences, phone spellings match, an erased phone stays out; only a GDPR erasure remembers a phone (HMAC), which drops only the contact on import |
| `test_ab.py` | one draft per company and trigger (superseded run and Activity, a rule that drafted nothing does not supersede, audit and score unaffected, contact-mode gate first, redelivery keeps the winner); A/B draw by weight, sticky arm and the draft's `ab` data, redraw after an arm is removed, rules without arms, the `0021` data migration, `rule_draws` on the card, arms API (validation, response, PATCH back to one arm), results per arm with real communicator templates, messages and replies, reversed range; a removed arm redraws only a draw without a draft |
| `test_audit_fill.py` | audit findings as attributes: the request asks for the profile's keys (prompt and schema), none without `fills_attributes`, filled / dropped values, a person's value kept with a proposal, audit overwrites its own value until a person sets one, `attr.<key>` conditions and `{attr[key]}` context, profile API validation |
| `test_draft_quota.py` | daily draft quota (stubbed `remaining_today`, conftest `draft_quota`): drafts stop at the quota and the rest waits, the waiting rule is the writer, only drafts ask, a draft in flight and a rotation in flight hold a slot, drain order (score, null last, oldest wait), no room moves nothing, the task, a broken channel, drops at drain (left `ai` by any path, conversation started, another rule's draft, switched-off rule), a switch away ends waits, a failing draft, the rotation waits without a failure and is due at once, `drafts/waiting/` count and list filter, communicator's quota on a frozen channel clock, staff only, waits dropped `stage_changed` / `wait_expired`, the zero-quota alert once a day, settings areas of the workbench and the team report, the concurrent index of `0023` |
| `test_workbench.py` | `draft-preview/`: the real draft context, unsaved content without a saved version, the named contact, refusals by field (template, contact, placeholder, version), toolbox status, staff only, nothing saved; `companies/sample/` within the filters and `n` bounds |
| `test_pipeline.py` | `ai_pick` with stored reason, invalid pick fallback, analysis and `intel_ready`, empty sources, redelivery pays once, prompt injection, no toolbox call inside a transaction, locking vs opt-out, rotation, communicator receivers, won seam with and without accounts, intel retry after a toolbox outage (transient vs permanent, attempts cap, unreachable toolbox, expired audit, taken claim, no call inside a transaction, dev endpoint), toolbox switched off (analysis skipped then run after enabling, pick fallback, rotation waits in `retry`) |
| `test_retention.py` | retention selection and anonymisation, token blocks re-import, GDPR export/erase across modules, hook registry, API and command, blank email refused, concurrent erase + retention, hash and token parity with the communicator and agreements copies, connector registry |
| `test_erased_address.py` | an erased / anonymised address is refused by `POST contacts/`, the first-email `PATCH`, `create_contact`, `update_contact`, `upsert_contact` (form path) and both import paths |
| `test_upgrade_migrations.py` | PostgreSQL only: the schema is wound back to leads 0.4.0 (`0007`), rows written, `check` and `migrate` to head; rows survive, backfills of `0009` / `0017` / `0018` hold, a deal and its timeline entry survive `0017` |
| `test_admin_api.py` / `test_rules_api.py` | auth (403 for customers), filters, sort allowlist, conflicts, PATCH whitelists, stage delete 409, contacts (remove = delete or anonymise, one primary), uploads, consent ref, rules and profiles CRUD, prompt never listed, development endpoints and their 404 |
| `test_stage_events.py` | event → stage map: `reply:<class>` → `reply` fallback, null target, no row, won / lost and forward-only guards (table), `first_sent` (first send only, never backwards), replies by class and alert severity, `sequence_finished` then rotation, API, `on_reply` data migration and its reverse |
| `test_do_not_contact.py` | `opt_out` and `set_do_not_contact` with communicator suppressions, confirmed opt-out under `channel` and `install` scope, reviewer skip, hard bounce, wrong-person reply, gate reasons in order with `can_mail`, `mailable` endpoint |
| `test_mail_block.py` | `mail_block` of every reason of the send check equal to the first reason of `mailable/`, on the list, the company card and one contact; without a communicator channel; the same query count for any page size; `company_name` on a rule run in one query for the page, runs of a deleted company gone |
| `test_import_rules.py` | `run_rules`: one evaluation per created company, none without the flag, none extra on a resumed run, rolled-back bulk write, drafts for created companies, upload field, batch report, command; `origin` column and filter |
| `test_attributes.py` | every attribute kind valid / refused / null removes, required on create and patch, definition rules (built-in key, options, kind fixed once used, delete in use), attributes API, company and contact values, list filter with a query budget and the GIN index (PostgreSQL), `fields/`, facts, GDPR export / anonymise / erase of contact attributes |
| `test_conditions.py` | every op against text, number, select, multiselect, bool, date and attribute facts (table), missing values, validation at save, a failing condition skips without cooldown, CSV-imported select drives a rule for matching companies only, template context `attr` / `contact_attr` with a missing key rendering empty |
| `test_scoring.py` | threshold boundaries, sum of matching rules, disqualifier → S4, profile validation and CRUD, `score/` stores the result and the timeline reasons, 409 without a profile, rule action `score`, `segment` filter and `score_points` sort within a query budget |
| `test_sender_brand.py` | sender brand as the `sender_brand` company attribute: `mailbox_brand` of drafts and compose (through the real communicator `compose`), `companies/bulk-attribute/` (set, clear, only changes counted, other keys kept, refused value, unknown / inactive / foreign-entity key, required key, limit, foreign channel changes nothing, staff only), import that drops a bad cell and counts a warning |
| `test_owner.py` | owner picker (active staff only, service users left out, search, cap of 50, `{id, username, name}` only), manual create defaults to the caller, patch set / clear with `owner:` notes, a non-staff or inactive owner refused, bulk assign (only changes, over 200 or a foreign company → 400), list filter `me` / `none` / id, `owner__username` sort, constant list query count (50 companies, 5 owners), import with and without `owner_id` (bulk and slow path), reply alert to the owner only / to the role, no-op without notifications, `mailbox_user_id` of drafts |
| `test_import_attributes.py` | two attribute columns and a contact column, ignored headers reported once, bad value skips the row, matched company filled for missing keys only |
| `test_funnel.py` | funnel numbers on a fixed timeline, a creation entering the first stage, origin and date filters, fixed query count, endpoint |
| `test_bulk_filter.py` | bulk owner / attribute / contact mode by the list filter: every matching company, `skipped`, 409 on a changed count (nothing written), `owner=me`, the list's query accepted as it is (strings, paging, nulls), ids xor filter, unknown key / refused filter / over the cap → 400, chunks, a company deleted after the selection, chunk within every writer's limit, `attr.<key>` filter, the contact mode's handover effects, `selection_token` and 409 `selection_changed`, a chunk failing after a commit lands in `failed`, row locks in id order |
| `test_retention_batches.py` | quarterly retention on the task's clock: warning once 14 days before (to the role, nothing when nobody goes), the batch on the quarter day only and in the channel timezone, no batch without its warning, catch-up window, activity keeps contacts, continuous cadence, next batch, `retention_due` list filter, `retention/next-batch/` dry run and access, `test/anonymise-now/` ignores the cadence, an undelivered warning is tried again, one failing channel does not stop the run |
| `test_team_report.py` | team activity per person and Warsaw day: calls / tasks done / meetings from django_todo (system actors and out-of-range days left out), handovers to `ai` (card and bulk), communicator draft counts by user id (mocked contract and the real empty answer), a channel unknown to communicator, range validation (forward, ≤ 92 days, required), staff only, bounded query count, `calls_by_result` (a call without a note still counts), a done phone task moves a New company like `first_sent` |
| `test_recipient_check.py` | `recipient_check`: every reason of `block_reasons` refuses an approval with its sentence, do-not-contact without a contact, foreign thread, two queries; the wrong-person flag withdraws waiting drafts |
| `test_deals.py` | deal stages (order, unique key, delete / kind refused while in use), opening (first open stage, owner and currency defaults, timeline), amounts (string round trip, floats, decimals, digits, negative, no currency), update whitelist and contact of the company, open → won → reopened → lost with the signal, lost reason 400, no lost stage 409, delete only open, a deleted contact keeps the deal, list filters and sort, board order / per-currency totals / column limit / owner, query counts of list and board, company card counts and deals, deal timeline, deal attributes and `fields/?entity=deal`, default currency, deal tasks on the timeline and `open_tasks`, archive (closed only, twice, restore, timeline events, no update / owner / reopen / delete while archived, out of the lists, board and counts, `archived=true` without extra queries, the funnel unchanged) |
| `test_activity_words.py` | `subject_label` = company name on drafts and hand-written mail; reply alert title in words and `REPLY_ALERTED` (notifications installed / absent, a company of no one); activity `data` of the CRM features (reply, tasks incl. reopened, composed, sequence stopped / paused, deals, owners, bulk assign); import `ignored_columns` and `automation_started_count` |
| `test_version.py` | `__version__` of `django_leads` equals the `pyproject.toml` version |
| `test_history.py` | the channel history: every entry carries its channel, `activities/` filters (actor, kind, day range), the person filter and `activities/actors/`, a settings change as an entry, migration 17 reversible |
| `test_referral_request.py` | a communicator referral request may go to a wrong-person contact, every other reason still refuses it |
| `test_tasks.py` | a task per reply class (table), the interested task's note, no task for the other classes, owner and due now, dedup, `resume_days`, a newer reply / opt-out / anonymisation cancelling the "come back" task, no-op without `django_todo`, a failing creation keeping the reply, timeline of person-created, done and cancelled tasks, other subjects and channels ignored, channel settings API, GDPR export and scrub (skipped without `django_todo`) |
| `test_compose.py` | compose through the owner's mailbox after the gate, an opted-out contact refused with one `blocked`, answering a reply, a reply of another company or contact, no communicator channel, no clause set, bad requests, staff only |
| `test_openapi.py` | `spectacular --validate --fail-on-warn` over `django_leads.urls` |

## BDD in zeno

In the entirius-zeno harness: `make seed`, `make bdd`, `make e2e-funnel`, `make e2e-accept` run the Emporium test
package, `features/leads/` (read-only from this repo). Needs `make dev`, `make seed` (`SEED OK`),
`make mail` and the AI toolbox up (`make toolbox-check`).

| Feature | Covers | One-shot |
|---|---|---|
| `leads_import.feature` | CSV import, form leads, consent | no |
| `leads_pipeline.feature` | rules, outreach gate, recipient pick, rotation | `@leads-oneshot` on rotation |
| `leads_gdpr.feature` | retention, GDPR erase | `@leads-oneshot` on both |
| `leads_funnel.feature` (`@funnel`) | reference scenario: CSV → audit → draft → review → send → reply → escalation, blocked contact | `@leads-oneshot` (whole feature) |

```bash
make bdd TAGS=@leads           # all leads features
make seed && make bdd TAGS=@funnel
```

A one-shot scenario consumes its data (rotation, anonymisation, erasure, the funnel import and reply); re-running it
needs a fresh `make seed`.

## End-to-end

- Mode B: `make e2e-funnel` — Playwright over the admin CMS (`e2e/cms/test_leads_funnel.py` in emporium), phone
  emulation then desktop, after `make bdd TAGS=@funnel` on a fresh seed.
- Mode C: `make e2e-accept` — AI-tester acceptance run over the CMS.
- Modes, prerequisites and failure triage: the portal guide `guides/leads-end-to-end-testing.md` (entirius-docs).
