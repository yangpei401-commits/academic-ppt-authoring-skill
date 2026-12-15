"""Discover platform-provided resources/env hints without external dependencies.

The execution environment may expose `environment/resources.yaml`; this probe
records where it was found and extracts renderer/PDF/OCR command hints. It is
advisory: verify_export still checks PATH and known paths independently.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any

from common import read_json, write_json


def _candidate_paths(input_dir: str | os.PathLike[str] | None, work_dir: Path) -> list[Path]:
    paths: list[Path] = []
    if input_dir:
        paths += [
            Path(input_dir) / "environment" / "resources.yaml",
            Path(input_dir) / "resources.yaml",
        ]
    paths += [
        Path("/input/environment/resources.yaml"),
        Path("/input/resources.yaml"),
        Path("/app/environment/resources.yaml"),
        Path("/app/resources.yaml"),
        Path.cwd() / "environment" / "resources.yaml",
        work_dir / "environment" / "resources.yaml",
        work_dir.parent / "environment" / "resources.yaml",
        work_dir.parent / "resources.yaml",
    ]
    out: list[Path] = []
    seen: set[str] = set()
    for p in paths:
        try:
            key = str(p.resolve())
        except Exception:
            key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def probe_resources(work_dir: str | os.PathLike[str], input_dir: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    work = Path(work_dir)
    found: Path | None = None
    for p in _candidate_paths(input_dir, work):
        try:
            if p.exists() and p.is_file():
                found = p
                break
        except OSError:
            continue
    result: dict[str, Any] = {
        "schema_version": "resource-probe/v1",
        "found": False,
        "path": None,
        "renderer_candidates": [],
        "tool_excerpts": {},
        "warnings": [],
    }
    if not found:
        result["warnings"].append("resources_yaml_not_found")
        write_json(work / "resources_detected.json", result)
        return result
    try:
        text = found.read_text(encoding="utf-8", errors="ignore")
    except Exception as exc:
        result["warnings"].append(f"resources_yaml_read_failed:{exc}")
        write_json(work / "resources_detected.json", result)
        return result
    result["found"] = True
    result["path"] = str(found)
    lines = text.splitlines()
    tool_names = [
        "office-renderer", "office_renderer", "office-render", "office_render",
        "libreoffice", "soffice", "pdf-text-tool", "pdf-render-tool", "ocr-tool",
        "font-discovery", "scientific-python", "latex-compiler",
    ]
    excerpts: dict[str, list[str]] = {}
    renderer_tokens: list[str] = []
    token_re = re.compile(r"[A-Za-z0-9_./\\:-]*(?:office[-_]render(?:er)?|soffice|libreoffice)[A-Za-z0-9_./\\:-]*", re.I)
    for i, line in enumerate(lines):
        low = line.lower()
        for name in tool_names:
            if name in low:
                start = max(0, i - 3)
                end = min(len(lines), i + 5)
                excerpts.setdefault(name, [])
                for x in lines[start:end]:
                    x = x.strip()
                    if x and x not in excerpts[name]:
                        excerpts[name].append(x[:400])
    for m in token_re.finditer(text):
        tok = m.group(0).strip("'\"` ,;{}[]()")
        if tok and tok not in renderer_tokens:
            renderer_tokens.append(tok)
    # Prefer tokens that resolve locally, but keep raw hints for audit.
    resolved: list[str] = []
    for tok in renderer_tokens:
        cand = tok
        if cand.startswith("-"):
            continue
        if Path(cand).exists():
            resolved.append(str(Path(cand)))
        elif shutil.which(cand):
            resolved.append(cand)
    for explicit in os.environ.get("OFFICE_RENDERER_BIN", "").split(os.pathsep):
        if explicit.strip():
            resolved.append(explicit.strip())
    result["renderer_candidates"] = list(dict.fromkeys(resolved + renderer_tokens))
    result["tool_excerpts"] = excerpts
    if not result["renderer_candidates"]:
        result["warnings"].append("no_renderer_hint_in_resources_yaml")
    write_json(work / "resources_detected.json", result)
    return result
