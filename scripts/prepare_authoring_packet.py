"""Prepare a compact source packet for an Agent to author/refine a slide workorder.

The deterministic planner is a safe baseline. When the Agent wants a better
narrative, audience adaptation or translation, it reads this packet, writes
`slide-workorder.json`, and lets `validate_workorder.py` + `run_pipeline.py`
enforce the same evidence contract. No model call happens inside this script.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from case_io import load_case
from common import ensure_dir, normalize_ws, read_json, truncate_text, write_json
from source_extract import extract_all


def _packet_chunks(
    source_index: dict[str, Any], max_chars: int = 1100, max_per_section: int = 40,
    max_total_chars: int = 30000, focus_text: str = "",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    import re

    grouped: dict[str, list[dict[str, Any]]] = {}
    for order, c in enumerate(source_index.get("chunks", [])):
        sec = normalize_ws(c.get("section") or "") or "(no section)"
        grouped.setdefault(sec, []).append((order, c))
    focus = {w.lower() for w in re.findall(r"[A-Za-z]{4,}|[\u4e00-\u9fff]{2,}", focus_text or "")}
    candidates: list[tuple[float, int, str, dict[str, Any]]] = []
    total_sections = 0
    for sec, items in grouped.items():
        total_sections += 1
        for order, c in items[:max_per_section]:
            txt = str(c.get("text") or "")
            trunc, _ = truncate_text(txt, max_chars)
            hit = sum(1 for w in focus if w and w in (txt + " " + sec).lower()) if focus else 0
            score = hit * 2.0 + (1.0 if order < 60 else 0.0)
            candidates.append((score, order, sec, {
                "id": c.get("id"),
                "source_id": c.get("source_id"),
                "locator": c.get("locator"),
                "page": c.get("page"),
                "section": c.get("section") or "",
                "text": trunc,
                "text_truncated": len(txt) > len(trunc),
                "hash": c.get("hash"),
            }))
    # Keep high-relevance chunks first when a hard total cap applies, then
    # restore document order in the packet for readable narrative context.
    selected: list[tuple[int, dict[str, Any]]] = []
    used = 0
    omitted = 0
    omitted_sections: set[str] = set()
    for score, order, sec, item in sorted(candidates, key=lambda x: (-x[0], x[1])):
        cost = len(item.get("text") or "") + 120
        if max_total_chars > 0 and selected and used + cost > max_total_chars:
            omitted += 1
            omitted_sections.add(sec)
            continue
        selected.append((order, item))
        used += cost
    selected.sort(key=lambda x: x[0])
    stats = {
        "total_sections": total_sections,
        "included_chunks": len(selected),
        "omitted_chunks": omitted,
        "omitted_sections": sorted(omitted_sections),
        "max_total_chars": max_total_chars,
        "approx_chars_used": used,
        "truncated": omitted > 0,
    }
    return [x[1] for x in selected], stats


def _packet_chunks_legacy(source_index: dict[str, Any], max_chars: int = 1100, max_per_section: int = 40) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for c in source_index.get("chunks", []):
        sec = normalize_ws(c.get("section") or "") or "(no section)"
        grouped.setdefault(sec, []).append(c)
    out: list[dict[str, Any]] = []
    for sec, chunks in grouped.items():
        for c in chunks[:max_per_section]:
            txt = str(c.get("text") or "")
            trunc, _ = truncate_text(txt, max_chars)
            out.append({
                "id": c.get("id"),
                "source_id": c.get("source_id"),
                "locator": c.get("locator"),
                "page": c.get("page"),
                "section": c.get("section") or "",
                "text": trunc,
                "text_truncated": len(txt) > len(trunc),
                "hash": c.get("hash"),
            })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Prepare an Agent authoring packet from input materials.")
    ap.add_argument("--input", required=True, help="Input directory containing case.json/task.md and source files")
    ap.add_argument("--work", default="work", help="Work directory for source_index/figure_index/packet")
    ap.add_argument("--output", help="Packet path (default: <work>/authoring_packet.json)")
    ap.add_argument("--case", help="Optional explicit case.json")
    ap.add_argument("--task", help="Optional explicit task.md")
    ap.add_argument("--source-index", help="Reuse an existing source_index.json")
    ap.add_argument("--figure-index", help="Reuse an existing figure_index.json")
    ap.add_argument("--max-chars", type=int, default=1100)
    ap.add_argument("--max-per-section", type=int, default=40)
    ap.add_argument("--max-total-chars", type=int, default=30000, help="Global packet chunk budget; 0 disables it")
    args = ap.parse_args()

    input_dir = Path(args.input).resolve()
    work_dir = ensure_dir(Path(args.work).resolve())
    spec = load_case(input_dir=input_dir, work_dir=work_dir, case_path=args.case, task_path=args.task)
    if args.source_index:
        source_index = read_json(args.source_index, {}) or {}
        figure_index = read_json(args.figure_index, {}) if args.figure_index else {"figures": [], "warnings": []}
    else:
        source_index, figure_index = extract_all(spec, work_dir)
        write_json(work_dir / "source_index.json", source_index)
        write_json(work_dir / "figure_index.json", figure_index)

    packet_chunks, packet_stats = _packet_chunks(
        source_index,
        max_chars=max(300, args.max_chars),
        max_per_section=max(1, args.max_per_section),
        max_total_chars=max(0, args.max_total_chars),
        focus_text=spec.get("task_text") or "",
    )
    packet = {
        "schema_version": "authoring-packet/v1",
        "case_id": spec.get("case_id"),
        "task": {
            "task_text": spec.get("task_text") or "",
            "mode": spec.get("mode"),
            "language": spec.get("language"),
            "audience": spec.get("audience"),
            "slide_count": spec.get("slide_count"),
            "slide_count_exact": spec.get("slide_count_exact"),
            "constraints": spec.get("constraints") or [],
            "output_contract_keys": spec.get("output_contract_keys") or [],
            "output_contract": spec.get("output_contract"),
        },
        "documents": [
            {
                "source_id": d.get("source_id"), "name": d.get("name"), "kind": d.get("kind"),
                "pages": d.get("pages"), "extraction_method": d.get("extraction_method"),
                "title_candidate": d.get("title_candidate"), "chunk_count": d.get("chunk_count"),
                "identifiers": d.get("identifiers") or [],
            }
            for d in source_index.get("documents", [])
        ],
        "chunks": packet_chunks,
        "packet_stats": packet_stats,
        "packet_truncated": bool(packet_stats.get("truncated")),
        "omitted_chunks": packet_stats.get("omitted_chunks", 0),
        "omitted_sections": packet_stats.get("omitted_sections", []),
        "tables": [
            {"id": t.get("id"), "source_id": t.get("source_id"), "locator": t.get("locator"), "rows": (t.get("rows") or [])[:12]}
            for t in source_index.get("tables", [])
        ],
        "figures": [
            {
                "id": f.get("id"), "path": f.get("path"), "source_id": f.get("source_id"),
                "locator": f.get("locator"), "label": f.get("label"), "caption": f.get("caption"),
                "confidence": f.get("confidence"), "kind": f.get("kind"), "extraction": f.get("extraction"),
                "width": f.get("width"), "height": f.get("height"), "sha256": f.get("sha256"),
            }
            for f in figure_index.get("figures", [])
        ],
        "instructions": {
            "workorder_schema": "slide-workorder/v1",
            "hard_rules": [
                "Each content slide needs at least one exact source quote; copy the quote verbatim from a chunk above and keep its source_id/locator.",
                "You may shorten, paraphrase, translate or adapt the on-slide claim/bullets to the audience, but NEVER change numbers, units, named entities, increase/decrease direction, or negation relative to the evidence quote.",
                "Do not invent citations, statistics, figures, table rows or conclusions. Use evidence_optional true only for title/sources slides.",
                "Figures must come from the figures list; tables from the tables list. Never fabricate a figure or data point.",
                "Keep the requested slide count and language unless the task says otherwise.",
                "If packet_truncated is true, use the listed omitted_sections/source_index.json for additional evidence; do not invent content for omitted chunks.",
            ],
            "recommended_roles": ["title", "background", "question|aim", "methods", "result/theme", "limitation", "conclusion", "sources"],
            "workorder_skeleton": {
                "schema_version": "slide-workorder/v1",
                "case_id": spec.get("case_id"),
                "mode": spec.get("mode", "generate"),
                "language": spec.get("language", "en"),
                "title": spec.get("title") or "",
                "audience": spec.get("audience") or "",
                "slide_count": spec.get("slide_count"),
                "slides": [
                    {
                        "id": "S1", "role": "background", "title": "Short slide title",
                        "claim": "Concise claim preserving numbers/direction/negation",
                        "bullets": ["Optional supporting point"],
                        "evidence": [{"source_id": "SOURCE_ID", "locator": "LOCATOR", "quote": "EXACT VERBATIM SOURCE SENTENCE", "role": "claim"}],
                        "figure": None, "notes": "Speaker notes", "layout_hint": "content",
                    }
                ],
                "ops": [], "ops_unparsed": [],
            },
            "commands": [
                "python scripts/validate_workorder.py --workorder <slide-workorder.json> --source-index <work/source_index.json> --spec <work/case_contract.json>",
                "python scripts/run_pipeline.py --input <input> --output <output> --work <work> --workorder <slide-workorder.json>",
            ],
        },
        "source_index_path": str(work_dir / "source_index.json"),
        "figure_index_path": str(work_dir / "figure_index.json"),
    }
    out = Path(args.output).resolve() if args.output else work_dir / "authoring_packet.json"
    write_json(out, packet)
    print(f"authoring_packet written: {out}")
    print(f"documents={len(packet['documents'])} chunks={len(packet['chunks'])} figures={len(packet['figures'])} tables={len(packet['tables'])} truncated={packet['packet_truncated']} omitted_chunks={packet['omitted_chunks']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
