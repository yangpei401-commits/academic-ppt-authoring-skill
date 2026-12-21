"""Discover case inputs, constraints, template/deck and output contract.

The organizer's case.json schema may evolve. This module reads documented
fields first, then falls back to task.md and filename conventions, recording
every inference so downstream output can state what was assumed.
"""
from __future__ import annotations

import os
import re
import zipfile
from pathlib import Path
from typing import Any

from common import detect_language, ensure_dir, normalize_ws, read_json, read_text, unique_preserve

DOC_EXT = {".pdf", ".docx", ".doc", ".txt", ".md", ".rtf"}
DATA_EXT = {".csv", ".tsv", ".xlsx", ".xls", ".jsonl", ".parquet"}
ROOT_META_NAMES = {"case.json", "task.md", "config.json", "challenge.json", "rubric.md"}


def _walk_files(root: Path) -> list[Path]:
    out: list[Path] = []
    if not root.exists():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in {"__pycache__", ".git", "node_modules", ".venv", "venv"})
        for name in sorted(filenames):
            out.append(Path(dirpath) / name)
    return out


def _norm_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


def _search_values(obj: Any, wanted: set[str], skip: set[str] | None = None, depth: int = 0) -> list[Any]:
    """Search a JSON tree for keys whose normalized name is in wanted."""
    skip = skip or set()
    found: list[Any] = []
    if depth > 8:
        return found
    if isinstance(obj, dict):
        for k, v in obj.items():
            nk = _norm_key(str(k))
            if nk in skip:
                continue
            if nk in wanted:
                found.append(v)
        for k, v in obj.items():
            nk = _norm_key(str(k))
            if nk in skip:
                continue
            found.extend(_search_values(v, wanted, skip, depth + 1))
    elif isinstance(obj, list):
        for v in obj:
            found.extend(_search_values(v, wanted, skip, depth + 1))
    return found


def _first_text(values: list[Any]) -> str | None:
    for v in values:
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, (int, float)):
            return str(v)
    return None


def _first_int(values: list[Any]) -> int | None:
    for v in values:
        if isinstance(v, bool):
            continue
        if isinstance(v, int):
            return v
        if isinstance(v, float) and v.is_integer():
            return int(v)
        if isinstance(v, str) and re.fullmatch(r"\s*\d{1,3}\s*", v):
            return int(v.strip())
    return None


def _extract_contract_keys(contract: Any) -> list[str]:
    keys: list[str] = []
    if isinstance(contract, dict):
        for meta in ("required", "fields", "keys"):
            if isinstance(contract.get(meta), list):
                for item in contract[meta]:
                    if isinstance(item, str):
                        keys.append(item)
                    elif isinstance(item, dict):
                        val = item.get("name") or item.get("key") or item.get("field") or item.get("id")
                        if isinstance(val, str):
                            keys.append(val)
        props = contract.get("properties")
        if isinstance(props, dict):
            keys.extend(str(k) for k in props.keys())
        schema = contract.get("schema")
        if isinstance(schema, dict):
            keys.extend(_extract_contract_keys(schema))
        meta_only = {"name", "description", "version", "type", "required", "fields", "keys", "properties", "schema"}
        for k in contract.keys():
            if str(k).lower() not in meta_only:
                keys.append(str(k))
    elif isinstance(contract, list):
        for item in contract:
            if isinstance(item, str):
                keys.append(item)
            elif isinstance(item, dict):
                val = item.get("name") or item.get("key") or item.get("field") or item.get("id")
                if isinstance(val, str):
                    keys.append(val)
    elif isinstance(contract, str) and contract.strip():
        # A comma/newline separated list is a useful fallback for task-authored contracts.
        for tok in re.split(r"[,;\n]", contract):
            tok = tok.strip()
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", tok):
                keys.append(tok)
    return unique_preserve(keys)


