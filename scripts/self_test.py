"""Self-contained regression checks for the Academic PPT Authoring Skill.

Run with:
    python scripts/self_test.py            # fast core checks
    python scripts/self_test.py --full     # also runs the synthetic end-to-end smoke test

The checks are synthetic and never claim to be official benchmark results.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from planner import auto_plan, parse_edit_ops
from prepare_authoring_packet import _packet_chunks
from result_io import validate_output_contract
from page_gold import build_page_gold, write_page_gold
from validate_workorder import validate
from verify_export import _proxy_previews, numeric_audit, verify_claim_grounding


def _source_index() -> dict:
    chunks = [
        {"id": "p-p1-01", "source_id": "p", "locator": "p.1 ¶1 §Results", "page": 1, "section": "Results",
         "text": "The structured condition improved the primary endpoint by 18.5%, whereas the control condition improved by 7.2%."},
        {"id": "p-p2-01", "source_id": "p", "locator": "p.2 ¶1 §Discussion", "page": 2, "section": "Discussion",
         "text": "A secondary sensitivity analysis reported 5% missing data in the control arm."},
        {"id": "p-p1-02", "source_id": "p", "locator": "p.1 ¶2 §Results", "page": 1, "section": "Results",
         "text": "The structured condition reached 52.4% adherence compared with 44.1% in the control condition."},
    ]
    tables = [{"id": "p-table1", "source_id": "p", "locator": "rows 1-2", "rows": [["Method", "Accuracy (%)"], ["Baseline", "78.4"]]}]
    return {"chunks": chunks, "tables": tables, "documents": [{"source_id": "p", "name": "paper.pdf", "title_candidate": "Synthetic paper"}], "warnings": []}


def _check_ops() -> None:
    text = (
        'Compress slide 2 to 2 bullets. Delete bullet 2 on slide 3. '
        'Set the claim on slide 4 to "A concise paraphrase with 12% improvement". '
        'Replace "old" with "new" on slides 2-4. Replace "old" with "new" on all slides. Move slide 5 to position 2.'
    )
    ops, unparsed = parse_edit_ops(text)
    kinds = [o.get("op") for o in ops]
    assert not unparsed, unparsed
    for kind in ("compress_slide", "delete_bullet", "set_claim", "replace_text", "move_slide"):
        assert kind in kinds, kinds
    assert any(o.get("scope") == "all" for o in ops)
    assert len([o for o in ops if o.get("op") == "replace_text" and isinstance(o.get("slide"), int)]) == 3


def _check_titles_and_notes() -> None:
    spec = {"case_id": "synthetic", "title": "Synthetic paper", "language": "en", "slide_count": 5, "slide_count_exact": True}
    plan = auto_plan(spec, _source_index(), {"figures": []})
    content = [s for s in plan["slides"] if s.get("role") not in {"title", "sources"}]
    assert content, plan
    assert not any(str(s.get("title", "")).startswith("Key finding") for s in content), [s.get("title") for s in content]
    assert all(len(str(s.get("title") or "")) > 0 for s in content)
    assert any("Likely question" in str(s.get("notes")) for s in content), content[0].get("notes")


def _check_claim_fidelity_and_numeric() -> None:
    si = _source_index()
    quote = si["chunks"][0]["text"]
    evidence = [{"source_id": "p", "locator": "p.1 ¶1 §Results", "quote": quote, "role": "claim"}]
    good = {"slides": [{"role": "result", "title": "Primary endpoint", "claim": "Structured condition: +18.5% on the primary endpoint vs +7.2% in control.", "bullets": [], "evidence": evidence}]}
    assert verify_claim_grounding(good)["issue_count"] == 0, verify_claim_grounding(good)
    bad_num = {"slides": [{"role": "result", "title": "Primary endpoint", "claim": "Structured condition: +19.5% on the primary endpoint vs +7.2% in control.", "bullets": [], "evidence": evidence}]}
    assert any(i["type"] == "claim_numeric_not_in_evidence" for i in verify_claim_grounding(bad_num)["issues"])
    bad_dir = {"slides": [{"role": "result", "title": "Primary endpoint", "claim": "Structured condition reduced the primary endpoint by 18.5% vs 7.2% in control.", "bullets": [], "evidence": evidence}]}
    assert any(i["type"] == "claim_direction_changed" for i in verify_claim_grounding(bad_dir)["issues"])
    other_page = {"slides": [
        {"role": "result", "title": "Primary endpoint", "claim": "The primary endpoint improved by 18.5%.", "bullets": [], "evidence": evidence},
        {"role": "result", "title": "Other page", "claim": "Missing data was 5%.", "bullets": [], "evidence": [{"source_id": "p", "locator": "p.1 ¶1 §Results", "quote": quote, "role": "claim"}]},
    ]}
    issues = numeric_audit(other_page, si, {"case_id": "s", "title": "T"})["issues"]
    assert any(i.get("token") == "5%" and i.get("slide") == 2 for i in issues), issues
    fake_table = {"slides": [{"role": "result", "title": "Table", "claim": "Baseline was 78.4%.", "bullets": [], "evidence": evidence,
                              "table": {"table_id": "p-table1", "rows": [["Method", "Accuracy (%)"], ["Baseline", "92%"]]}}]}
    t_issues = numeric_audit(fake_table, si, {"case_id": "s", "title": "T"})["issues"]
    assert any(i["type"] == "table_cell_not_in_source" for i in t_issues), t_issues


def _check_edited_claims() -> None:
    si = _source_index()
    quote = si["chunks"][0]["text"]
    w = {"mode": "edit", "edited_claims": [{
        "slide": 2,
        "claim": "Structured condition: +18.5% vs +7.2% control.",
        "evidence": [{"source_id": "p", "locator": "p.1 ¶1 §Results", "quote": quote, "role": "claim"}],
    }], "ops": []}
    report = validate(w, si, {"case_id": "s", "title": "T"}, work_dir=None)
    assert report["passed"], report["summary"]
    w["edited_claims"][0]["claim"] = "Structured condition: +19.5% vs +7.2% control."
    report2 = validate(w, si, {"case_id": "s", "title": "T"}, work_dir=None)
    assert not report2["passed"], report2["summary"]


def _check_packet_cap() -> None:
    si = _source_index()
    big = {"chunks": [{"id": f"c{i}", "source_id": "p", "locator": f"p.{i} ¶1", "text": "result text " * 40, "section": f"S{i % 3}"} for i in range(120)]}
    chunks, stats = _packet_chunks(big, max_chars=5000, max_per_section=100, max_total_chars=1500, focus_text="result")
    assert stats["truncated"] and stats["omitted_chunks"] > 0, stats
    assert stats["approx_chars_used"] <= 1800, stats
    assert chunks


def _check_chart_binding_and_audit() -> None:
    si = _source_index()
    si["tables"] = [{"id": "p-table1", "source_id": "p", "locator": "rows 1-3",
                     "rows": [["Year", "Control", "Intervention"], ["2020", "10.0", "12.0"], ["2021", "12.5", "15.0"]]}]
    si["documents"][0]["kind"] = "table"
    spec = {"case_id": "synthetic-chart", "task_text": "Create exactly 3 slides and insert a native column chart from the table.",
            "language": "en", "slide_count": 3, "slide_count_exact": True, "title": "Synthetic chart"}
    plan = auto_plan(spec, si, {"figures": []})
    assert len(plan["slides"]) == 3, len(plan["slides"])
    charts = [s.get("chart") for s in plan["slides"] if s.get("chart")]
    assert charts, [(s.get("role"), s.get("table"), s.get("chart")) for s in plan["slides"]]
    assert charts[0]["series"] and charts[0]["categories"], charts[0]
    audit = numeric_audit(plan, si, spec)
    assert audit["issue_count"] == 0, audit["issues"]
    tampered = {"slides": [{"chart": {"table_id": "p-table1", "categories": ["2020"], "series": [
        {"name": "Control", "values": [99.9], "values_raw": ["99.9"]}]}}]}
    bad = numeric_audit(tampered, si, spec)
    assert any(i["type"] == "chart_value_not_in_source_table" for i in bad["issues"]), bad["issues"]


def _check_contract_validation() -> None:
    contract = {"type": "object", "required": ["status", "summary"], "properties": {
        "status": {"type": "string"},
        "summary": {"type": "string"},
        "content_map": {"type": "object", "required": ["slides"]},
    }}
    good = {"status": "partial", "summary": "ok", "content_map": {"slides": []}}
    assert validate_output_contract(good, contract, list(contract["properties"].keys()))["passed"]
    bad = {"status": "partial", "summary": "ok", "content_map": []}
    rep = validate_output_contract(bad, contract, list(contract["properties"].keys()))
    assert not rep["passed"] and any(i["type"] == "contract_type_mismatch" for i in rep["issues"]), rep
    enum_contract = {"type": "object", "properties": {"status": {"type": "string", "enum": ["complete", "partial"]}}}
    enum_bad = {"status": "done"}
    rep2 = validate_output_contract(enum_bad, enum_contract, ["status"])
    assert not rep2["passed"] and any(i["type"] == "contract_value_not_in_enum" for i in rep2["issues"]), rep2


def _check_extended_edit_parser() -> None:
    ops, unparsed = parse_edit_ops(
        'Add a slide titled "Robustness check" with bullets "Sensitivity analysis" and "Bootstrap CI". '
        'Replace the image on slide 2 with "figure2.png". Translate slide 3 to English please.'
    )
    assert any(o.get("op") == "insert_slide" and o.get("title") == "Robustness check" for o in ops), ops
    assert any(o.get("op") == "replace_image" and o.get("path") == "figure2.png" for o in ops), ops
    assert any("requires_authored_rewrite" in str(x) for x in unparsed), unparsed


def _check_claim_modal_units() -> None:
    evidence = [{"role": "claim", "quote": "Treatment was associated with a 2.4% reduction in risk at 12 months."}]
    slides = [{"role": "result", "claim": "Treatment proves a 2.4% reduction; dose was 50 mg at 12 months.", "bullets": [], "evidence": evidence}]
    types = {i["type"] for i in verify_claim_grounding({"slides": slides})["issues"]}
    assert "claim_modality_stronger" in types, types
    assert "claim_unit_not_in_evidence" in types, types
    good = [{"role": "result", "claim": "Treatment was associated with a 2.4% reduction at 12 months.", "bullets": [], "evidence": evidence}]
    assert verify_claim_grounding({"slides": good})["issue_count"] == 0, verify_claim_grounding({"slides": good})


def _check_contract_extended() -> None:
    contract = {"type": "object", "required": ["status", "items"], "additionalProperties": False, "properties": {
        "status": {"type": "string", "pattern": "^(complete|partial)$"},
        "items": {"type": "array", "minItems": 1, "items": {"oneOf": [
            {"type": "string", "minLength": 2}, {"type": "object", "required": ["id"]}
        ]}},
    }}
    good = {"status": "partial", "items": ["ok", {"id": 1}]}
    rep = validate_output_contract(good, contract, ["status", "items"])
    assert rep["passed"], rep
    bad = {"status": "done", "items": [], "extra": 1}
    rep2 = validate_output_contract(bad, contract, ["status", "items"])
    types = {i["type"] for i in rep2["issues"]}
    assert "contract_pattern_mismatch" in types and "contract_min_items" in types and "contract_additional_property" in types, types


def _check_runtime_page_gold() -> None:
    td = Path.cwd() / f"ppt_gold_check_{os.getpid()}"
    shutil.rmtree(td, ignore_errors=True)
    td.mkdir(parents=True, exist_ok=True)
    try:
        spec = {"case_id": "gold-check", "mode": "generate", "language": "en", "slide_count": 2}
        si = _source_index()
        w = {"title": "Gold check", "slides": [
            {"id": "S1", "role": "title", "title": "Gold check", "claim": "", "bullets": [], "evidence": [], "notes": "title notes"},
            {"id": "S2", "role": "result", "title": "Primary result", "claim": "The primary endpoint improved by 18.5%.",
             "bullets": [], "evidence": [{"source_id": "p", "locator": "p.1", "quote": si["chunks"][0]["text"]}], "notes": "result notes"},
        ]}
        em = {"slides": [{"title": "Gold check"}, {"title": "Primary result", "claim": w["slides"][1]["claim"], "bullets": [], "evidence": w["slides"][1]["evidence"]}]}
        checks = {"evidence": {"issues": []}, "numeric_audit": {"issues": []}, "claim_fidelity": {"issues": []}, "structural": {"issues": []}, "deck_consistency": {"issues": []}}
        render = {"render_status": "proxy_only", "preview_files": [str(td / "preview-01.png"), str(td / "preview-02.png")], "pdf_page_count": 2}
        gold, md_lines = build_page_gold(spec, w, em, checks, render, {"slides": [{"title": "Gold check"}, {"title": "Primary result", "text": "The primary endpoint improved by 18.5%."}]})
        assert gold["slide_count"] == 2 and gold["summary"]["slides_with_preview"] == 2, gold["summary"]
        assert "Slide 2: Primary result" in md_lines
        g2, jp, mp = write_page_gold(td, spec, w, em, checks, render, {"slides": []})
        assert Path(jp).exists() and Path(mp).exists() and g2["schema_version"] == "page-gold-standard/v1"
    finally:
        shutil.rmtree(td, ignore_errors=True)


def _check_proxy_pdf_and_fake_office_render() -> None:
    from pptx import Presentation
    from verify_export import render_deck
    td = Path.cwd() / f"ppt_render_check_{os.getpid()}"
    shutil.rmtree(td, ignore_errors=True)
    td.mkdir(parents=True, exist_ok=True)
    try:
        pptx_path = td / "one.pptx"
        prs = Presentation()
        s = prs.slides.add_slide(prs.slide_layouts[6])
        tb = s.shapes.add_textbox(100000, 100000, 3000000, 500000)
        tb.text_frame.text = "Render check slide"
        prs.save(str(pptx_path))
        files, kind, errs, pdf_path = _proxy_previews(pptx_path, td)
        assert len(files) == 1 and kind == "layout_proxy_pdf" and Path(str(pdf_path)).exists() and not errs, (files, kind, errs, pdf_path)
        # Fake Office renderer: writes one real PNG page per requested page.
        fake = td / "fake_render.py"
        fake.write_text(
            "import argparse, pathlib\nfrom PIL import Image, ImageDraw\n"
            "p=argparse.ArgumentParser(); p.add_argument('--input'); p.add_argument('--outdir'); p.add_argument('--name'); a=p.parse_args()\n"
            "o=pathlib.Path(a.outdir); o.mkdir(parents=True, exist_ok=True)\n"
            "im=Image.new('RGB',(960,540),'white'); d=ImageDraw.Draw(im); d.text((40,40),'FAKE OFFICE RENDER',fill='black')\n"
            "im.save(o/'page-01.png')\n", encoding="utf-8")
        os.environ["OFFICE_RENDERER_CMD"] = f'"{sys.executable}" "{fake}" --input "{{input}}" --outdir "{{outdir}}" --name "{{name}}"'
        try:
            rr = render_deck(pptx_path, td / "out", td / "work", 1, preferred_pdf_name="one.pdf")
            assert rr["render_status"] == "rendered", rr
            assert rr["preview_kind"] in {"office_render_images", "office_render_images_pdf_assembled"}, rr["preview_kind"]
            assert len(rr["preview_files"]) == 1, rr["preview_files"]
        finally:
            os.environ.pop("OFFICE_RENDERER_CMD", None)
    finally:
        shutil.rmtree(td, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="also run the synthetic end-to-end smoke test")
    args = ap.parse_args()
    checks = [_check_ops, _check_titles_and_notes, _check_claim_fidelity_and_numeric, _check_edited_claims, _check_packet_cap, _check_chart_binding_and_audit, _check_contract_validation, _check_extended_edit_parser, _check_claim_modal_units, _check_contract_extended, _check_runtime_page_gold, _check_proxy_pdf_and_fake_office_render]
    for fn in checks:
        fn()
        print(f"PASS {fn.__name__}")
    if args.full:
        smoke = SCRIPT_DIR / "smoke_test.py"
        td_path = Path.cwd() / f".ppt_selftest_{os.getpid()}"
        td = str(td_path)
        td_path.mkdir(exist_ok=True)
        try:
            proc = subprocess.run([sys.executable, str(smoke), "--root", td], text=True, encoding="utf-8", errors="replace", capture_output=True)
            if proc.returncode != 0:
                print((proc.stdout or "")[-2000:])
                print((proc.stderr or "")[-1000:])
                raise SystemExit("smoke test failed")
        finally:
            shutil.rmtree(td, ignore_errors=True)
        print("PASS smoke_test.py --full")
    print(json.dumps({"passed": True, "checks": len(checks), "full": bool(args.full)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
