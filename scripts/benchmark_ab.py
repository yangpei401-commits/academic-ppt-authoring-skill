"""Compare two pipeline output directories (baseline vs Skill) on machine metrics.

This is a *measurement* helper, not a model runner. Run the naive baseline and
the Skill on the same inputs, then pass their output directories here. Every
metric below is read from the files in those directories; no score is invented.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import read_json, write_json


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def metrics_from_dir(directory: Path) -> dict[str, Any]:
    result = read_json(directory / "result.json", {}) or {}
    checks = read_json(directory / "checks.json", {}) or {}
    review = read_json(directory / "review_report.json", {}) or {}
    content_map = read_json(directory / "content_map.json", {}) or {}
    evidence = checks.get("evidence") or {}
    numeric = checks.get("numeric_audit") or {}
    structural = checks.get("structural") or {}
    deck_consistency = checks.get("deck_consistency") or {}
    render = checks.get("render") or {}
    template = checks.get("template") or {}
    summary = content_map.get("summary") or {}
    review_summary = checks.get("review_report_summary") or review.get("summary") or {}
    page_gold = read_json(directory / "page_gold_standard.json", {}) or {}
    pg_summary = page_gold.get("summary") or {}
    cache = result.get("cache") or {}
    stages = result.get("stage_timings") or {}
    artifact_manifest = read_json(directory / "artifact_manifest.json", {}) or {}
    ops = result.get("ops") or []
    diff_summary = (result.get("deck_diff") or {}).get("summary") or {}
    render_summary = result.get("render") or {}
    wall = 0.0
    try:
        wall = round(sum(float(v) for v in stages.values() if isinstance(v, (int, float))), 3)
    except Exception:
        wall = 0.0
    return {
        "status": result.get("status"),
        "outcome": result.get("outcome"),
        "skill_version": result.get("skill_version"),
        "slide_count": _int(result.get("slide_count") or structural.get("slide_count")),
        "template_used": bool((template or {}).get("used")),
        "template_master_unchanged": (template or {}).get("master_unchanged"),
        "render_status": render.get("render_status"),
        "preview_count": len(render.get("preview_files") or []),
        "evidence_items": _int(evidence.get("evidence_items")),
        "evidence_verified": _int(evidence.get("verified_items")),
        "evidence_unverified": _int(evidence.get("unverified_items")),
        "numeric_errors": sum(1 for i in (numeric.get("issues") or []) if i.get("severity") == "error"),
        "numeric_issue_count": _int(numeric.get("issue_count")),
        "numeric_tokens_checked": _int(numeric.get("checked_tokens")),
        "table_cells_checked": _int(numeric.get("table_cells_checked")),
        "chart_values_checked": _int(numeric.get("chart_values_checked")),
        "structural_passed": bool(structural.get("passed")),
        "structural_issue_count": _int(structural.get("issue_count")),
        "deck_consistency_passed": bool(deck_consistency.get("passed")),
        "content_map_slides": _int(summary.get("slides")),
        "content_map_verified_items": _int(summary.get("evidence_items") or evidence.get("verified_items")),
        "review_quality_flags": _int(review_summary.get("quality_flag_count")),
        "review_error_flags": _int(review_summary.get("error_flag_count")),
        "page_gold_status": pg_summary.get("status"),
        "page_gold_pass": _int(pg_summary.get("pass")),
        "page_gold_warn": _int(pg_summary.get("warn")),
        "page_gold_fail": _int(pg_summary.get("fail")),
        "artifact_files": _int(artifact_manifest.get("file_count")),
        "artifact_bytes": _int(artifact_manifest.get("total_bytes")),
        "cache_hit": bool(cache.get("hit")),
        "cache_reused": bool(cache.get("reused")),
        "stage_seconds_sum": wall,
        "pdf_quality_checked": bool((render_summary.get("pdf_quality") or {})),
        "render_preview_kind": render_summary.get("preview_kind"),
        "ops_total": len(ops),
        "ops_completed": sum(1 for o in ops if o.get("status") == "completed"),
        "ops_failed": sum(1 for o in ops if o.get("status") != "completed"),
        "diff_modified": _int(diff_summary.get("modified")),
        "diff_removed": _int(diff_summary.get("removed")),
    }


def compare(baseline: Path, skill: Path) -> dict[str, Any]:
    b = metrics_from_dir(baseline)
    s = metrics_from_dir(skill)
    delta = {
        "numeric_errors": s["numeric_errors"] - b["numeric_errors"],
        "evidence_unverified": s["evidence_unverified"] - b["evidence_unverified"],
        "structural_issue_count": s["structural_issue_count"] - b["structural_issue_count"],
        "review_quality_flags": s["review_quality_flags"] - b["review_quality_flags"],
        "page_gold_fail": s["page_gold_fail"] - b["page_gold_fail"],
        "page_gold_pass": s["page_gold_pass"] - b["page_gold_pass"],
        "ops_failed": s["ops_failed"] - b["ops_failed"],
        "diff_modified": s["diff_modified"] - b["diff_modified"],
        "slide_count": s["slide_count"] - b["slide_count"] if b["slide_count"] else None,
    }
    return {
        "schema_version": "skill-ab-report/v1",
        "protocol": "same inputs, same requested slide count/language, four equal A/B runs recommended; this report contains machine metrics only.",
        "baseline_dir": str(baseline),
        "skill_dir": str(skill),
        "baseline": b,
        "skill": s,
        "delta_skill_minus_baseline": delta,
        "caveats": [
            "A quality score is not computed here; use the rubric or human review for effect/quality.",
            "If the baseline did not produce a field, its value is 0 and the delta is not interpretable for that field.",
            "Run both variants on identical copies of the input directory; never reuse work/cache across variants.",
        ],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Compare baseline and Skill output directories.")
    ap.add_argument("--baseline-dir", required=True)
    ap.add_argument("--skill-dir", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--baseline-label", default="naive baseline")
    ap.add_argument("--skill-label", default="weekly-skill")
    args = ap.parse_args()
    b = Path(args.baseline_dir).resolve()
    s = Path(args.skill_dir).resolve()
    for p in (b, s):
        if not (p / "result.json").exists():
            print(f"missing result.json in {p}", file=sys.stderr)
            return 2
    report = compare(b, s)
    report["baseline_label"] = args.baseline_label
    report["skill_label"] = args.skill_label
    out = Path(args.output).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    write_json(out, report)
    print(f"wrote {out}")
    print(f"baseline: {report['baseline']['status']} outcome={report['baseline']['outcome']} numeric_errors={report['baseline']['numeric_errors']}")
    print(f"skill:    {report['skill']['status']} outcome={report['skill']['outcome']} numeric_errors={report['skill']['numeric_errors']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
