"""Evidence confidence with authenticated source freshness attestations."""
import hashlib
import hmac
from datetime import datetime, timezone, timedelta

TRUSTED_EVIDENCE_SOURCES = {"raw_log", "diagnostic_output", "cli_output"}
KNOWN_SOURCE_TYPES = TRUSTED_EVIDENCE_SOURCES | {"operator_report", "derived_context", "unknown"}
DEFAULT_MAX_AGE = timedelta(hours=24)


def _parse_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (ValueError, TypeError):
        return None


def evidence_attestation_payload(source_name, source_text, observed_at):
    """Canonical bytes signed by the trusted evidence-ingestion service."""
    digest = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
    return f"{source_name}\n{observed_at}\n{digest}".encode("utf-8")


def verify_evidence_attestations(sources, attestations, secret, now=None,
                                 max_age=DEFAULT_MAX_AGE):
    """Return metadata only for HMAC-authenticated, fresh, content-bound evidence."""
    if not isinstance(secret, str) or len(secret) < 32:
        return {}
    if not isinstance(sources, dict) or not isinstance(attestations, dict):
        return {}
    reference = now or datetime.now(timezone.utc)
    verified = {}
    for source_name, source_text in sources.items():
        item = attestations.get(source_name)
        if not isinstance(source_text, str) or not source_text or not isinstance(item, dict):
            continue
        if set(item) != {"observed_at", "signature"}:
            continue
        observed_at, signature = item.get("observed_at"), item.get("signature")
        observed = _parse_timestamp(observed_at)
        if observed is None or observed > reference or reference - observed > max_age:
            continue
        if not isinstance(signature, str) or len(signature) != 64:
            continue
        expected = hmac.new(
            secret.encode("utf-8"),
            evidence_attestation_payload(source_name, source_text, observed_at),
            hashlib.sha256
        ).hexdigest()
        if hmac.compare_digest(expected, signature.lower()):
            verified[source_name] = {"observed_at": observed_at}
    return verified


def classify_evidence_confidence(finding, evidence_items, source_text,
                                 source_kind="unknown", current=True,
                                 contradictory_evidence=None,
                                 require_timestamp=False, now=None,
                                 max_age=DEFAULT_MAX_AGE):
    if not isinstance(finding, str) or not finding.strip():
        return {"classification": "INSUFFICIENT", "reason": "Finding is missing."}
    if source_kind not in KNOWN_SOURCE_TYPES:
        source_kind = "unknown"
    if not current:
        return {"classification": "LOW", "reason": "Evidence is not confirmed to be current."}
    if not isinstance(source_text, str) or not source_text:
        return {"classification": "INSUFFICIENT", "reason": "No source evidence supplied."}
    valid, stale = [], []
    for item in evidence_items if isinstance(evidence_items, list) else []:
        if not isinstance(item, dict):
            continue
        quote, kind = item.get("quote"), item.get("source_kind", source_kind)
        if kind not in KNOWN_SOURCE_TYPES:
            kind = "unknown"
        if not isinstance(quote, str) or not quote.strip() or quote not in source_text:
            continue
        if require_timestamp:
            observed = _parse_timestamp(item.get("observed_at"))
            reference = now or datetime.now(timezone.utc)
            if observed is None or observed > reference or reference - observed > max_age:
                stale.append(quote)
                continue
        valid.append((quote, kind))
    for item in contradictory_evidence if isinstance(contradictory_evidence, list) else []:
        if isinstance(item, str) and not require_timestamp and item.strip() in source_text:
            return {"classification": "CONTRADICTED", "reason": "Explicit contradictory evidence is present."}
        if not isinstance(item, dict):
            continue
        quote, target = item.get("quote"), item.get("finding")
        if isinstance(quote, str) and quote.strip() in source_text and target == finding:
            if require_timestamp:
                observed = _parse_timestamp(item.get("observed_at"))
                reference = now or datetime.now(timezone.utc)
                if observed is None or observed > reference or reference - observed > max_age:
                    continue
            return {"classification": "CONTRADICTED", "reason": "Current, source-backed contradictory evidence is present."}
    supporting = [(quote, kind) for quote, kind in valid if finding in quote]
    if any(kind in TRUSTED_EVIDENCE_SOURCES for _, kind in supporting):
        return {"classification": "CONFIRMED", "reason": "Finding appears verbatim in fresh, authenticated source evidence."}
    if stale and not valid:
        return {"classification": "LOW", "reason": "Evidence attestation is missing, invalid, future-dated, or stale."}
    if valid:
        return {"classification": "MEDIUM" if any(k in TRUSTED_EVIDENCE_SOURCES for _, k in valid) else "LOW",
                "reason": "Evidence exists but does not directly and freshly support this finding."}
    return {"classification": "INSUFFICIENT", "reason": "No verifiable evidence quote supports this finding."}


def classify_correlation_findings(findings, sources, evidence_metadata=None,
                                  contradictory_evidence=None, now=None):
    evidence_metadata = evidence_metadata if isinstance(evidence_metadata, dict) else {}
    kinds = {"logs": "raw_log", "diagnostics": "diagnostic_output", "cli": "cli_output"}
    all_text = "\n".join(v for v in sources.values() if isinstance(v, str))
    decisions = []
    for finding in findings if isinstance(findings, list) else []:
        items = []
        for name, kind in kinds.items():
            source, meta = sources.get(name, ""), evidence_metadata.get(name, {})
            if isinstance(source, str) and source and isinstance(meta, dict) and isinstance(finding, str) and finding in source:
                items.append({"quote": finding, "source_kind": kind, "observed_at": meta.get("observed_at")})
        conflicts = []
        for conflict in contradictory_evidence if isinstance(contradictory_evidence, list) else []:
            if not isinstance(conflict, dict):
                continue
            name, quote = conflict.get("source"), conflict.get("quote")
            source, meta = sources.get(name, ""), evidence_metadata.get(name, {})
            if conflict.get("finding") == finding and isinstance(source, str) and isinstance(quote, str) and quote in source:
                conflicts.append({"finding": finding, "quote": quote, "source_kind": kinds.get(name, "unknown"),
                                  "observed_at": meta.get("observed_at") if isinstance(meta, dict) else None})
        decision = classify_evidence_confidence(finding, items, all_text, require_timestamp=True,
                                                contradictory_evidence=conflicts, now=now)
        decisions.append({"finding": finding, **decision})
    return decisions
