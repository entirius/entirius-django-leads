---
title: Gotchas
description: The one list of rules that bite — read before touching imports, rules, the outreach gate, receivers or GDPR.
---

Install-time traps (shared temp dir, `leads_default` queue, beat schedule, celery-once) live in `install.md`. Each
item below: the rule, then where it is enforced.

## Contracts

- **Never rename the package, the app label or the table prefix `django_leads`**, and never edit a released
  migration — both are schema contracts.
- **Settings are read once, at import** (`django_leads/settings.py` is `getattr` at module level, and tasks take
  their queue at decoration). `override_settings` does not reach them: tests monkeypatch `django_leads.settings`
  attributes. That patch reaches only code that reads `leads_settings.X` through the module; `alert_service`
  (`LEADS_NOTIFY_ROLE`) and `intel_service` (`LEADS_ANALYSIS_MAX_HOOKS`) import the value and ignore it.
- **`Activity` is written only through `activity_service`** — it moves `Company.last_activity_at`, which retention
  reads. A bulk `Activity.objects.create` elsewhere makes a company look idle.
- **Leads has no history purge.** The History journal keeps its entries; retention is the GDPR one (anonymisation of
  idle contacts), nothing deletes entries by age.
- **Two retention entry points.** The daily task `anonymise_inactive` (`retention_service.run_scheduled`) follows each
  channel's cadence — on a `quarterly` channel it anonymises nothing outside a warned quarter day; a test that wants
  contacts gone now calls `retention_service.anonymise_inactive(as_of)` or `POST test/anonymise-now/`. Never compute
  the due set from anything but `last_activity_at` at batch time: storing it would ignore work done after the warning.
- **Bulk by filter goes through `list_companies`.** A new list filter is automatically a bulk filter; a filter added
  to the list view only (not to `CompanyListQuery` / `list_companies`) is a 400 in the bulk body. A new list-only query
  key (like `selection_token`) goes into `FILTER_IGNORED_KEYS`, or a bulk body copied from the list URL is a 400.
  Bulk writers `select_for_update` with `.order_by("pk")`; without it two overlapping actions deadlock.
- **`transition_stage` is the only stage change.** Setting `company.stage` directly skips the timeline and
  `stage_entered`, so no rule runs. Django admin keeps `stage` read-only and cannot add companies for that reason.
- **Leads never writes a communicator `Message` or a contact_forms `Lead`** — drafts go through `communicate()`,
  hand-written mail through `compose()`, submissions are only read.
- **`utils/emails` token functions are copied, not imported,** into communicator and agreements. A change here
  without the copies breaks suppression; `tests/test_retention.py` pins all three.

## Import

- **A lead type is a code, not a foreign key.** `Company.lead_type` keeps the string even when the `LeadType` row
  turns inactive; only the filter, create/patch, the import and the intel guess check `lead_type_service.active_codes`.
  The code is fixed after create (companies and communicator template audiences hold it) and a type in use cannot be
  deleted — deactivate it instead.

- **No CSV content in the broker, the database or the logs.** The task message is the batch id; the report keeps row
  numbers and reason codes only. A new skip reason is a code, never the offending value.
- **A mapped import is rewritten before it is stored.** `import_mapping_service.prepare_import` turns any upload with
  `mapping` into the import's own CSV, so `run_file` reads one format; a new import field is a `CandidateRow` field,
  a `BUILTIN_FIELDS` entry and a `FIELD_SYNONYMS` entry — never a branch in the run. Without `mapping` a UTF-8 file is
  stored as it came (the exact-name import must not change).
- **Only `OperationalError` may leave `run_file`** — it is the task retry. Anything else must end the batch
  `failed` with a code; a batch left `running` waits for the stale sweep.
- **A chunk's counters and `last_row_done` commit with its rows.** Moving the progress save outside the chunk
  transaction makes a retry replay or skip rows.
- **The per-chunk query budget is ≤ 3 selects plus bulk writes** (L-05). Per-row lookups belong in `Lookups`
  (fetched once per batch) or in the chunk prefetch.
- **`upsert_company` / `upsert_contact` write no Activity.** Callers (import, form) record their own — an extra
  Activity there doubles every timeline.
- **`legal_basis` is never filled by `fill_empty`** — only `propose_legal_basis` (import, form) or `set_legal_basis`
  (operator). `consent` without a `consent_ref` raises `ConsentRefRequired`.

## Attributes, conditions and scoring

- **`attributes` is written only through `attribute_service`** (`initial`, `apply`, `fill_missing`, the import's
  `clean_value`). It is never in an `EDITABLE_FIELDS` whitelist and never set from a request dict.
