"""Assemble result.json, mirror the organizer's output_contract and record status.

Contract handling follows the task statement: every key supplied by the
organizer is present in result.json. Unanswerable fields are explicitly null
with a reason in null_reasons; standard artifacts are always included.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from common import ensure_dir, now_iso, read_json, write_json


def _norm_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _contract_description(contract: Any, key: str) -> str:
    if isinstance(contract, dict):
        for k, v in contract.items():
            if str(k) == key or _norm_key(str(k)) == _norm_key(key):
                if isinstance(v, str):
                    return v
                try:
                    return json.dumps(v, ensure_ascii=False)
                except Exception:
                    return str(v)
    return ""


def _wants_path(desc: str) -> bool:
    low = desc.lower()
    return any(tok in low for tok in ("path", "路径", "文件位置", "file path", "filename", "file name", "指向"))


def _wants_list(desc: str) -> bool:
    low = desc.lower()
    return any(tok in low for tok in ("list", "array", "列表", "数组"))


def _wants_object(desc: str) -> bool:
    low = desc.lower()
    return any(tok in low for tok in ("dict", "object", "mapping", "object结构", "映射对象", "键值"))


def _schema_for_key(contract: Any, key: str) -> Any:
    if isinstance(contract, dict):
        props = contract.get("properties") if isinstance(contract.get("properties"), dict) else None
        if props:
            for k, v in props.items():
                if str(k) == key or _norm_key(str(k)) == _norm_key(key):
                    return v
        for k, v in contract.items():
            if str(k) == key or _norm_key(str(k)) == _norm_key(key):
                return v
        if isinstance(contract.get("schema"), dict):
            return _schema_for_key(contract["schema"], key)
    return None


def _expected_types(schema: Any) -> set[str]:
    if isinstance(schema, dict):
        t = schema.get("type")
        if isinstance(t, str):
            return {t}
        if isinstance(t, list):
            return {str(x) for x in t}
        if isinstance(schema.get("properties"), dict) or isinstance(schema.get("required"), list):
            return {"object"}
        if "items" in schema:
            return {"array"}
        return set()
    if isinstance(schema, str):
        low = schema.lower()
        types: set[str] = set()
        if any(w in low for w in ("list", "array", "列表", "数组")):
            types.add("array")
        if any(w in low for w in ("object", "dict", "mapping", "对象", "映射")):
            types.add("object")
        if any(w in low for w in ("bool", "布尔")):
            types.add("boolean")
        if any(w in low for w in ("int", "number", "float", "整数", "数字")):
            types.update({"number", "integer"})
        if any(w in low for w in ("path", "string", "str", "路径", "文本", "文件")):
            types.add("string")
        return types
    return set()


def _value_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _validate_against_schema(value: Any, schema: Any, path: str, issues: list[dict[str, Any]], depth: int = 0) -> int:
    if depth > 8 or schema is None:
        return 0
    checked = 0
    if isinstance(schema, str):
        types = _expected_types(schema)
        if types and value is not None:
            checked += 1
            actual = _value_type(value)
            if actual not in types and not (actual == "number" and "integer" in types):
                issues.append({"type": "contract_type_mismatch", "path": path, "expected": sorted(types), "actual": actual, "severity": "error"})
        return checked
    if isinstance(schema, dict):
        # Composition keywords are evaluated as independent branches; a value
        # passes if at least one branch passes (oneOf/anyOf) or all (allOf).
        for comp in ("allOf", "anyOf", "oneOf"):
            branches = schema.get(comp)
            if isinstance(branches, list) and branches:
                if comp == "allOf":
                    for bi, branch in enumerate(branches):
                        checked += _validate_against_schema(value, branch, path, issues, depth + 1)
                else:
                    branch_issues: list[list[dict[str, Any]]] = []
                    for branch in branches:
                        bi_issues: list[dict[str, Any]] = []
                        checked += _validate_against_schema(value, branch, path, bi_issues, depth + 1)
                        branch_issues.append(bi_issues)
                    if not any(not any(i.get("severity") == "error" for i in bi) for bi in branch_issues):
                        issues.append({"type": f"contract_{comp}_failed", "path": path, "severity": "error"})
        if value is None:
            if "nullable" in schema and not schema.get("nullable"):
                issues.append({"type": "contract_null_not_allowed", "path": path, "severity": "warning"})
            return checked
        types = _expected_types(schema)
        if types:
            checked += 1
            actual = _value_type(value)
            ok = actual in types or (actual == "number" and "integer" in types) or (actual == "integer" and "number" in types)
            if not ok:
                issues.append({"type": "contract_type_mismatch", "path": path, "expected": sorted(types), "actual": actual, "severity": "error"})
        if "const" in schema and value != schema.get("const"):
            issues.append({"type": "contract_const_mismatch", "path": path, "severity": "error"})
        enum = schema.get("enum")
        if isinstance(enum, list) and value not in enum:
            issues.append({"type": "contract_value_not_in_enum", "path": path, "severity": "error"})
        if isinstance(value, str):
            if isinstance(schema.get("pattern"), str):
                try:
                    if re.search(schema["pattern"], value) is None:
                        issues.append({"type": "contract_pattern_mismatch", "path": path, "severity": "error"})
                except Exception:
                    pass
            if isinstance(schema.get("minLength"), int) and len(value) < schema["minLength"]:
                issues.append({"type": "contract_min_length", "path": path, "severity": "error"})
            if isinstance(schema.get("maxLength"), int) and len(value) > schema["maxLength"]:
                issues.append({"type": "contract_max_length", "path": path, "severity": "error"})
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if isinstance(schema.get("minimum"), (int, float)) and value < schema["minimum"]:
                issues.append({"type": "contract_minimum", "path": path, "severity": "error"})
            if isinstance(schema.get("maximum"), (int, float)) and value > schema["maximum"]:
                issues.append({"type": "contract_maximum", "path": path, "severity": "error"})
        if isinstance(value, dict):
            req = schema.get("required")
            if isinstance(req, list):
                for k in req:
                    if isinstance(k, str) and k not in value:
                        issues.append({"type": "contract_required_key_missing", "path": f"{path}.{k}", "severity": "error"})
            props = schema.get("properties")
            if isinstance(props, dict):
                for k, sub in props.items():
                    if k in value:
                        checked += _validate_against_schema(value[k], sub, f"{path}.{k}", issues, depth + 1)
                if schema.get("additionalProperties") is False:
                    for k in value:
                        if k not in props:
                            issues.append({"type": "contract_additional_property", "path": f"{path}.{k}", "severity": "warning"})
            if isinstance(schema.get("minProperties"), int) and len(value) < schema["minProperties"]:
                issues.append({"type": "contract_min_properties", "path": path, "severity": "error"})
        if isinstance(value, list):
            if isinstance(schema.get("minItems"), int) and len(value) < schema["minItems"]:
                issues.append({"type": "contract_min_items", "path": path, "severity": "error"})
            if isinstance(schema.get("maxItems"), int) and len(value) > schema["maxItems"]:
                issues.append({"type": "contract_max_items", "path": path, "severity": "error"})
            if isinstance(schema.get("items"), dict):
                for i, item in enumerate(value[:30]):
                    checked += _validate_against_schema(item, schema["items"], f"{path}[{i}]", issues, depth + 1)
            elif isinstance(schema.get("items"), list):
                for i, sub in enumerate(schema["items"][:30]):
                    if i < len(value):
                        checked += _validate_against_schema(value[i], sub, f"{path}[{i}]", issues, depth + 1)
    return checked


def validate_output_contract(result: dict[str, Any], contract: Any, keys: list[str]) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    checked = 0
    if isinstance(contract, dict) and isinstance(contract.get("required"), list):
        for k in contract["required"]:
            if isinstance(k, str) and k not in result:
                issues.append({"type": "contract_required_key_missing", "path": k, "severity": "error"})
    if isinstance(contract, dict) and contract.get("additionalProperties") is False:
        props = contract.get("properties") if isinstance(contract.get("properties"), dict) else {}
        for k in result:
            if k not in props:
                issues.append({"type": "contract_additional_property", "path": k, "severity": "warning"})
    for key in keys:
        if key not in result:
            issues.append({"type": "contract_key_missing", "path": key, "severity": "error"})
            continue
        schema = _schema_for_key(contract, key)
        if schema is not None:
            checked += _validate_against_schema(result.get(key), schema, key, issues)
    return {"checked": checked, "issue_count": len(issues), "issues": issues, "passed": not any(i.get("severity") == "error" for i in issues)}


def map_contract_key(key: str, contract: Any, ctx: dict[str, Any]) -> tuple[Any, str]:
    nk = _norm_key(key)
    desc = _contract_description(contract, key)
    wants_path = _wants_path(desc) or nk.endswith("path")
    wants_list = _wants_list(desc)
    wants_obj = _wants_object(desc)
    key_schema = _schema_for_key(contract, key)
    if isinstance(key_schema, dict):
        st = key_schema.get("type")
        if isinstance(st, str) and st == "object":
            wants_obj = True
        elif isinstance(st, str) and st == "array":
            wants_list = True
        elif isinstance(st, str) and st == "string" and "path" in nk:
            wants_path = True

    def path_or_obj(path_val: str | None, obj_val: Any) -> tuple[Any, str]:
        if wants_path:
            return path_val, "path"
        if wants_obj:
            return obj_val, "object"
        return (path_val if path_val is not None else obj_val), "default_path"

    if nk in {"caseid", "id"}:
        return ctx.get("case_id"), "case_id"
    if nk in {"status", "runstatus"}:
        return ctx.get("status"), "status"
    if nk in {"outcome", "resultstatus"}:
        return ctx.get("outcome") or ("success" if ctx.get("status") == "complete" else ctx.get("status")), "outcome"
    if nk in {"summary", "abstract", "conclusion"}:
        return ctx.get("summary"), "summary"
    if any(tok in nk for tok in ("editable", "pptx", "presentation", "sourcefile", "sourceartifact", "editableartifact", "deck")) and not any(tok in nk for tok in ("content", "preview", "notes", "diff")):
        if wants_list:
            return [ctx.get("editable_source")], "path_list"
        return ctx.get("editable_source"), "editable_source_path"
    if any(tok in nk for tok in ("exportartifact", "exported", "exportpdf", "renderpdf", "pdf", "renderedfile")) and not any(tok in nk for tok in ("preview", "check")):
        return ctx.get("export_artifact"), "export_artifact_path"
    if any(tok in nk for tok in ("contentmap", "evidencemap", "pagemap", "slidemap", "evidence", "pageevidence", "slideevidence", "citationmap", "sourcemap")):
        return path_or_obj(ctx.get("content_map_path"), ctx.get("content_map"))
    if any(tok in nk for tok in ("pagegold", "goldstandard", "pagespec", "slidegold", "goldenstandard")):
        return path_or_obj(ctx.get("page_gold_standard_path"), ctx.get("page_gold_standard"))
    if any(tok in nk for tok in ("artifactmanifest", "manifest", "artifactindex", "filemanifest")):
        return path_or_obj(ctx.get("artifact_manifest_path"), ctx.get("artifact_manifest"))
    if any(tok in nk for tok in ("observability", "diagnostics", "stagetiming", "toolversion", "runtimeprofile")):
        return {
            "stage_timings": ctx.get("stage_timings") or {},
            "tool_versions": ctx.get("tool_versions") or {},
            "cache": ctx.get("cache") or {},
            "renderer_attempts": ctx.get("renderer_attempts") or [],
        }, "observability_object"
    if nk in {"limitations", "limitation", "caveats"}:
        return ctx.get("limitations") or ctx.get("uncertainty"), "limitations_list"
    if any(tok in nk for tok in ("qualityreport", "reviewreport", "selfreview", "review")):
        return path_or_obj(ctx.get("review_report_path"), ctx.get("review_report")), "review_report"
    if any(tok in nk for tok in ("ops", "editlog", "operationlog")) and "unparsed" not in nk:
        if wants_obj:
            return {"ops": ctx.get("ops"), "unparsed": ctx.get("ops_unparsed")}, "ops_object"
        return ctx.get("ops"), "ops_list"
    if "unparsed" in nk:
        return ctx.get("ops_unparsed"), "ops_unparsed_list"
    if "deckconsistency" in nk:
        return ctx.get("deck_consistency"), "deck_consistency_object"
    if "claimfidelity" in nk:
        return ctx.get("claim_fidelity"), "claim_fidelity_object"
    if "resources" in nk or "environment" in nk:
        return ctx.get("resources_detected"), "resources_object"
    if any(tok in nk for tok in ("compliance", "check", "validation", "qa")):
        return ctx.get("compliance_checks"), "checks_object"
    if any(tok in nk for tok in ("exception", "error", "warning")):
        return ctx.get("exceptions") if not wants_obj else ctx.get("checks"), "exceptions_list"
    if any(tok in nk for tok in ("uncertain", "unknown", "nullreason")):
        if "nullreason" in nk:
            return ctx.get("null_reasons"), "null_reasons_object"
        return ctx.get("uncertainty"), "uncertainty_list"
    if nk in {"sources", "sourcelist", "references"}:
        return (ctx.get("sources") if not wants_obj else {"sources": ctx.get("sources")}), "sources_list"
    if "sourceindex" in nk:
        return path_or_obj(ctx.get("source_index_path"), ctx.get("source_index") or {"path": ctx.get("source_index_path")})
    if "figureindex" in nk:
        return path_or_obj(ctx.get("figure_index_path"), {"path": ctx.get("figure_index_path")})
    if "plan" in nk and "slideplan" not in nk:
        return path_or_obj(ctx.get("plan_path"), ctx.get("plan"))
    if nk in {"slides", "slideplan", "pageplan", "pages"}:
        return ctx.get("slides"), "slides_list"
    if "preview" in nk or "renderedpages" in nk:
        if wants_obj:
            return {"files": ctx.get("preview_files"), "kind": ctx.get("preview_kind")}, "preview_object"
        return ctx.get("preview_files"), "preview_list"
    if "render" in nk:
        if wants_path:
            return ctx.get("export_artifact"), "render_pdf_path"
        return ctx.get("render_summary"), "render_object"
    if "diff" in nk:
        return path_or_obj(ctx.get("diff_path"), ctx.get("diff"))
    if any(tok in nk for tok in ("changelog", "changes", "changerecord", "modification")):
        if "record" in nk or wants_list:
            return ctx.get("change_records"), "change_records_list"
        return ctx.get("changes_path"), "changes_path"
    if any(tok in nk for tok in ("version", "history", "rollback")):
        if wants_obj:
            return ctx.get("version_history"), "version_object"
        if any(tok in nk for tok in ("history", "file", "path")):
            return ctx.get("version_history_path"), "version_history_path"
        return ctx.get("version_history"), "version_object"
    if "runlog" in nk or nk == "log":
        return ctx.get("run_log_path"), "run_log_path"
    if "artifact" in nk:
        return ctx.get("artifacts"), "artifacts_object"
    if nk in {"mode", "language", "audience", "slidecount", "title"}:
        return ctx.get(nk), "case_scalar"
    if "template" in nk:
        return ctx.get("template_summary"), "template_object"
    if "speakernotes" in nk or "notes" in nk:
        if wants_list:
            return ctx.get("speaker_notes") or [], "speaker_notes_list"
        if wants_obj:
            return {"path": ctx.get("speaker_notes_path"), "slides": ctx.get("speaker_notes") or []}, "speaker_notes_object"
        return ctx.get("speaker_notes_path"), "notes_path"
    if nk in {"model", "runtime", "runstatusdetail", "method"}:
        return ctx.get("method_summary"), "method_summary"
    # Fallback: keep the key present with a useful, explicit artifact pointer.
    if wants_list:
        return ctx.get("preview_files") or [], "fallback_preview_list"
    if wants_obj:
        return ctx.get("artifacts"), "fallback_artifacts_object"
    return ctx.get("summary"), "fallback_summary"


def build_result(
    spec: dict[str, Any],
    workorder: dict[str, Any],
    source_index: dict[str, Any],
    figure_index: dict[str, Any],
    build_info: dict[str, Any],
    evidence_map: dict[str, Any],
    verification: dict[str, Any],
    numeric: dict[str, Any],
    structural: dict[str, Any],
    render: dict[str, Any],
    output_dir: str | Path,
    paths: dict[str, Any],
    diff: dict[str, Any] | None = None,
    op_results: list[dict[str, Any]] | None = None,
    status_override: str | None = None,
    fatal_errors: list[str] | None = None,
    deck_consistency: dict[str, Any] | None = None,
    review_report: dict[str, Any] | None = None,
    resources: dict[str, Any] | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    output_dir = Path(output_dir)
    diagnostics = diagnostics or {}
    fatal_errors = fatal_errors or []
    op_results = op_results or build_info.get("ops") or []
    deck_consistency = deck_consistency or {"checked": 0, "issue_count": 0, "passed": True, "issues": []}
    review_report = review_report or {"summary": {"quality_flag_count": 0}, "warnings": [], "quality_flags": []}
    resources = resources or {}

    build_warnings = list(build_info.get("warnings") or [])
    render_errors = list(render.get("errors") or [])
    render_warnings = list(render.get("warnings") or [])
    evidence_issues = list(verification.get("issues") or [])
    numeric_issues = list(numeric.get("issues") or [])
    structural_issues = list(structural.get("issues") or [])
    unparsed_ops = list(workorder.get("ops_unparsed") or [])
    failed_ops = [o for o in op_results if o.get("status") != "completed"]

    partial_reasons: list[str] = []
    if spec.get("mode") == "edit" and not op_results:
        partial_reasons.append("edit_ops_empty")
    if failed_ops:
        partial_reasons.append(f"edit_ops_failed:{len(failed_ops)}")
    if unparsed_ops:
        partial_reasons.append(f"edit_ops_unparsed:{len(unparsed_ops)}")
    if verification.get("unverified_items", 0) > 0:
        partial_reasons.append(f"unverified_evidence:{verification.get('unverified_items')}")
    if any(i.get("severity") == "error" for i in evidence_issues):
        partial_reasons.append("evidence_issues")
    if any(i.get("severity") == "error" for i in numeric_issues):
        partial_reasons.append(f"numeric_audit_issues:{sum(1 for i in numeric_issues if i.get('severity') == 'error')}")
    if not structural.get("passed", False) or any(i.get("severity") == "error" for i in structural_issues):
        partial_reasons.append("structural_check_failed")
    if deck_consistency.get("passed") is False or any(i.get("severity") == "error" for i in deck_consistency.get("issues") or []):
        partial_reasons.append("deck_plan_consistency_failed")
    claim_fidelity = verification.get("claim_fidelity") or {}
    if any(i.get("severity") == "error" for i in claim_fidelity.get("issues") or []):
        partial_reasons.append("claim_fidelity_issues")
    if structural.get("template_master_unchanged") is False:
        partial_reasons.append("template_master_changed")
    if render.get("render_status") != "rendered":
        partial_reasons.append(f"render_status:{render.get('render_status')}")
    if spec.get("mode") == "generate" and not spec.get("template_path") and spec.get("template_requested"):
        partial_reasons.append("template_missing")
    if spec.get("template_requested") and any("template_missing" in w for w in build_warnings):
        partial_reasons.append("template_missing_fallback")
    if build_info.get("template_fallback"):
        partial_reasons.append("template_unusable_fallback")
    if any("figure_missing" in w or "figure_insert_failed" in w for w in build_warnings):
        partial_reasons.append("figure_insert_issue")
    if spec.get("mode") == "edit" and spec.get("starting_deck_path") is None:
        partial_reasons.append("starting_deck_missing")

    if status_override:
        status = status_override
    elif fatal_errors:
        status = "failed"
    elif not spec.get("case_file") and not spec.get("task_file"):
        status = "failed_input"
    elif partial_reasons:
        status = "partial"
    else:
        status = "complete"
    outcome = "success" if status == "complete" else status

    # Human-readable exceptions (strings), detailed issues remain in checks.
    exceptions: list[str] = []
    exceptions.extend(f"fatal: {e}" for e in fatal_errors)
    for w in build_warnings:
        exceptions.append(f"build_warning: {w}")
    exceptions.extend(f"render_error: {e}" for e in render_errors)
    exceptions.extend(f"render_warning: {w}" for w in render_warnings)
    for issue in evidence_issues:
        exceptions.append(f"{issue.get('type')}: slide {issue.get('slide')} {issue.get('quote_excerpt') or issue.get('unverified_count') or ''}".strip())
    for issue in numeric_issues:
        if issue.get("severity") == "error":
            exceptions.append(f"numeric_audit: slide {issue.get('slide')} {issue.get('field')}={issue.get('token')}")
    for issue in structural_issues:
        if issue.get("severity") == "error":
            exceptions.append(f"structural: {issue.get('type')} {issue.get('detail') or ''}".strip())
    for issue in deck_consistency.get("issues") or []:
        if issue.get("severity") == "error":
            exceptions.append(f"deck_consistency: {issue.get('type')} slide {issue.get('slide')} {issue.get('field') or ''}".strip())
    for issue in claim_fidelity.get("issues") or []:
        if issue.get("severity") == "error":
            exceptions.append(f"claim_fidelity: {issue.get('type')} slide {issue.get('slide')}")
    for r in failed_ops:
        exceptions.append(f"edit_op_failed: #{r.get('index')} {r.get('op')} slide {r.get('slide')} {r.get('detail')}")
    for clause in unparsed_ops:
        exceptions.append(f"edit_instruction_unparsed: {clause}")
    exceptions = list(dict.fromkeys(exceptions))

    uncertainties: list[str] = []
    if render.get("render_status") == "proxy_only":
        uncertainties.append("No Office renderer was available; only clearly labelled layout-proxy PNGs and a watermarked layout proxy PDF were produced, not a real Office render.")
    elif render.get("render_status") in {"pdf_rendered_preview_missing", "render_unavailable"}:
        uncertainties.append(f"Export/preview is incomplete: render_status={render.get('render_status')}.")
    if render.get("warnings"):
        uncertainties.extend(render["warnings"])
    if spec.get("template_requested") and not spec.get("template_path") and spec.get("mode") == "generate":
        uncertainties.append("No target template was found; a bare 16:9 editable deck was used, so template layout inheritance could not be verified.")
    if build_info.get("template_fallback"):
        uncertainties.append("The supplied template could not be opened; a clean 16:9 deck was used and the fallback is recorded in template_fallback.")
    if spec.get("mode") == "edit" and not op_results:
        uncertainties.append("No structured or parseable edit operation was found; the starting deck was preserved unchanged.")
    if unparsed_ops:
        uncertainties.append("Some edit instructions could not be parsed conservatively and were not executed: " + "; ".join(str(x)[:160] for x in unparsed_ops[:5]))
    if verification.get("unverified_items", 0) > 0:
        uncertainties.append(f"{verification['unverified_items']} evidence item(s) did not match the extracted source text verbatim; see content_map.json issues.")
    if verification.get("edit_unmatched_text_lines", 0) > 0:
        uncertainties.append(f"Edit-mode snapshot mapping: {verification.get('edit_unmatched_text_lines')} text line(s) in the final deck were not found verbatim in source_index; they are listed as unmatched_text in content_map.json.")
    if deck_consistency.get("passed") is False:
        uncertainties.append("Built deck text did not fully match the planned title/claim/bullets/notes; see deck_consistency.json.")
    if any(i.get("severity") == "error" for i in numeric_issues):
        uncertainties.append("Some numeric tokens on slides were not found verbatim in the source; see checks.numeric_audit.")
    if any("figure" in w for w in build_warnings) or not figure_index.get("figures"):
        uncertainties.append("Figures were inserted only from real source images with a confirmed match; no plots, curves or placeholders were fabricated.")
    for w in source_index.get("warnings") or []:
        uncertainties.append(f"source_extraction_warning: {w}")
    if spec.get("warnings"):
        uncertainties.extend(spec["warnings"])
    uncertainties = list(dict.fromkeys(uncertainties))
    for e in exceptions:
        if e not in uncertainties:
            uncertainties.append(e)

    # Speaker notes path and summary.
    notes_summary_path = paths.get("speaker_notes_path")
    summary = (
        f"{spec.get('mode', 'generate').title()} deck: {build_info.get('slide_count', 0)} editable slide(s); "
        f"{verification.get('verified_items', 0)}/{verification.get('evidence_items', 0)} evidence items verified; "
        f"render={render.get('render_status')}; status={status}."
    )
    engine_label = "standard-library OOXML fallback" if build_info.get("fallback_used") else "python-pptx editable"
    method_summary = f"Deterministic extractive planning + {engine_label} build/edit + evidence/number verification + optional Office render/PNG preview."

    # Artifact manifest.
    artifacts = {
        k: v for k, v in paths.items() if isinstance(v, (str, type(None)))
    }
    artifacts.update({
        "preview_files": render.get("preview_files") or [],
        "editable_source": paths.get("editable_source"),
        "export_artifact": paths.get("export_artifact"),
    })

    checks = {
        "evidence": verification,
        "numeric_audit": numeric,
        "structural": structural,
        "deck_consistency": deck_consistency,
        "claim_fidelity": claim_fidelity,
        "review_report": review_report.get("summary") or {},
        "page_gold": (read_json(paths.get("page_gold_standard_path"), {}) if paths.get("page_gold_standard_path") else {}).get("summary") or {},
        "artifact_manifest": {
            "path": paths.get("artifact_manifest_path"),
            "file_count": (read_json(paths.get("artifact_manifest_path"), {}) if paths.get("artifact_manifest_path") else {}).get("file_count"),
        },
        "resources": {"found": resources.get("found"), "path": resources.get("path"), "warnings": resources.get("warnings") or []},
        "render": {
            "render_status": render.get("render_status"),
            "renderer": render.get("renderer"),
            "renderer_manifest": render.get("renderer_manifest") or {},
            "pdf_path": render.get("pdf_path"),
            "pdf_page_count": render.get("pdf_page_count"),
            "pdf_quality": render.get("pdf_quality") or {},
            "is_real_office_render": str(render.get("render_status") or "") in {"rendered", "rendered_with_warnings", "pdf_rendered_preview_missing"} and "proxy" not in str(render.get("preview_kind") or ""),
            "preview_count": len(render.get("preview_files") or []),
            "preview_kind": render.get("preview_kind"),
            "errors": render_errors,
            "warnings": render_warnings,
        },
        "template": {
            "path": spec.get("template_path"),
            "used": build_info.get("template_used"),
            "master_unchanged": build_info.get("template_master_unchanged"),
            "integrity": build_info.get("template_integrity"),
            "theme": build_info.get("theme") or {},
            "slots": build_info.get("slots") or [],
        },
        "edit": {
            "ops_total": len(op_results),
            "ops_completed": len([o for o in op_results if o.get("status") == "completed"]),
            "ops_failed": len(failed_ops),
            "ops_unparsed": unparsed_ops,
            "diff_summary": (diff or {}).get("summary"),
        } if spec.get("mode") == "edit" else None,
        "partial_reasons": partial_reasons,
        "fatal_errors": fatal_errors,
    }

    # Version/change records.
    if spec.get("mode") == "edit":
        change_records = []
        for r in op_results:
            change_records.append({
                "step": "edit",
                "op_index": r.get("index"),
                "slide": r.get("slide"),
                "change": f"{r.get('op')}: {r.get('detail')}",
                "why": nearest_reason(workorder, r.get("index")),
                "status": r.get("status"),
            })
        if not change_records:
            change_records.append({
                "step": "copy",
                "change": "Starting deck copied unchanged to output because no edit op was available.",
                "why": "Conservative handling of an empty/unparsed edit request.",
            })
    else:
        change_records = []
        for i, s in enumerate(workorder.get("slides") or [], start=1):
            change_records.append({
                "step": "build",
                "slide": i,
                "change": f"Created {s.get('role')} slide: {s.get('title')}",
                "why": "Assigned slide role and verbatim evidence from source_index.",
            })

    sources = [{
        "source_id": d.get("source_id"),
        "name": d.get("name"),
        "path": d.get("path"),
        "kind": d.get("kind"),
        "pages": d.get("pages"),
        "extraction_method": d.get("extraction_method"),
        "chunk_count": d.get("chunk_count"),
        "sha256": d.get("sha256"),
    } for d in source_index.get("documents", [])]

    template_summary = {
        "path": spec.get("template_path"),
        "used": build_info.get("template_used"),
        "master_unchanged": build_info.get("template_master_unchanged"),
        "integrity": build_info.get("template_integrity"),
        "fallback": build_info.get("template_fallback") or {},
        "theme": build_info.get("theme") or {},
        "slots": build_info.get("slots") or [],
    }
    render_summary = {
        "status": render.get("render_status"),
        "pdf": render.get("pdf_path"),
        "preview_kind": render.get("preview_kind"),
        "preview_method": render.get("preview_method"),
        "pdf_quality": render.get("pdf_quality") or {},
        "is_real_office_render": str(render.get("render_status") or "") in {"rendered", "rendered_with_warnings", "pdf_rendered_preview_missing"} and "proxy" not in str(render.get("preview_kind") or ""),
        "previews": render.get("preview_files") or [],
        "errors": render_errors,
        "warnings": render_warnings,
    }

    page_gold = read_json(paths.get("page_gold_standard_path"), {}) if paths.get("page_gold_standard_path") else {}
    artifact_manifest = read_json(paths.get("artifact_manifest_path"), {}) if paths.get("artifact_manifest_path") else {}
    ctx = {
        "case_id": spec.get("case_id"),
        "status": status,
        "outcome": outcome,
        "summary": summary,
        "mode": spec.get("mode"),
        "language": spec.get("language"),
        "audience": spec.get("audience"),
        "slide_count": build_info.get("slide_count"),
        "title": spec.get("title") or workorder.get("title"),
        "editable_source": paths.get("editable_source"),
        "export_artifact": paths.get("export_artifact") or render.get("pdf_path"),
        "content_map": evidence_map,
        "content_map_path": paths.get("content_map_path"),
        "page_gold_standard": page_gold,
        "page_gold_standard_path": paths.get("page_gold_standard_path"),
        "artifact_manifest": artifact_manifest,
        "artifact_manifest_path": paths.get("artifact_manifest_path"),
        "stage_timings": diagnostics.get("stage_timings") or {},
        "tool_versions": diagnostics.get("tool_versions") or {},
        "cache": diagnostics.get("cache") or {},
        "renderer_attempts": diagnostics.get("renderer_attempts") or [],
        "warnings_summary": diagnostics.get("warnings_summary") or {},
        "compliance_checks": checks,
        "exceptions": exceptions,
        "uncertainty": uncertainties,
        "null_reasons": {},
        "sources": sources,
        "slides": workorder.get("slides") or [],
        "plan": workorder,
        "plan_path": paths.get("plan_path"),
        "diff": diff or {},
        "diff_path": paths.get("deck_diff_path"),
        "changes_path": paths.get("changes_path"),
        "change_records": change_records,
        "version_history": read_json(paths.get("version_history_path"), {}),
        "version_history_path": paths.get("version_history_path"),
        "run_log_path": paths.get("run_log_path"),
        "artifacts": artifacts,
        "template_summary": template_summary,
        "render_summary": render_summary,
        "speaker_notes_path": paths.get("speaker_notes_path"),
        "source_index_path": paths.get("source_index_path"),
        "figure_index_path": paths.get("figure_index_path"),
        "source_index": {"path": paths.get("source_index_path")},
        "preview_files": render.get("preview_files") or [],
        "preview_kind": render.get("preview_kind"),
        "version_history": read_json(paths.get("version_history_path"), {}),
        "speaker_notes": read_json(paths.get("speaker_notes_path"), {}).get("slides", []),
        "deck_diff": diff or {},
        "speaker_notes": read_json(paths.get("speaker_notes_path"), {}).get("slides", []),
        "ops": op_results,
        "ops_unparsed": unparsed_ops,
        "deck_consistency": deck_consistency,
        "claim_fidelity": claim_fidelity,
        "review_report": review_report,
        "review_report_path": paths.get("review_report_path"),
        "limitations": uncertainties,
        "resources_detected": resources,
        "method_summary": method_summary,
    }

    result: dict[str, Any] = {
        "schema_version": "academic-slide-result/v1",
        "case_id": spec.get("case_id"),
        "status": status,
        "outcome": outcome,
        "summary": summary,
        "mode": spec.get("mode"),
        "language": spec.get("language"),
        "audience": spec.get("audience"),
        "slide_count": build_info.get("slide_count"),
        "editable_source": paths.get("editable_source"),
        "export_artifact": paths.get("export_artifact") or render.get("pdf_path"),
        "content_map": paths.get("content_map_path") or evidence_map,
        "content_map_path": paths.get("content_map_path"),
        "content_map_data": evidence_map,
        "page_gold_standard": ctx["page_gold_standard"],
        "page_gold_standard_path": ctx["page_gold_standard_path"],
        "artifact_manifest": ctx["artifact_manifest"],
        "artifact_manifest_path": ctx["artifact_manifest_path"],
        "stage_timings": ctx["stage_timings"],
        "tool_versions": ctx["tool_versions"],
        "cache": ctx["cache"],
        "renderer_attempts": ctx["renderer_attempts"],
        "warnings_summary": ctx["warnings_summary"],
        "skill_version": "0.6.0",
        "compliance_checks": checks,
        "exceptions": exceptions,
        "uncertainty": uncertainties,
        "sources": sources,
        "slide_plan": workorder.get("slides") or [],
        "change_records": change_records,
        "version_history": ctx["version_history"],
        "deck_diff": ctx["deck_diff"],
        "speaker_notes": ctx["speaker_notes"],
        "ops": ctx["ops"],
        "ops_unparsed": ctx["ops_unparsed"],
        "deck_consistency": ctx["deck_consistency"],
        "claim_fidelity": ctx["claim_fidelity"],
        "review_report": ctx["review_report"],
        "limitations": ctx["limitations"],
        "resources_detected": ctx["resources_detected"],
        "artifacts": artifacts,
        "render": render_summary,
        "template": template_summary,
        "output_contract": spec.get("output_contract"),
        "null_reasons": ctx["null_reasons"],
        "generated_at": now_iso(),
    }

    # Mirror every organizer contract key. Core fields keep their standard form
    # unless the contract explicitly requests another shape; mapped values are
    # reflected in contract_fields for auditability.
    contract = spec.get("output_contract")
    contract_fields: dict[str, Any] = {}
    for key in spec.get("output_contract_keys") or []:
        try:
            val, mapping = map_contract_key(key, contract, ctx)
        except Exception as exc:
            val, mapping = None, f"mapping_exception:{exc}"
        result[key] = val
        contract_fields[key] = {
            "provided": val is not None,
            "mapping": mapping,
            "type": type(val).__name__,
        }
        if val is None:
            result["null_reasons"][key] = "No value could be derived from this run; see exceptions and checks for details."
    result["contract_fields"] = contract_fields

    # Schema-aware validation of mirrored contract values (including nested
    # required keys and basic JSON-schema types). Nulls remain explicit with
    # null_reasons; type mismatches are reported rather than hidden.
    contract_validation = validate_output_contract(result, contract, list(spec.get("output_contract_keys") or []))
    result["contract_validation"] = contract_validation
    checks["contract_validation"] = contract_validation
    if not contract_validation.get("passed"):
        reasons = checks.setdefault("partial_reasons", [])
        if "contract_validation_failed" not in reasons:
            reasons.append("contract_validation_failed")
        if result.get("status") == "complete":
            result["status"] = "partial"
            result["outcome"] = "partial"
        for issue in contract_validation.get("issues") or []:
            if issue.get("severity") == "error":
                msg = f"contract_validation: {issue.get('type')} {issue.get('path')}"
                if msg not in result.get("exceptions", []):
                    result.setdefault("exceptions", []).append(msg)

    # Ensure case_id is never overwritten by an alias mapping.
    result["case_id"] = spec.get("case_id")
    return result


def nearest_reason(workorder: dict[str, Any], op_index: Any) -> str:
    try:
        idx = int(op_index) - 1
        ops = workorder.get("ops") or []
        if 0 <= idx < len(ops):
            op = ops[idx]
            return str(op.get("reason") or op.get("why") or "Requested edit operation from case instructions/workorder.")
    except Exception:
        pass
    return "Requested edit operation from case instructions/workorder."


def write_result(output_dir: str | Path, result: dict[str, Any]) -> str:
    return write_json(Path(output_dir) / "result.json", result)
