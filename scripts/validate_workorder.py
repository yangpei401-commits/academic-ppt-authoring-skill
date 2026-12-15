"""Validate an Agent-authored slide workorder before building the deck.

Checks exact evidence quotes, claim numeric/direction/negation fidelity,
per-slide numeric audit, table cells, figure paths, and slide count. Exits
nonzero when an error-level issue is found.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import read_json, write_json
from verify_export import numeric_audit, verify_claim_grounding, verify_evidence


def validate(workorder: dict[str, Any], source_index: dict[str, Any], spec: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = dict(spec or {})
    for key in ("case_id", "title", "audience", "language"):
        spec.setdefault(key, workorder.get(key))
    evidence_map, verification = verify_evidence(workorder, source_index)
    fidelity = verify_claim_grounding(workorder)
    numeric = numeric_audit(workorder, source_index, spec)
    schema_issues: list[dict[str, Any]] = []
    slides = workorder.get("slides") or []
    if not isinstance(slides, list):
        schema_issues.append({"type": "slides_not_list", "severity": "error"})
        slides = []
    for i, s in enumerate(slides, start=1):
        if not isinstance(s, dict):
            schema_issues.append({"type": "slide_not_object", "slide": i, "severity": "error"})
            continue
        if s.get("role") in {"title", "sources"}:
            continue
        if not (s.get("claim") or s.get("bullets")):
            schema_issues.append({"type": "empty_content_slide", "slide": i, "severity": "warning"})
        fig = s.get("figure")
        if isinstance(fig, dict):
            p = fig.get("path")
            if not p or not Path(str(p)).exists():
                schema_issues.append({"type": "figure_path_missing", "slide": i, "path": p, "severity": "error"})
    counts = {
        "evidence_items": verification.get("evidence_items", 0),
        "evidence_verified": verification.get("verified_items", 0),
        "evidence_unverified": verification.get("unverified_items", 0),
        "claim_fidelity_errors": sum(1 for i in fidelity.get("issues") or [] if i.get("severity") == "error"),
        "numeric_errors": sum(1 for i in numeric.get("issues") or [] if i.get("severity") == "error"),
        "schema_errors": sum(1 for i in schema_issues if i.get("severity") == "error"),
        "error_total": 0,
        "warning_total": 0,
    }
    all_issues = list(verification.get("issues") or []) + list(fidelity.get("issues") or []) + list(numeric.get("issues") or []) + schema_issues
    counts["error_total"] = sum(1 for i in all_issues if i.get("severity") == "error")
    counts["warning_total"] = sum(1 for i in all_issues if i.get("severity") != "error")
    passed = counts["error_total"] == 0
    return {
        "schema_version": "workorder-validation/v1",
        "passed": passed,
        "summary": counts,
        "checks": {
            "evidence": verification,
            "claim_fidelity": fidelity,
            "numeric_audit": numeric,
            "schema_issues": schema_issues,
        },
        "all_issues": all_issues,
        "content_map_preview": {
            "slides": len(evidence_map.get("slides") or []),
            "summary": evidence_map.get("summary"),
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate a slide-workorder.json before building.")
    ap.add_argument("--workorder", required=True)
    ap.add_argument("--source-index", required=True)
    ap.add_argument("--spec", help="Optional case_contract.json for title/audience metadata")
    ap.add_argument("--report", help="Optional JSON report path")
    args = ap.parse_args()
    workorder = read_json(args.workorder, None)
    source_index = read_json(args.source_index, {}) or {}
    if not isinstance(workorder, dict):
        print("ERROR: workorder is not a JSON object")
        return 1
    spec = read_json(args.spec, {}) if args.spec else {}
    report = validate(workorder, source_index, spec)
    if args.report:
        write_json(args.report, report)
    print(json.dumps({"passed": report["passed"], "summary": report["summary"]}, ensure_ascii=False, indent=2))
    if not report["passed"]:
        for issue in report["all_issues"]:
            if issue.get("severity") == "error":
                print(f"ERROR {issue.get('type')} slide={issue.get('slide')} {issue.get('token') or issue.get('tokens') or ''}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