- **Decisions read facts, not columns.** Rule conditions, scoring and the template context go through
  `fact_service.facts`; a new built-in fact is added there (`BUILTIN_KINDS`), never read ad hoc.
- **A condition naming an unknown field is refused at save** (`condition_service.check_all`), never at run time. A
  definition deactivated later reads as an empty fact — the condition then fails (only `ne` / `empty` hold).
- **`attributes` is merged on the locked row.** A patch re-reads the JSON under `select_for_update`
  (`attribute_service.apply_locked`), and the import chunk locks the companies and contacts it prefetches (company
  first) because `bulk_update` writes the JSON back whole.
- **The list filter is a containment lookup** (`attributes__contains`) so the GIN index serves it; an
  `attributes__<key>` lookup would scan.

## Rules, gate and paid calls

- **Automation reaches only `ai` companies; a person's action reaches every company.** A new automated path checks
  `Company.contact_mode` on the locked row and records `blocked: contact_mode`; a new person path never does. The
  actor is the origin of a draft: `rule:<id>` and `system` (the rotation) are automation, any other actor a person — a
  new automated caller of `request_draft` uses one of them, and a person's username must never be `system`. The DRAFT
  Activity stores the answer as `automated`; readers take the flag first and the actor only for older Activities.
  `recipient_check` also runs on reads of the approval list: record its Activity only for a message on its way.
  `contact_mode` has one writer, `contact_mode_service` (switch effects, timeline note); it is never in a whitelist.
- **The `intel_ready` event carries the last contact mode change** (`audit:<id>:<changed_at>`): drop it and a
  handover through a reused audit finds the old run and drafts nothing.
- **A handover is checked twice: at the switch and in the worker.** The worker requires the event to end with the
  company's current `contact_mode_changed_at` and re-runs `handover_blocker` on the locked row; a bulk switch queues
  up to 200 tasks and a person may write meanwhile. Withdrawing a draft on a switch away from `ai` stamps its run
  `withdrawn_at` — keep that, or the cooldown blocks the next handover.
- **One draft per company and trigger is per evaluation.** `rule_service` passes the writer through the loop; a new
  `communicate`-like action that drafts must count as a writer (`_writer`), and a run that did not draft must not.
- **Every automated draft asks the quota under the channel lock.** A new automated drafting path calls
  `draft_quota_service.has_room` inside the transaction that writes its claim (company lock first, then the channel)
  and must leave a claimed row without a message while it drafts, or two workers take the last slot twice. A waiting
  run resumes only through `rule_service.resume_waiting`, which runs every check again.
- **An A/B draw is final.** `RuleDraw` is written once per (rule, company) and never redrawn while its arm is in the
  rule; never redraw on a weight change, or a company switches arms mid-sequence and the results mix. A draw that has
  a draft is never rewritten even when its arm left the rule (the results would lose their history).
- **The audit never overwrites a person's attribute value.** `attribute_sources` marks audit values; every writer for
  a person (`update_company`, `set_attribute_many`) must clear the mark, else the next audit overwrites their value.
- **The outreach gate runs only inside `outreach_service.request_draft` and `compose_message`,** on locked company
  then contact rows. A new outreach path calls one of them; it never checks `block_reason` itself and never calls
  `communicate()` or `compose()`.
- **Only `services/task_bridge.py` (and `signals/`) import `django_todo`.** Every bridge call is a no-op without it;
  a new caller goes through the bridge, so the module stays optional.
- **Lock order is company, then contact** everywhere. The reverse deadlocks against a concurrent draft.
- **No toolbox call inside a transaction or under a row lock** (`test_no_toolbox_call_inside_atomic`). Claims are
  committed before the paid call and completed after it.
- **A claim is never retried after `LEADS_CLAIM_STALE_MINUTES`** (`outcome_unknown`): the call may have been paid.
- **Only a transient toolbox failure or a switched-off toolbox leaves an intel claim in `retry`**
  (`intel_service.is_transient`, `AnalysisSkipped` — the latter counts no failure). The retry
  takes the claim `retry → claimed` by compare-and-set before its one completion; a `claimed` retry that never
  finishes stays claimed — never re-run.
  Rotation's `retry` state is the only automatic second attempt, and only after no draft was produced.
- **Skipped, blocked and cooldown runs never start a cooldown.** Counting them would silence a company after one
  missing email.
- **`event` dedupes redelivery; an empty `event` does not.** `test/evaluate/` passes none, so calling it twice runs
  the rules twice (cooldown still applies to fired runs).
- **`StageRule.require_legal_basis` has no effect** and is not exposed by the API — the gate is the only legal-basis
  decision.
