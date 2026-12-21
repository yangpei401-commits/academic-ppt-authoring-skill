"""One-command academic presentation pipeline.

Usage:
  python scripts/run_pipeline.py --input /input --output /app/output --work /app/work

Stages: load contract -> extract sources/figures -> plan/workorder -> build ->
provisional result -> verify -> render/export -> version/diff/changes -> result.
All stages are logged; a provisional result.json is written immediately after
the editable deck exists so partial progress is never lost.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
import traceback
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common import append_log, ensure_dir, now_iso, read_json, read_text, sha256_file, source_fingerprint, tool_versions, truncate_text, write_json, write_text
from case_io import load_case
from source_extract import extract_all
from planner import auto_plan, normalize_ops, parse_edit_ops
from verify_export import (
    build_edit_content_map,
    edited_claim_slides,
    numeric_audit,
    render_deck,
    structural_checks,
    verify_claim_grounding,
    verify_deck_consistency,
    verify_edited_claim_consistency,
    verify_evidence,
)
from result_io import build_result, write_result
from resource_probe import probe_resources
from review_report import build_review_report
from page_gold import write_page_gold


def _source_fingerprint(spec: dict[str, Any]) -> str:
    """Content + extractor-version fingerprint for reusable extraction."""
    return source_fingerprint(spec)

# Prefer the full python-pptx implementation. If it is not installed (or the
# fallback is explicitly forced for testing), use the standard-library OOXML
# implementation in fallback_pptx.py so a valid editable deck can still ship.
FORCE_FALLBACK = os.environ.get("PPT_SKILL_FORCE_FALLBACK", "").strip().lower() in {"1", "true", "yes", "on"}
try:
    if FORCE_FALLBACK:
        raise ImportError("PPT_SKILL_FORCE_FALLBACK is set")
    from pptx_kit import build_edit, build_generate, diff_snapshots, package_hashes, snapshot_deck
    USING_FALLBACK = False
except Exception:
    from fallback_pptx import (
        build_edit_fallback as build_edit,
        build_generate_fallback as build_generate,
        diff_snapshots_xml as diff_snapshots,
        snapshot_deck_xml as snapshot_deck,
        structural_checks_xml as structural_checks_fallback,
    )
    USING_FALLBACK = True


def _path_self_check(paths: dict[str, Any]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for key, val in sorted(paths.items()):
        if not isinstance(val, str) or not val:
            continue
        p = Path(val)
        if key.endswith("_path") or key in {"editable_source", "export_artifact"}:
            items.append({"key": key, "path": val, "exists": p.exists(), "is_file": p.is_file()})
    missing = [x for x in items if not x["exists"]]
    return {"checked": len(items), "missing": missing, "passed": not missing, "items": items}


def _artifact_manifest(output_dir: Path) -> dict[str, Any]:
    """Checksums of every real output file, used for independent review."""
    files: list[dict[str, Any]] = []
    try:
        for p in sorted(output_dir.rglob("*")):
            if not p.is_file() or "__pycache__" in p.parts:
                continue
            rel = p.relative_to(output_dir).as_posix()
            if rel == "result.json":
                continue
            try:
                files.append({
                    "path": rel,
                    "bytes": p.stat().st_size,
                    "sha256": sha256_file(p),
                    "role": ("deck" if p.suffix.lower() in {".pptx", ".potx", ".pptm"} else
                             "pdf" if p.suffix.lower() == ".pdf" else
                             "preview" if p.suffix.lower() in {".png", ".jpg", ".jpeg"} else
                             "report"),
                })
            except Exception:
                continue
    except Exception:
        pass
    return {
        "schema_version": "artifact-manifest/v1",
        "output_dir": str(output_dir),
        "generated_at": now_iso(),
        "file_count": len(files),
        "total_bytes": sum(x["bytes"] for x in files),
        "excluded": ["result.json", "artifact_manifest.json"],
        "files": files,
    }


def _log(log_path: Path, msg: str) -> None:
    append_log(log_path, msg)


def _copy_json(src: Any, dst: Path) -> str | None:
    try:
        if isinstance(src, (str, os.PathLike)):
            p = Path(src)
            if p.exists():
                ensure_dir(dst.parent)
                if p.resolve() != dst.resolve():
                    shutil.copyfile(p, dst)
                return str(dst)
        else:
            write_json(dst, src)
            return str(dst)
    except Exception:
        pass
    return None


def _ops_from_edited_claims(workorder: dict[str, Any]) -> None:
    """Translate explicit edited_claims entries into part-level edit ops."""
    claims = workorder.get("edited_claims") or []
    if not isinstance(claims, list):
        workorder["edited_claims"] = []
        return
    ops = workorder.get("ops") or []
    existing = {(o.get("op"), o.get("slide")) for o in ops if isinstance(o, dict)}
    for item in claims:
        if not isinstance(item, dict):
            continue
        try:
            slide_no = int(item.get("slide") or 0)
        except Exception:
            continue
        if slide_no < 1:
            continue
        bullets = item.get("bullets")
        if isinstance(bullets, list) and ("set_bullets", slide_no) not in existing:
            payload = [str(b) for b in bullets if str(b).strip()]
            # Preserve the claim as the first paragraph so the following
            # set_claim op can restore its formatting without losing bullets.
            if item.get("claim"):
                payload = [str(item.get("claim"))] + payload
            ops.append({"op": "set_bullets", "slide": slide_no, "bullets": payload, "reason": "edited_claims bullets"})
            existing.add(("set_bullets", slide_no))
        if item.get("claim") and ("set_claim", slide_no) not in existing:
            ops.append({"op": "set_claim", "slide": slide_no, "text": str(item.get("claim")), "reason": "edited_claims claim"})
            existing.add(("set_claim", slide_no))
        if item.get("title") and ("set_title", slide_no) not in existing:
            ops.append({"op": "set_title", "slide": slide_no, "text": str(item.get("title")), "reason": "edited_claims title"})
            existing.add(("set_title", slide_no))
        if item.get("notes") and ("set_notes", slide_no) not in existing:
            ops.append({"op": "set_notes", "slide": slide_no, "text": str(item.get("notes")), "reason": "edited_claims notes"})
            existing.add(("set_notes", slide_no))
    workorder["ops"] = normalize_ops(ops)


def _prepare_workorder(spec: dict[str, Any], work_dir: Path, workorder_path: str | None) -> tuple[dict[str, Any], str]:
    candidates: list[tuple[str, Path]] = []
    if workorder_path:
        candidates.append(("cli", Path(workorder_path)))
    candidates += [
        ("input_artifact", Path(spec["input_dir"]) / "artifacts" / "slide-workorder.json"),
        ("input_workorder", Path(spec["input_dir"]) / "slide-workorder.json"),
        ("work_resume", work_dir / "slide-workorder.json"),
    ]
    loaded: dict[str, Any] | None = None
    source = "auto"
    for name, p in candidates:
        if p.exists():
            obj = read_json(p, None)
            if isinstance(obj, dict):
                loaded = obj
                source = name
                break
    if loaded is None:
        # Source index/figure index are loaded after extraction in the caller.
        return {}, "auto"
    # Normalize ops and fill missing metadata.
    loaded.setdefault("schema_version", "slide-workorder/v1")
    loaded.setdefault("case_id", spec.get("case_id"))
    loaded.setdefault("mode", spec.get("mode", "generate"))
    loaded.setdefault("language", spec.get("language", "en"))
    if not loaded.get("slide_count") and spec.get("slide_count"):
        loaded["slide_count"] = spec.get("slide_count")
    loaded.setdefault("slide_count_exact", bool(spec.get("slide_count_exact")))
    if not isinstance(loaded.get("slides"), list):
        loaded["slides"] = []
    ops = normalize_ops(loaded.get("ops") or [])
    if not ops and spec.get("mode") == "edit":
        extra, unparsed = parse_edit_ops(spec.get("task_text", ""))
        ops = normalize_ops(spec.get("case_ops", [])) + extra
        loaded["ops_unparsed"] = list(dict.fromkeys((loaded.get("ops_unparsed") or []) + unparsed))
    elif spec.get("case_ops"):
        existing = {(o.get("op"), o.get("slide"), o.get("text"), o.get("find")) for o in ops}
        for o in normalize_ops(spec.get("case_ops", [])):
            key = (o.get("op"), o.get("slide"), o.get("text"), o.get("find"))
            if key not in existing:
                ops.append(o)
    loaded["ops"] = ops
    return loaded, source


def _provisional_result(spec: dict[str, Any], out_dir: Path, pptx_path: str, log_path: Path, stage_note: str) -> None:
    keys = spec.get("output_contract_keys") or []
    prov: dict[str, Any] = {
        "schema_version": "academic-slide-result/v1",
        "case_id": spec.get("case_id"),
        "status": "running",
        "outcome": "running",
        "summary": f"Provisional result written at {now_iso()}; {stage_note}",
        "mode": spec.get("mode"),
        "editable_source": pptx_path,
        "export_artifact": None,
        "content_map": None,
        "content_map_path": None,
        "compliance_checks": {"stage": stage_note},
        "exceptions": [],
        "uncertainty": ["Run is still in progress; verification/render fields are not final."],
        "artifacts": {"editable_source": pptx_path, "run_log": str(log_path)},
        "null_reasons": {k: "Pending verification/render; provisional result written after build." for k in keys},
        "created_at": now_iso(),
    }
    for k in keys:
        prov[k] = None
    prov["case_id"] = spec.get("case_id")
    write_json(out_dir / "result.json", prov)


def _version_entry(path: Path, version_id: str, parent: str | None, note: str, slide_count: int | None = None) -> dict[str, Any]:
    return {
        "id": version_id,
        "path": str(path),
        "sha256": sha256_file(path) if path.exists() else None,
        "slide_count": slide_count,
        "created_at": now_iso(),
        "parent": parent,
        "note": note,
    }


def _write_changes_md(path: Path, spec: dict[str, Any], workorder: dict[str, Any], build_info: dict[str, Any], diff: dict[str, Any] | None, op_results: list[dict[str, Any]], version_history: dict[str, Any], evidence_map: dict[str, Any]) -> None:
    lines: list[str] = []
    lines.append("# Changes and rationale\n")
    lines.append(f"- Case: `{spec.get('case_id')}`")
    lines.append(f"- Mode: `{spec.get('mode')}`")
    lines.append(f"- Generated at: {now_iso()}")
    lines.append("")
    if spec.get("mode") == "edit":
        lines.append("## 改了什么 / What changed\n")
        ops = workorder.get("ops") or []
        if not ops:
            lines.append("- 没有可执行的编辑操作；起始演示稿被原样保留。\n")
        for r in op_results:
            status = r.get("status")
            detail = r.get("detail")
            lines.append(f"- 第 {r.get('slide')} 页，操作 `{r.get('op')}`：{detail}（{status}）。")
        lines.append("")
        lines.append("## 为什么 / Why\n")
        for i, r in enumerate(op_results, start=1):
            lines.append(f"- 操作 {i}：{r.get('op')}；依据来自题目/施工单的显式编辑指令。")
        lines.append("")
        lines.append("## 逐页比较 / Per-slide diff\n")
        if diff:
            for item in diff.get("per_slide", []):
                lines.append(f"- 输出第 {item.get('slide')} 页：{item.get('status')}；对应输入页 {item.get('matched_before_slide')}；变化字段：{', '.join(item.get('changed_fields') or []) or '无'}。")
            lines.append(f"- 删除页：{diff.get('removed_slides')}")
        lines.append("")
    else:
        lines.append("## 改了什么 / What was built\n")
        for i, s in enumerate(workorder.get("slides") or [], start=1):
            ev = s.get("evidence") or []
            locs = "; ".join(f"{e.get('source_id')} {e.get('locator')}" for e in ev[:3])
            lines.append(f"- 第 {i} 页（{s.get('role')}）：{s.get('title')}。证据定位：{locs or '标题/来源索引页，无需单条证据'}。")
        lines.append("")
        lines.append("## 为什么 / Why\n")
        lines.append("- 页序按“问题/目标—方法—每页一个结果主张—局限—结论—来源索引”组织；证据引文逐字匹配来源，页面主张可在保留数字、方向与否定关系的前提下压缩或改写。")
        lines.append("")
    lines.append("## 如何回退 / How to roll back\n")
    versions = version_history.get("versions") or []
    for v in versions:
        lines.append(f"- `{v.get('id')}`: `{v.get('path')}` (SHA-256 `{v.get('sha256')}`), {v.get('note')}")
    lines.append("")
    lines.append("回退命令示例：")
    lines.append("```bash")
    if versions:
        lines.append(f"python scripts/rollback.py --version-history {version_history.get('path', '/app/output/version_history.json')} --version {versions[0].get('id')} --target {build_info.get('output_path')}")
    else:
        lines.append("# no version snapshot available")
    lines.append("```")
    lines.append("")
    lines.append("## 证据核验摘要 / Evidence verification\n")
    lines.append(f"- 证据条目：{evidence_map.get('summary', {}).get('evidence_items', 0)}，已验证：{evidence_map.get('summary', {}).get('verified_items', 0)}，未验证：{evidence_map.get('summary', {}).get('unverified_items', 0)}。")
    write_text(path, "\n".join(lines) + "\n")


def run(args: argparse.Namespace) -> int:
    t_start = time.time()
    input_dir = Path(args.input).resolve()
    output_dir = ensure_dir(Path(args.output).resolve())
    work_dir = ensure_dir(Path(args.work).resolve())
    log_path = output_dir / "run_log.md"
    _log(log_path, f"START pipeline input={input_dir} output={output_dir} work={work_dir} engine={'fallback_ooxml' if USING_FALLBACK else 'python-pptx'}")

    stage_times: dict[str, float] = {}
    fatal_errors: list[str] = []

    # 1) Load case contract.
    t0 = time.time()
    try:
        spec = load_case(
            input_dir=input_dir,
            work_dir=work_dir,
            case_path=args.case,
            task_path=args.task,
            template_override=args.template,
            deck_override=args.deck,
            mode_override=None if args.mode == "auto" else args.mode,
        )
        if args.slide_count:
            spec["slide_count"] = int(args.slide_count)
            spec["slide_count_exact"] = True
            spec["slide_count_source"] = "cli"
        if args.language and args.language != "auto":
            spec["language"] = args.language
        write_json(work_dir / "case_contract.json", spec)
        _log(log_path, f"STEP load_case ok mode={spec.get('mode')} slide_count={spec.get('slide_count')} template={bool(spec.get('template_path'))} starting_deck={bool(spec.get('starting_deck_path'))} sources={len(spec.get('source_files', []))}")
    except Exception as exc:
        fatal_errors.append(f"load_case failed: {exc}")
        spec = {"case_id": "unknown", "mode": "generate", "output_contract_keys": [], "output_contract": None}
        _log(log_path, f"STEP load_case ERROR {exc}")
    stage_times["load_case"] = round(time.time() - t0, 2)

    # 1b) Discover platform-provided resources/environment hints early.
    try:
        resources = probe_resources(work_dir, spec.get("input_dir") or input_dir)
        _log(log_path, f"STEP resource_probe found={resources.get('found')} renderer_candidates={len(resources.get('renderer_candidates') or [])} warnings={resources.get('warnings')}")
    except Exception as exc:
        resources = {"found": False, "warnings": [f"resource_probe_exception:{exc}"], "renderer_candidates": []}
        _log(log_path, f"STEP resource_probe ERROR {exc}")

    # 2) Extract source text and figures.
    t0 = time.time()
    source_index: dict[str, Any] = {"documents": [], "chunks": [], "tables": [], "warnings": [], "stats": {}}
    figure_index: dict[str, Any] = {"figures": [], "warnings": []}
    cache_info: dict[str, Any] = {"fingerprint": None, "reused": False, "hit": False, "reason": "not_run"}
    try:
        fingerprint = _source_fingerprint(spec)
        cache_info.update({"fingerprint": fingerprint, "key": fingerprint[:16]})
        fp_path = work_dir / "extract_fingerprint.txt"
        src_path = work_dir / "source_index.json"
        fig_path = work_dir / "figure_index.json"
        reused = False
        if getattr(args, "reuse_extraction", True) and fp_path.exists() and src_path.exists() and fig_path.exists():
            try:
                old_fp = fp_path.read_text(encoding="utf-8").strip()
                if old_fp == fingerprint:
                    source_index = read_json(src_path, {})
                    figure_index = read_json(fig_path, {})
                    reused = bool(source_index.get("chunks") is not None and figure_index.get("figures") is not None)
            except Exception:
                reused = False
        if reused:
            cache_info.update({"reused": True, "hit": True, "reason": "fingerprint_match"})
            _log(log_path, f"STEP extract_sources reused fingerprint={fingerprint[:12]} chunks={len(source_index.get('chunks', []))} figures={len(figure_index.get('figures', []))}")
        else:
            source_index, figure_index = extract_all(spec, work_dir)
            fp_path.write_text(fingerprint + "\n", encoding="utf-8")
            cache_info.update({"reused": False, "hit": False, "reason": "miss_or_disabled"})
            _log(log_path, f"STEP extract_sources ok documents={len(source_index.get('documents', []))} chunks={len(source_index.get('chunks', []))} figures={len(figure_index.get('figures', []))}")
    except Exception as exc:
        cache_info.update({"reused": False, "hit": False, "reason": f"error:{exc}"})
        fatal_errors.append(f"extract_sources failed: {exc}")
        _log(log_path, f"STEP extract_sources ERROR {exc}")
    stage_times["extract_sources"] = round(time.time() - t0, 2)
    cache_info["extract_seconds"] = stage_times["extract_sources"]

    # 3) Workorder: organizer artifact > explicit workorder > resume > deterministic planner.
    t0 = time.time()
    workorder, wo_source = _prepare_workorder(spec, work_dir, args.workorder)
    if not workorder:
        workorder = auto_plan(spec, source_index, figure_index)
        wo_source = "auto_planner"
    # Enforce consistent metadata.
    workorder.setdefault("case_id", spec.get("case_id"))
    workorder.setdefault("mode", spec.get("mode", "generate"))
    workorder.setdefault("language", spec.get("language", "en"))
    if workorder.get("mode") == "edit" and spec.get("mode") == "edit" and not workorder.get("ops"):
        ops, unparsed = parse_edit_ops(spec.get("task_text", ""))
        workorder["ops"] = normalize_ops(spec.get("case_ops", [])) + ops
        workorder["ops_unparsed"] = unparsed
    if workorder.get("mode") == "edit" and workorder.get("edited_claims"):
        _ops_from_edited_claims(workorder)
    write_json(work_dir / "slide-workorder.json", workorder)
    write_json(output_dir / "plan.json", workorder)
    _log(log_path, f"STEP workorder ok source={wo_source} slides={len(workorder.get('slides') or [])} ops={len(workorder.get('ops') or [])} unparsed={len(workorder.get('ops_unparsed') or [])}")
    stage_times["workorder"] = round(time.time() - t0, 2)

    # Output paths.
    pptx_name = spec.get("output_hints", {}).get("pptx") or "presentation.pptx"
    if not pptx_name.lower().endswith((".pptx", ".potx", ".pptm")):
        pptx_name += ".pptx"
    pdf_name = spec.get("output_hints", {}).get("pdf") or (Path(pptx_name).stem + ".pdf")
    if not pdf_name.lower().endswith(".pdf"):
        pdf_name += ".pdf"
    pptx_path = output_dir / pptx_name
    pdf_path = output_dir / pdf_name

    # Helper to build the paths dict after artifacts exist.
    paths: dict[str, Any] = {"editable_source": str(pptx_path), "export_artifact": None}

    def finalize_failed(message: str) -> int:
        try:
            paths.update({
                "plan_path": str(output_dir / "plan.json"),
                "run_log_path": str(log_path),
                "result_path": str(output_dir / "result.json"),
                "source_index_path": str(output_dir / "source_index.json"),
                "figure_index_path": str(output_dir / "figure_index.json"),
            })
            write_json(output_dir / "source_index.json", source_index)
            write_json(output_dir / "figure_index.json", figure_index)
            empty_map = {"schema_version": "content-map/v1", "case_id": spec.get("case_id"), "slides": [], "summary": {"slides": 0, "evidence_items": 0, "verified_items": 0, "unverified_items": 0, "issues": 0}}
            res = build_result(
                spec=spec, workorder=workorder, source_index=source_index, figure_index=figure_index,
                build_info={"slide_count": 0, "warnings": [], "output_path": str(pptx_path)},
                evidence_map=empty_map,
                verification={"evidence_items": 0, "verified_items": 0, "unverified_items": 0, "all_content_slides_verified": False, "issues": []},
                numeric={"checked_tokens": 0, "issue_count": 0, "issues": []},
                structural={"passed": False, "issues": [], "slide_count": 0},
                render={"render_status": "not_run", "pdf_path": None, "preview_files": [], "errors": [], "warnings": []},
                output_dir=output_dir, paths=paths, status_override="failed", fatal_errors=[message],
            )
            write_result(output_dir, res)
            _log(log_path, f"FAILED {message}")
        except Exception:
            write_json(output_dir / "result.json", {"case_id": spec.get("case_id"), "status": "failed", "exceptions": [message], "traceback": traceback.format_exc()})
        return 1

    # 4) Build editable deck.
    t0 = time.time()
    build_info: dict[str, Any] = {}
    try:
        if spec.get("mode") == "edit":
            build_info = build_edit(spec, workorder, source_index, pptx_path, work_dir)
        else:
            build_info = build_generate(spec, workorder, source_index, pptx_path, work_dir)
        paths["editable_source"] = str(pptx_path)
        write_json(work_dir / "build_report.json", build_info)
        _log(log_path, f"STEP build ok mode={build_info.get('mode')} slides={build_info.get('slide_count')} template_used={build_info.get('template_used')} master_unchanged={build_info.get('template_master_unchanged')}")
    except Exception as exc:
        fatal_errors.append(f"build_deck failed: {type(exc).__name__}: {exc}")
        _log(log_path, f"STEP build ERROR {exc}")
        stage_times["build"] = round(time.time() - t0, 2)
        return finalize_failed(f"build_deck failed: {type(exc).__name__}: {exc}")
    stage_times["build"] = round(time.time() - t0, 2)
    _provisional_result(spec, output_dir, str(pptx_path), log_path, "editable deck built; verification/render pending")

    # 5) Evidence + numeric + structural verification.
    t0 = time.time()
    try:
        if spec.get("mode") == "edit" and not (workorder.get("slides") or []):
            edit_snapshot = snapshot_deck(pptx_path)
            evidence_map, verification = build_edit_content_map(edit_snapshot, source_index, workorder)
            _log(log_path, f"STEP evidence_verify edit_snapshot verified={verification.get('verified_items')} unmatched={verification.get('edit_unmatched_text_lines')}")
        else:
            evidence_map, verification = verify_evidence(workorder, source_index)
            _log(log_path, f"STEP evidence_verify ok items={verification.get('verified_items')}/{verification.get('evidence_items')} unverified={verification.get('unverified_items')}")
        claim_fidelity = verify_claim_grounding(workorder)
        verification["claim_fidelity"] = claim_fidelity
        verification["issues"].extend(claim_fidelity.get("issues") or [])
        if any(i.get("severity") == "error" for i in claim_fidelity.get("issues") or []):
            verification["claim_fidelity_errors"] = sum(1 for i in claim_fidelity.get("issues") or [] if i.get("severity") == "error")
        write_json(output_dir / "content_map.json", evidence_map)
    except Exception as exc:
        evidence_map = {"schema_version": "content-map/v1", "case_id": spec.get("case_id"), "slides": [], "summary": {"slides": 0, "evidence_items": 0, "verified_items": 0, "unverified_items": 0, "issues": 0}}
        verification = {"evidence_items": 0, "verified_items": 0, "unverified_items": 0, "all_content_slides_verified": False, "claim_fidelity": {"issues": []}, "issues": [{"type": "evidence_verify_exception", "message": str(exc), "severity": "error"}]}
        write_json(output_dir / "content_map.json", evidence_map)
        _log(log_path, f"STEP evidence_verify ERROR {exc}")
    try:
        numeric = numeric_audit(workorder, source_index, spec)
        write_json(output_dir / "numeric_audit.json", numeric)
        _log(log_path, f"STEP numeric_audit ok checked={numeric.get('checked_tokens')} issues={numeric.get('issue_count')}")
    except Exception as exc:
        numeric = {"checked_tokens": 0, "issue_count": 1, "issues": [{"type": "numeric_audit_exception", "message": str(exc), "severity": "error"}]}
        write_json(output_dir / "numeric_audit.json", numeric)
        _log(log_path, f"STEP numeric_audit ERROR {exc}")
    try:
        if USING_FALLBACK:
            structural = structural_checks_fallback(pptx_path, spec, build_info, workorder)
        else:
            structural = structural_checks(pptx_path, spec, build_info, workorder)
        write_json(output_dir / "structural_checks.json", structural)
        _log(log_path, f"STEP structural_checks ok slide_count={structural.get('slide_count')} issues={structural.get('issue_count')} passed={structural.get('passed')} engine={'fallback_ooxml' if USING_FALLBACK else 'python-pptx'}")
    except Exception as exc:
        structural = {"passed": False, "issue_count": 1, "issues": [{"type": "structural_check_exception", "message": str(exc), "severity": "error"}], "slide_count": build_info.get("slide_count")}
        _log(log_path, f"STEP structural_checks ERROR {exc}")
    stage_times["verify"] = round(time.time() - t0, 2)

    # 6) Diff and snapshots.
    t0 = time.time()
    final_snapshot = snapshot_deck(pptx_path)
    if spec.get("mode") == "edit":
        diff = diff_snapshots(build_info.get("before_snapshot") or {}, build_info.get("after_snapshot") or final_snapshot, build_info.get("ops") or [])
    else:
        diff = diff_snapshots({"slides": []}, final_snapshot, None)
    write_json(output_dir / "deck_diff.json", diff)
    _log(log_path, f"STEP deck_diff ok summary={diff.get('summary')}")
    try:
        deck_consistency = verify_deck_consistency(final_snapshot, workorder)
        write_json(output_dir / "deck_consistency.json", deck_consistency)
        _log(log_path, f"STEP deck_consistency checked={deck_consistency.get('checked')} issues={deck_consistency.get('issue_count')} passed={deck_consistency.get('passed')}")
    except Exception as exc:
        deck_consistency = {"checked": 0, "issue_count": 1, "passed": False, "issues": [{"type": "deck_consistency_exception", "message": str(exc), "severity": "error"}]}
        write_json(output_dir / "deck_consistency.json", deck_consistency)
        _log(log_path, f"STEP deck_consistency ERROR {exc}")
    # Edit-mode semantic rewrites: verify edited claims against verbatim evidence.
    if spec.get("mode") == "edit" and (workorder.get("edited_claims") or []):
        try:
            claim_slides = edited_claim_slides(workorder)
            claim_workorder = {
                "case_id": spec.get("case_id"),
                "mode": "edit",
                "slides": claim_slides,
            }
            ev2, ver2 = verify_evidence(claim_workorder, source_index)
            cf2 = verify_claim_grounding(claim_workorder)
            num2 = numeric_audit(claim_workorder, source_index, spec)
            cons2 = verify_edited_claim_consistency(final_snapshot, workorder)
            # Merge evidence summaries and issues into the main verification map.
            evidence_map["edited_claims"] = ev2.get("slides") or []
            esum = evidence_map.setdefault("summary", {})
            for key in ("evidence_items", "verified_items", "unverified_items"):
                esum[key] = int(esum.get(key) or 0) + int((ev2.get("summary") or {}).get(key) or 0)
            esum["issues"] = int(esum.get("issues") or 0) + int((ev2.get("summary") or {}).get("issues") or 0)
            for key in ("evidence_items", "verified_items", "unverified_items"):
                verification[key] = int(verification.get(key) or 0) + int(ver2.get(key) or 0)
            verification.setdefault("issues", []).extend(ver2.get("issues") or [])
            verification["edited_claims_evidence"] = {
                "evidence_items": ver2.get("evidence_items", 0),
                "verified_items": ver2.get("verified_items", 0),
                "unverified_items": ver2.get("unverified_items", 0),
            }
            merged_cf = verification.get("claim_fidelity") or {}
            merged_cf.setdefault("issues", []).extend(cf2.get("issues") or [])
            merged_cf["checked_slides"] = int(merged_cf.get("checked_slides") or 0) + int(cf2.get("checked_slides") or 0)
            merged_cf["issue_count"] = len(merged_cf.get("issues") or [])
            merged_cf["edited_claim_checked_slides"] = cf2.get("checked_slides", 0)
            verification["claim_fidelity"] = merged_cf
            verification.setdefault("issues", []).extend(cf2.get("issues") or [])
            numeric.setdefault("issues", []).extend(num2.get("issues") or [])
            numeric["checked_tokens"] = int(numeric.get("checked_tokens") or 0) + int(num2.get("checked_tokens") or 0)
            numeric["issue_count"] = len(numeric.get("issues") or [])
            numeric["edited_claim_tokens_checked"] = num2.get("checked_tokens", 0)
            deck_consistency.setdefault("issues", []).extend(cons2.get("issues") or [])
            deck_consistency["issue_count"] = len(deck_consistency.get("issues") or [])
            deck_consistency["passed"] = not any(i.get("severity") == "error" for i in deck_consistency.get("issues") or [])
            deck_consistency["edited_claims"] = cons2
            write_json(output_dir / "content_map.json", evidence_map)
            write_json(output_dir / "numeric_audit.json", numeric)
            write_json(output_dir / "deck_consistency.json", deck_consistency)
            _log(log_path, f"STEP edited_claims checked={len(claim_slides)} evidence={ver2.get('verified_items')}/{ver2.get('evidence_items')} claim_issues={cf2.get('issue_count')} numeric_issues={num2.get('issue_count')} deck_ok={cons2.get('passed')}")
        except Exception as exc:
            verification.setdefault("issues", []).append({"type": "edited_claims_verify_exception", "message": str(exc), "severity": "error"})
            _log(log_path, f"STEP edited_claims ERROR {exc}")
    stage_times["diff"] = round(time.time() - t0, 2)

    # 7) Render / export.
    t0 = time.time()
    if args.no_render:
        render = {
            "render_status": "skipped", "renderer": None, "renderer_source": None, "pdf_path": None,
            "pdf_page_count": None, "preview_files": [], "preview_kind": "none", "preview_method": "none",
            "errors": [], "warnings": ["render_skipped_by_cli"],
        }
    else:
        try:
            render = render_deck(pptx_path, output_dir, work_dir, int(final_snapshot.get("slide_count") or build_info.get("slide_count") or 0), preferred_pdf_name=pdf_name)
        except Exception as exc:
            render = {
                "render_status": "render_unavailable", "renderer": None, "renderer_source": None, "pdf_path": None,
                "pdf_page_count": None, "preview_files": [], "preview_kind": "none", "preview_method": "none",
                "errors": [f"render_exception:{exc}"], "warnings": [],
            }
    paths["export_artifact"] = render.get("pdf_path")
    paths["preview_files"] = render.get("preview_files") or []
    _log(log_path, f"STEP render status={render.get('render_status')} pdf={bool(render.get('pdf_path'))} previews={len(render.get('preview_files') or [])} kind={render.get('preview_kind')} errors={len(render.get('errors') or [])}")
    stage_times["render"] = round(time.time() - t0, 2)

    # 8) Copies, notes, versions, changes.
    t0 = time.time()
    try:
        # Copy source/figures indexes and plan for review.
        source_index_path = output_dir / "source_index.json"
        figure_index_path = output_dir / "figure_index.json"
        plan_path = output_dir / "plan.json"
        write_json(source_index_path, source_index)
        write_json(figure_index_path, figure_index)
        write_json(plan_path, workorder)

        # Speaker notes extraction.
        notes = []
        for sl in final_snapshot.get("slides", []):
            notes.append({
                "slide": sl["index"],
                "title": sl.get("title", ""),
                "notes": sl.get("notes", ""),
            })
        notes_path = output_dir / "speaker_notes.json"
        write_json(notes_path, {"schema_version": "speaker-notes/v1", "case_id": spec.get("case_id"), "slides": notes})
        notes_md = ["# Speaker notes\n"]
        for n in notes:
            notes_md.append(f"## Slide {n['slide']}: {n['title']}\n\n{n['notes']}\n")
        write_text(output_dir / "speaker_notes.md", "\n".join(notes_md))

        # Versions.
        ver_dir = ensure_dir(output_dir / "versions")
        versions: list[dict[str, Any]] = []
        parent = None
        final_slide_count = final_snapshot.get("slide_count")
        if spec.get("mode") == "edit" and spec.get("starting_deck_path") and Path(spec["starting_deck_path"]).exists():
            v0 = ver_dir / "v001_start.pptx"
            shutil.copyfile(spec["starting_deck_path"], v0)
            e0 = _version_entry(v0, "v001_start", None, "Starting deck snapshot (before edits)", (build_info.get("before_snapshot") or {}).get("slide_count"))
            versions.append(e0)
            parent = e0["id"]
        final_id = "v002_final" if versions else "v001_final"
        vf = ver_dir / f"{final_id}.pptx"
        shutil.copyfile(pptx_path, vf)
        ef = _version_entry(vf, final_id, parent, "Final delivered editable deck" + (" after edit ops" if spec.get("mode") == "edit" else ""), final_slide_count)
        versions.append(ef)
        version_history = {
            "schema_version": "version-history/v1",
            "case_id": spec.get("case_id"),
            "path": str(output_dir / "version_history.json"),
            "current": final_id,
            "versions": versions,
            "rollback_command": f"python scripts/rollback.py --version-history <path-to-version_history.json> --version {versions[0]['id']} --target <output.pptx>",
        }
        version_path = output_dir / "version_history.json"
        write_json(version_path, version_history)

        # Changes + operation log.
        op_results = build_info.get("ops") or []
        changes_path = output_dir / "changes.md"
        _write_changes_md(changes_path, spec, workorder, build_info, diff, op_results, version_history, evidence_map)
        write_json(output_dir / "change_log.json", {
            "schema_version": "change-log/v1",
            "case_id": spec.get("case_id"),
            "mode": spec.get("mode"),
            "ops": op_results,
            "diff_summary": diff.get("summary"),
            "versions": version_history,
        })
        _log(log_path, "STEP versions_and_changes ok")
    except Exception as exc:
        _log(log_path, f"STEP versions_and_changes ERROR {exc}")
        # Still make sure minimal files exist.
        version_history = read_json(output_dir / "version_history.json", {})
        changes_path = output_dir / "changes.md"
        if not changes_path.exists():
            write_text(changes_path, "# Changes\n\nVersion/changelog generation failed; see run_log.md.\n")
        notes_path = output_dir / "speaker_notes.json"
        if not notes_path.exists():
            write_json(notes_path, {"slides": []})
    stage_times["finalize"] = round(time.time() - t0, 2)

    # 9) Final checks & result.json.
    paths.update({
        "content_map_path": str(output_dir / "content_map.json"),
        "plan_path": str(output_dir / "plan.json"),
        "source_index_path": str(output_dir / "source_index.json"),
        "figure_index_path": str(output_dir / "figure_index.json"),
        "deck_diff_path": str(output_dir / "deck_diff.json"),
        "changes_path": str(output_dir / "changes.md"),
        "change_log_path": str(output_dir / "change_log.json"),
        "version_history_path": str(output_dir / "version_history.json"),
        "run_log_path": str(log_path),
        "speaker_notes_path": str(output_dir / "speaker_notes.json"),
        "speaker_notes_md_path": str(output_dir / "speaker_notes.md"),
        "build_report_path": str(output_dir / "build_report.json"),
        "structural_checks_path": str(output_dir / "structural_checks.json"),
        "numeric_audit_path": str(output_dir / "numeric_audit.json"),
        "deck_consistency_path": str(output_dir / "deck_consistency.json"),
        "resources_path": str(work_dir / "resources_detected.json"),
        "review_report_path": str(output_dir / "review_report.json"),
        "review_report_md_path": str(output_dir / "review_report.md"),
        "checks_path": str(output_dir / "checks.json"),
        "result_path": str(output_dir / "result.json"),
    })
    # Save a consolidated checks file (may also include result mapping after build).
    pre_checks = {
        "schema_version": "checks/v1",
        "case_id": spec.get("case_id"),
        "evidence": verification,
        "claim_fidelity": verification.get("claim_fidelity") or {},
        "numeric_audit": numeric,
        "structural": structural,
        "deck_consistency": deck_consistency,
        "render": render,
        "template": {
            "path": spec.get("template_path"),
            "used": build_info.get("template_used"),
            "master_unchanged": build_info.get("template_master_unchanged"),
            "integrity": build_info.get("template_integrity"),
            "fallback": build_info.get("template_fallback") or {},
            "theme": build_info.get("theme") or {},
            "slots": build_info.get("slots") or [],
        },
        "edit": {
            "ops": build_info.get("ops") or [],
            "ops_unparsed": workorder.get("ops_unparsed") or [],
            "diff": diff.get("summary"),
        } if spec.get("mode") == "edit" else None,
        "stage_times_seconds": stage_times,
        "run_wall_seconds": round(time.time() - t_start, 2),
    }
    write_json(output_dir / "checks.json", pre_checks)
    try:
        review_report = build_review_report(
            spec=spec,
            workorder=workorder,
            source_index=source_index,
            figure_index=figure_index,
            final_snapshot=final_snapshot,
            checks=pre_checks,
            output_dir=output_dir,
            resources=resources,
        )
        pre_checks["review_report_summary"] = review_report.get("summary")
        write_json(output_dir / "checks.json", pre_checks)
        _log(log_path, f"STEP review_report warnings={len(review_report.get('warnings') or [])} quality_flags={review_report.get('summary', {}).get('quality_flag_count')}")
    except Exception as exc:
        review_report = {"summary": {"quality_flag_count": 0}, "warnings": [f"review_report_exception:{exc}"], "quality_flags": []}
        _log(log_path, f"STEP review_report ERROR {exc}")
    write_json(output_dir / "build_report.json", {
        "mode": build_info.get("mode"),
        "engine": "fallback_ooxml" if USING_FALLBACK else "python-pptx",
        "fallback_used": bool(build_info.get("fallback_used") or USING_FALLBACK),
        "template_used": build_info.get("template_used"),
        "template_path": build_info.get("template_path"),
        "template_master_unchanged": build_info.get("template_master_unchanged"),
        "template_integrity": build_info.get("template_integrity"),
        "template_fallback": build_info.get("template_fallback") or {},
        "theme": build_info.get("theme") or {},
        "slide_count": build_info.get("slide_count"),
        "layout_usage": build_info.get("layout_usage"),
        "slots": build_info.get("slots") or [],
        "warnings": build_info.get("warnings"),
        "ops": build_info.get("ops"),
    })
    page_gold: dict[str, Any] = {}
    try:
        page_gold, gold_json, gold_md = write_page_gold(
            output_dir, spec, workorder, evidence_map, pre_checks, render, final_snapshot,
        )
        paths["page_gold_standard_path"] = gold_json
        paths["page_gold_standard_md_path"] = gold_md
        pre_checks["page_gold_summary"] = page_gold.get("summary")
        write_json(output_dir / "checks.json", pre_checks)
        _log(log_path, f"STEP page_gold_standard slides={page_gold.get('slide_count')} status={page_gold.get('summary', {}).get('status')}")
    except Exception as exc:
        _log(log_path, f"STEP page_gold_standard ERROR {exc}")
    try:
        manifest = _artifact_manifest(output_dir)
        path_check = _path_self_check(paths)
        manifest["path_self_check"] = path_check
        manifest_path = output_dir / "artifact_manifest.json"
        write_json(manifest_path, manifest)
        paths["artifact_manifest_path"] = str(manifest_path)
        pre_checks["artifact_path_self_check"] = path_check
        write_json(output_dir / "checks.json", pre_checks)
        _log(log_path, f"STEP artifact_manifest files={manifest.get('file_count')} bytes={manifest.get('total_bytes')} paths_ok={path_check.get('passed')}")
    except Exception as exc:
        _log(log_path, f"STEP artifact_manifest ERROR {exc}")
    warnings_summary = {
        "build": list(build_info.get("warnings") or []),
        "render": list(render.get("warnings") or []),
        "extraction": list(source_index.get("warnings") or []),
        "figure": list(figure_index.get("warnings") or []),
        "review": list(review_report.get("warnings") or []),
    }
    diagnostics = {
        "stage_timings": dict(stage_times),
        "tool_versions": tool_versions(),
        "cache": cache_info,
        "renderer_attempts": render.get("attempts") or render.get("renderer_attempts") or [],
        "warnings_summary": warnings_summary,
    }

    result = build_result(
        spec=spec,
        workorder=workorder,
        source_index=source_index,
        figure_index=figure_index,
        build_info=build_info,
        evidence_map=evidence_map,
        verification=verification,
        numeric=numeric,
        structural=structural,
        render=render,
        output_dir=output_dir,
        paths=paths,
        diff=diff,
        op_results=build_info.get("ops") or [],
        deck_consistency=deck_consistency,
        review_report=review_report,
        resources=resources,
        diagnostics=diagnostics,
    )
    write_result(output_dir, result)
    _log(log_path, f"FINISH status={result.get('status')} wall_seconds={round(time.time() - t_start, 2)}")
    print(json.dumps({
        "status": result.get("status"),
        "case_id": result.get("case_id"),
        "mode": result.get("mode"),
        "slide_count": result.get("slide_count"),
        "editable_source": result.get("editable_source"),
        "export_artifact": result.get("export_artifact"),
        "preview_count": len(result.get("render", {}).get("previews") or []),
        "render_status": result.get("render", {}).get("status"),
        "output_dir": str(output_dir),
        "result_json": str(output_dir / "result.json"),
        "wall_seconds": round(time.time() - t_start, 2),
    }, ensure_ascii=False, indent=2))
    return 0 if result.get("status") in {"complete", "partial", "running"} else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Academic PPT generation/editing pipeline")
    parser.add_argument("--input", default="/input", help="Input directory (default /input)")
    parser.add_argument("--output", default="/app/output", help="Output directory (default /app/output)")
    parser.add_argument("--work", default="/app/work", help="Work directory (default /app/work)")
    parser.add_argument("--case", default=None, help="Explicit case.json path")
    parser.add_argument("--task", default=None, help="Explicit task.md path")
    parser.add_argument("--template", default=None, help="Explicit target template .pptx path")
    parser.add_argument("--deck", default=None, help="Explicit starting deck .pptx path (edit mode)")
    parser.add_argument("--mode", default="auto", choices=["auto", "generate", "edit"])
    parser.add_argument("--workorder", default=None, help="Explicit slide-workorder.json path")
    parser.add_argument("--slide-count", type=int, default=None, help="Override exact slide count")
    parser.add_argument("--language", default="auto", help="auto|en|zh or language tag")
    parser.add_argument("--no-render", action="store_true", help="Skip Office/PDF rendering (debug only; status becomes partial)")
    parser.add_argument("--reuse-extraction", dest="reuse_extraction", action="store_true", default=True, help="Reuse source_index/figure_index when input fingerprint matches (default: on)")
    parser.add_argument("--no-reuse-extraction", dest="reuse_extraction", action="store_false", default=True, help="Force re-extraction from input sources")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Exception as exc:
        # Last-resort failed result so the run never ends without a record.
        try:
            out = Path(args.output)
            out.mkdir(parents=True, exist_ok=True)
            write_json(out / "result.json", {
                "schema_version": "academic-slide-result/v1",
                "case_id": "unknown",
                "status": "failed",
                "exceptions": [f"pipeline_exception:{type(exc).__name__}:{exc}"],
                "traceback": traceback.format_exc(),
                "generated_at": now_iso(),
            })
            append_log(out / "run_log.md", f"FATAL pipeline exception: {exc}")
        except Exception:
            pass
        print(f"FATAL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
