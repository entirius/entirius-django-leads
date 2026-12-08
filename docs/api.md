---
title: Admin API
description: Every admin API v2 endpoint — method, path, parameters, response shape, errors.
---

All endpoints live under `/api/leads/v2/admin/` (the host includes `django_leads.urls`). The machine-readable
contract is `docs/openapi.yaml` (generated from the service, filtered to `/api/leads/`); this page adds what the
schema cannot say. Views are thin: parse into a Pydantic schema (`schemas/requests.py`), call a service, dump a
response schema (`schemas/responses.py`). Field whitelists live in the services.

## Auth, scoping, paging

| | |
|---|---|
| Authentication | `JWTAuthentication`, declared on every view (never inherited from the host default) |
| Permission | `IsAdminUser` — a customer JWT is a 403 |
| Channel | `<channel_idx>` is `Channel.idx`; an unknown idx is a 404. A row id of another channel is a 404, never a leak |
| Paged lists | `?page=&page_size=` (default 20, max 100) → `{count, next, previous, results}` |
| Unpaged lists | stages, deal stages, the deal board, rules, analysis and recipient profiles → `{results}` |

## Companies

| Method | Path | Body / params | Success |
|---|---|---|---|
| GET | `<channel_idx>/companies/` | `stage` (key), `search` (substring of name or domain), `sort` (`name`, `domain`, `stage_entered_at`, `last_activity_at`, `score_points`, `owner__username` — never-scored and unowned companies last either way; `-` prefix; default `name`), `lead_type` (an active lead type code of the channel or `UNKNOWN`; anything else is a 400), `do_not_contact` (bool), `has_reply` (bool: at least one `reply` Activity), `origin` (exact), `segment` (`S1`–`S4`), `attr.<key>` (exact value of an active company attribute with `show_in_list` of kind `select`, `bool` or `text`; any other key is a 400), `owner` (`me` = the caller, `none` = unowned, a user id), `mine_first` (bool: the caller's companies first, `sort` orders within each part), `contact_mode` (`phone`, `ai`, `personal`; comma-separated = any of them; another value is a 400), `has_phone` (bool: at least one contact with a phone), `draft_waiting` (bool: a rule draft waits for the daily draft quota), `retention_due` (bool: has contacts the next retention batch would anonymise, as the data stands — any activity takes a company off; `GET retention/next-batch/`), paging; `selection_token` (bool: also the fingerprint of every matching company, for a bulk action's `expected_token`) | 200 `CompanyListResponse` (+ `selection_token`, a string, null over 5000 companies, only when asked) |
| POST | `<channel_idx>/companies/` | `domain` (required, domain or URL, stored registrable), `name` (default: the domain), `website`, `lead_type` (active code or `UNKNOWN`, default `UNKNOWN`), `industry`, `attributes` (every `required` company attribute must be given), `owner_id` (absent = the requesting user when they can own companies, else none; null = no owner), `contact_mode` (default `personal`; `ai` starts the handover) | 201 `CompanyDetailResponse`; Activity `note` "company created" (+ "owner: <username>", + "contact mode: personal -> <mode>") |
| GET | `<channel_idx>/companies/<id>/` | — | 200 `CompanyDetailResponse` |
| PATCH | `<channel_idx>/companies/<id>/` | any of `name`, `website` (null clears), `lead_type` (active code or `UNKNOWN`), `industry`, `description`, `do_not_contact` (on: the domain is suppressed in communicator; off: that suppression is removed), `external_ref`, `origin` (≤ 64), `attributes` (merged: given keys are set, a `null` key is removed; a required key may not be removed), `owner_id` (null clears), `contact_mode` (`phone`, `ai`, `personal`; not null; `concept.md` § Contact mode) | 200 `CompanyDetailResponse`; an owner change is an Activity `note` "owner: <username \| none>", a mode change "contact mode: <from> -> <to>" (to `ai`: the handover; away from `ai`: sequences stopped, unsent automated drafts withdrawn) |
| POST | `<channel_idx>/companies/bulk-attribute/` | a selection (below), `key` (an active company attribute), `value` (cleaned by the attribute's kind; `null` or `""` clears the key) | 200 `{updated, skipped, failed}` (companies whose value changed / selected but unchanged / by filter: ids of a chunk that failed after another committed); no Activity (attribute edits have none); more than 200 ids or an id of another channel is a 400 on `company_ids`, an unknown / inactive key, a refused value or clearing a required key a 400 on `attributes`. The sender brand is `key: "sender_brand"` (`concept.md` § Owner) |
| POST | `<channel_idx>/companies/assign/` | a selection (below), `owner_id` (null clears) | 200 `{updated, skipped, failed}` (companies whose owner changed / selected but unchanged / by filter: ids of a chunk that failed after another committed); one Activity `note` per change; more than 200 ids or an id of another channel is a 400 on `company_ids` |
| POST | `<channel_idx>/companies/bulk-contact-mode/` | a selection (below), `contact_mode` | 200 `{updated, skipped, failed}` (companies whose mode changed / selected but unchanged / by filter: ids of a chunk that failed after another committed); each change as on PATCH (note, handover or stop); more than 200 ids is a 400, an id of another channel a 400 on `company_ids` (nothing changes) |
| GET | `<channel_idx>/drafts/waiting/` | — | 200 `DraftWaitingResponse` `{waiting (companies with a rule draft waiting for the daily draft quota), quota: {cap, open_day, percent, quota, used, remaining} \| null}` — `quota` is communicator's status of the channel-local day, null without a communicator channel; area `leads.companies` |
| GET | `<channel_idx>/companies/sample/` | `n` (1–5, default 3; else a 400) and every filter of the list (`search`, `stage`, `contact_mode`, `attr.<key>`, …; no paging, no `sort`) | 200 `{results: [{id, name, domain}]}` — up to `n` companies of the filtered list in random order (the prompt workbench's sample) |
| GET | `<channel_idx>/assignable-users/` | `search` (substring of username, first or last name) | 200 `{results: [{id, username, name}]}` — active staff by name, at most 50; nothing else about a user |
| POST | `<channel_idx>/companies/<id>/transition/` | `stage_key` | 200 `CompanyDetailResponse`; Activity `stage`, `stage_entered` on commit (same stage: no-op) |
| POST | `<channel_idx>/companies/<id>/score/` | — | 200 `ScoreResponse` `{segment, points, disqualified, reasons, reasons_structured: [{field, kind, points, label}], profile_id}`; stores `score_points`, `score_segment`, `scored_at`; Activity `score` with the reasons |
| POST | `<channel_idx>/companies/<id>/communicate/` | `template_key`, `contact_id` | 201 `{message_id, status}` — a reviewable communicator draft |
| POST | `<channel_idx>/companies/<id>/compose/` | `contact_id`, `subject` (1–255), `body` (plain text, the legal footer is added), `reply_id` (optional: a reply of a thread of this company) | 201 `{message_id, status}` — approved, from the owner's mailbox; Activity `draft` "written by hand" |
| POST | `<channel_idx>/companies/<id>/draft-preview/` | exactly one of `template_id` (a communicator template of the channel) and `template_key` (resolved like a draft: the contact's language, the company's lead type); `contact_id` (optional, a contact with an e-mail; absent = the first eligible candidate, else the first with an e-mail); `version` (optional, unsaved fields of communicator's `UnsavedVersionRequest`: `subject`, `body`, `json_schema`, `model`) | 200 `CompanyDraftPreviewResponse` — below. Nothing is saved |
| GET | `<channel_idx>/companies/<id>/contacts/<contact_id>/mailable/` | — | 200 `MailableResponse` |
| POST | `<channel_idx>/companies/<id>/request-audit/` | — | 202 `{audit_id, status}`; Activity `intel` "audit requested" |
| POST | `<channel_idx>/companies/<id>/create-customer/` | — (routed only with `django_accounts`) | 200 `{customer_uid}` |

`CompanyResponse`: `id, name, domain, website, lead_type, industry, description, platform, hooks, stage
{id, key, label, order, kind, is_terminal}, stage_entered_at, source, external_ref, do_not_contact,
customer_uid, rotation_count, last_activity_at, origin, attributes, score_points (null = never scored), score_segment
("" = never scored), scored_at, owner {id, username, name} | null, contact_mode, contact_mode_changed_at (null = never
changed), phone` (the primary contact's phone, else the oldest contact's with one; `""` = none; the list reads it in
the same query). `CompanyDetailResponse` adds `contacts` (all), `activities`
(last 20, newest first), `deals` (`{open, won, lost}` counts, one query), `rule_draws` (the A/B arms the company
drew: `[{rule_id, template_key, message_id, created_at}]`) and `customer_name` (the linked customer's name, `""` without `django_accounts` or when
the customer is gone — the uid stays the reference). `stage`, `domain`, `hooks`, the score fields and `customer_uid`
are not writable here. A refused attribute (unknown or inactive key, a value its kind refuses, a missing required
key) is a 400 on `attributes`. An `owner_id` that is not an active staff user (or is a service user of an access
application) is a 400 on `owner_id`, here, on `assign/` and on `imports/`.

`compose/` errors: 409 `NOT_ELIGIBLE` (the outreach gate, one Activity `blocked`), `NO_LEGAL_BASIS` (no clause set or
an empty footer), `COMMUNICATOR_CHANNEL_MISSING`; 400 for a foreign or email-less contact, a `reply_id` of another
company or another contact, a blank or too long subject or body.

`communicate/` skips rule conditions and cooldown, not the outreach gate (`concept.md` § Outreach gate). It and
`request-audit/` are a person's actions and work in every contact mode.
`draft-preview/` (the prompt workbench) renders with the context of a real draft — company fields, hooks, `attr`,
the recipient's `first_name`, `last_name`, `email` and `contact.attr` — through communicator's `generate_preview`; no
message, version or Activity is written, the outreach gate and the contact mode are not checked. Response: `company_id,
contact_id, template_id, subject, body_text, rendered_prompt, model, usage, cost` (`rendered_prompt`, `model`, `usage`,
`cost` describe an AI template; static: `""`, `{}`, `null`). Errors: 400 on `contact_id` (no contact with an e-mail,
or a contact of another company), `template_id` / `template_key` (unknown), `version.<field>` (content communicator
would refuse to save), `context` (a placeholder the context lacks, named in the message), a body with both or neither
template field; 409 `COMMUNICATOR_CHANNEL_MISSING`; toolbox errors as on `communicate/` (402, 502, 503
`AI_TOOLBOX_DISABLED`, 504) and 502 `SCHEMA_INVALID` for model output of the wrong shape. Every request stands
alone (no session). Area `leads.settings`: unsaved prompts and models are a settings task (`companies/sample/` stays
`leads.companies`).
`create-customer/` links the Customer owning the primary contact's email through a **verified** allauth
`EmailAddress`; v1 never creates an account.

**The selection of the three bulk actions** (`assign/`, `bulk-attribute/`, `bulk-contact-mode/`; same area
`leads.companies`): exactly one of

- `company_ids`: 1–200 companies of the channel (an id of another channel is a 400 on `company_ids`, nothing changes);
- `filter` + `expected_count`: `filter` is the list's query as one object — every parameter of `GET companies/`
  (`stage`, `search`, `owner`, `contact_mode`, `has_phone`, `retention_due`, `attr.<key>`, …), query-string values or
  JSON types; null values and `page` / `page_size` are ignored, `sort` and `mine_first` accepted without effect, any
  other key is a 400 (a typo never widens the action). `expected_count` is the `count` the list showed (0–5000).
  The list's own queryset selects the companies, at most 5000 (`bulk_service.BY_FILTER_LIMIT`): more is a 400 on
  `filter`, so is a filter the list refuses (unknown lead type, an attribute that is no list filter); another count
  than `expected_count` is a **409 `count_changed`** ("N companies match the filter now, not M") and nothing changes.
  Optional `expected_token` (32 hex characters, only with `filter`): the `selection_token` of `GET
  companies/?…&selection_token=1` — a hash of the sorted matching ids; other companies now (even at the same count) is
  a **409 `selection_changed`** and nothing changes. `expected_count` stays required.
  The work runs in chunks of 200, each its own transaction, with the effects of the id variant; a company deleted
  after the selection counts as `skipped`. A chunk failing after an earlier one committed does not stop the rest: it is
  logged and its ids come back in `failed` (not changed, not in `skipped`; retry them by ids). A failure in the first
  chunk is the error response and nothing changed. `owner=me` is the caller.

Example: `{"filter": {"owner": "none", "contact_mode": "phone", "attr.shop_engine": "magento"}, "expected_count":
340, "expected_token": "<selection_token>", "owner_id": 7}` → `{"updated": 338, "skipped": 2,
"failed": []}`.

`MailableResponse` (a read; the gate itself runs only when a draft is requested): `eligible`, `reasons` (every
refusal in gate order: `do_not_contact`, `no_email`, `opted_out`, `anonymised`, `wrong_person`, `no_legal_basis`,
then communicator's `suppressed` / `address_invalid`), `legal_basis {value, source, set_at}` (source and time of the
last `legal_basis` Activity, null when never recorded), `communicator` (null without an email or a communicator
channel: `{email, refusal, suppressions: [{id, kind, source, reason, scope, created_at}], address_status {status,
reason, verified_at} | null}`), `retention {days, due_at, exempt_won}` (`due_at` = last activity + days).

## Contacts

| Method | Path | Body / params | Success |
|---|---|---|---|
| GET | `<channel_idx>/contacts/` | `company` (id), paging | 200 `ContactListResponse` |
| POST | `<channel_idx>/contacts/` | `company_id` (required), `email`, `first_name`, `last_name`, `job_title`, `phone`, `language` (ISO 639-1), `is_primary`, `legal_basis`, `consent_ref`, `attributes` (every `required` contact attribute must be given) | 201 `ContactResponse` |
| GET | `<channel_idx>/contacts/<id>/` | — | 200 `ContactResponse` |
| PATCH | `<channel_idx>/contacts/<id>/` | any of `email` (only while the contact has none), `first_name`, `last_name`, `job_title`, `phone`, `language` (null clears), `is_primary`, `legal_basis` (null clears), `consent_ref`, `attributes` (merged; a `null` key is removed) | 200 `ContactResponse` |
| DELETE | `<channel_idx>/contacts/<id>/` | — | 204 — the contact was never used and is deleted; 200 `ContactResponse` — it was used and is anonymised instead |

`ContactResponse`: `id, company_id, email, first_name, last_name, job_title, phone, language, is_primary, source,
legal_basis, opt_out_at, anonymised_at, wrong_person_at, attributes, mail_block`. `mail_block` is the first reason of
the send check behind `mailable/` (`recipient_service.block_reasons`: same codes, same order) why the contact cannot
be mailed now, `""` when it can; a list page asks communicator for all its addresses at once. Contact attributes are personal data: GDPR
export includes them, anonymisation and erasure clear them. `email` is set once: a contact without one may get it by PATCH (409
`CONTACT_EXISTS` when the company already has it), a set email never changes (400). An address held in the erased-address
memory (erased or anonymised earlier) is refused on POST and on that PATCH with 409 `ADDRESS_ERASED`: the same check
stops the form path and the import (which skips the row as `erased_address`). `legal_basis` is one of
`consent`, `legitimate_interest`, `contract`; `consent` requires a non-blank `consent_ref` (≤ 255), recorded in the
`legal_basis` Activity as `admin:<user>:<consent_ref>`; other bases as `admin:<user>`.

A company has at most one primary contact: `is_primary: true` on create or PATCH unsets the others. Removing the
primary promotes nobody — the rules then take the first eligible contact by id.

DELETE decides by use (`contact_service.is_used`): a contact that opted out, has a recorded consent (`legal_basis`
`consent` or a `consent_ref`), an outreach Activity (draft, sent, reply, bounce, opt-out) or a communicator thread to its
email under the company's `subject_ref` is anonymised like retention does it (`anonymised_at` set, personal fields
blanked, timeline and thread kept, never a recipient again); any other contact is deleted and a `contact removed` note
stays on the timeline. Removing an anonymised contact answers 200 and changes nothing.

## Channel settings

| Method | Path | Body | Success |
|---|---|---|---|
| GET | `<channel_idx>/channel/` | — | 200 `{idx, name, default_currency, resume_days}` |
| PATCH | `<channel_idx>/channel/` | `resume_days` `{not_now, out_of_office}` (1–365 days; replaces the stored values, a key left out or null = the default; `resume_days: null` resets all); `default_currency` (ISO 4217 of a platform currency, pre-fills new deals; null clears; unknown code → 400); the whole request is validated before anything is saved). A change that moves a value writes a `settings` history entry (no company; `data.changes` = `{field: {from, to}}`) | 200 `{idx, name, default_currency, resume_days}` |

`resume_days` in the response is effective: the channel's values over the defaults `{not_now: 30, out_of_office: 7}`
— days until the "come back" task of a reply of that class (`concept.md` § Tasks). Area `leads.settings`.

## Stages

| Method | Path | Body | Success |
|---|---|---|---|
| GET | `<channel_idx>/stages/` | — | 200 `{results: [StageResponse]}` in `order` |
| POST | `<channel_idx>/stages/` | `key` (slug, required), `label` (required), `order` (0–32767), `kind` (`open`, `won`, `lost`, `unresponsive`), `is_terminal` | 201 `StageResponse` |
| GET | `<channel_idx>/stages/<id>/` | — | 200 `StageResponse` |
| PATCH | `<channel_idx>/stages/<id>/` | any field of POST, no nulls | 200 `StageResponse` |
| DELETE | `<channel_idx>/stages/<id>/` | — | 204 |

## Deal stages

| Method | Path | Body | Success |
|---|---|---|---|
| GET | `<channel_idx>/deal-stages/` | — | 200 `{results: [DealStageResponse]}` in `order` — `id, key, label, order, kind` |
| POST | `<channel_idx>/deal-stages/` | `key` (slug, required), `label` (required), `order` (0–32767), `kind` (`open`, `won`, `lost`; default `open`) | 201 `DealStageResponse`; 409 `deal_stage_exists` |
| GET | `<channel_idx>/deal-stages/<id>/` | — | 200 `DealStageResponse` |
| PATCH | `<channel_idx>/deal-stages/<id>/` | any field of POST, no nulls | 200; 409 `deal_stage_not_empty` on a new kind while the stage holds deals |
| DELETE | `<channel_idx>/deal-stages/<id>/` | — | 204; 409 `deal_stage_not_empty` while deals sit in it |

Area `leads.settings`. A channel needs a stage of each kind to close deals; a new deal starts in the first `open` one.

## Deals

| Method | Path | Body / params | Success |
|---|---|---|---|
| GET | `<channel_idx>/deals/` | `stage` (key), `kind` (`open`, `won`, `lost`), `owner` (`me`, `none`, a user id), `company` (id), `search` (title, company name or domain), `close_from` / `close_to` (expected close date, ISO), `archived` (`true` = only archived deals; default `false` = only the others), `sort` (`expected_close_date`, `stage_entered_at`, `value_one_off`, `value_recurring`, `created`; `-` prefix; empty values last; default `-created`), paging | 200 `DealListResponse` |
| POST | `<channel_idx>/deals/` | `company_id` (required, a company of the channel), `title` (required, ≤ 255), `contact_id` (a contact of that company), `owner_id` (absent = the company's active owner, else the requesting user when they can own; null = none), `value_one_off`, `value_recurring` (decimal strings, ≤ 14 digits, 2 decimals, never negative), `recurring_period` (`month`, `year`), `currency` (ISO 4217; absent = the channel default), `expected_close_date`, `attributes` (deal attributes; required ones must be given) | 201 `DealResponse`; Activity `deal` "deal opened: <title>"; 409 `no_deal_stage` without an open stage |
| GET | `<channel_idx>/deals/board/` | `owner` | 200 `{results: [{stage, count, totals: [{currency, one_off, recurring}], deals}]}` — archived deals left out; every deal stage in order, totals per currency (`recurring` per month: a yearly value counts as a twelfth; deals without a value count but add nothing), the first 25 deals by `stage_entered_at` |
| GET | `<channel_idx>/deals/<id>/` | — | 200 `DealResponse` |
| PATCH | `<channel_idx>/deals/<id>/` | any field of POST except `company_id`; `title` and `recurring_period` not null; `contact_id`, `currency`, values, `expected_close_date`, `owner_id` null clear; `attributes` merged (null removes a key) | 200 `DealResponse`; Activity `deal` "deal updated: <title>" (`data.fields`), an owner change "deal owner: <username \| none>"; 409 `deal_archived` for an archived deal |
| DELETE | `<channel_idx>/deals/<id>/` | — | 204, Activity `deal` "deal deleted: <title>", the deal's open tasks cancelled; 409 `deal_archived` for an archived deal, `deal_closed` for a won or lost one |
| POST | `<channel_idx>/deals/<id>/transition/` | exactly one of `stage_key` or `kind` (= the first stage of that kind), `lost_reason` (≤ 255) | 200 `DealResponse`; Activity `deal` "deal <from> -> <to>" (`data = {deal_id, from, to}`); 404 unknown key; 409 `no_deal_stage` when the channel has no stage of the kind; 400 on `lost_reason` for a lost stage without one; 409 `deal_archived` for an archived deal |
| POST | `<channel_idx>/deals/<id>/archive/` | — | 200 `DealResponse` with `archived_at`; Activity `deal` "deal archived: <title>"; an archived deal is returned unchanged; 409 `deal_open` for an open deal |
| POST | `<channel_idx>/deals/<id>/restore/` | — | 200 `DealResponse`, `archived_at` null; Activity `deal` "deal restored: <title>"; a deal that is not archived is returned unchanged |
| GET | `<channel_idx>/activities/actors/` | — | 200 `{results: [person, …]}` — the person filter of the channel history: each actor once, every import batch as `import:` |
| GET | `<channel_idx>/deals/<id>/activities/` | paging | 200 `ActivityListResponse` of the entries about the deal (stage moves, edits, tasks) |
| GET | `<channel_idx>/companies/<id>/deals/` | paging | 200 `DealListResponse` of the company, newest first, archived deals left out |

`DealResponse`: `id, title, company {id, name, domain}, contact {id, name} | null, owner {id, username, name} | null,
stage {key, label, kind}, stage_entered_at, value_one_off, value_recurring` (decimal strings or null)`,
recurring_period, currency` (ISO code or null)`, expected_close_date, closed_at, lost_reason, archived_at` (null = not archived)`, attributes, open_tasks`
(open todo tasks about the deal; 0 without the todo module)`, subject_ref` (`leads.Deal:<id>`)`, subject_label`
("<company> — <title>", for a task about the deal)`, created_by, created_at, modified_at`. A value without a currency,
a negative value or a JSON number instead of a string is a 400 on that field. Area `leads.companies`.

## Stage events

The event → stage map (`concept.md` § Event → stage map); area `leads.settings`. `<event>` is one of `first_sent`,
`reply`, `reply:interested`, `reply:not_now`, `reply:not_interested`, `reply:out_of_office`, `reply:wrong_person`,
`reply:unsubscribe`, `reply:unclear`, `sequence_finished`; any other is a 404.

| Method | Path | Body | Success |
|---|---|---|---|
| GET | `<channel_idx>/stage-events/` | — | 200 `{results: [StageEventResponse]}`, one per event |
| PUT | `<channel_idx>/stage-events/<event>/` | `target_stage_key` (required; null = keep the stage), `forward_only` (default true) | 200 `StageEventResponse`; an unknown stage key is a 400 |
| DELETE | `<channel_idx>/stage-events/<event>/` | — | 204 — the event moves nothing any more |

`StageEventResponse`: `event, target_stage_key, forward_only, configured` (false = no row: the event moves nothing).

## Attributes and fields

A channel defines its own fields for companies, contacts and deals. Values live in the entity's `attributes` and are
written only through company / contact / deal create and patch, and the CSV import. Values are stored normalised: `number` → decimal string (at most 30 digits), `date` → ISO date, `bool` → bool, `select` → one
listed value, `multiselect` → a list of listed values, `url` → http(s) URL, `text` → at most 2 000 characters, never
interpreted as HTML.

| Method | Path | Body / params | Success |
|---|---|---|---|
| GET | `<channel_idx>/attributes/` | `entity` (`company`, `contact`, `deal`) | 200 `{results: [AttributeDefinitionResponse]}` by entity, then `order` |
| POST | `<channel_idx>/attributes/` | `entity`, `key` (`^[a-z][a-z0-9_]*$`, ≤ 48, not a built-in fact name), `label`, `kind` (`text`, `number`, `bool`, `date`, `select`, `multiselect`, `url`), `options` (`[{value, label}]`, required for the select kinds, refused for the others), `required`, `order`, `show_in_list`, `is_active` | 201 `AttributeDefinitionResponse` |
| GET | `<channel_idx>/attributes/<id>/` | — | 200 `AttributeDefinitionResponse` |
| PATCH | `<channel_idx>/attributes/<id>/` | any of `label`, `kind` (409 once a value is stored or a condition names it), `options`, `required`, `order`, `show_in_list`, `is_active`, no nulls — entity and key are fixed | 200 `AttributeDefinitionResponse` |
| DELETE | `<channel_idx>/attributes/<id>/` | — | 204; 409 while values are stored (deactivate instead) |
| GET | `<channel_idx>/fields/` | `entity` (`company`, default, or `deal`) | 200 `{results: [{name, kind, label, options}]}` |

`required` is enforced on create and on a patch that touches the key, never retroactively. An inactive definition
keeps its stored values but is refused in new values, conditions, imports and list filters.

`fields/` lists every fact a rule condition or a scoring rule may name: the built-ins `lead_type` (select of the
active lead types and `UNKNOWN`), `industry`, `platform`, `domain`, `origin` (text), `stage` (select of the stage
keys), `hooks_count`, `emails_count`, `phones_count`, `rotation_count`, `score_points` (number), `score_segment`
(select `S1`–`S4`), `contact_mode` (select `phone`, `ai`, `personal`), then `attr.<key>` for every active company attribute. `entity=deal` lists only the active deal attributes as
`attr.<key>` (deals have no built-in facts). Area `leads.settings`.

A scoring profile PATCH re-checks only the fields it carries: a profile whose attribute was deactivated can still be
switched off, while re-saving its rules is refused until they name known fields. A condition whose stored value no
longer fits the fact never matches (a definition named by a condition keeps its kind).

## Scoring profiles

| Method | Path | Body | Success |
|---|---|---|---|
| GET | `<channel_idx>/scoring-profiles/` | — | 200 `{results: [ScoringProfileResponse]}` by key |
| POST | `<channel_idx>/scoring-profiles/` | `key` (default `leads.scoring`), `thresholds` `{S, M, L}` (integers, S ≤ M ≤ L), `rules` `[{field, op, value, points, label}]`, `disqualifiers` `[{field, op, value, label}]`, `is_active` | 201 `ScoringProfileResponse` |
| GET / PATCH / DELETE | `<channel_idx>/scoring-profiles/<id>/` | PATCH: any field of POST, no nulls | 200 / 200 / 204 |

The first active profile by key scores the channel. Points ≥ L → `S1`, ≥ M → `S2`, ≥ S → `S3`, else `S4`; a matching
disqualifier forces `S4`. Rules and disqualifiers are conditions (§ Rules) — an unknown field or an op its kind does
not take is a 400 at save.

## Lead types

The kinds of lead a channel works with — configuration, not code. `Company.lead_type` holds the `code`; `UNKNOWN`
is built in, never a row, always valid. An inactive type still reads on its companies but is not accepted by the
filter, create/patch, the import (reads as `UNKNOWN`) or the intel guess. A communicator template targets a lead
type through its `audience` (cascade in `concept.md` § Outreach).

| Method | Path | Body | Success |
|---|---|---|---|
| GET | `<channel_idx>/lead-types/` | — | 200 `{results: [LeadTypeResponse]}` in `order`, inactive ones included |
| POST | `<channel_idx>/lead-types/` | `code` (upper-case `A-Z0-9_`, required), `label` (required), `order` (0–32767), `is_active` | 201 `LeadTypeResponse` |
| GET | `<channel_idx>/lead-types/<id>/` | — | 200 `LeadTypeResponse` |
| PATCH | `<channel_idx>/lead-types/<id>/` | any of `label`, `order`, `is_active`, no nulls — the code is fixed | 200 `LeadTypeResponse` |
| DELETE | `<channel_idx>/lead-types/<id>/` | — | 204 |

`LeadTypeResponse`: `id, code, label, order, is_active`.

## Timeline and imports

| Method | Path | Body / params | Success |
|---|---|---|---|
| GET | `<channel_idx>/activities/` | `company` (id), `actor` (a person of `activities/actors/`; `import:` = every import batch), `kind` (comma-separated), `date_from` / `date_to` (days, both included, server time zone; `date_to` before `date_from` = 400), paging | 200 `ActivityListResponse` — the channel history: `id, company_id (null = about the channel), company_name, contact_id, deal_id, deal_title, kind, message, data, actor, created_at`, newest first; the CRM activities carry their parts in `data` (`concept.md` § Activity data) |
| GET | `<channel_idx>/imports/` | paging | 200 `ImportBatchListResponse`, newest first, without `report` |
| POST | `<channel_idx>/imports/preview/` | `multipart/form-data` `file` (`.csv` or `.xlsx`, ≤ 20 MB); `mapping` (optional, JSON `{column: field \| "ignore"}`: the user's choices, the other columns get the proposal) | 200 `ImportPreviewResponse` — nothing is stored |
| POST | `<channel_idx>/imports/` | `multipart/form-data` field `file`: CSV or `.xlsx`, ≤ 20 MB; `run_rules` (`true` / `false`, default `false`); `owner_id` (optional); `mapping` (optional: JSON `{column: field \| "ignore"}`, columns left out are ignored; absent = the exact-name import; `auto` is refused); `contact_mode` (`phone`, `ai`, `personal`, default `personal`: the mode of created companies; matched companies keep theirs) | 202 `ImportBatchResponse` (`pending`); the run is queued after commit |
| GET | `<channel_idx>/imports/<id>/` | — | 200 `ImportBatchDetailResponse` |

`ImportBatchResponse`: `id, source, filename, status (pending|running|done|failed), created_count, matched_count,
skipped_count, warnings, row_count, size_bytes, created_by, created_at, run_rules, owner_id, contact_mode, rules_queued, ignored_columns, automation_started_count`
(`warnings`: `{reason: rows}` of values dropped while the row was imported, e.g. `{"bad_attribute:sender_brand": 2}`; `rules_queued`: one rule evaluation per created company when `run_rules` is on, else 0; `ignored_columns`: header
names of the file the import did not read, never repeated in `report`; `automation_started_count`: companies of the batch that entered their first
stage with its rules, 0 when `run_rules` is off). The detail adds `report: [{row, reason}]` — CSV line
(header = 1) and reason code, never a row value; `row: 0` is a file-level failure. Codes: `operations.md` § Import.
`column_mapping: [{column, field, label}]` — which column went where, in file order (`label` null for `ignore`); `[]`
for an import without `mapping`, whose `ignored_columns` are as before. With `mapping`, `ignored_columns` are the
columns mapped to `ignore`.

`ImportPreviewResponse`: `filename, format (csv|xlsx), encoding (csv: utf-8|utf-8-sig|utf-16|cp1250), delimiter
(csv), sheet (xlsx: the first), row_count, columns, rows, warnings, fields`.
- `columns[]`: `name` (the mapping key: the header stripped; an empty header is `Column <n>`, a repeated one
  `<name> (2)`), `index`, `field` (a key of `fields` or `ignore`), `confidence` (0..1), `level` (`certain` ≥ 0.85,
  `check`, `unrecognised`), `source` (`exact` · `header` · `custom_field` · `content` · `user` · `none`),
  `reason` when ignored (`unrecognised` · `duplicate_field` + `conflict_with` · `no_crm_field` · `empty_column` ·
  `user`), `concept` (a recognised idea without a built-in field: `tax_id`, `regon`, `krs`, `street`, `city`,
  `postal_code`, `country`, `region`, `address`, `employees`, `revenue`, `linkedin`), `samples` (≤ 5 values).
- `rows[]`: the first 5 data rows, `{row, values: {field: value}, skip_reason}` — `full_name` already split; the
  reason is the code the import would skip the row with.
- `warnings[]`: `{code, message}` — `no_company_key` (nothing maps to domain, website or email), `no_company_name`.

400s of both (`details[].field` / `issue`): `file` — `REQUIRED`, `TOO_LARGE`, `UNSUPPORTED_FORMAT` (`.xls`, PDF, …),
`ENCODING`, `UNREADABLE`, `NO_HEADER`; `mapping` — `INVALID_JSON`, `UNKNOWN_COLUMN`, `UNKNOWN_FIELD`; only
`imports/`: `DUPLICATE_FIELD`, `NO_COMPANY_KEY` (the preview reports them as `duplicate_field` / a warning). How the
proposal is made: `operations.md` § Column mapping.

## Reports

| Method | Path | Params | Success |
|---|---|---|---|
| GET | `<channel_idx>/reports/funnel/` | `origin` (exact), `date_from`, `date_to` (`YYYY-MM-DD`, inclusive; `date_to` before `date_from` = 400) | 200 `FunnelResponse` |
| GET | `<channel_idx>/reports/team-activity/` | `date_from`, `date_to` (required, `YYYY-MM-DD`, inclusive, channel timezone; backwards or more than 92 days = 400 on `date_to`) | 200 `TeamActivityResponse` |
| GET | `<channel_idx>/retention/next-batch/` | — | 200 `{date, cadence, retention_days, contacts, companies}` — the next retention batch, a dry run |

`FunnelResponse` (area `leads.companies`), aggregated from `stage` activities in five queries: `transitions:
[{from_stage, to_stage, count, mean_seconds}]` (moves in the period, mean time in the source stage — from the
previous move or the company's creation), `stages: [{key, label, current, entered, left, mean_seconds}]` in pipeline
order (`current` = companies there now, of the origin; `entered` = moves in plus the companies created in the period
that started there — the stage they are in without a move, else the `from` stage of their earliest move;
`mean_seconds` over the moves out), `origins: [{origin,
companies}]` (companies created in the period). Dates filter moves and creations by their local day.

`TeamActivityResponse` (area `leads.settings`): `date_from, date_to, timezone` (the channel's, from communicator's
channel of the same idx, else `TIME_ZONE`), `rows: [{user_id, user, day, calls, calls_by_result, tasks_done, meetings, handovers_ai,
drafts_accepted, drafts_edited, drafts_rejected, drafts_escalated}]` — one row per person and day with any count, by
name then day — and `totals: [{user_id, user, <the same counts>}]` per person. `user` is the full name, else the
username. `calls` = django_todo phone tasks closed done with a call result or an outcome (rows before call results
have only the note; the card's Log call creates one done), `calls_by_result` = the same per call result
(`{not_answered, answered, call_back, wrong_number, not_interested, meeting_booked: n}`, absent results left out; a
call without a result counts in `calls` only; `{}` before django_todo 0.2.0),
`tasks_done` = every other task closed done, both by `done_by` on the day of `done_at`; `meetings` = meeting tasks
created by the person; `handovers_ai` = the person's switches of a company to contact mode `ai` (card or bulk; an
import's handover has no person); `drafts_*` = communicator's `review_stats_service.per_person_day` (accepted, edited
by hand, rejected in review, escalated). Actors that are no user (rules, imports, `system`) are left out. Without
django_todo the task counts are 0; a channel communicator does not know has no draft counts.

`retention/next-batch/` (area `leads.companies`): `date` = the next batch day (quarterly: the next 1 Jan / Apr / Jul /
Oct, or today's warned batch not run yet; continuous: tomorrow), `cadence` (`quarterly` / `continuous`),
`retention_days`, `contacts` and `companies` it would anonymise if nothing changed until then (`operations.md` §
Retention).

## Rules and prompt profiles

| Method | Path | Body / params | Success |
|---|---|---|---|
| GET | `<channel_idx>/rules/` | — | 200 `{results: [RuleResponse]}` in evaluation order |
| POST | `<channel_idx>/rules/` | `trigger` (`stage_entered`, `intel_ready`, `contact_mode_ai` — the handover, runs when a company's contact mode becomes `ai`; required), `stage_id` (required for `stage_entered`), `action` (`communicate` default, `request_audit`, `score`; `request_audit` and `communicate` only for an `ai` company), `template_key` (required for `communicate` without `arms`), `arms` (A/B: `[{template_key, weight}]`, 1–5 arms, weight 1–1000, keys unique and existing in the channel's communicator templates — else a 400; `template_key` becomes the first arm's key; `template_key` alone = one arm of weight 1), `contact_strategy` (`primary`, `ai_pick`), `require_hooks` (true), `require_email` (true), `cooldown_hours` (24, 0–8760), `is_active`, `order`, `conditions` (`[{field, op, value}]`, all must hold) | 201 `RuleResponse` |
| GET / PATCH / DELETE | `<channel_idx>/rules/<id>/` | PATCH: any field of POST, null only for `stage_id`; `template_key` alone resets the rule to that one arm | 200 / 200 / 204 (runs and draws deleted with the rule) |
| GET | `<channel_idx>/rules/<id>/results/` | `date_from`, `date_to` (dates, both optional; reversed = a 400 on `date_to`) | 200 `RuleResultsResponse` `{rule_id, date_from, date_to, arms: [{template_key, weight (null = the arm left the rule), draws (companies that drew it, by draw day), drafted (draws with a draft), total, versions}]}`; `total` is communicator's counts `{drafted, sent, replied, replies: {<class>: n}, replies_total, reply_rate, rejected, reject_reasons, bounces, optouts}` for the messages of the arm's threads in the window, `versions[]` the same per template version `{template_id, template_key, language, audience, version_id, version_number, counts}` |
| GET | `<channel_idx>/rule-runs/` | `company` (id), paging | 200 `RuleRunListResponse` — `id, rule_id, company_id, company_name, fired_at, outcome (fired|skipped|blocked|cooldown, empty while claimed), detail, message_id (the draft), withdrawn_at`; companies joined with the page |
| GET | `<channel_idx>/analysis-profiles/` | — | 200 `{results: [{id, key, model, is_active, fills_attributes}]}` |
| POST | `<channel_idx>/analysis-profiles/` | `key` (default use: `leads.analysis`), `prompt_text` (`{attributes_wanted}` places the wanted attributes), `json_schema`, `model`, `is_active`, `fills_attributes` (active company attribute keys the analysis fills; an unknown key is a 400) | 201 profile with `prompt_text`, `json_schema` |
| GET / PATCH / DELETE | `<channel_idx>/analysis-profiles/<id>/` | PATCH: any field, no nulls | 200 / 200 / 204 |
| GET | `<channel_idx>/recipient-profiles/` | — | 200 `{results: [{id, key, model}]}` |
| POST | `<channel_idx>/recipient-profiles/` | `key` (default use: `leads.pick_recipient`), `prompt_text`, `json_schema`, `model` | 201 profile with `prompt_text`, `json_schema` |
| GET / PATCH / DELETE | `<channel_idx>/recipient-profiles/<id>/` | PATCH: any field, no nulls | 200 / 200 / 204 |

`RuleResponse` carries `arms` (`[{template_key, weight}]`; a rule saved before arms answers its `template_key` as one
arm). Of several `communicate` rules matching one company on one event only the first by `order` drafts; the others'
runs read `skipped: superseded_by_rule:<id>` (`concept.md` § Rules). Lists never carry `prompt_text`. `require_legal_basis` exists on the model but is not exposed and has no effect.

**Conditions** (`StageRule.conditions`, scoring rules and disqualifiers): `field` is a name from `fields/`, `op` one
its kind takes, `value` normalised like an attribute value of that kind; checked at save (400), never at run time.

| Kind | Ops |
|---|---|
| `text`, `url` | `eq`, `ne`, `in`, `contains` (case-insensitive), `empty` |
| `number` | `eq`, `ne`, `in`, `gte`, `lte`, `empty` |
| `date` | `eq`, `ne`, `gte`, `lte`, `empty` |
| `bool` | `eq`, `ne`, `empty` |
| `select` | `eq`, `ne`, `in`, `empty` |
| `multiselect` | `contains` (one listed value), `empty` |

`in` takes a non-empty list; `empty` takes a bool (default true: the fact must be empty; false: it must hold a
value). A fact without a value satisfies only `ne` and `empty`. Text `eq` / `ne` / `in` compare case-insensitively.

## GDPR (channel-independent)

| Method | Path | Body | Success |
|---|---|---|---|
| POST | `gdpr/export/` | `email` (Django `validate_email`, so `.test` addresses pass) | 200 `{email, generated_at, modules: {app: {Model: [rows]}}}` |
| POST | `gdpr/erase/` | `email` | 200 `{modules: {app: {kind: count}}}` — irreversible |

Both span every installed app with a `gdpr` hooks module (`concept.md` § GDPR). No 404.

## Development endpoints

Routed and answering only with `ENVIRONMENT == "development"` (404 otherwise). Used by the BDD suite.

| Method | Path | Body | Success |
|---|---|---|---|
| POST | `<channel_idx>/test/import-now/` | multipart `file` and `mapping`, as `imports/` | 200 `ImportBatchDetailResponse` — imported in the request, no worker or shared temp dir |
| POST | `<channel_idx>/test/evaluate/` | `company_id`, `trigger`, `stage_key` (default: the company's stage) | 200 `{runs: [RuleRunResponse]}` — no event key, so no redelivery dedupe |
| POST | `<channel_idx>/test/rotate-now/` | — | 200 `{rotated}` — the daily rotation scan, this channel only |
| POST | `<channel_idx>/test/retry-analyses/` | — | 200 `{recovered, failed}` — the intel analysis retry in-process, **every** channel |
| POST | `<channel_idx>/test/anonymise-now/` | `as_of` (aware datetime, optional) | 200 `{anonymised: {channel_idx: count}}` — idle contacts anonymised in-process now, **every** channel, whatever its cadence (no quarterly batch, no warning) |

## Errors

Validation and DRF errors go through the host's v2 exception handler:
`{error, message, debug_id, details: [{field, location, issue, description}]}`.

| Status | Cause |
|---|---|
| 400 | schema validation (unknown field, bad enum, `sort` outside the allowlist, `consent` without `consent_ref`, null where not allowed); unknown `language`; missing, oversized or non-UTF-8 upload; `contact_id` not a contact with an email in the company; rule `clean()` (stage required / from another channel, template required); a condition, scoring rule or disqualifier on an unknown field or with an op its kind does not take; thresholds out of order; an attribute definition with a built-in key or bad options; a refused attribute value, filter or missing required attribute (`attributes`) |
| 401 / 403 | no or invalid JWT / not staff |
| 404 | unknown channel, row of another channel, unknown `stage_key`, development endpoint outside development |
| 409 | one of the codes below |
| 503 | `communicate/` with an AI template while the toolbox is switched off (`AI_TOOLBOX_ENABLED = False`): body `{error: "AI_TOOLBOX_DISABLED", message}`, no draft, Activity `skipped: AI toolbox disabled` |

Every 409 uses the same v2 shape, `{error, message, debug_id, details}` — `error` is the code below,
upper-cased; `message` is human-readable; `details` is empty for these (no field-level errors).

| Code (`error`) | Raised by |
|---|---|
| `STAGE_EXISTS` | `POST`/`PATCH stages/`: another stage of the channel already has this key |
| `STAGE_NOT_EMPTY` | `DELETE stages/<pk>/`: the stage still holds companies, or a stage event moves companies to it |
| `LEAD_TYPE_EXISTS` | `POST lead-types/`: the channel already has this code, or the code is the built-in `UNKNOWN` |
| `LEAD_TYPE_IN_USE` | `DELETE lead-types/<pk>/`: companies of the channel still carry the code — retype them or deactivate the type |
| `DOMAIN_EXISTS` | `POST companies/`: another company of the channel already has this registrable domain |
| `NO_STAGES` | `POST companies/`: the channel has no pipeline yet |
| `CONTACT_EXISTS` | `POST contacts/`, `PATCH contacts/<id>/` (`email`): the company already has a contact with this email |
| `PROFILE_EXISTS` | `POST`/`PATCH {analysis,recipient,scoring}-profiles/`: another profile of the channel already has this key |
| `ATTRIBUTE_EXISTS` | `POST attributes/`: the channel already defines this key for the entity |
| `ATTRIBUTE_IN_USE` | `PATCH attributes/<pk>/` (`kind`), `DELETE attributes/<pk>/`: values are stored, or a rule condition / scoring rule names the attribute — deactivate instead |
| `NO_SCORING_PROFILE` | `POST companies/<id>/score/`: the channel has no active scoring profile |
| `COMMUNICATOR_CHANNEL_MISSING` | `communicate/`: no communicator channel is configured |
| `NOT_ELIGIBLE` | `communicate/`: the outreach gate refused the contact (`do_not_contact`, `opted_out`, `anonymised`, `wrong_person`, `no_legal_basis`, `suppressed`, `address_invalid`) |
| `NO_DRAFT` | `communicate/`: no draft could be built (no clause set) — see the company timeline |
| `NOT_IMPLEMENTED` | `create-customer/`: no Customer owns the primary contact's email — v1 never creates accounts |
