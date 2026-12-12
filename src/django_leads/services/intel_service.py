# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""siteintel → leads: request an audit, turn a finished audit into hooks through the toolbox."""

import logging

from django.conf import settings
from django.utils import timezone
from django_siteintel.enums import REUSABLE_AUDIT_STATUSES, SUCCEEDED_REPORT_STATUSES
from django_siteintel.models import Audit
from django_siteintel.services.audit_service import request_audit
from django_utils.toolbox import (
    ToolboxClient,
    ToolboxConnectionError,
    ToolboxError,
    ToolboxStatus,
    ToolboxTimeoutError,
    is_enabled,
    status,
)
from django_utils.toolbox.schemas import CompletionRequest

from django_leads import settings as leads_settings
from django_leads.enums import UNKNOWN_LEAD_TYPE, ActivityKind, ClaimState, RuleTrigger
from django_leads.models import AnalysisProfile, Claim, Company
from django_leads.services import (
    activity_service,
    alert_service,
    claim_service,
    fill_service,
    lead_type_service,
    rule_service,
)
from django_leads.settings import LEADS_ANALYSIS_MAX_HOOKS
from django_leads.utils.domains import registrable_domain
from django_leads.utils.prompts import json_summary, prompt_messages

logger = logging.getLogger(__name__)

ANALYSIS_KEY = "leads.analysis"
SOURCES = ("lighthouse", "urlscan", "heuristic")
ANALYSIS_SKIPPED = "analysis skipped: AI toolbox disabled"


