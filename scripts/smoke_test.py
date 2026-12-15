"""Self-contained smoke test with synthetic demo data (NOT official case output).

Creates a synthetic research note, a master/layout template, and a starting
deck in a temporary directory, runs the pipeline in generate and edit modes,
checks evidence/render/version behavior, and exercises rollback.

Run:
  python scripts/smoke_test.py [--keep] [--root PATH]
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _build_template(path: Path) -> None:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    # Add a visible master-level footer/bar to verify master preservation.
    try:
        master = prs.slide_master
        bar = master.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(0.18), Inches(7.5))
        bar.fill.solid()
        bar.fill.fore_color.rgb = RGBColor(0x1F, 0x4E, 0x79)
        bar.line.fill.background()
        fb = master.shapes.add_textbox(Inches(0.6), Inches(7.12), Inches(7.0), Inches(0.25))
        fb.text_frame.text = "SYNTHETIC TEMPLATE FOOTER"
        for r in fb.text_frame.paragraphs[0].runs:
            r.font.size = Pt(9)
            r.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
    except Exception:
        pass
    # Add a sample slide so the generator must clear example content without touching master/layouts.
    sample = prs.slides.add_slide(prs.slide_layouts[1])
    sample.shapes.title.text = "Example slide to be replaced"
    for ph in sample.placeholders:
        if ph != sample.shapes.title and ph.has_text_frame:
            ph.text_frame.text = "Template sample content"
    prs.save(str(path))


def _write_demo_inputs(input_dir: Path, template_name: str = "target-template.pptx") -> None:
    input_dir.mkdir(parents=True, exist_ok=True)
    source = """# Synthetic demonstration paper (NOT real research)

## Abstract
Reliable academic slides require one clear claim per page and a traceable connection to the source text. This synthetic example reports a controlled demonstration with 120 simulated participants across 3 sessions. The primary endpoint improved by 18.5% in the structured condition compared with 7.2% in the control condition.

## Introduction
Presentation tools often overload slides with long paragraphs and make it difficult to check whether numbers match the source. The practical gap is a reproducible workflow that preserves evidence locators while keeping every slide editable.

## Methods
We generated a synthetic dataset with 120 participants and 3 repeated sessions. Slides were assembled from template layouts, and every quoted sentence was compared with the extracted source chunk. Numeric values were copied verbatim and never rounded. The pipeline also checked slide bounds and exported page count.

## Results
The structured condition improved the primary endpoint by 18.5%, whereas the control condition improved by 7.2%. The difference was 11.3 percentage points in this synthetic demonstration. All 6 slides retained speaker notes and verified evidence locators.

## Limitations
This synthetic demonstration does not establish clinical or educational efficacy. Only one template and 120 simulated participants were evaluated, and no real human subjects were involved.

## Conclusion
The demonstration supports a conservative evidence-traceable slide workflow. Images and figures must come from real source files, and any missing renderer or unsupported edit must be reported rather than hidden.
"""
    (input_dir / "source_note.md").write_text(source, encoding="utf-8")
    case = {
        "case_id": "synthetic-demo-001",
        "mode": "generate",
        "slide_count": 6,
        "audience": "Lab meeting",
        "language": "en",
        "template": template_name,
        "output_contract": {
            "status": "Run status as a string",
            "editable_source": "Path to the editable .pptx file",
            "export_artifact": "Path to the exported PDF if rendering is available, otherwise null",
            "content_map": "Path to the page-level evidence map JSON",
            "compliance_checks": "Object with verification and structural checks",
            "exceptions": "List of exceptions and warnings",
            "presentation_deck": "Path to the editable presentation deck",
        },
    }
    (input_dir / "case.json").write_text(json.dumps(case, ensure_ascii=False, indent=2), encoding="utf-8")
    task = """# Synthetic demo task