- **An import fires first-stage rules only with `run_rules`.** Without it a created company sends no `stage_entered`
  (rules run after a transition or through `test/evaluate/`). With it every created company costs one
  `evaluate_rules` task, sent after its chunk commits: a rolled-back chunk or bulk write fires nothing, a matched row
  never fires, a redelivered event is deduped by `event`.
- **`opt_out_at` and `do_not_contact` have one writer each** (`contact_service.opt_out`,
  `company_service.set_do_not_contact`); a direct write skips the communicator suppression. `do_not_contact` is not in
  `update_company`'s whitelist.
- **A stage moves on an event only through the map** (`stage_event_service.apply` → `transition_stage`); it never
  leaves `won` / `lost`. There is no `Stage.on_reply` any more.
- **Profile prompts and rendered prompts never reach logs, Activity data or API lists.** Company and site values go
  into prompts only wrapped by `utils/prompts.as_data`.

## Deals

- **Company stages and deal stages are different tables and services.** Never reuse `Stage` / `stage_service` for a
  deal, and never move a company when a deal is won — the company's stage map stays independent.
- **`deal_service.transition` is the only deal stage change;** `owner_service.set_deal_owner` the only owner change.
  `stage`, `owner`, `company` and `closed_at` are never in the update whitelist.
- **Amounts are `Decimal` end to end** and strings in the API; a JSON number is refused (it would pass through a
  float). Totals are grouped by currency — never add two currencies, never sum amounts in Python.
- **The board and the lists must not query per deal or per stage:** `select_related` of company, contact, owner,
  stage and currency; one aggregate for totals, one windowed query for the first 25 deals per stage, one query for
  open tasks (`task_bridge.open_counts`). `test_deals.py` compares query counts.
- **No personal data in deal titles or lost reasons.** GDPR erasure scrubs contacts and their tasks, never deals; a
  contact anonymised or deleted only clears `Deal.contact`.
- **`deal_service.update` saves only the patched columns** (`update_fields`). A full `save()` of a deal loaded
  before a concurrent transition writes the old stage back.

## Receivers

- **Every receiver defers with `signals/_deferred.after_commit` and never raises into the sender,** with
  `dispatch_uid="django_leads.<name>"`. A receiver that raises would roll back a communicator send or a form
  submission. The one exception is `reply_received`: communicator sends it after its own commit with `send_robust`
  and reads the answer, so `handle_reply_received` runs at once, catches and logs every error itself and answers
  `REPLY_ALERTED` only when its alert went out — answer it before the alert and a failed alert leaves no bell entry.
- **Only `subject_ref` `leads.Company:<int>` and `leads.Deal:<int>` belong to leads** (`utils/refs`); other modules'
  threads and tasks share the signals. A deal's task is written on the deal's company, only for the deal's channel.
- **GDPR hooks are discovered at call time** (`gdpr/registry.discover`), never in `ready()`. A `gdpr` module missing
  either hook raises `ImproperlyConfigured` on the first export or erase, not at boot.

## GDPR and retention

- **Rows are never deleted** — anonymisation clears personal fields and keeps company, stage and timeline. The one
  delete is an operator removing a contact nothing used (`contact_service.remove_contact`); a used one is anonymised.
- **A blank email must never reach `contacts_of_email`** — it would match every contact without an address; it raises
  `ValueError`, and the command and API validate first.
- **`anonymise_contact` re-reads the contact `select_for_update(of=self)` and skips one already anonymised,** so erase
  and retention racing write the Activity and send `contact_anonymised` once.
- **`LEADS_ANONYMISED_DOMAIN` must be one value across leads, communicator and agreements** — the token is compared
  as a string.
- **A company without any Activity is never picked by retention** (`last_activity_at` null).

- **Only a GDPR erasure remembers a phone** (`anonymise_contact(..., erase_phone=True)`); the token is an HMAC keyed by
  `SECRET_KEY` (`utils/phones.phone_token`), so a key rotation forgets every remembered phone. Never store a plain hash
  of a phone: the number space is small enough to try every number.

- **Migration `0023` is non-atomic** (`AddIndexConcurrently` on PostgreSQL). Never add another operation to it, and
  never run it inside a wrapping transaction.

## API

- **Named 409 bodies differ from handler 409s.** `NotEligible` and `NotImplemented` are built by the view; every
  other 409 passes the v2 handler, which drops the detail (`api.md` § Errors).
- **`create-customer/` is routed only when `django_accounts` is installed,** and its module is imported only then
  (L-15). Never import `customer_link_views` unconditionally.
- **`test/anonymise-now/` runs retention for every channel,** not only the one in the path.
