# Changelog

## 0.6.0 — 2026-12-12

### Upgrade

1. Upgrade `entirius-django-communicator` to 0.6.0 and, where it is installed, `entirius-django-todo` to 0.2.0 in the
   same deploy, then run `manage.py migrate`. Migration `0023_draft_quota_wait` builds its index concurrently on
   PostgreSQL: run it outside a wrapping transaction.
2. **Choose the companies automation works.** After the migration every existing company is `personal` and automation
   stands still: no audits, no drafts, no rotation, no follow-ups. Set the companies it should go on with to `ai`, in
   the CMS (Companies, filter, bulk change) or with `POST companies/bulk-contact-mode/`. The switch runs the
   `contact_mode_ai` rules of the channel; without such a rule it only lets the existing automation through again.
3. Add the beat entry `django_leads.draft_waiting`, hourly at minute 1. Without it a draft that met the daily quota
   waits for good.
4. Check that the channel has a send policy in communicator: without one the quota is 0 and every rule draft waits.
5. Retention now runs in quarterly batches, and a batch runs only after its warning was delivered. **Without
   `entirius-django-notifications` no warning leaves, so a quarterly channel never anonymises its contacts** (an error
   is logged every day of the two weeks before the quarter). Install it, or set `Channel.retention_batch` to
   `continuous` (Django admin), which anonymises every day as before.

### Added