def _collect_path_strings(obj: Any, out: list[str], depth: int = 0) -> None:
    if depth > 8:
        return
    if isinstance(obj, str):
        s = obj.strip()
        if len(s) < 500 and re.search(r"\.(pptx|potx|pptm|pdf|docx|doc|md|txt|csv|tsv|xlsx|json|png|jpe?g|tiff?)$", s, re.I):
            out.append(s)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_path_strings(v, out, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            _collect_path_strings(v, out, depth + 1)


def _resolve_input_path(raw: str, input_dir: Path) -> Path | None:
    s = raw.strip().strip('"').strip("'")
    if not s or "\n" in s:
        return None
    s_norm = s.replace("\\", "/")
    if s_norm.startswith("/input/"):
        cand = input_dir / s_norm[len("/input/"):]
    elif s_norm.startswith("input/"):
        cand = input_dir / s_norm[len("input/"):]
    elif os.path.isabs(s_norm):
        cand = Path(s_norm)
    else:
        cand = input_dir / s_norm
    try:
        if cand.exists() and cand.is_file():
            return cand.resolve()
    except OSError:
        return None
    # Try matching by basename anywhere under the input directory.
    base = Path(s_norm).name.lower()
    if base:
        for p in _walk_files(input_dir):
            if p.name.lower() == base:
                return p.resolve()
    return None


def _extract_value_hint(obj: Any, key_names: set[str], depth: int = 0) -> Any:
    if depth > 8:
        return None
    if isinstance(obj, dict):
        for k, v in obj.items():
            if _norm_key(str(k)) in key_names:
                return v
        for v in obj.values():
            got = _extract_value_hint(v, key_names, depth + 1)
            if got is not None:
                return got
    elif isinstance(obj, list):
        for v in obj:
            got = _extract_value_hint(v, key_names, depth + 1)
            if got is not None:
                return got
    return None


def _parse_slide_constraints(task_text: str, case_obj: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "slide_count": None,
        "slide_count_exact": False,
        "min_slides": None,
        "max_slides": None,
        "source": None,
    }
    # 1) explicit case.json values
    wanted = {"slidecount", "slides", "numslides", "targetslides", "pagecount", "slidecountexact"}
    vals = _search_values(case_obj, wanted, skip={"outputcontract", "expectedoutputs"})
    ints = [v for v in (_first_int([x]) for x in vals) if v and 1 <= v <= 80]
    if ints:
        result.update(slide_count=ints[0], slide_count_exact=True, source="case.json")
        return result

    # 2) task.md constraints
    text = task_text or ""
    max_m = re.search(r"(?:不超过|最多|至多|at\s+most|max(?:imum)?(?:\s+of)?)\s*(\d{1,2})\s*(?:页|张|slides?|pages?)", text, re.I)
    min_m = re.search(r"(?:至少|不少于|at\s+least|min(?:imum)?(?:\s+of)?)\s*(\d{1,2})\s*(?:页|张|slides?|pages?)", text, re.I)
    range_m = re.search(r"(?:^|[^\d])(\d{1,2})\s*(?:[-–—~到至]|to)\s*(\d{1,2})\s*(?:页|张|slides?|pages?)", text, re.I)
    exact_patterns = [
        r"(?:exactly|precisely|fixed\s+at|fixed\s+to)\s+(\d{1,2})\s*(?:slides?|pages?)",
        r"(?:共|总计|合计|严格|恰好|固定为?|生成|制作|输出)\s*(\d{1,2})\s*(?:页|张)(?:幻灯片|PPT|演示稿|学术汇报)?",
        r"(\d{1,2})\s*(?:页|张)\s*(?:幻灯片|PPT|演示稿|学术汇报)",
        r"(\d{1,2})\s*(?:slides?|pages?)\b",
        r"(?:slide[_ ]?count|页数)\s*[:：=为]\s*(\d{1,2})",
    ]
    exact_val: int | None = None
    for pat in exact_patterns:
        m = re.search(pat, text, re.I)
        if m:
            val = int(m.group(1))
            if 1 <= val <= 80:
                exact_val = val
                break
    if max_m:
        result["max_slides"] = int(max_m.group(1))
    if min_m:
        result["min_slides"] = int(min_m.group(1))
    if range_m:
        lo, hi = sorted((int(range_m.group(1)), int(range_m.group(2))))
        result["min_slides"] = max(result["min_slides"] or 0, lo) or None
        result["max_slides"] = min(result["max_slides"] or hi, hi)
        if exact_val is None:
            exact_val = max(lo, min(hi, (lo + hi) // 2))
            result["source"] = "task.md-range"
    if exact_val is not None:
        # "不超过 N 页" is a maximum, not an exact count.
        if max_m and int(max_m.group(1)) == exact_val and "不超过" in max_m.group(0) + "最多" and not re.search(r"(?:共|总计|恰好|exactly)", text, re.I):
            result["slide_count"] = exact_val
            result["slide_count_exact"] = False
            result["source"] = "task.md-max"
        else:
            result["slide_count"] = exact_val
            result["slide_count_exact"] = True
            result["source"] = result["source"] or "task.md"
    return result


def _unzip_pptx_if_needed(path: Path, work_dir: Path) -> Path | None:
    if path.suffix.lower() != ".zip":
        return path
    out_dir = ensure_dir(work_dir / "extracted_templates" / path.stem)
    try:
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith((".pptx", ".potx")) and not n.startswith("__MACOSX/")]
            if not names:
                return None
            target = out_dir / Path(names[0]).name
            with zf.open(names[0]) as src, open(target, "wb") as dst:
                dst.write(src.read())
            return target.resolve()
    except Exception:
        return None


def _scan_output_paths(contract: Any, input_dir: Path) -> dict[str, str]:
    hints: dict[str, str] = {}
    strings: list[str] = []

    def scan(v: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(v, str):
            strings.append(v)
        elif isinstance(v, dict):
            for x in v.values():
                scan(x, depth + 1)
        elif isinstance(v, list):
            for x in v:
                scan(x, depth + 1)

    scan(contract)
    for s in strings:
        for m in re.finditer(r"([A-Za-z0-9_./\\-]+\.(pptx|potx|pptm|pdf|png|jpg|jpeg|json|md))\b", s, re.I):
            raw = m.group(1).replace("\\", "/")
            ext = m.group(2).lower()
            if ext in {"pptx", "potx", "pptm"} and "pptx" not in hints:
                hints["pptx"] = Path(raw).name
            elif ext == "pdf" and "pdf" not in hints:
                hints["pdf"] = Path(raw).name
            elif ext in {"png", "jpg", "jpeg"} and "preview" not in hints:
                hints["preview"] = Path(raw).name
    return hints


def classify_pptx_files(files: list[Path], case_obj: Any, task_text: str) -> tuple[Path | None, Path | None, list[str]]:
    warnings: list[str] = []
    pptxs = [p for p in files if p.suffix.lower() in {".pptx", ".potx", ".pptm"}]
    # Explicit references in case.json: template vs starting deck.
    flat_paths: list[str] = []
    _collect_path_strings(case_obj, flat_paths)
    template_hint = _extract_value_hint(case_obj, {"template", "templatepath", "targettemplate", "targettemplatepath", "master", "masterpath", "layouttemplate"})
    starting_hint = _extract_value_hint(case_obj, {"startingdeck", "startingdeckpath", "inputdeck", "startingpresentation", "deck", "deckpath", "draft", "draftdeck"})

    template: Path | None = None
    starting: Path | None = None

    def resolve_hint(hint: Any) -> Path | None:
        vals: list[str] = []
        if isinstance(hint, str):
            vals.append(hint)
        elif isinstance(hint, dict):
            _collect_path_strings(hint, vals)
        elif isinstance(hint, list):
            for item in hint:
                if isinstance(item, str):
                    vals.append(item)
                elif isinstance(item, dict):
                    _collect_path_strings(item, vals)
        for raw in vals:
            found = _resolve_input_path(raw, Path("."))
            if found:
                # _resolve_input_path was given "."; retry with input dir handled by caller paths below
                return found
        return None

    # Resolve hints relative to the actual pptx candidates by basename first.
    def match_candidate(hint: Any) -> Path | None:
        vals: list[str] = []
        if isinstance(hint, str):
            vals.append(hint)
        elif isinstance(hint, (dict, list)):
            _collect_path_strings(hint, vals)
        for raw in vals:
            base = Path(raw.replace("\\", "/")).name.lower()
            for p in pptxs:
                if p.name.lower() == base:
                    return p.resolve()
        return None

    template = match_candidate(template_hint)
    starting = match_candidate(starting_hint)

    if template is None:
        for p in pptxs:
            n = p.name.lower()
            if any(k in n for k in ("template", "master", "layout")) and p != starting:
                template = p.resolve()
                break
    if starting is None:
        for p in pptxs:
            n = p.name.lower()
            if any(k in n for k in ("starting", "draft", "input-deck", "input_deck", "starting-deck")):
                starting = p.resolve()
                break

    remaining = [p.resolve() for p in pptxs if p.resolve() not in {template, starting}]
    if template is None and remaining:
        # Prefer filename containing template; otherwise the first remaining file.
        template = remaining[0]
        remaining = remaining[1:]
    if starting is None and remaining:
        # If an explicit edit instruction exists, treat extra pptx as starting deck.
        explicit_edit = bool(re.search(r"(edit|modify|修改|编辑|起始稿|starting deck)", task_text or "", re.I))
        if explicit_edit:
            starting = remaining[0]
            remaining = remaining[1:]
        else:
            warnings.append(f"multiple_pptx_files_unclassified: {[p.name for p in remaining]}")

    if pptxs and template is None and starting is None:
        warnings.append("pptx_files_found_but_not_classified")
    return template, starting, warnings


def load_case(
    input_dir: str | os.PathLike[str],
    work_dir: str | os.PathLike[str],
    case_path: str | None = None,
    task_path: str | None = None,
    template_override: str | None = None,
    deck_override: str | None = None,
    mode_override: str | None = None,
) -> dict[str, Any]:
    input_dir = Path(input_dir).resolve()
    work_dir = ensure_dir(work_dir).resolve()
    files = _walk_files(input_dir)

    case_file = Path(case_path).resolve() if case_path else input_dir / "case.json"
    if not case_file.exists():
        case_file = next((p for p in files if p.name.lower() == "case.json"), case_file)
    task_file = Path(task_path).resolve() if task_path else input_dir / "task.md"
    if not task_file.exists():
        task_file = next((p for p in files if p.name.lower() == "task.md"), task_file)

    case_obj = read_json(case_file, {}) if case_file.exists() else {}
    if not isinstance(case_obj, dict):
        case_obj = {"raw_case": case_obj}
    task_text = read_text(task_file) if task_file.exists() else ""
    instructions = _first_text(_search_values(case_obj, {"instructions", "instruction", "prompt", "taskdescription"}, skip={"outputcontract"}))
    if instructions:
        task_text = (task_text + "\n\n" + instructions).strip()
    full_task_text = task_text

    template, starting, pptx_warnings = classify_pptx_files(files, case_obj, full_task_text)
    if template_override:
        p = _resolve_input_path(template_override, input_dir) or Path(template_override)
        if p.exists():
            template = p.resolve()
    if deck_override:
        p = _resolve_input_path(deck_override, input_dir) or Path(deck_override)
        if p.exists():
            starting = p.resolve()

    if template and template.suffix.lower() == ".zip":
        template = _unzip_pptx_if_needed(template, work_dir)
    if starting and starting.suffix.lower() == ".zip":
        starting = _unzip_pptx_if_needed(starting, work_dir)

    case_id = _first_text(_search_values(case_obj, {"caseid", "id"}, skip={"outputcontract", "expectedoutputs"})) or input_dir.name or "case"
    case_id = re.sub(r"[^\w.\-\u4e00-\u9fff]+", "-", case_id).strip("-") or "case"

    mode_hint = _first_text(_search_values(case_obj, {"mode", "tasktype", "operation", "action"}, skip={"outputcontract"})) or ""
    if mode_override:
        mode_hint = mode_override
    if re.search(r"edit|修改|编辑|revise", mode_hint, re.I):
        mode = "edit"
    elif re.search(r"generate|create|build|生成|制作|新建", mode_hint, re.I):
        mode = "generate"
    elif starting is not None or re.search(r"\bedit\b|修改|编辑|起始稿|starting[ -]?deck", full_task_text, re.I):
        mode = "edit"
    else:
        mode = "generate"
    if mode == "edit" and starting is None and template is not None:
        # A lone deck in edit mode is more likely the starting deck.
        if template.name.lower().startswith(("starting", "draft")):
            starting, template = template, None

    # Slide constraints.
    sc = _parse_slide_constraints(full_task_text, case_obj)
    duration_raw = _first_text(_search_values(case_obj, {"durationminutes", "durationmin", "minutes", "durationseconds", "duration"}, skip={"outputcontract"}))
    duration_minutes: float | None = None
    if duration_raw:
        m = re.search(r"(\d+(?:\.\d+)?)", duration_raw)
        if m:
            duration_minutes = float(m.group(1))
            if "second" in duration_raw.lower() or "秒" in duration_raw:
                duration_minutes /= 60.0
    if duration_minutes is None:
        m = re.search(r"(?:时长|duration|time)\s*[:：约]?\s*(\d+(?:\.\d+)?)\s*(?:分钟|min(?:ute)?s?)", full_task_text, re.I)
        if m:
            duration_minutes = float(m.group(1))

    if sc["slide_count"] is None:
        if sc["min_slides"] and sc["max_slides"]:
            sc["slide_count"] = max(sc["min_slides"], min(sc["max_slides"], (sc["min_slides"] + sc["max_slides"]) // 2))
            sc["source"] = "task.md-range"
        elif duration_minutes and mode != "edit":
            sc["slide_count"] = max(4, min(14, round(duration_minutes / 1.5)))
            sc["source"] = "duration-estimate"
        elif mode != "edit":
            sc["slide_count"] = 8
            sc["source"] = "default"
        else:
            sc["slide_count"] = None
            sc["source"] = "starting-deck"

    # Audience / language / title.
    audience = _first_text(_search_values(case_obj, {"audience", "targetaudience", "listener"}, skip={"outputcontract"})) or ""
    if not audience:
        m = re.search(r"(?:受众|面向|audience)\s*[:：为]?\s*([^\n。；;]{2,60})", full_task_text, re.I)
        if m:
            audience = m.group(1).strip()
    language_hint = _first_text(_search_values(case_obj, {"language", "lang", "locale"}, skip={"outputcontract"})) or ""
    if not language_hint:
        m = re.search(r"(?:语言|language)\s*[:：为]?\s*(中文|汉语|英文|English|Chinese|[a-z]{2}(?:-[A-Z]{2})?)", full_task_text, re.I)
        if m:
            language_hint = m.group(1)
    if re.search(r"zh|中文|汉语|chinese", language_hint, re.I):
        language = "zh"
    elif re.search(r"en|英文|english", language_hint, re.I):
        language = "en"
    else:
        language = detect_language(full_task_text, audience, default="en")

    # Optional role requirements from case.json or task wording.
    required_roles: list[str] = []
    raw_required = _search_values(case_obj, {"requiredroles", "required_sections", "mustincludeslides", "must_include"}, skip={"outputcontract"})
    for raw in raw_required:
        if isinstance(raw, list):
            for x in raw:
                if isinstance(x, str):
                    required_roles.append(x.strip().lower())
        elif isinstance(raw, str):
            required_roles.extend(x.strip().lower() for x in re.split(r"[,;/|，；、]+", raw) if x.strip())
    role_map = {
        "background": "background", "背景": "background",
        "method": "methods", "methods": "methods", "方法": "methods", "方法学": "methods",
        "result": "result", "results": "result", "结果": "result", "发现": "result",
        "limitation": "limitation", "limitations": "limitation", "局限": "limitation", "限制": "limitation",
        "conclusion": "conclusion", "conclusions": "conclusion", "结论": "conclusion", "总结": "conclusion",
        "aim": "aim", "objective": "aim", "目标": "aim", "问题": "question", "question": "question",
        "theme": "theme", "主题": "theme", "landscape": "landscape", "综述": "landscape",
    }
    req_blob = " ".join(str(x) for x in raw_required) + " " + full_task_text
    for token in re.findall(r"(?:必须包含|必须包括|must\s+include|include\s+(?:a|an|the)?\s*)([^。.;\n]{1,80})", req_blob, re.I):
        for key, role in role_map.items():
            if key in token.lower():
                required_roles.append(role)
    for key, role in role_map.items():
        if re.search(rf"(?:必须有|需要|包含|包括|包括一页)\s*[^。.;\n]{{0,12}}{re.escape(key)}", full_task_text, re.I):
            required_roles.append(role)
    required_roles = [role_map.get(r, r) for r in required_roles]
    required_roles = [r for r in dict.fromkeys(required_roles) if r in {"background", "question", "aim", "methods", "result", "theme", "landscape", "limitation", "conclusion", "sources"}]

    title = _first_text(_search_values(case_obj, {"title", "presentationtitle", "talktitle", "topic"}, skip={"outputcontract"})) or ""
    if not title:
        m = re.search(r"^(?:#+\s*)?(?:标题|题目|title)\s*[:：]\s*(.+)$", full_task_text, re.I | re.M)
        if m:
            title = m.group(1).strip()
    footer = _first_text(_search_values(case_obj, {"footer", "footertext", "runningfooter"}, skip={"outputcontract"})) or ""
    task_template_hint = re.search(r"(?:\btemplate\b|target-template|模板|母版|\bmaster\b|\blayout\b)", full_task_text, re.I)
    template_negated = bool(re.search(r"(?:\bno\b|\bwithout\b|do not use|don't use|无需|不需要|不使用).{0,25}(?:template|模板)", full_task_text, re.I))
    template_hint = _first_text(_search_values(case_obj, {"template", "templatepath", "templatefile", "templaterequired"}, skip={"outputcontract"})) or ""
    template_requested = bool((task_template_hint and not template_negated) or template_hint)

    # Source files: documents, data, images; exclude metadata/template/starting deck.
    exclude = {p.resolve() for p in (template, starting) if p}
    source_files: list[dict[str, Any]] = []
    figure_files: list[Path] = []
    for p in files:
        rp = p.resolve()
        if rp in exclude:
            continue
        name_lower = p.name.lower()
        if p.parent.name.lower() == "artifacts" and name_lower.endswith(".json"):
            continue
        if p.name in ROOT_META_NAMES:
            continue
        ext = p.suffix.lower()
        if ext in DOC_EXT or ext in DATA_EXT:
            # JSON files are usually config/metadata unless explicitly named as data.
            if ext == ".json" and not any(k in name_lower for k in ("data", "result", "table", "metric")):
                continue
            source_files.append({"path": str(rp), "kind": ext.lstrip("."), "name": p.name})
        elif ext in {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".svg"}:
            figure_files.append(rp)
            source_files.append({"path": str(rp), "kind": "image", "name": p.name})

    # Explicit source paths in case.json (even if extension unusual).
    flat_paths: list[str] = []
    _collect_path_strings(case_obj, flat_paths)
    for raw in flat_paths:
        p = _resolve_input_path(raw, input_dir)
        if not p or p in exclude:
            continue
        if p.suffix.lower() in {".pptx", ".potx", ".pptm"}:
            continue
        if p not in {Path(x["path"]) for x in source_files}:
            source_files.append({"path": str(p), "kind": p.suffix.lower().lstrip("."), "name": p.name})

    # Output contract and expected file names.
    contract = case_obj.get("output_contract")
    if contract is None:
        contract = _extract_value_hint(case_obj, {"outputcontract"})
    contract_keys = _extract_contract_keys(contract)
    output_hints = _scan_output_paths(contract, input_dir)

    # Structured ops, if any.
    ops: list[Any] = []
    for key in ("ops", "edit_ops", "editOps", "operations", "edits"):
        v = case_obj.get(key)
        if isinstance(v, list):
            ops.extend(v)
    if not ops:
        v = _extract_value_hint(case_obj, {"ops", "editops", "operations"})
        if isinstance(v, list):
            ops.extend(v)

    constraints: list[str] = []
    for line in full_task_text.splitlines():
        s = line.strip(" -*\t")
        if 8 <= len(s) <= 220 and re.search(r"(不得|禁止|必须|仅使用|只能|证据范围|页数|字体|模板|不编造|不能编造|uncertaint|must not|do not|only use|slide count)", s, re.I):
            constraints.append(s)

    warnings = list(pptx_warnings)
    if not case_file.exists():
        warnings.append("case_json_missing")
    if not task_file.exists():
        warnings.append("task_md_missing")
    if template is None and template_requested:
        warnings.append("template_missing")
    if mode == "edit" and starting is None:
        warnings.append("edit_mode_without_starting_deck")

    return {
        "input_dir": str(input_dir),
        "work_dir": str(work_dir),
        "case_file": str(case_file) if case_file.exists() else None,
        "task_file": str(task_file) if task_file.exists() else None,
        "case_id": case_id,
        "mode": mode,
        "mode_source": "override" if mode_override else ("case.json" if mode_hint else "filename/task inference"),
        "title": title,
        "footer": footer,
        "audience": audience,
        "language": language,
        "required_roles": required_roles,
        "duration_minutes": duration_minutes,
        "slide_count": sc["slide_count"],
        "slide_count_exact": bool(sc["slide_count_exact"]),
        "min_slides": sc["min_slides"],
        "max_slides": sc["max_slides"],
        "slide_count_source": sc["source"],
        "template_path": str(template) if template else None,
        "template_requested": template_requested,
        "starting_deck_path": str(starting) if starting else None,
        "source_files": source_files,
        "figure_files": [str(p) for p in figure_files],
        "output_contract": contract,
        "output_contract_keys": contract_keys,
        "output_hints": output_hints,
        "case_ops": ops,
        "task_text": full_task_text,
        "constraints": unique_preserve(constraints),
        "warnings": warnings,
    }
