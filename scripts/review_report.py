"""Self-review diagnostics for a finished academic PPT run.

This is advisory quality control, not a secret grader. It highlights weak
slides, missing evidence, unused figures/tables, unparsed edit instructions and
render limitations so an agent can decide whether one more revision pass is
worth the remaining execution budget.
"""
from __future__ import annotations

import argparse
import re
from collections import Counter
from pathlib import Path
from typing import Any

from common import read_json, write_json, write_text


def _slide_role_counts(slides: list[dict[str, Any]]) -> dict[str, int]:
    return dict(Counter(str(s.get("role") or "unknown") for s in slides))


def build_review_report(
    spec: dict[str, Any],
    workorder: dict[str, Any],
    source_index: dict[str, Any],
    figure_index: dict[str, Any],
    final_snapshot: dict[str, Any],
    checks: dict[str, Any],
    output_dir: str | Path,
    resources: dict[str, Any] | None = None,
) -> dict[str, Any]:
    output_dir = Path(output_dir)
    slides = workorder.get("slides") or []
    actual_slides = (final_snapshot or {}).get("slides") or []
    flags: list[dict[str, Any]] = []
    warnings: list[str] = []
    roles = _slide_role_counts(slides)
    content_roles = {"background", "question", "aim", "methods", "result", "landscape", "theme", "limitation", "conclusion"}
    n_content = sum(1 for s in slides if s.get("role") in content_roles)
    if len(slides) >= 5 and roles.get("conclusion", 0) == 0:
        flags.append({"type": "missing_conclusion_role", "severity": "warning", "message": "Deck has no conclusion slide role."})
    if len(slides) >= 5 and roles.get("background", 0) == 0:
        flags.append({"type": "missing_background_role", "severity": "warning", "message": "Deck has no background/gap slide role."})
    for i, s in enumerate(slides, start=1):
        claim = str(s.get("claim") or "")
        title = str(s.get("title") or "")
        if s.get("role") in content_roles:
            if len(claim) > 300:
                flags.append({"type": "claim_too_long", "slide": i, "severity": "warning", "message": f"Claim is {len(claim)} chars; condense while keeping evidence quote verbatim."})
            elif len(claim) > 230:
                flags.append({"type": "claim_long", "slide": i, "severity": "info", "message": f"Claim is {len(claim)} chars; consider a shorter slide expression."})
            if len(title) > 95:
                flags.append({"type": "title_too_long", "slide": i, "severity": "warning", "message": f"Title is {len(title)} chars; shorten to a noun phrase."})
            if re.match(r"^(?:key finding|evidence detail|result|evidence|theme)\s*\d*$", title, re.I):
                flags.append({"type": "title_generic", "slide": i, "severity": "info", "message": f"Title is generic: {title}"})
            if len(s.get("bullets") or []) > 3:
                flags.append({"type": "too_many_bullets", "slide": i, "severity": "warning", "message": f"{len(s.get('bullets') or [])} bullets; keep at most 3."})
            if not str(s.get("notes") or "").strip():
                flags.append({"type": "content_slide_no_notes", "slide": i, "severity": "warning", "message": "Content slide has no speaker notes."})
            ev = s.get("evidence") or []
            if not ev:
                flags.append({"type": "content_slide_no_evidence", "slide": i, "severity": "warning", "message": "Content slide has no evidence quote."})
            if not (s.get("bullets") or []) and not s.get("figure") and not s.get("table") and not s.get("chart"):
                flags.append({"type": "sparse_content_slide", "slide": i, "severity": "info", "message": "Slide has only a claim (no bullets/figure/table/chart)."})
            table = s.get("table")
            if isinstance(table, dict):
                rows = table.get("rows") or []
                ncols = max((len(r) for r in rows if isinstance(r, list)), default=0)
                if ncols > 6 or len(rows) > 12:
                    flags.append({"type": "table_dense", "slide": i, "severity": "info", "message": f"Table has {len(rows)} rows x {ncols} columns; review readability."})
            chart = s.get("chart")
            if isinstance(chart, dict):
                if not chart.get("x_axis") or not chart.get("y_axis"):
                    flags.append({"type": "chart_axis_missing", "slide": i, "severity": "info", "message": "Chart has no explicit axis title/unit."})
                if len(chart.get("series") or []) > 3:
                    flags.append({"type": "chart_many_series", "slide": i, "severity": "info", "message": "More than 3 chart series may be hard to read."})
    for i, sl in enumerate(actual_slides, start=1):
        chars = int(sl.get("char_count") or len(str(sl.get("text") or "")))
        if chars > 1700:
            flags.append({"type": "dense_actual_slide", "slide": i, "severity": "warning", "message": f"Rendered slide text is {chars} chars; check density/overflow."})
    ev = checks.get("evidence") or {}
    numeric = checks.get("numeric_audit") or {}
    structural = checks.get("structural") or {}
    render = checks.get("render") or {}
    deck_check = checks.get("deck_consistency") or {}
    if ev.get("unverified_items"):
        flags.append({"type": "unverified_evidence", "severity": "error", "message": f"{ev.get('unverified_items')} evidence item(s) unverified."})
    if any(i.get("severity") == "error" for i in numeric.get("issues") or []):
        flags.append({"type": "numeric_errors", "severity": "error", "message": f"{sum(1 for i in numeric.get('issues') or [] if i.get('severity') == 'error')} numeric error(s)."})
    if deck_check.get("passed") is False:
        flags.append({"type": "deck_plan_mismatch", "severity": "error", "message": "Built deck text does not match the workorder."})
    if not structural.get("passed", True):
        flags.append({"type": "structural_errors", "severity": "error", "message": "Structural checks reported errors."})
    if render.get("render_status") != "rendered":
        flags.append({"type": "render_not_real", "severity": "warning", "message": f"render_status={render.get('render_status')}; export may be proxy/partial."})
    unparsed = workorder.get("ops_unparsed") or []
    if unparsed:
        flags.append({"type": "edit_ops_unparsed", "severity": "warning", "message": f"{len(unparsed)} edit clause(s) unparsed; consider authoring structured ops."})

    figs = figure_index.get("figures") or []
    used_fig_slides = [s for s in slides if s.get("figure")]
    used_tables = [s for s in slides if s.get("table")]
    used_charts = [s for s in slides if s.get("chart")]
    if figs and not used_fig_slides:
        first = figs[0]
        flags.append({"type": "figures_unused", "severity": "info", "figure_id": first.get("id"), "caption_excerpt": (first.get("caption") or "")[:120], "message": f"{len(figs)} figure candidate(s) extracted but none bound to slides; first={first.get('id')} {first.get('label') or ''}".strip()})
    source_tables = source_index.get("tables") or []
    if source_tables and not used_tables and not used_charts:
        flags.append({"type": "tables_unused", "severity": "info", "message": f"{len(source_tables)} source table(s) available but none bound to slides."})
    if resources is not None and not resources.get("found"):
        flags.append({"type": "resources_yaml_not_found", "severity": "info", "message": "environment/resources.yaml was not found; renderer discovery used PATH/known paths."})

    # Attach a concrete next action to every flag so the report is actionable.
    def _fix_for(f: dict[str, Any]) -> str:
        t = str(f.get("type") or "")
        slide = f.get("slide")
        if t in {"claim_too_long", "claim_long"}:
            return f"Condense slide {slide} claim to <=230 chars (aim <=180) while keeping evidence.quote verbatim; move detail to bullets or notes."
        if t == "title_too_long":
            return f"Shorten slide {slide} title to a concise noun phrase (<=90 chars) while keeping the claim."
        if t == "title_generic":
            return f"Replace slide {slide} generic title with the main noun phrase from its claim."
        if t == "too_many_bullets":
            return f"Keep at most 3 support bullets on slide {slide}; move the rest to notes."
        if t == "content_slide_no_notes":
            return f"Add a short presenter note to slide {slide}: transition, explanation, or likely question."
        if t == "table_dense":
            return f"Reduce slide {slide} table to <=6 columns and <=12 rows, or move the full table to an appendix."
        if t == "chart_axis_missing":
            return f"Add x/y axis title and unit to slide {slide} chart, or state them in the caption."
        if t == "chart_many_series":
            return f"Limit slide {slide} chart to <=3 series or split into two charts."
        if t == "content_slide_no_evidence":
            return f"Add one verbatim evidence quote from source_index.json to slide {slide}; do not paraphrase the quote."
        if t == "sparse_content_slide":
            return f"Add one same-section support bullet or bind a real caption-matched figure/table/chart to slide {slide}."
        if t == "dense_actual_slide":
            return f"Split or trim slide {slide} to <=1200 chars; move detail to speaker notes."
        if t in {"missing_conclusion_role", "missing_background_role"}:
            return "Revise the workorder role sequence so the deck has a clear background and conclusion slide."
        if t == "unverified_evidence":
            return "Replace missing quotes with exact substrings from source_index.json and correct their source_id/locator."
        if t == "numeric_errors":
            return "Remove or correct unsupported numbers; keep only values present in that slide's evidence/locators or table cells."
        if t == "deck_plan_mismatch":
            return "Rebuild from the validated workorder and inspect build_report warnings; check title/body shapes in the built PPTX."
        if t == "structural_errors":
            return "Inspect checks.structural.issues and fix slide count, titles, notes, placeholders or overflow."
        if t == "render_not_real":
            return "Install/point to LibreOffice or office-renderer; otherwise keep the honest proxy_only/partial result."
        if t == "edit_ops_unparsed":
            return "Convert the unparsed request into explicit structured ops or an edited_claims workorder with evidence quotes."
        if t == "figures_unused":
            first = f.get("figure_id") or (figs[0].get("id") if figs else "figure")
            cap = (figs[0].get("caption") or "")[:90] if figs else ""
            return f"Bind a real figure (candidate {first}{': ' + cap if cap else ''}) to a matching content slide, or leave it out if not relevant."
        if t == "tables_unused":
            first = source_tables[0].get("id") if source_tables else "table"
            return f"If the narrative needs data, bind real source table {first} (rows copied verbatim); otherwise state why it is omitted."
        if t == "resources_yaml_not_found":
            return "If the harness provides environment/resources.yaml, place it under /input/environment/ so renderer discovery can use it."
        return str(f.get("message") or "Review this flag against the evidence contract.")
    for f in flags:
        f["fix"] = _fix_for(f)
    priority_actions: list[str] = []
    for sev in ("error", "warning", "info"):
        for f in flags:
            if f.get("severity") == sev and f.get("fix") and f["fix"] not in priority_actions:
                priority_actions.append(f["fix"])
            if len(priority_actions) >= 8:
                break
        if len(priority_actions) >= 8:
            break

    error_count = sum(1 for f in flags if f.get("severity") == "error")
    warning_count = sum(1 for f in flags if f.get("severity") == "warning")
    report = {
        "schema_version": "review-report/v1",
        "case_id": spec.get("case_id"),
        "mode": spec.get("mode"),
        "summary": {
            "slide_count": len(slides),
            "actual_slide_count": len(actual_slides),
            "content_slides": n_content,
            "roles": roles,
            "role_count": len(roles),
            "evidence_items": ev.get("evidence_items", 0),
            "evidence_verified": ev.get("verified_items", 0),
            "numeric_errors": sum(1 for i in numeric.get("issues") or [] if i.get("severity") == "error"),
            "render_status": render.get("render_status"),
            "figure_candidates": len(figs),
            "figures_bound": len(used_fig_slides),
            "table_candidates": len(source_tables),
            "tables_bound": len(used_tables),
            "charts_bound": len(used_charts),
            "unparsed_ops": len(unparsed),
            "quality_flag_count": len(flags),
            "error_flag_count": error_count,
            "warning_flag_count": warning_count,
            "advisory_only": True,
        },
        "quality_flags": flags,
        "warnings": [f for f in ([x.get("message") for x in flags if x.get("severity") in {"error", "warning"}]) if f],
        "next_actions": priority_actions or [
            "Resolve error flags first (evidence/numeric/deck consistency/structural).",
            "If claim_length or sparse_content_slide flags appear, author a concise workorder with verbatim evidence quotes or add same-section support bullets.",
            "If figures_unused/tables_unused appear, bind a real caption-matched figure or a small real source table; never invent a visual.",
            "If render_not_real appears, obtain a real Office renderer or keep the honest proxy_only/partial report.",
        ],
        "note": "Advisory self-check only; official scoring is performed by the platform after submission.",
    }
    write_json(output_dir / "review_report.json", report)
    lines = [
        "# Review report (advisory)",
        "",
        f"- Case: `{spec.get('case_id')}`",
        f"- Mode: `{spec.get('mode')}`",
        f"- Slides: {len(slides)} planned / {len(actual_slides)} actual",
        f"- Evidence: {ev.get('verified_items', 0)}/{ev.get('evidence_items', 0)} verified",
        f"- Render: `{render.get('render_status')}`",
        f"- Quality flags: {len(flags)} (errors: {error_count}, warnings: {warning_count})",
        "",
        "## Flags",
        "",
    ]
    if flags:
        for f in flags:
            slide = f" slide {f['slide']}" if f.get("slide") else ""
            lines.append(f"- [{f.get('severity')}] `{f.get('type')}`{slide}: {f.get('message')}")
            if f.get("fix"):
                lines.append(f"  - Fix: {f.get('fix')}")
    else:
        lines.append("- No advisory flags.")
    lines += ["", "## Next actions", ""] + [f"- {a}" for a in report["next_actions"]] + [""]
    write_text(output_dir / "review_report.md", "\n".join(lines))
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Build advisory review report from a run output directory.")
    ap.add_argument("--output", required=True)
    ap.add_argument("--workorder")
    args = ap.parse_args()
    out = Path(args.output)
    result = read_json(out / "result.json", {}) or {}
    checks = result.get("compliance_checks") or read_json(out / "checks.json", {}) or {}
    plan = read_json(args.workorder, {}) if args.workorder else {}
    if not plan:
        plan = read_json(out / "plan.json", {}) or {}
    source_index = read_json(out / "source_index.json", {}) or {}
    figure_index = read_json(out / "figure_index.json", {}) or {}
    snapshot = {"slides": [{"index": i, "text": s.get("text") or "", "title": s.get("title") or "", "notes": s.get("notes") or ""} for i, s in enumerate((result.get("speaker_notes") or []), start=1)]}
    report = build_review_report(
        spec={"case_id": result.get("case_id"), "mode": result.get("mode")},
        workorder=plan,
        source_index=source_index,
        figure_index=figure_index,
        final_snapshot=snapshot,
        checks=checks,
        output_dir=out,
        resources=result.get("resources_detected"),
    )
    print(f"review_report flags={report['summary']['quality_flag_count']} errors={report['summary']['error_flag_count']} warnings={report['summary']['warning_flag_count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
