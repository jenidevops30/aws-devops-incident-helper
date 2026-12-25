"""Deterministic confidence classification for incident evidence.

Confidence is derived from provenance and exact source support, never from
model self-assessment. Semantic causality still requires operator validation.
"""
TRUSTED_EVIDENCE_SOURCES = {"raw_log", "diagnostic_output", "cli_output"}
KNOWN_SOURCE_TYPES = TRUSTED_EVIDENCE_SOURCES | {"operator_report", "derived_context", "unknown"}


def classify_evidence_confidence(finding, evidence_items, source_text,
                                 source_kind="unknown", current=True,
                                 contradictory_evidence=None):
    if not isinstance(finding, str) or not finding.strip():
        return {"classification": "INSUFFICIENT", "reason": "Finding is missing."}
    if source_kind not in KNOWN_SOURCE_TYPES:
        source_kind = "unknown"
    if not current:
        return {"classification": "LOW", "reason": "Evidence is not confirmed to be current."}
    if not isinstance(source_text, str) or not source_text:
        return {"classification": "INSUFFICIENT", "reason": "No source evidence supplied."}
    quotes = [
        item.get("quote") for item in evidence_items if isinstance(item, dict)
        and isinstance(item.get("quote"), str) and item["quote"].strip()
        and item["quote"] in source_text
    ] if isinstance(evidence_items, list) else []
    conflicts = [
        quote for quote in (contradictory_evidence or [])
        if isinstance(quote, str) and quote.strip() and quote in source_text
    ]
    if conflicts:
        return {"classification": "CONTRADICTED", "reason": "Explicit contradictory evidence is present."}
    if not quotes:
        return {"classification": "INSUFFICIENT", "reason": "No verifiable evidence quote supports this finding."}
    if any(finding in quote for quote in quotes) and source_kind in TRUSTED_EVIDENCE_SOURCES:
        return {"classification": "CONFIRMED", "reason": "Finding appears verbatim in current, source-backed evidence."}
    if source_kind in TRUSTED_EVIDENCE_SOURCES:
        return {"classification": "MEDIUM", "reason": "Evidence exists, but the finding is an interpretation."}
    return {"classification": "LOW", "reason": "Evidence comes from an unverified report or derived context."}