class AnalysisFailed(Exception):
    """The analysis produced no usable result; `code` goes to the timeline, `transient` makes it retryable."""

    def __init__(self, code: str, *, transient: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.transient = transient


class AnalysisSkipped(Exception):
    """The toolbox is switched off on purpose: nothing failed, the claim waits in `retry` for the switch."""


def request_audit_for(company: Company, *, actor: str) -> Audit:
    audit = request_audit(domain_or_url=company.domain, channel_idx=company.channel.idx, requested_by=actor)
    activity_service.record(
        company, ActivityKind.INTEL, "audit requested", data={"audit_id": str(audit.pk)}, actor=actor
    )
    return audit


def company_for_audit(audit: Audit) -> Company | None:
    companies = Company.objects.select_related("channel")
    return companies.filter(channel__idx=audit.channel_idx, domain=registrable_domain(audit.domain)).first()


def analyse_audit(audit_id: str, succeeded_sources: list[str], *, run_id: str = "") -> Company | None:
    """Hooks from a finished audit, then the `intel_ready` rules; a failed analysis alerts and evaluates nothing.
    Claim `intel:<audit>:<run>` — a redelivered task finds it and never repeats the paid completion."""
    audit = Audit.objects.filter(pk=audit_id).first()
    company = company_for_audit(audit) if audit else None
    claim = claim_service.take(company, f"intel:{audit_id}:{run_id}") if company else None
    if claim is None:
        return None
    _run_claimed(claim, company, audit, succeeded_sources)
    return company


def retry_failed_analyses() -> dict[str, int]:
    """Beat: analyses that failed transiently (claim `retry`) run again once `status()` reports the toolbox
    reachable, while their audit is still valid."""
    counts = {"recovered": 0, "failed": 0}
    if status() != ToolboxStatus.CONFIGURED:
        return counts
    claims = Claim.objects.filter(key__startswith="intel:", state=ClaimState.RETRY).select_related("company__channel")
    for claim in claims.order_by("pk"):
        outcome = _retry(claim)
        if outcome is not None:
            counts["recovered" if outcome else "failed"] += 1
    return counts


def _retry(claim: Claim) -> bool | None:
    """True analysed, False failed again, None when the audit is no longer valid, superseded or another run took the
    claim. Invalid and superseded claims end `failed` without spending a retry."""
    audit = Audit.objects.filter(pk=claim.key.split(":")[1]).first()
    if audit is None or audit.status not in REUSABLE_AUDIT_STATUSES or audit.expires_at <= timezone.now():
        claim_service.finish(claim, ClaimState.FAILED, "audit_invalid")
        return None
    if _superseded(claim, audit):
        claim_service.finish(claim, ClaimState.FAILED, "superseded")
        return None
    taken = Claim.objects.filter(pk=claim.pk, state=ClaimState.RETRY).update(
        state=ClaimState.CLAIMED, attempted_at=timezone.now()
    )
    if not taken:
        return None
    sources = sorted(audit.reports.filter(status__in=SUCCEEDED_REPORT_STATUSES).values_list("source", flat=True))
    return _run_claimed(claim, claim.company, audit, sources)


def _superseded(claim: Claim, audit: Audit) -> bool:
    """A newer successful audit of the domain (manual re-audit during the outage) or a later successful analysis of
    the company. A newer audit that failed or is still in flight leaves the retry valid."""
    newer_audits = Audit.objects.filter(
        domain=audit.domain,
        channel_idx=audit.channel_idx,
        created_at__gt=audit.created_at,
        status__in=REUSABLE_AUDIT_STATUSES,
    )
    later_analyses = Claim.objects.filter(
        company=claim.company_id, key__startswith="intel:", state=ClaimState.DONE, pk__gt=claim.pk
    )
    return newer_audits.exists() or later_analyses.exists()


def _run_claimed(claim: Claim, company: Company, audit: Audit, succeeded_sources: list[str]) -> bool:
    try:
        _analyse_sources(company, audit, succeeded_sources)
    except AnalysisFailed as error:
        state = _finish_failed(claim, error)
        _analysis_failed(company, error.code, alert=claim.failures == 1 or state == ClaimState.FAILED)
        return False
    except AnalysisSkipped:
        _analysis_skipped(claim, company)
        return False
    claim_service.finish(claim, ClaimState.DONE)
    rule_service.evaluate_rules(company, RuleTrigger.INTEL_READY, event=intel_event(audit, company))
    return True


def intel_event(audit: Audit, company: Company) -> str:
    """`audit:<id>` — one rule run per audit — plus the time of the company's last contact mode change: after a
    handover to `ai` the same (reused) audit fires the `intel_ready` rules again, even when they ran (or were
    refused by the contact mode) for it before."""
    event = f"audit:{audit.pk}"
    changed = company.contact_mode_changed_at
    return f"{event}:{changed.isoformat()}" if changed else event


def _analysis_skipped(claim: Claim, company: Company) -> None:
    """No failure counted, no alert, no rules: `retry_failed_analyses` runs the analysis once the toolbox is on."""
    claim_service.finish(claim, ClaimState.RETRY, "toolbox_disabled")
    activity_service.record(company, ActivityKind.INTEL, ANALYSIS_SKIPPED)
    logger.info("leads: intel analysis of company %s skipped: AI toolbox disabled", company.pk)


def _finish_failed(claim: Claim, error: AnalysisFailed) -> str:
    """`retry` for a transient failure while retries remain (`LEADS_INTEL_RETRY_LIMIT`), else `failed` for good."""
    failures = claim.failures + 1
    retryable = error.transient and failures <= leads_settings.LEADS_INTEL_RETRY_LIMIT
    state = ClaimState.RETRY if retryable else ClaimState.FAILED
    claim_service.finish(claim, state, error.code[:64], failures=failures)
    return state


def _analyse_sources(company: Company, audit: Audit, succeeded_sources: list[str]) -> None:
    """No source succeeded → the hooks of an older audit are cleared, rules never draft on stale hooks."""
    if succeeded_sources:
        _analyse(company, audit)
        return
    company.hooks = []
    company.save(update_fields=["hooks", "modified_at"])
    activity_service.record(company, ActivityKind.INTEL_EMPTY, "no intel sources succeeded")


def _analyse(company: Company, audit: Audit) -> None:
    if not is_enabled():
        raise AnalysisSkipped()
    profile = AnalysisProfile.objects.filter(channel=company.channel, key=ANALYSIS_KEY, is_active=True).first()
    if profile is None:
        raise AnalysisFailed("no_profile")
    fills = fill_service.wanted(profile)
    values = {**_prompt_values(company, audit), "attributes_wanted": fill_service.wanted_text(fills)}
    request = CompletionRequest(
        model=profile.model,
        messages=prompt_messages(fill_service.prompt_template(profile, fills), values),
        json_schema=fill_service.json_schema(profile, fills),
        tags=[ANALYSIS_KEY, f"channel:{company.channel.idx}"],
    )
    try:
        with ToolboxClient(settings.AI_TOOLBOX_CHANNEL) as client:
            response = client.complete(request)
    except ToolboxError as error:
        raise AnalysisFailed(error.code or type(error).__name__, transient=is_transient(error)) from None
    _apply(company, response.parsed, usage=response.usage.model_dump(), fills=fills)


def _prompt_values(company: Company, audit: Audit) -> dict[str, str]:
    processed = dict(audit.reports.filter(source__in=SOURCES).values_list("source", "processed"))
    summaries = {f"{source}_summary": json_summary(processed.get(source, {})) for source in SOURCES}
    lead_types = ", ".join(
        f"{t.code} ({t.label})" for t in lead_type_service.list_lead_types(company.channel) if t.is_active
    )
    values = {"company_name": company.name, "website": company.website or company.domain, "lead_types": lead_types}
    return {**values, **summaries}


def _apply(company: Company, parsed: dict | None, *, usage: dict, fills: list | None = None) -> None:
    """Hooks, platform and the lead type guess; then the profile's attributes from `attributes` (`fill_service`)."""
    hooks = (parsed or {}).get("hooks")
    if not isinstance(hooks, list) or not isinstance(parsed.get("platform"), str):
        raise AnalysisFailed("schema")
    company.hooks = [hook for hook in hooks if isinstance(hook, dict)][:LEADS_ANALYSIS_MAX_HOOKS]
    company.platform = parsed["platform"][:64]
    if company.lead_type == UNKNOWN_LEAD_TYPE:
        company.lead_type = _lead_type_guess(company, parsed)
    company.save(update_fields=["hooks", "platform", "lead_type", "modified_at"])
    filled = fill_service.apply(company, fills or [], parsed.get(fill_service.ANSWER_KEY))
    data = {"hooks": len(company.hooks), "platform": company.platform, "attributes": filled, "usage": usage}
    activity_service.record(company, ActivityKind.INTEL, "intel analysed", data=data)


def _lead_type_guess(company: Company, parsed: dict) -> str:
    """The model's guess, kept only when it is an active lead type of the channel. `company_type_guess` is the key
    of profiles written before lead types (accepted for one release)."""
    guess = parsed.get("lead_type_guess") or parsed.get("company_type_guess")
    if not isinstance(guess, str):  # a profile without json_schema may answer a list or an object here
        return UNKNOWN_LEAD_TYPE
    guess = guess.strip().upper()
    return guess if guess in lead_type_service.active_codes(company.channel) else UNKNOWN_LEAD_TYPE


def is_transient(error: ToolboxError) -> bool:
    """Toolbox unreachable, timed out or 5xx — worth a retry; budget, model, schema and auth errors are not."""
    return isinstance(error, ToolboxConnectionError | ToolboxTimeoutError) or error.status_code >= 500


def _analysis_failed(company: Company, code: str, *, alert: bool = True) -> None:
    logger.warning("leads: intel analysis of company %s failed: %s", company.pk, code)
    activity_service.record(company, ActivityKind.INTEL, f"analysis failed: {code}")
    if alert:
        alert_service.alert(company, severity="medium", title="Intel analysis failed")