Create exactly 6 slides for a lab meeting in English using the provided template. Every content slide must make one claim and link to a real source locator. Keep all numbers verbatim, write speaker notes, export previews, and do not fabricate figures or benchmark scores.

This is a synthetic demonstration input, not an official test case.
"""
    (input_dir / "task.md").write_text(task, encoding="utf-8")


def _make_synthetic_figure(path: Path) -> None:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (960, 600), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([60, 80, 900, 540], outline=(31, 78, 121), width=3)
    d.rectangle([160, 360, 320, 500], fill=(31, 78, 121))
    d.rectangle([420, 290, 580, 500], fill=(70, 130, 180))
    d.text((120, 520), "Synthetic demo only — not real data", fill=(90, 90, 90))
    img.save(path)


def _check_result(result: dict, expected_slides: int, expect_status: str = "partial", required_keys: tuple[str, ...] | None = None) -> list[str]:
    errs: list[str] = []
    if result.get("status") != expect_status:
        errs.append(f"status={result.get('status')} expected {expect_status}")
    keys = required_keys or ("case_id", "editable_source", "export_artifact", "content_map", "compliance_checks", "exceptions", "presentation_deck")
    for key in keys:
        if key not in result:
            errs.append(f"missing contract/result key: {key}")
    if result.get("slide_count") != expected_slides:
        errs.append(f"slide_count={result.get('slide_count')} expected {expected_slides}")
    if not Path(str(result.get("editable_source"))).exists():
        errs.append("editable_source missing on disk")
    checks = result.get("compliance_checks") or {}
    ev = checks.get("evidence") or {}
    if ev.get("unverified_items", 0) != 0:
        errs.append(f"unverified evidence={ev.get('unverified_items')}")
    if not ev.get("all_content_slides_verified", False):
        errs.append("not all content slides verified")
    num = checks.get("numeric_audit") or {}
    if any(i.get("severity") == "error" for i in (num.get("issues") or [])):
        errs.append("numeric audit error")
    if checks.get("template", {}).get("master_unchanged") is not True:
        errs.append("template master changed or missing")
    if result.get("render", {}).get("status") != "proxy_only":
        errs.append(f"expected proxy_only render in local smoke test, got {result.get('render', {}).get('status')}")
    if len(result.get("render", {}).get("previews") or []) != expected_slides:
        errs.append("preview count mismatch")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=None, help="Root directory for demo files (default: fresh temp dir)")
    ap.add_argument("--keep", action="store_true", help="Keep temporary files")
    args = ap.parse_args()
    base = Path(args.root).resolve() if args.root else Path(tempfile.mkdtemp(prefix="ppt_skill_smoke_"))
    base.mkdir(parents=True, exist_ok=True)

    # Import after sys.path setup.
    from run_pipeline import main as pipeline_main
    from pptx import Presentation
    from pptx.util import Inches

    report: dict = {"base": str(base), "checks": []}
    errors: list[str] = []

    # --- Generate mode ---
    gen_in = base / "generate_input"
    gen_out = base / "generate_output"
    gen_work = base / "generate_work"
    _write_demo_inputs(gen_in)
    _build_template(gen_in / "target-template.pptx")
    rc = pipeline_main(["--input", str(gen_in), "--output", str(gen_out), "--work", str(gen_work)])
    gen_result = json.loads((gen_out / "result.json").read_text(encoding="utf-8"))
    e = _check_result(gen_result, 6, expect_status="partial")
    errors.extend(f"generate: {x}" for x in e)
    report["checks"].append({"stage": "generate", "rc": rc, "errors": e, "status": gen_result.get("status")})

    # Verify template master/layout/theme bytes unchanged against the template input.
    from pptx_kit import package_hashes, diff_hashes

    h_in = package_hashes(gen_in / "target-template.pptx")
    h_out = package_hashes(gen_out / "presentation.pptx")
    td = diff_hashes(h_in, h_out)
    if not td["unchanged"]:
        errors.append(f"generate: template master/layout/theme bytes changed: {td}")
    report["checks"].append({"stage": "template_integrity", "diff": td})

    # Verify slides are editable: reopen and assert title/body are native text.
    prs_gen = Presentation(str(gen_out / "presentation.pptx"))
    if len(prs_gen.slides) != 6:
        errors.append("generate: reopened deck slide count != 6")
    for si, sl in enumerate(prs_gen.slides, start=1):
        text = "\n".join(sh.text for sh in sl.shapes if sh.has_text_frame)
        if len(text.strip()) < 10:
            errors.append(f"generate: slide {si} has too little editable text")
        notes = sl.notes_slide.notes_text_frame.text if sl.has_notes_slide else ""
        if len(notes.strip()) < 15:
            errors.append(f"generate: slide {si} missing notes")

    # --- Explicit workorder with a real synthetic figure ---
    # Place the synthetic figure in the input directory so the media-path
    # whitelist treats it like a real organizer-supplied figure.
    fig_path = gen_in / "synthetic_demo_figure.png"
    _make_synthetic_figure(fig_path)
    wo = json.loads((gen_work / "slide-workorder.json").read_text(encoding="utf-8"))
    for slide in wo.get("slides", []):
        if slide.get("role") == "result":
            slide["figure"] = {
                "path": str(fig_path),
                "caption": "Synthetic demo figure only; not real research data.",
                "locator": "synthetic demo image",
                "source_id": "synthetic_demo_figure.png",
            }
            slide["layout_hint"] = "figure"
            break
    wo_path = base / "generate_work" / "slide-workorder-with-figure.json"
    wo_path.write_text(json.dumps(wo, ensure_ascii=False, indent=2), encoding="utf-8")
    gen2_out = base / "generate2_output"
    gen2_work = base / "generate2_work"
    # Copy input and add an explicit workorder arg.
    rc2 = pipeline_main(["--input", str(gen_in), "--output", str(gen2_out), "--work", str(gen2_work), "--workorder", str(wo_path)])
    gen2_result = json.loads((gen2_out / "result.json").read_text(encoding="utf-8"))
    e2 = _check_result(gen2_result, 6, expect_status="partial")
    errors.extend(f"generate_figure: {x}" for x in e2)
    prs_fig = Presentation(str(gen2_out / "presentation.pptx"))
    pic_count = sum(1 for sl in prs_fig.slides for sh in sl.shapes if sh.shape_type == 13)  # PICTURE enum = 13
    if pic_count < 1:
        errors.append("generate_figure: expected at least one real picture shape")
    report["checks"].append({"stage": "generate_figure", "rc": rc2, "errors": e2, "pictures": pic_count})

    # --- Edit mode on the generated deck ---
    edit_in = base / "edit_input"
    edit_out = base / "edit_output"
    edit_work = base / "edit_work"
    edit_in.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(gen_out / "presentation.pptx", edit_in / "starting-deck.pptx")
    shutil.copyfile(gen_in / "source_note.md", edit_in / "source_note.md")
    # Find a real string to replace on slide 3.
    prs_edit = Presentation(str(edit_in / "starting-deck.pptx"))
    slide3_text = "\n".join(sh.text for sh in prs_edit.slides[2].shapes if sh.has_text_frame)
    import re

    m = re.search(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)", slide3_text)
    old_num = m.group(1) if m else "120"
    new_num = "121" if old_num == "120" else (old_num + "1")  # synthetic edit test only
    edit_case = {
        "case_id": "synthetic-demo-edit-001",
        "mode": "edit",
        "starting_deck": "starting-deck.pptx",
        "language": "en",
        "ops": [
            {"op": "set_title", "slide": 2, "text": "Edited background title"},
            {"op": "replace_text", "slide": 3, "find": old_num, "replace": new_num},
            {"op": "add_notes", "slide": 4, "text": "Presenter reminder added by synthetic edit test."},
            {"op": "delete_slide", "slide": 6},
        ],
        "output_contract": {
            "status": "Run status",
            "editable_source": "Path to edited pptx",
            "content_map": "Path to evidence map",
            "deck_diff": "Path to per-slide diff",
            "version_history": "Path to version history",
        },
    }
    (edit_in / "case.json").write_text(json.dumps(edit_case, ensure_ascii=False, indent=2), encoding="utf-8")
    (edit_in / "task.md").write_text("Edit the starting deck using the listed ops; preserve all other slides and the master.", encoding="utf-8")
    rc3 = pipeline_main(["--input", str(edit_in), "--output", str(edit_out), "--work", str(edit_work)])
    edit_result = json.loads((edit_out / "result.json").read_text(encoding="utf-8"))
    e3 = _check_result(edit_result, 5, expect_status="partial", required_keys=("case_id", "editable_source", "content_map", "status", "deck_diff", "version_history"))
    errors.extend(f"edit: {x}" for x in e3)
    diff = json.loads((edit_out / "deck_diff.json").read_text(encoding="utf-8"))
    ops = (edit_result.get("compliance_checks") or {}).get("edit") or {}
    if ops.get("ops_completed") != 4 or ops.get("ops_failed") != 0:
        errors.append(f"edit: expected 4 completed ops, got {ops}")
    # Unmodified slides 1 and 5 (after deletion of old 6) must remain unchanged.
    per = {x["slide"]: x for x in diff.get("per_slide", [])}
    if per.get(1, {}).get("status") != "unchanged":
        errors.append(f"edit: slide 1 not unchanged: {per.get(1)}")
    if per.get(5, {}).get("status") != "unchanged":
        errors.append(f"edit: old slide 5 not unchanged after edits: {per.get(5)}")
    if diff.get("removed_slides") != [6]:
        errors.append(f"edit: expected removed slide [6], got {diff.get('removed_slides')}")
    report["checks"].append({"stage": "edit", "rc": rc3, "errors": e3, "ops": {"completed": ops.get("ops_completed"), "failed": ops.get("ops_failed")}, "diff": diff.get("summary")})

    # --- Rollback ---
    from rollback import main as rollback_main
    import contextlib
    import io

    target = edit_out / "presentation.pptx"
    start_hash = __import__("hashlib").sha256((edit_in / "starting-deck.pptx").read_bytes()).hexdigest()
    buf = io.StringIO()
    old_argv = sys.argv
    try:
        sys.argv = ["rollback.py", "--version-history", str(edit_out / "version_history.json"), "--version", "v001_start", "--target", str(target)]
        with contextlib.redirect_stdout(buf):
            rrc = rollback_main()
    finally:
        sys.argv = old_argv
    restored_hash = __import__("hashlib").sha256(target.read_bytes()).hexdigest()
    if rrc != 0 or restored_hash != start_hash:
        errors.append("rollback: restored file hash does not match starting deck")
    report["checks"].append({"stage": "rollback", "rc": rrc, "hash_match": restored_hash == start_hash})

    # --- Bare-deck fallback (no template) ---
    bare_in = base / "bare_input"
    bare_out = base / "bare_output"
    bare_work = base / "bare_work"
    _write_demo_inputs(bare_in, template_name="__missing_template__.pptx")
    rc4 = pipeline_main(["--input", str(bare_in), "--output", str(bare_out), "--work", str(bare_work)])
    bare_result = json.loads((bare_out / "result.json").read_text(encoding="utf-8"))
    if bare_result.get("slide_count") != 6 or not Path(str(bare_result.get("editable_source"))).exists():
        errors.append("bare: fallback deck not generated")
    report["checks"].append({"stage": "bare_fallback", "rc": rc4, "status": bare_result.get("status")})

    report["passed"] = len(errors) == 0
    report["errors"] = errors
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not args.keep and not args.root:
        shutil.rmtree(base, ignore_errors=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