- **The handover: switching to `ai`.** A new rule trigger `contact_mode_ai` ("Contact mode became AI", no stage) runs
  in the worker once the switch commits, from any open stage, so a company enters the mail queue (audit, then a draft
  in review) without a status change. It is skipped (timeline `handover skipped: <reason>`) when the stage is not of
  kind `open`, the channel has no active `contact_mode_ai` rule, a conversation is in progress (an unsent outbound
  message, or a running or paused sequence in one of the company's threads: `conversation_in_progress`) or a
  conversation exists (a reply in any thread, or an outbound message sent within the last 30 days,
  `CONVERSATION_RECENT_DAYS`: `conversation_exists`; a person decides then). The worker checks again on the locked
  row: a handover overtaken by a later switch is skipped `handover mode_changed`, one whose company a person wrote to
  in the meantime `handover <reason>`. A run whose draft a switch away from `ai` withdrew (`RuleRun.withdrawn_at`) no
  longer counts for the rule's cooldown, so `ai` → `personal` → `ai` drafts again. Companies an `ai` import creates
  and companies created as `ai` by hand go through the same handover (event `contact_mode_ai:import:<batch>:…`, a
  timeline note `contact mode: ai (import)`) once the chunk commits. The `intel_ready` event now carries the time of
  the last mode change, so a reused fresh audit fires its rules again after a handover (before, a run of the same
  audit — even a refused one — stopped them).
- **Switching away from `ai`** stops the running and paused sequences of the company's threads (`manual`) and
  withdraws its unsent automated drafts (`rejected`, reason `contact mode changed`); sent mail and a person's drafts
  are left alone; an approved automated message is refused at delivery. One timeline entry `automation stopped`.
  **Opening a deal switches the company to `personal`.** Every mode change is a timeline note `contact mode: <from> ->
  <to>` with the actor.
- **Where the mode is set.** `POST companies/` `contact_mode` (default `personal`; `ai` starts the handover), `PATCH
  companies/<id>/` `contact_mode`, `POST companies/bulk-contact-mode/` `{company_ids (≤ 200), contact_mode}` →
  `{updated}`, import option `contact_mode` (multipart, default `personal`; `ImportBatch.contact_mode`) for the
  companies an import creates — a matched company keeps its mode; `leads_import_csv --contact-mode`. Form leads are
  `personal`. Company responses carry `contact_mode` and `contact_mode_changed_at`.
- **Phone work.** The company list filters `contact_mode=<mode>[,<mode>…]` and `has_phone=true|false` (a contact with
  a phone); company responses carry `phone` (the primary contact's, else the oldest contact's with one). New facts for
  conditions and scoring: `contact_mode` (select), `phones_count`, `sent_count` (sent mails) and `has_reply`.
  **Import:** a row with a phone and no name or e-mail now creates a phone-only contact, matched again by its
  normalised phone (digits; a leading `+` or `00` kept as the country code), never duplicated on a re-import. A
  contact erased on a GDPR request leaves its phone in the erased-address memory (an HMAC keyed by `SECRET_KEY`, never
  the number; retention anonymisation remembers no phone): an import row with that phone keeps its company and drops
  only the contact (batch warning `erased_phone`); a contact write with it is refused like an erased e-mail
  (`erased_address`). Rotating `SECRET_KEY` forgets the remembered phones.
- **A/B in a rule.** A `communicate` rule holds up to 5 arms `{template_key, weight}` (`arms` on `POST/PATCH rules/`,
  weights 1–1000, keys unique and existing in the channel's communicator templates; `template_key` alone is one arm
  and stays the first arm's key). Each company draws its arm once by weight; the draw (`RuleDraw`: rule, company,
  template key, first draft's message id) is kept and reused. When its arm left the rule, a draw without a draft is
  drawn again; a drafted one is never changed (the results keep their history) and the next draft takes a fresh pick
  that is not stored. The DRAFT timeline entry carries `ab: {rule_id, template_key, arms}`, the company detail
  `rule_draws`, rule runs `message_id`. `GET rules/<id>/results/?date_from=&date_to=` answers per arm: draws, drafted,
  communicator's results per version and the total. Migration `0021_rule_arms_draws_attribute_fills` gives every
  existing rule its template as one arm (no change in behaviour).
- **Audit findings as company attributes.** An analysis profile names `fills_attributes` (active company attribute
  keys); the analysis is asked for them (`{attributes_wanted}` in the prompt, else an appended instruction; the answer
  schema gains an optional `attributes` object) and the answer fills them, cleaned by kind. A refused value is dropped
  with a timeline entry `audit attribute dropped: <key>`; the audit never fails on it. A value a person or an import
  set is never replaced: the audit records `audit proposes <key>` instead. `Company.attribute_sources` marks audit
  values (`{key: "audit"}`); a person's write clears the mark. Filled values work in conditions (`attr.<key>`) and
  templates (`{attr[key]}`) like any attribute.
- **Prompt workbench.** `POST companies/<id>/draft-preview/` renders a template (`template_id`, or `template_key`
  resolved like a draft) for the company with the context of a real draft, optionally for `contact_id` and on unsaved
  `version` fields, through communicator's `generate_preview`. Nothing is saved; every contact mode; area
  `leads.settings` (unsaved prompts and models are a settings task). `GET companies/sample/?n=1..5&<list filters>` →
  `{results: [{id, name, domain}]}` draws companies at random (area `leads.companies`).
- **Daily draft quota.** Automated drafts follow communicator's daily quota (a percentage of the sending cap,
  `draft_quota_service.remaining_today`). A `communicate` rule run (stage, intel and handover triggers) that would
  draft for an `ai` company while no room is left waits instead: outcome `waiting`, detail `waiting: draft_quota`,
  Activity `rule` (data `event: "draft_waiting"`), no draft, no failure; it still counts as the evaluation's one
  writer. The new beat task `django_leads.draft_waiting` (hourly at minute 1 — add it to the host's schedule) drafts
  the waiting runs while room remains, best score first (never scored last), then the oldest wait, after every check
  again: a company that left `ai`, became do-not-contact, failed a condition, got a draft of another rule for the same
  event, or started a conversation during the wait (an outbound message or a reply since the wait began) leaves the
  wait with its reason; a switched-off rule `skipped: rule inactive`; a `stage_entered` run whose company left (or
  re-entered) the rule's stage `skipped: stage_changed`; a wait older than 14 days (`MAX_WAIT_DAYS`) `skipped:
  wait_expired`. When runs wait while the quota is 0 on a sending day (or the cap is 0), the drain alerts the channel
  (`high`, `leads.DraftQuota:<day>`) once a day, so a missing send policy is noticed. A switch away from `ai` ends the
  company's waits at once (`blocked: contact_mode`, counted in the `automation stopped` note as `waits_ended`). The
  rotation counts too (a first draft to a new contact): with no room its claim waits in `retry` (`draft_quota`,
  Activity `rotation waiting: draft_quota`, no failure counted) and the next rotation scan takes it at once. Drafts
  being written count against the room (claimed runs and rotations without a message yet), checked under the channel
  row lock. `GET drafts/waiting/` → `{waiting, quota: {cap, open_day, percent, quota, used, remaining} | null}`; list
  filter `draft_waiting=true|false` on `GET companies/`. Migration `0023_draft_quota_wait` (non-atomic: the partial
  index `leads_rulerun_waiting` is built `CONCURRENTLY` on PostgreSQL, so the deploy takes no write lock on the rule
  run table; run it outside a wrapping transaction). **Behaviour change:** a channel whose communicator channel has no
  send policy has a quota of 0, so its rule drafts wait. A draft asked for by hand (`communicate/`) is never paced,
  but communicator counts it in `used`.
- **Bulk actions by filter.** `POST companies/assign/`, `companies/bulk-attribute/` and `companies/bulk-contact-mode/`
  take either `company_ids` (≤ 200, as before) or `filter` (the parameters of `GET companies/` as one object,
  validated by the list's schema; `attr.<key>` keys, query-string values, paging keys and nulls accepted, any other
  unknown key is a 400) with `expected_count`, the count the list showed. The list's own queryset selects the
  companies (at most 5000, `bulk_service.BY_FILTER_LIMIT`); another count now is a 409 `count_changed` and nothing
  changes. The writer runs per chunk of 200, each its own transaction, with the same effects as by ids (timeline
  notes; for the contact mode the handover or the stop of automation). **Every bulk response gains `skipped`**
  (selected, not changed) **and `failed`**: by filter, a chunk failing after an earlier one committed is logged and
  its ids returned in `failed`, the rest still runs (a failure in the first chunk is the error, nothing changed).
  **Selection fingerprint:** `GET companies/?…&selection_token=1` adds `selection_token` (a hash of the sorted
  matching ids; null over 5000); a bulk `filter` request may send it as `expected_token`, and other companies now
  (same count or not) is a 409 `selection_changed`. `expected_count` stays required. The row locks of
  `owner_service.assign` and `company_service.set_attribute_many` are taken in id order (no deadlock between two
  overlapping bulk actions).
- **Team activity report.** `GET reports/team-activity/?date_from=&date_to=` (≤ 92 days, channel timezone) → per
  person and day: `calls` (phone tasks done with a call result or an outcome — the card's Log call), `calls_by_result`
  (`{result: n}` of django_todo's call results: `not_answered`, `answered`, `call_back`, `wrong_number`,
  `not_interested`, `meeting_booked`; needs django_todo 0.2.0, else `{}`), `tasks_done` (other tasks done), `meetings`
  (meeting tasks created), `handovers_ai` (switches to contact mode `ai`), and communicator's `drafts_accepted` /
  `edited` / `rejected` / `escalated`; plus `totals` per person. Area `leads.settings` (people's numbers are for
  whoever runs the team).
- **Reject reasons on the timeline.** communicator's `message_skipped` carries the reviewer's `reason` code and
  `note`; each rejected draft leaves an Activity `skipped` `draft rejected: <reason>` with `{message_id, reason,
  note}`.

### Changed

- **Behaviour change: automation works only `ai` companies.** `Company.contact_mode` (`phone` / `ai` / `personal`,
  migration `0020_contact_mode`) says who works a company. **Every existing company becomes `personal`, so automation
  stops for all of them until they are set to `ai`.** Automation is the rule actions `request_audit` and `communicate`
  (both triggers), rotation, automatic retries of failed drafts and sequence follow-ups: for a company that is not
  `ai` each refuses with one `blocked: contact_mode` timeline entry (rule runs end `blocked`, rotation closes the
  thread's claim). `score` runs in every mode. A person's action works in every mode: hand-written mail, the manual
  `communicate/` and `request-audit/` endpoints. communicator's `recipient_check` and `draft_retry_requested` refuse
  only automated messages (a follow-up, or a draft whose first version a rule, the rotation or communicator itself
  made — e.g. a referral request); a draft a person asked for and a hand-written mail are never refused. The `blocked:
  contact_mode` entry of `recipient_check` is written only when the message is on its way (approved, scheduled,
  sending), never on a read of the approval list. A DRAFT timeline entry carries `automated: true|false`; older
  entries without it are judged by their actor. The new receiver of communicator's `follow_up_requested` refuses
  follow-ups for a company that is not `ai` (communicator stops the sequence); its own errors propagate (communicator
  sends the signal robustly and skips the tick). `contact_mode` columns have a database default (`personal`), so
  workers of the previous release can still insert during a rolling deploy.
- **Behaviour change: one draft per company and trigger.** Of several active `communicate` rules that match one
  company on one event, only the first by rule order writes; the others end `skipped` with `superseded_by_rule:<id>`
  (timeline `skipped: superseded_by_rule:<id>`). A rule that drafted nothing (blocked, skipped, failed) does not
  supersede the next. `request_audit` and `score` rules are unaffected; the contact-mode gate comes first. Before,
  every matching rule drafted its own mail.
- **Behaviour change: retention in quarterly batches with a warning.** `Channel.retention_batch` (migration
  `0022_retention_batches`): `quarterly`, the default for every channel, existing ones included, anonymises idle
  contacts once, on 1 January / April / July / October (channel timezone, communicator's channel), as of the start of
  that day; the first daily run within 14 days before it notifies the role `LEADS_NOTIFY_ROLE` (django_notifications)
  with the count of contacts and companies, and only a warned batch runs (missed by the beat: within 7 days). A
  warning the notification did not deliver is not marked: it is logged and tried again the next day. Each channel runs
  on its own: an error is logged and alerts the channel (`leads.Retention:failed:<day>`), the others go on. Any
  activity on a company before the batch takes its contacts off. `continuous` keeps the daily anonymisation. The daily
  task `django_leads.anonymise_inactive` keeps its name and now follows the cadence; `POST test/anonymise-now/` still
  anonymises at once, whatever the cadence. New: the company list filter `retention_due=true|false` and `GET
  retention/next-batch/` → `{date, cadence, retention_days, contacts, companies}` (a dry run). The retention period
  stays `Channel.retention_days` (Django admin).
- **A logged call counts as contact.** A phone task closed done (any result) on a company still in the channel's
  lowest open stage moves it where a first sent mail moves it: the `first_sent` row of the event → stage map, with its
  stage timeline entry (no row, no move). Other stages are left alone. The `task_done` timeline entry carries the call
  `result` (django_todo 0.2.0).

## 0.5.1 — 2026-11-29

### Changed

- The OpenAPI examples of channel identifiers read `example-store`, a neutral name.

## 0.5.0 — 2026-11-29

- **Fix: a reversed date range is a 400.** `GET reports/funnel/` and `GET activities/` with `date_from` after `date_to`
  answered 200 with an empty window; both now answer the v2 400 with a field error on `date_to`. One day
  (`date_from == date_to`) stays valid.
- **Sender brand as a company attribute (U21).** Every draft and hand-written mail passes `mailbox_brand` next to
  `mailbox_user_id`, read from the company attribute `sender_brand` (setting `LEADS_SENDER_BRAND_ATTRIBUTE`); the
  channel defines it as a `select` whose option values are its mailbox brands (`acme`, `beta`), leads never creates it.
  No new company field. `POST companies/bulk-attribute/` `{company_ids, key, value}` → `{updated}` sets or clears one
  attribute of up to 200 companies (validated by `attribute_service`, channel-scoped; null or blank clears).
  **Import:** a cell that fails its attribute's validation no longer skips the row (`bad_attribute:<key>` is gone from
  the skip reasons): the value is dropped, the row imported, and `ImportBatch.warnings` (migration
  `0019_import_warnings`, in `ImportBatchResponse`) counts `{bad_attribute:<key>: rows}`. **Release order:** needs
  communicator >= 0.5.0 with `mailbox_brand` on `communicate()` / `compose()`; against an older one every draft fails
  with `TypeError`.
- **Fix (GDPR): an erased address cannot come back through the contacts API.** `POST contacts/` and `PATCH contacts/<id>/`
  (first email) answered with a mailable contact for an address in the erased-address memory. Every writer of a contact
  email (`create_contact`, `update_contact`, `upsert_contact`) now calls `erased_address_service.ensure_not_erased`; the API
  answers 409 `ADDRESS_ERASED`; the import's row-by-row path skips the row as `erased_address`, like its chunk filter.
- **Upgrade from 0.4.0 is tested.** `tests/test_upgrade_migrations.py` (PostgreSQL) winds the schema back to `0007`,
  writes rows, runs `check` and `migrate` to head and asserts the rows and the backfills of `0009`, `0017`, `0018`. The
  module has no system check and `ready()` only connects signals; none reads the database, no code change was needed.
- **Review fixes (history, channel settings).** `PATCH channel/` saves nothing when any part of the request is
  invalid. Migration `0017` is reversible with `settings` entries present (they are deleted on the way back) and
  backfills before it builds the indexes. `mine_first` is in the OpenAPI.
- **Import understands the file's own headers (U17).** `POST imports/preview/` proposes for every column a CRM field
  with a confidence and where it came from (the exact name, the channel's custom fields, a dictionary of PL / EN / DE
  header words in `services/import_vocabulary.py`, the values: email, website / domain, phone, NIP and REGON with check
  digit, postal code, lead type, language), plus the first 5 rows after the mapping with the reason a row would be
  skipped. The legal basis is never guessed: it comes from a header or from the user's mapping. One field takes one
  column (the more certain wins, `duplicate_field`); `full_name` is split into first and last name. `POST imports/` and
  `test/import-now/` take the confirmed `mapping` (`{column: field | "ignore"}`); the batch keeps it as
  `column_mapping` (migration `0018`). Files: `.xlsx` (first sheet; new dependency `openpyxl`, MIT, with `defusedxml`)
  and CSV with `,` `;` tab `|`, UTF-8 / UTF-16 BOM / cp1250. Limits, for xlsx and CSV alike: `LEADS_IMPORT_MAX_ROWS`
  (100 000), `LEADS_IMPORT_MAX_COLUMNS` (200) and `LEADS_IMPORT_MAX_UNPACKED_MB` (200, xlsx size after unzipping);
  over a limit the answer is 400. A corrupt sheet is a 400 too. Without `mapping` the exact-name import is unchanged; it
  now also reads `description` (company notes) and accepts xlsx / cp1250 / `;` files with exact names. A file named
  `name,domain,email` now gets its company names (test C9). The `notifications` extra needs
  `entirius-django-notifications>=0.3.0` (alerts to the company owner, `recipient_user_id`).

- **History: the channel's journal of every activity.** `Activity.channel` (set on every entry, backfilled from the
  company) and a nullable `company` (migration `0017`, indexes on channel + date / actor / kind). `activities/` filters
  by `actor`, `kind` (comma-separated), `date_from` / `date_to` and carries `company_name` / `deal_title`;
  `activities/actors/` lists the person filter: one entry per actor and one `import:` for every import batch. A channel settings change writes a `settings` entry with old and new
  values. Leads purges no entries by age; retention is the GDPR one.
- **The company list can put the caller's companies first.** `companies/?mine_first=true` lists the companies the
  caller owns before the rest, `sort` ordering within each part (the task dialog's company picker).

- **A referral request may reach the wrong person.** The `recipient_check` receiver lets a communicator referral
  request (`referral_request`, the answer to a `wrong_person` reply) reach a wrong-person contact; every other reason
  still refuses it.

- **A closed deal can be archived.** `Deal.archived_at` (migration `0016`, in `DealResponse`);
  `POST deals/<id>/archive/` (won or lost only, 409 `deal_open`) and `POST deals/<id>/restore/`, both idempotent,
  with Activity `deal` "deal archived: <title>" / "deal restored: <title>" (`event` `deal_archived` /
  `deal_restored`). An archived deal is left out of `deals/`, `companies/<id>/deals/`, the board and the company
  card's counts; `deals/?archived=true` lists only the archived ones. It takes no update, transition or delete until
  restored (409 `deal_archived`). The funnel is unchanged.

- **The outreach gate answers for the recipient.** A receiver of communicator's `recipient_check` refuses a message
  about a company whose contact with the thread's address the gate refuses, as a sentence
  (`recipient_service.REFUSAL_SENTENCES`, `refusal_sentence`); a do-not-contact company refuses also without such a
  contact. No approval, approval list or delivery lets such a draft through.
- **A wrong-person flag withdraws the address's waiting drafts** (`contact_service.flag_wrong_person`, communicator
  `review_service.withdraw`).
- **Funnel: a creation counts as entering the first stage.** `entered` of a stage adds the companies created in the
  window that started there (no move: their current stage; else the `from` stage of their earliest move); five queries.

- **What the screens no longer guess.** `ContactResponse.mail_block`: the first reason of the send check behind
  `mailable/` (`""` when the contact can be mailed), from the same `block_reasons`; a page of contacts (list, company
  card) asks communicator's `can_mail_many` once. `RuleRunResponse.company_name`, companies joined with the page.
  The import report no longer carries `ignored_column:<name>` rows: the names are in `ignored_columns` only. The reply
  alert is titled by communicator's `reply_title`: a flagged reply without a class reads `Reply from <company> — Needs
  review`.

- **Words for the screens.** Every `communicate` / `compose` call passes `subject_label=<company name>`, so
  communicator's approval inbox names the company. The reply alert reads `Reply from <company> — <class words>`
  (`Reply from <company>` without a class; communicator's `reply_type_label`), and the `reply_received` receiver
  now runs synchronously and answers `REPLY_ALERTED` when it raised it: communicator raises none, one bell entry per
  reply. Activities of the CRM features carry their parts in `data` (`event`, ids, titles, stage names, owner name;
  `concept.md` § Activity data); stored messages are unchanged. New: Activity `task` "reopened: <title>" and Activity
  `note` "sequence stopped" / "sequence paused [until <date>]" after a reply or a hand-written mail that ended a
  running sequence. `ImportBatch.ignored_columns` and `automation_started_count` (migration `0015`), both in the
  import batch response. `__version__` 0.5.0 matches `pyproject.toml`; a test keeps them equal.

- **Deals** (migration `0014`). A second level next to the company stages: one sales pipeline per channel
  (`DealStage`: `key`, `label`, `order`, `kind` `open | won | lost`) and `Deal` on a company — owner, one-off and
  recurring value (`Decimal(14, 2)`, `month` / `year`), currency (FK `django_regional.Currency`), expected close date,
  `closed_at`, `lost_reason`, deal attributes, `created_by`. `deal_service` is the only writer: create (first open
  stage; owner = the company's owner, else the creator; currency = `Channel.default_currency`), update (whitelist;
  `stage`, `owner`, `company`, `closed_at` never), transition (any stage to any stage; won / lost set `closed_at`,
  lost needs a reason, reopening clears both; signal `deal_stage_changed` on commit), delete (open deals only; their
  open tasks are cancelled). Anonymising a contact takes it off its deals.
  Every change is an Activity `deal` on the company timeline with `Activity.deal` set. A won deal does not move the
  company's stage.
- **Deals API** (area `leads.companies`): `deals/` (filters `stage`, `kind`, `owner`, `company`, `search`,
  `close_from`, `close_to`; sort allowlist), `deals/board/` (columns per stage, totals per currency with the recurring
  value per month, first 25 deals; constant query count), `deals/<id>/`, `deals/<id>/transition/` (`stage_key` or
  `kind`; 400 without a lost reason, 409 `no_deal_stage`), `deals/<id>/activities/`, `companies/<id>/deals/`; the
  company card gains `deals {open, won, lost}`. Deal stages under `deal-stages/` (area `leads.settings`; 409 while in
  use). Amounts travel as decimal strings; a JSON number is refused.
- **Deal attributes and fields.** Attribute definitions of entity `deal` now hold values; `fields/?entity=deal`
  lists them. `Channel.default_currency` in `GET` / `PATCH channel/`.
- **Tasks about deals.** `subject_ref = leads.Deal:<id>` (`utils/refs.deal_ref` / `deal_from_ref`); the timeline
  receivers write those tasks on the deal's company with the deal set; deal responses carry `subject_ref`,
  `subject_label` ("<company> — <title>") and `open_tasks`. The interested-reply task gets the note "Open a deal on
  this company" — no deal is opened automatically. `ActivityResponse` gains `deal_id`.

- **Tasks from replies** (soft dependency `django_todo`; `services/task_bridge.py` is its only importer, every call
  a no-op without it). A reply creates at most one task for the company's owner (none or deactivated → unowned),
  about `leads.Company:<id>`, naming `leads.Contact:<id>`: needs review or no class → "Read the reply"; `interested`
  → "Interested: answer and open a deal"; `not_now` → "Come back: <contact>" the day after the return date, else in
  `resume_days["not_now"]` (30); `out_of_office` without a return date → "Try again: <contact>" in
  `resume_days["out_of_office"]` (7); `wrong_person` → "Find the right person". Dedup keys `reply:<id>`,
  `resume:<contact id>`, `wrong:<contact id>`. A newer reply, an opt-out and an anonymisation cancel the contact's
  open "come back" task. A failing task creation is logged; the reply stays recorded.
- **Channel settings.** `Channel.resume_days` (JSON, migration `0013`) and `GET` / `PATCH channel/` (area
  `leads.settings`) with the effective days per class.
- **Tasks in the timeline.** Activity kind `task` (migration `0013`): "task: <title>" when a person creates a task
  about a company, "done: <title> — <outcome>" / "cancelled: <title>" when one closes; `data = {task_id, kind,
  status}` and the task's contact.
- **Writing by hand.** `POST companies/<id>/compose/` `{contact_id, subject, body, reply_id?}` →
  `outreach_service.compose_message`: the locks and gate of `request_draft` (409 `not_eligible`, one `blocked`
  activity), the legal footer of the contact's basis and language (409 `no_legal_basis`), then communicator's
  `compose()` from the owner's mailbox, answering the given reply of this company. Activity `draft` "written by hand".
- **GDPR.** Erasure and anonymisation erase the free text of the contact's tasks (`task_service.scrub`); the export
  lists them under `Task`.
- **Packaging.** The `todo` extra (`entirius-django-todo>=0.1.0`) is added once todo 0.1.0 is on PyPI — until then
  the host installs it next to leads; the suite runs the task tests when `django_todo` is importable.

- **Company owner.** `Company.owner` (FK user, `SET_NULL`, index `(channel, owner)`) and `ImportBatch.owner`
  (migration `0012`) — the module's first user FK, so it now reads `AUTH_USER_MODEL`. Written only by
  `owner_service` (never in `EDITABLE_FIELDS`), every change an Activity `note` "owner: <username | none>". API:
  `GET assignable-users/?search=` (active staff by name, ≤ 50, `{id, username, name}` only; service users of access
  applications left out), `owner_id` on company create (default: the requesting user when assignable) and patch (null clears),
  `POST companies/assign/` `{company_ids (≤ 200), owner_id | null}` → `{updated}`; company list filter
  `owner=me|none|<id>`, sort `owner__username` (unowned last either way), response `owner {id, username, name} | null` (joined, no N+1).
  Import: multipart `owner_id` → created companies and matched ones without an owner.
- **Alerts and drafts follow the owner.** `alert_service.alert` passes the owner as `recipient_user_id` (the
  owner only; unowned or a deactivated owner = the role as before) — needs entirius-django-notifications 0.3.0; `request_draft` (rules,
  rotation, manual) passes `mailbox_user_id=company.owner_id` to `communicate()`. Raise the notifications pin to
  `>=0.3.0` with the communicator one at release.

- **Custom attributes.** `AttributeDefinition(channel, entity, key, label, kind, options, required, order,
  show_in_list, is_active)`, entity `company | contact | deal`, kind `text | number | bool | date | select |
  multiselect | url`; values in `Company.attributes` / `Contact.attributes` (JSON), validated and normalised only by
  `attribute_service`. A key may not shadow a built-in fact; the kind is fixed once a value is stored; a definition
  in use is deactivated, not deleted. API `attributes/` (CRUD, area `leads.settings`); company and contact create /
  patch take `attributes` (patch merges, `null` removes a key, `required` enforced on create and on a patch touching
  the key). Company list filter `attr.<key>=<value>` for `show_in_list` select / bool / text attributes, served by a
  GIN index on `Company.attributes` (migration `0011`).
- **One accessor of facts.** `fact_service.facts(company, contact=None)` (built-ins plus `attr.<key>` and
  `contact.attr.<key>`) feeds rule conditions, scoring and the template context; `GET fields/` describes them with
  kinds and options.
- **Rule conditions.** `StageRule.conditions` = `[{field, op, value}]`, ops `eq`, `ne`, `in`, `contains`, `gte`,
  `lte`, `empty`, all must hold; checked at save against `fields/`. Evaluated after the cooldown and before the
  action: a failing condition is a `skipped` run with Activity `skipped: condition <field>` and starts no cooldown.
  `require_hooks` / `require_email` stay.
- **Scoring.** `ScoringProfile(channel, key, thresholds, rules, disqualifiers, is_active)`; points ≥ L → `S1`, ≥ M →
  `S2`, ≥ S → `S3`, else `S4`, a disqualifier forces `S4`. The result is stored on the company (`score_points`,
  `score_segment`, `scored_at`) and written to the timeline (Activity `score`, reasons as text and data). API
  `scoring-profiles/` (CRUD, area `leads.settings`), `POST companies/<id>/score/` (409 `NO_SCORING_PROFILE`), rule
  action `score`, company list filter `segment` and sort `score_points` (never-scored last).
- Templates: the draft context adds `attr` and `contact_attr` (`{attr[key]}`; a key without a value renders empty).
- Import: `attr.<key>` / `contact.attr.<key>` columns for active definitions (a bad value skips the row with
  `bad_attribute:<key>`, a matched row gets missing keys only); every column the import does not read is reported
  once as `{row: 1, reason: "ignored_column:<header>"}`. `CandidateRow` gains `attributes` / `contact_attributes`.
- GDPR: contact attributes are personal data — exported with the contact, cleared by anonymisation and erasure.

- **Release order:** this release needs entirius-django-communicator 0.5.0 (reply classes and `plan_applied`,
  `message_bounced`, `suppression_service.can_mail` / `explain` / `scope`). Raise the `entirius-django-communicator`
  pin to `>=0.5.0` when releasing this module, once 0.5.0 is on PyPI — leads imports that API directly.
- **The event → stage map replaces `Stage.on_reply`** (breaking for API clients). `StageEventRule(channel, event,
  target_stage, forward_only)`; events `first_sent`, `reply`, `reply:<class>`, `sequence_finished`. `reply:<class>`
  falls back to `reply`, a null target keeps the stage, no row moves nothing; a move never leaves a `won` / `lost`
  stage and, with `forward_only` (default), only goes to a higher `order`. Migrations `0008`–`0010`: every
  `on_reply` stage becomes a `reply` row (`forward_only=false`, the old behaviour) plus a `reply:out_of_office` row
  that keeps the stage; the reverse restores the flag. `on_reply` is gone from stage requests and responses. API
  `stage-events/` (list, `PUT`, `DELETE`; area `leads.settings`).
- Replies: Activity `reply` carries the class (`reply received: <class>`), the alert takes the reply plan's
  severity (`none` = no alert). A `wrong_person` reply sets `Contact.wrong_person_at` (Activity `note`); the gate,
  the recipient pick and the rotation skip that contact. A finished sequence may move the stage before the rotation.
- **Do not contact has one writer each.** `contact_service.opt_out` sets `opt_out_at` and suppresses the address in
  communicator; `company_service.set_do_not_contact` (also behind `PATCH companies/<id>/` and the reviewer's skip)
  suppresses the company's domain and removes it when turned off. A confirmed opt-out from communicator opts out
  the contacts with the address in its channel, or in every channel under the `install` suppression scope. A hard
  bounce leaves Activity `note` "address invalid: hard bounce".
- Gate: `recipient_service.block_reasons` lists every refusal (`do_not_contact`, `no_email`, `opted_out`,
  `anonymised`, `wrong_person`, `no_legal_basis`, then communicator's `suppressed` / `address_invalid`).
  `GET companies/<id>/contacts/<contact_id>/mailable/` explains it with the legal basis, communicator's answer and
  the retention clock.
- **Import `run_rules`** (multipart field, default off; `leads_import_csv --run-rules`): every created company
  enters its first stage with `stage_entered` after its chunk commits — one `evaluate_rules` task each, shown as
  `rules_queued` on the batch. `ImportBatch.run_rules`.
- `Company.origin` (free text, ≤ 64): CSV column `origin` (fills an empty origin), editable, list filter `origin`.
  `GET reports/funnel/?origin=&date_from=&date_to=`: stage moves with mean time in the source stage, per-stage
  current / entered / left / mean time, companies per origin — aggregated by the database in four queries.

## 0.4.0 — 2026-10-12

- **Toolbox switched off (`AI_TOOLBOX_ENABLED = False`).** Nothing fails and nothing alerts. An intel analysis is
  skipped: Activity `analysis skipped: AI toolbox disabled`, claim `retry` with no failure counted, no rules;
  `retry_failed_analyses` runs it once the toolbox is on. `request_draft` records `skipped: AI toolbox disabled`
  and re-raises `ToolboxDisabledError` for an AI template: `POST companies/<id>/communicate/` answers 503
  `AI_TOOLBOX_DISABLED`, a rule run is `skipped` (no cooldown), a rotation waits in `retry` without a counted
  failure. `ai_pick` keeps its fallback to the first eligible contact. Needs the entirius-django-communicator and
  entirius-django-utils releases that carry the switch.
- Access: the module declares its own access areas on its AppConfig and its admin views (copied from the
  entirius-django-access defaults; behaviour unchanged).
- OpenAPI: tags in Title Case (`Leads Activities`, `Companies`, `Contacts`, `Imports`, `Lead Types`, `Analysis
  Profiles`, `Recipient Profiles`, `Rules`, `Stages`), also in `docs/openapi.yaml`. Metadata only; a client that
  groups by tag name sees the new names.
- Requires `entirius-django-utils` 2.3.0 and `entirius-django-communicator` 0.4.0 or later (the AI toolbox switch).

## 0.3.0 — 2026-09-30

- **Release order:** outreach now calls `communicate(audience=…)`, which needs the next entirius-django-communicator
  release (template `audience`, migration `0010`). Raise the `entirius-django-communicator` pin to that version when
  releasing this module — against communicator 0.2.0 every communicate rule fails with `TypeError`.
- **Lead types are configuration per channel** (`LeadType`: `code`, `label`, `order`, `is_active`), replacing the
  hard-coded `CompanyType` enum. `Company.company_type` is renamed `lead_type` (migration `0007`, which also creates a
  row for every code a company of a channel already carries); the API field, the company filter (`lead_type`) and the
  outreach context field follow. `UNKNOWN` stays built in.
- Admin API `lead-types/` (list, create, detail, patch, delete; `LEAD_TYPE_EXISTS`, `LEAD_TYPE_IN_USE`). The filter
  and company create/patch accept only an active code of the channel or `UNKNOWN` (400 otherwise).
- CSV import reads `lead_type`, still accepts a `company_type` column; a code outside the channel's active lead types
  imports as `UNKNOWN` (it used to be stored blank).
- Intel: the analysis prompt gets the channel's lead types as `{lead_types}`; the guess (`lead_type_guess`, or
  `company_type_guess` for one release) is kept only when it is an active code.
- Outreach passes the company's lead type to communicator `communicate(audience=…)`, so one rule template key picks
  the lead-type variant of the template (needs django-communicator with template audiences).
- Admin API `DELETE contacts/<id>/`: a never-used contact is deleted (204, `contact removed` note on the timeline);
  a used one — thread, outreach Activity, consent, opt-out — is anonymised instead (200 with the row).
- One primary contact per company: making a contact primary (create or PATCH) unsets the others.
- `PATCH contacts/<id>/` takes `email` while the contact has none (409 `CONTACT_EXISTS` on a duplicate); a set email
  stays immutable (400).

## 0.2.0 — 2026-09-16

- **Intel recovery after a toolbox outage.** An analysis that failed transiently (`ToolboxConnectionError`, timeout,
  HTTP 5xx) leaves its claim in `retry`; new beat task `django_leads.retry_failed_analyses` (host schedule every
  10 min) runs it again once `status()` reports the toolbox reachable and the audit is still valid, at most
  `LEADS_INTEL_RETRY_LIMIT` (3) times, then evaluates the `intel_ready` rules. Budget, model and schema failures
  stay failed. The alert fires on the first and the final failure only. Development endpoint
  `test/retry-analyses/`.
- An analysis retry superseded by a newer audit of the domain or a later successful analysis ends `failed/superseded`
  without spending a retry; `retry_failed_analyses` runs once at a time (`QueueOnce`). Draft retries in communicator
  honour the outreach gate (`do_not_contact`, opt-out, anonymised, no legal basis) through `draft_retry_requested`.
- `CompanyDetailResponse` carries `customer_name` — the linked customer's display name, so a card shows a name
  instead of the raw uid. Empty without `django_accounts`; the response stays backward compatible.
- Only a newer audit that completed (or partially completed) supersedes an analysis retry — a failed re-audit leaves
  the retry valid. A draft retry refused by the outreach gate records one `blocked: <reason>` Activity per draft.

## 0.1.0 — 2026-09-15

Initial release. Leads and B2B pipeline for Volkanos: prospect companies and their contacts in a per-channel
pipeline, rules that decide when outreach may happen, and drafts requested from communicator — never sent by leads
itself. Covers the leads edge cases L-01 … L-19 of the leads-platform catalogue in unit tests, and L-01, L-04,
L-06 … L-12, L-14, L-16, L-17, L-19 in the zeno BDD suite.

- **Pipeline core** — `Channel`, ordered `Stage`s (`open`/`won`/`lost`/`unresponsive`, `on_reply`), `Company`
  deduplicated by `(channel, registrable domain)` (L-01, L-02), `Contact` by normalised email (L-03), an `Activity`
  timeline, and `transition_stage` as the only stage change with the `stage_entered` signal. A stage holding
  companies cannot be deleted (L-18).
- **CSV import** — `leads_import_csv` command, `POST imports/` and a Celery task. The message carries the batch id
  only; the upload waits in `LEADS_IMPORT_TMP_DIR`. Chunks commit with their counters and resume point, ≤ 3 selects
  per chunk (L-05), skipped rows reported by line and reason code without row values (L-04). A sweep every
  10 minutes fails stale batches, deletes old temp files and retries missed form submissions.
- **contact_forms bridge** (soft) — a new form Lead becomes a contact on its company after commit (L-06); consent
  only for an explicit yes, otherwise no legal basis (L-07); nothing happens without a lead creation rule (L-19).
- **Legal basis** — proposed by import and form only when empty (`legal_basis` / `legal_basis_conflict` Activity),
  changed by operators through the API; `consent` always carries a reference.
- **Stage rules** — `stage_entered` / `intel_ready` triggers, a `RuleRun` per evaluation with a claim, cooldown per
  (rule, company) (L-10), event dedupe of redelivered tasks, skips without email (L-08) or hooks (L-11).
- **Outreach gate** — one check inside `request_draft` on locked rows: `do_not_contact` (L-09), no email, opted
  out, anonymised, no legal basis. Drafts only through communicator `communicate()` with review required and an
  agreements legal footer.
- **siteintel analysis** — `report_ready` → one toolbox completion per audit (`AnalysisProfile`): hooks, platform,
  company type, then `intel_ready` rules; prompt values fenced as data.
- **Recipient pick** — primary contact or a toolbox pick among gate-eligible contacts (`RecipientPickProfile`,
  L-12); a pick outside the candidates falls back (L-13).
- **Rotation** — after a finished sequence without a reply, a draft to the next eligible contact; the company parks
  in the `unresponsive` stage after `LEADS_ROTATION_MAX` (L-14); no-draft attempts retry, then give up.
- **communicator receivers** — reply → `on_reply` stage + high notification, reviewer skip → `do_not_contact`,
  sent → timeline.
- **Won seam** — `companies/<id>/create-customer/` links the Customer of a verified email address, routed only with
  django_accounts (L-15).
- **Retention** — daily `anonymise_inactive` pseudonymises contacts of idle companies per channel; `ErasedAddress`
  tokens block re-import; `contact_anonymised` makes communicator suppress the address (L-16).
- **GDPR** — export and erasure by email across every app with `gdpr` hooks: `leads_gdpr` command and
  `api/leads/v2/admin/gdpr/{export,erase}/` (L-17).
- **Connector seam** — `Connector` protocol and `leads_connectors` entry points; `csv` feeds every import, `twenty`
  is an interface only.
- **Admin API v2** — companies (server-side filters `company_type`, `do_not_contact`, `has_reply`), contacts,
  stages, activities, imports, rules, rule runs, analysis and recipient profiles, company communicate /
  request-audit / create-customer, GDPR; development endpoints `test/import-now/`, `test/evaluate/`,
  `test/rotate-now/`, `test/anonymise-now/`.
- **Docs** — `docs/` (`install`, `api`, `concept`, `operations`, `testing`, `gotchas`), `docs/openapi.yaml`, ERD
  config.
- **Fix: CSV header whitespace** — a padded header (e.g. `" domain"`) matched a known column but its values were
  read through the unstripped key and came back empty; header and value lookup now go through the same
  stripped-name mapping.
- **Fix: 409 error codes** — every 409 from the admin API now uses the shared v2 error shape with a distinct
  snake_case `code` (`stage_exists`, `stage_not_empty`, `domain_exists`, `no_stages`, `contact_exists`,
  `profile_exists`, `communicator_channel_missing`, `not_eligible`, `no_draft`, `not_implemented`), replacing the
  ad-hoc `NotEligible` / `NotImplemented` bodies on `communicate/` and `create-customer/`. See `docs/api.md`.
  Requires `entirius-django-utils>=2.1.0` (its v2 handler keeps a 409's code and message); the floor is declared.
