"""Runtime page-level gold standard for an academic deck.

The static examples explain the idea; this module turns the actual workorder,
evidence map and checks of a run into a per-slide review sheet. It is a
verification aid, not an additional grader score.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

from common import normalize_ws, now_iso, numeric_tokens, truncate_text, unique_preserve, write_json, write_text


def _issue_index(issues: list[dict[str, Any]] | None) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = {}
    for issue in issues or []:
        if not isinstance(issue, dict):
            continue
        try:
            idx = int(issue.get("slide") or issue.get("page") or 0)
        except Exception:
            continue
        if idx > 0:
            out.setdefault(idx, []).append(issue)
    return out


def _status_from_issues(errors: int, warnings: int) -> str:
    if errors:
        return "fail"
    if warnings:
        return "warn"
    return "pass"


def build_page_gold(
    spec: dict[str, Any],
    workorder: dict[str, Any],
    evidence_map: dict[str, Any],
    checks: dict[str, Any],
    render: dict[str, Any],
    final_snapshot: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    """Return (machine-readable gold standard, Markdown review sheet)."""
    checks = checks or {}
    render = render or {}
    plan_slides = [s for s in (workorder.get("slides") or []) if isinstance(s, dict)]
    cmap_slides = [s for s in (evidence_map.get("slides") or []) if isinstance(s, dict)]
    actual_slides = [s for s in ((final_snapshot or {}).get("slides") or []) if isinstance(s, dict)]
    base_slides = plan_slides if plan_slides else cmap_slides
    n = max(len(base_slides), len(actual_slides), len(cmap_slides), int(render.get("pdf_page_count") or 0) if str(render.get("pdf_page_count") or "").isdigit() else 0)

    ev_issues = _issue_index((checks.get("evidence") or {}).get("issues"))
    num_issues = _issue_index((checks.get("numeric_audit") or {}).get("issues"))
    claim_issues = _issue_index((checks.get("claim_fidelity") or {}).get("issues"))
    struct_issues = _issue_index((checks.get("structural") or {}).get("issues"))
    deck_issues = _issue_index((checks.get("deck_consistency") or {}).get("issues"))
    preview_files = [str(p) for p in (render.get("preview_files") or []) if p]
    pdf_pages = render.get("pdf_page_count")
    try:
        pdf_pages = int(pdf_pages) if pdf_pages is not None else None
    except Exception:
        pdf_pages = None

    slides: list[dict[str, Any]] = []
    for i in range(1, n + 1):
        plan = base_slides[i - 1] if i - 1 < len(base_slides) else {}
        cmap = cmap_slides[i - 1] if i - 1 < len(cmap_slides) else {}
        actual = actual_slides[i - 1] if i - 1 < len(actual_slides) else {}
        evidence = plan.get("evidence") if isinstance(plan.get("evidence"), list) else cmap.get("evidence")
        evidence = evidence if isinstance(evidence, list) else []
        quotes: list[dict[str, Any]] = []
        for ev in evidence:
            if isinstance(ev, dict):
                quotes.append({
                    "source_id": ev.get("source_id"),
                    "locator": ev.get("locator"),
                    "quote": ev.get("quote"),
                    "role": ev.get("role"),
                })
            elif ev:
                quotes.append({"quote": str(ev)})
        claim = normalize_ws(str(plan.get("claim") or cmap.get("claim") or actual.get("claim") or ""))
        title = normalize_ws(str(plan.get("title") or cmap.get("title") or actual.get("title") or ""))
        bullets = plan.get("bullets") if isinstance(plan.get("bullets"), list) else (cmap.get("bullets") if isinstance(cmap.get("bullets"), list) else [])
        notes = normalize_ws(str(plan.get("notes") or cmap.get("notes") or actual.get("notes") or ""))
        visual: list[str] = []
        if plan.get("figure") or cmap.get("figure"):
            fig = plan.get("figure") or cmap.get("figure") or {}
            visual.append("figure:" + str(fig.get("figure_id") or fig.get("caption") or "bound")[:80])
        if plan.get("table") or cmap.get("table"):
            tab = plan.get("table") or cmap.get("table") or {}
            visual.append("table:" + str(tab.get("table_id") or tab.get("caption") or "bound")[:80])
        if plan.get("chart") or cmap.get("chart"):
            ch = plan.get("chart") or cmap.get("chart") or {}
            visual.append("chart:" + str(ch.get("chart_id") or ch.get("title") or "bound")[:80])

        # Numeric expectations shown for human review. They are not a second
        # allowlist: the audit itself uses per-slide evidence and source tables.
        text_for_numbers = " ".join([title, claim] + [str(b) for b in bullets] + [str(q.get("quote") or "") for q in quotes])
        expected_numbers = unique_preserve(numeric_tokens(text_for_numbers))

        counts = Counter()
        issue_details: list[dict[str, Any]] = []
        for kind, by_slide in (
            ("evidence", ev_issues),
            ("numeric", num_issues),
            ("claim_fidelity", claim_issues),
            ("structural", struct_issues),
            ("deck_consistency", deck_issues),
        ):
            for issue in by_slide.get(i, []):
                sev = str(issue.get("severity") or "warning")
                counts[sev] += 1
                issue_details.append({
                    "kind": kind,
                    "type": issue.get("type"),
                    "severity": sev,
                    "message": truncate_text(str(issue.get("message") or issue.get("detail") or ""), 180)[0],
                })
        render_page_present = bool(i <= len(preview_files) or (pdf_pages is not None and i <= pdf_pages))
        if not render_page_present:
            issue_details.append({"kind": "render", "type": "no_rendered_page", "severity": "warning", "message": "No preview/PDF page is available for this slide."})
            counts["warning"] += 1
        status = _status_from_issues(counts.get("error", 0), counts.get("warning", 0))

        slides.append({
            "slide": i,
            "id": plan.get("id") or cmap.get("id") or f"S{i}",
            "role": plan.get("role") or cmap.get("role") or "unknown",
            "title": title,
            "claim": claim,
            "bullets": [normalize_ws(str(b)) for b in bullets if str(b).strip()],
            "evidence": quotes,
            "source_ids": sorted({str(q.get("source_id")) for q in quotes if q.get("source_id")}),
            "expected_numbers": expected_numbers,
            "visual": visual,
            "notes": notes,
            "preview_path": preview_files[i - 1] if i <= len(preview_files) else None,
            "actual_text": normalize_ws(str(actual.get("text") or ""))[:1200],
            "checks": {
                "status": status,
                "errors": counts.get("error", 0),
                "warnings": counts.get("warning", 0),
                "issues": issue_details,
                "render_page_present": render_page_present,
            },
        })

    summary_counts = Counter(s["checks"]["status"] for s in slides)
    gold = {
        "schema_version": "page-gold-standard/v1",
        "case_id": spec.get("case_id"),
        "mode": spec.get("mode") or workorder.get("mode"),
        "language": spec.get("language") or workorder.get("language"),
        "title": workorder.get("title") or spec.get("title") or "",
        "slide_count": len(slides),
        "expected_slide_count": spec.get("slide_count"),
        "generated_at": now_iso(),
        "summary": {
            "slides": len(slides),
            "pass": summary_counts.get("pass", 0),
            "warn": summary_counts.get("warn", 0),
            "fail": summary_counts.get("fail", 0),
            "status": _status_from_issues(summary_counts.get("fail", 0), summary_counts.get("warn", 0)),
            "slides_with_evidence": sum(1 for s in slides if s["evidence"]),
            "slides_with_notes": sum(1 for s in slides if s["notes"]),
            "slides_with_visual": sum(1 for s in slides if s["visual"]),
            "slides_with_preview": sum(1 for s in slides if s["preview_path"]),
            "render_status": render.get("render_status"),
        },
        "render": {
            "render_status": render.get("render_status"),
            "preview_kind": render.get("preview_kind"),
            "is_real_office_render": str(render.get("render_status") or "") in {"rendered", "rendered_with_warnings", "pdf_rendered_preview_missing"} and "proxy" not in str(render.get("preview_kind") or ""),
            "pdf_page_count": pdf_pages,
        },
        "slides": slides,
        "note": "Page-level review sheet derived from the actual workorder, evidence map and checks. It is not an official score.",
    }

    lines = [
        f"# Page-level gold standard — {gold['case_id'] or 'case'}",
        "",
        f"Generated: {gold['generated_at']}  ",
        f"Mode: {gold['mode']}  ",
        f"Slides: {gold['slide_count']}  ",
        f"Status: {gold['summary']['status']} (pass {gold['summary']['pass']}, warn {gold['summary']['warn']}, fail {gold['summary']['fail']})",
        "",
        "This sheet is generated from the actual run. It records what each slide is expected to say, which evidence supports it, and which checks passed. It is not an official grader score.",
        "",
        "| # | Role | Title | Evidence | Visual | Numbers | Status |",
        "|---|---|---|---|---|---|---|",
    ]
    for s in slides:
        ev_txt = "; ".join(f"{q.get('source_id') or ''} {q.get('locator') or ''}".strip() for q in s["evidence"]) or "—"
        vis_txt = "; ".join(s["visual"]) or "—"
        num_txt = ", ".join(s["expected_numbers"][:8]) or "—"
        safe = lambda x: str(x).replace("|", "/").replace("\n", " ")
        lines.append(f"| {s['slide']} | {safe(s['role'])} | {safe(s['title'])[:90]} | {safe(ev_txt)[:120]} | {safe(vis_txt)[:90]} | {safe(num_txt)[:90]} | **{s['checks']['status']}** |")
    lines.append("")
    for s in slides:
        lines.append(f"## Slide {s['slide']}: {s['title'] or '(untitled)'}")
        lines.append("")
        lines.append(f"- Role: `{s['role']}`; check status: **{s['checks']['status']}**")
        if s["claim"]:
            lines.append(f"- Expected claim: {s['claim']}")
        if s["bullets"]:
            lines.append("- Expected support bullets:")
            for b in s["bullets"][:4]:
                lines.append(f"  - {b}")
        if s["evidence"]:
            lines.append("- Evidence anchors:")
            for q in s["evidence"][:4]:
                lines.append(f"  - `{q.get('source_id') or ''}` / `{q.get('locator') or ''}`: {truncate_text(str(q.get('quote') or ''), 220)[0]}")
        if s["visual"]:
            lines.append("- Expected visual: " + "; ".join(s["visual"]))
        if s["expected_numbers"]:
            lines.append("- Numbers to check: " + ", ".join(s["expected_numbers"][:16]))
        if s["notes"]:
            lines.append("- Speaker note: " + truncate_text(s["notes"], 260)[0])
        if s["checks"]["issues"]:
            lines.append("- Review flags:")
            for it in s["checks"]["issues"][:8]:
                lines.append(f"  - `{it.get('kind')}/{it.get('type')}` ({it.get('severity')}): {it.get('message')}")
        lines.append("")
    return gold, "\n".join(lines).rstrip() + "\n"


def write_page_gold(output_dir: str | Path, spec: dict[str, Any], workorder: dict[str, Any], evidence_map: dict[str, Any], checks: dict[str, Any], render: dict[str, Any], final_snapshot: dict[str, Any] | None = None) -> tuple[dict[str, Any], str, str]:
    out = Path(output_dir)
    gold, md = build_page_gold(spec, workorder, evidence_map, checks, render, final_snapshot)
    json_path = out / "page_gold_standard.json"
    md_path = out / "page_gold_standard.md"
    write_json(json_path, gold)
    write_text(md_path, md)
    return gold, str(json_path), str(md_path)
