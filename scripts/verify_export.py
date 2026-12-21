"""Evidence verification, numeric audit, structural checks and export rendering.

All checks are grounded in the actual deck and source index. When a real
Office renderer is unavailable, the module writes clearly labelled Pillow
layout-proxy previews and reports render_status=proxy_only instead of
pretending a real Office PDF exists.
"""
from __future__ import annotations

import importlib.util
import io
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from common import (
    cjk_ratio,
    detect_language,
    ensure_dir,
    normalize_match,
    normalize_ws,
    numeric_tokens,
    read_json,
    sha256_file,
    truncate_text,
    write_json,
)


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _run(cmd: list[str], timeout: int = 180, cwd: str | None = None) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", errors="ignore"), p.stderr.decode("utf-8", errors="ignore")
    except Exception as exc:
        return 999, "", str(exc)


# ---------------------------------------------------------------------------
# Evidence verification
# ---------------------------------------------------------------------------

def _locator_base(locator: str) -> str:
    s = normalize_ws(locator or "")
    return s.split(" §")[0].strip().lower()


def _strip_punct(s: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", normalize_match(s))


def _quote_matches_chunk(quote: str, chunk_text: str) -> tuple[bool, str]:
    q = normalize_match(quote)
    t = normalize_match(chunk_text)
    if not q:
        return False, "empty_quote"
    if q in t:
        return True, "exact_normalized"
    if "..." in q or "…" in q:
        parts = [p.strip() for p in re.split(r"\.\.\.|…", q) if p.strip()]
        if parts:
            pos = 0
            ok = True
            for p in parts:
                idx = t.find(p, pos)
                if idx < 0:
                    ok = False
                    break
                pos = idx + len(p)
            if ok:
                return True, "ellipsis_segments"
    qs, ts = _strip_punct(quote), _strip_punct(chunk_text)
    if qs and qs in ts:
        return True, "alnum_normalized"
    return False, "not_found"


def _verify_figure_locator(figure: dict[str, Any] | None, source_index: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(figure, dict):
        return None
    locator = str(figure.get("locator") or "")
    source_id = figure.get("source_id")
    label = str(figure.get("label") or "")
    caption = str(figure.get("caption") or "")
    chunks = source_index.get("chunks", [])
    if source_id:
        chunks = [c for c in chunks if c.get("source_id") == source_id]
    page_m = re.search(r"p\.?\s*(\d+)", locator, re.I)
    page_chunks = chunks
    if page_m:
        page = page_m.group(1)
        page_chunks = [c for c in chunks if str(c.get("page")) == page]
    page_text = normalize_match(" ".join(str(c.get("text") or "") for c in page_chunks))
    checked = bool(page_text)
    verified = False
    method = "no_page_text"
    if page_text:
        if label and normalize_match(label) in page_text:
            verified, method = True, "label_in_page_text"
        elif caption:
            cap_words = set(re.findall(r"[a-z0-9]{3,}|[\u4e00-\u9fff]{2,}", normalize_match(caption)))
            if cap_words and page_chunks:
                hits = sum(1 for w in cap_words if w in page_text)
                if hits >= max(2, int(len(cap_words) * 0.35)):
                    verified, method = True, "caption_words_in_page_text"
            if not verified:
                method = "caption_not_found_on_page"
        else:
            method = "no_label_or_caption"
    return {
        "checked": checked,
        "verified": verified,
        "method": method,
        "page_text_chunks": len(page_chunks),
        "note": "page_crop figures are verified against caption/label text on the cited page; raster figures use the same locator text check.",
    }


def verify_evidence(workorder: dict[str, Any], source_index: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    chunks = source_index.get("chunks", [])
    by_source: dict[str, list[dict[str, Any]]] = {}
    for c in chunks:
        by_source.setdefault(c.get("source_id", ""), []).append(c)
    slides_out: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    total_ev = 0
    verified_ev = 0

    for pos, s in enumerate(workorder.get("slides") or [], start=1):
        idx = int(s.get("slide") or pos)
        slide_evidence: list[dict[str, Any]] = []
        optional = bool(s.get("evidence_optional") or s.get("role") in {"title", "sources"})
        for ev in s.get("evidence") or []:
            total_ev += 1
            source_id = ev.get("source_id") or ""
            locator = ev.get("locator") or ""
            quote = ev.get("quote") or ""
            candidates: list[dict[str, Any]] = []
            if source_id and source_id in by_source:
                candidates = by_source[source_id]
            else:
                candidates = chunks
            specific = [c for c in candidates if _locator_base(c.get("locator", "")) == _locator_base(locator)]
            ordered = specific + [c for c in candidates if c not in specific]
            matched_chunk = None
            method = "not_found"
            for c in ordered:
                ok, why = _quote_matches_chunk(quote, c.get("text", ""))
                if ok:
                    matched_chunk = c
                    method = why
                    break
            verified = matched_chunk is not None
            locator_corrected = False
            if verified:
                verified_ev += 1
                matched_loc = matched_chunk.get("locator", "")
                if _locator_base(matched_loc) != _locator_base(locator) or matched_chunk.get("source_id") != source_id:
                    locator_corrected = True
            else:
                issues.append({
                    "type": "evidence_quote_not_found",
                    "slide": idx,
                    "source_id": source_id,
                    "locator": locator,
                    "quote_excerpt": truncate_text(quote, 160)[0],
                    "severity": "error",
                })
            slide_evidence.append({
                "source_id": source_id,
                "locator": locator,
                "quote": quote,
                "role": ev.get("role") or "claim",
                "verified": verified,
                "verification_method": method,
                "matched_source_id": matched_chunk.get("source_id") if matched_chunk else None,
                "matched_locator": matched_chunk.get("locator") if matched_chunk else None,
                "locator_corrected": locator_corrected,
            })
        verified_count = sum(1 for e in slide_evidence if e["verified"])
        unverified_count = len(slide_evidence) - verified_count
        if not optional and unverified_count > 0:
            issues.append({
                "type": "slide_has_unverified_evidence",
                "slide": idx,
                "unverified_count": unverified_count,
                "severity": "warning",
            })
        if not optional and not slide_evidence:
            issues.append({
                "type": "content_slide_missing_evidence",
                "slide": idx,
                "severity": "warning",
            })
        figure_out = None
        if isinstance(s.get("figure"), dict):
            figure_out = dict(s["figure"])
            fig_check = _verify_figure_locator(figure_out, source_index)
            figure_out["locator_verification"] = fig_check
            if fig_check and fig_check.get("checked") and not fig_check.get("verified"):
                issues.append({
                    "type": "figure_locator_unverified",
                    "slide": idx,
                    "locator": figure_out.get("locator"),
                    "method": fig_check.get("method"),
                    "severity": "warning",
                })
        slides_out.append({
            "slide": idx,
            "id": s.get("id") or f"S{idx}",
            "role": s.get("role"),
            "title": s.get("title"),
            "claim": s.get("claim") or "",
            "evidence": slide_evidence,
            "figure": figure_out,
            "evidence_optional": optional,
            "verified_count": verified_count,
            "unverified_count": unverified_count,
            "evidence_status": "not_required" if optional and not slide_evidence else ("verified" if unverified_count == 0 and verified_count > 0 else "unverified"),
        })

    evidence_map = {
        "schema_version": "content-map/v1",
        "case_id": workorder.get("case_id"),
        "slides": slides_out,
        "summary": {
            "slides": len(slides_out),
            "evidence_items": total_ev,
            "verified_items": verified_ev,
            "unverified_items": total_ev - verified_ev,
            "issues": len(issues),
        },
    }
    verification = {
        "evidence_items": total_ev,
        "verified_items": verified_ev,
        "unverified_items": total_ev - verified_ev,
        "all_content_slides_verified": not any(i["type"] in {"slide_has_unverified_evidence", "content_slide_missing_evidence"} for i in issues),
        "issues": issues,
    }
    return evidence_map, verification


# ---------------------------------------------------------------------------
# Claim fidelity for agent-authored (paraphrased or translated) claims
# ---------------------------------------------------------------------------

_DIR_UP_RE = re.compile(
    r"\b(increase[ds]?|improv(?:e|es|ed|ing|ement)|higher|raise[ds]?|gain(?:s|ed)?|enhance[ds]?|boost(?:s|ed)?|superior|outperform(?:s|ed)?)\b|"
    r"(提升|提高|改善|增强|增加|升高|优于|超过|增益)",
    re.I,
)
_DIR_DOWN_RE = re.compile(
    r"\b(decrease[ds]?|reduce[ds]?|lower(?:ed)?|decline[ds]?|drop(?:s|ped)?|loss|worse|inferior|underperform(?:s|ed)?)\b|"
    r"(降低|减少|下降|减弱|恶化|低于|不如|损失)",
    re.I,
)
_NEG_RE = re.compile(
    r"\b(no|not|never|without|neither|nor|none|fail(?:s|ed)? to|unable|cannot|can't|doesn't|didn't|isn't|aren't|wasn't|weren't)\b|"
    r"(不|未|无|没有|并非|尚未|无法|不能|未能|并不)",
    re.I,
)
_UNIT_RE = re.compile(
    r"(?<=\d)\s*(%|mg|kg|µg|ug|ml|mL|L|mm|cm|km|ms|min|h|hr|hours?|days?|weeks?|months?|years?|fold|mmHg|°C|°F)(?![A-Za-z])",
    re.I,
)
_CAUSAL_RE = re.compile(r"\b(?:cause[sd]?|causes?|leads?\s+to|led\s+to|results?\s+in|resulted\s+in|drives?|due\s+to|because\s+of|prove[sd]?|demonstrate[sd]?)\b|(导致|引起|造成|证明|证实|因为)", re.I)
_ASSOC_RE = re.compile(r"\b(?:associat(?:ed|ion)|correlat(?:ed|ion)|related|linked|relationship|predict(?:s|ed)?|suggest(?:s|ed)?)\b|(相关|关联|伴随|提示)", re.I)
_STRONG_RE = re.compile(r"\b(?:prove[sd]?|demonstrate[sd]?|establish(?:es|ed)?|definitive|clearly|causal)\b|(证明|证实|明确因果)", re.I)


def _direction_flags(text: str) -> tuple[bool, bool]:
    t = text or ""
    return bool(_DIR_UP_RE.search(t)), bool(_DIR_DOWN_RE.search(t))


def _negated(text: str) -> bool:
    return bool(_NEG_RE.search(text or ""))


def verify_claim_grounding(workorder: dict[str, Any]) -> dict[str, Any]:
    """Check that a paraphrased/translated claim keeps numbers and polarity.

    The evidence quote remains verbatim; this check closes the semantic gap
    between an agent-authored slide claim and that quote. It deliberately does
    not require lexical overlap, so translation and audience adaptation remain
    possible when numbers, direction and negation are preserved.
    """
    issues: list[dict[str, Any]] = []
    checked = 0
    for pos, s in enumerate(workorder.get("slides") or [], start=1):
        idx = int(s.get("slide") or pos)
        claim = str(s.get("claim") or "")
        evidence = [e for e in (s.get("evidence") or []) if isinstance(e, dict)]
        if not claim.strip() or not evidence:
            continue
        quote_text = " ".join(str(e.get("quote") or "") for e in evidence)
        claim_ev = [e for e in evidence if str(e.get("role") or "claim").lower() == "claim"] or evidence[:1]
        claim_quote_text = " ".join(str(e.get("quote") or "") for e in claim_ev)
        loc_text = " ".join(str(e.get("locator") or "") for e in claim_ev)
        checked += 1
        claim_nums = _numeric_keys(claim)
        quote_nums = _numeric_keys(claim_quote_text + " " + loc_text)
        missing = sorted(claim_nums - quote_nums)
        if missing:
            issues.append({
                "type": "claim_numeric_not_in_evidence",
                "slide": idx,
                "tokens": missing,
                "severity": "error",
                "message": "claim contains numbers not present in its evidence quotes/locators",
            })
        c_up, c_down = _direction_flags(claim)
        q_up, q_down = _direction_flags(claim_quote_text)
        if (c_up and q_down and not c_down and not q_up) or (c_down and q_up and not c_up and not q_down):
            issues.append({
                "type": "claim_direction_changed",
                "slide": idx,
                "severity": "error",
                "message": "claim reverses the increase/decrease direction stated in the evidence quote",
            })
        c_neg, q_neg = _negated(claim), _negated(claim_quote_text)
        if c_neg and not q_neg:
            issues.append({
                "type": "claim_negation_added",
                "slide": idx,
                "severity": "warning",
                "message": "claim introduces a negation or limitation absent from the evidence quote",
            })
        elif q_neg and not c_neg and (c_up or c_down) and (q_up or q_down):
            issues.append({
                "type": "claim_negation_dropped",
                "slide": idx,
                "severity": "warning",
                "message": "claim drops a negation/limitation present in the evidence quote",
            })
        # Unit and relation/modal fidelity: catch claims that silently turn an
        # association into a cause or change percentage to an absolute count.
        c_units = {m.group(1).lower().replace("µ", "u") for m in _UNIT_RE.finditer(claim)}
        q_units = {m.group(1).lower().replace("µ", "u") for m in _UNIT_RE.finditer(claim_quote_text)}
        if c_units and q_units and not c_units.issubset(q_units):
            issues.append({
                "type": "claim_unit_not_in_evidence",
                "slide": idx,
                "units": sorted(c_units - q_units),
                "severity": "warning",
                "message": "claim uses a unit not present in its evidence quote",
            })
        if _CAUSAL_RE.search(claim) and not _CAUSAL_RE.search(claim_quote_text) and _ASSOC_RE.search(claim_quote_text):
            issues.append({
                "type": "claim_causal_strength_added",
                "slide": idx,
                "severity": "warning",
                "message": "claim states causation while the evidence quote only reports association",
            })
        if _STRONG_RE.search(claim) and not _STRONG_RE.search(claim_quote_text):
            issues.append({
                "type": "claim_modality_stronger",
                "slide": idx,
                "severity": "warning",
                "message": "claim uses stronger modality than the evidence quote (e.g. proves/demonstrates vs suggests)",
            })
        # Same-language lexical overlap is only a warning, useful for spotting
        # unrelated claims; translation is exempt from lexical overlap.
        if detect_language(claim) == detect_language(claim_quote_text):
            cw = set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", normalize_match(claim)))
            qw = set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", normalize_match(claim_quote_text)))
            if cw and qw:
                overlap = len(cw & qw) / max(1, min(len(cw), len(qw)))
                if overlap < 0.12:
                    issues.append({
                        "type": "claim_low_lexical_overlap",
                        "slide": idx,
                        "overlap": round(overlap, 3),
                        "severity": "warning",
                        "message": "same-language claim has very low lexical overlap with its evidence quote",
                    })
    return {
        "checked_slides": checked,
        "issue_count": len(issues),
        "issues": issues,
        "note": "Evidence quotes stay verbatim; claims may be paraphrased/translated if numbers, direction and negation are preserved.",
    }


def edited_claim_slides(workorder: dict[str, Any]) -> list[dict[str, Any]]:
    """Return slide-like checks for explicit edit-mode claim rewrites.

    An edit workorder may carry ``edited_claims`` entries with the new claim
    text and the verbatim source evidence that justifies it. They are checked
    separately from the starting deck's untouched slides.
    """
    out: list[dict[str, Any]] = []
    for pos, item in enumerate(workorder.get("edited_claims") or [], start=1):
        if not isinstance(item, dict):
            continue
        try:
            slide_no = int(item.get("slide") or pos)
        except Exception:
            slide_no = pos
        out.append({
            "slide": slide_no,
            "id": item.get("id") or f"S{slide_no}",
            "role": item.get("role") or "edited_claim",
            "title": item.get("title") or "",
            "claim": item.get("claim") or "",
            "bullets": item.get("bullets") or [],
            "notes": item.get("notes") or "",
            "evidence": item.get("evidence") or [],
            "figure": None,
            "table": None,
            "evidence_optional": False,
        })
    return out


def verify_edited_claim_consistency(snapshot: dict[str, Any], workorder: dict[str, Any]) -> dict[str, Any]:
    """Confirm edited claims/bullets actually appear on the cited final slides."""
    claims = workorder.get("edited_claims") or []
    slides = (snapshot or {}).get("slides") or []
    issues: list[dict[str, Any]] = []
    checked = 0
    for item in claims:
        if not isinstance(item, dict):
            continue
        try:
            slide_no = int(item.get("slide") or 0)
        except Exception:
            slide_no = 0
        if slide_no < 1 or slide_no > len(slides):
            issues.append({"type": "edited_claim_slide_missing", "slide": slide_no, "severity": "error"})
            continue
        actual = slides[slide_no - 1]
        actual_text = str(actual.get("text") or "")
        actual_notes = str(actual.get("notes") or "")
        for field in ("claim", "bullets"):
            values = [item.get("claim")] if field == "claim" else (item.get("bullets") or [])
            for value in values:
                if not value:
                    continue
                checked += 1
                if not _norm_contains(actual_text, str(value)):
                    issues.append({
                        "type": f"edited_{field}_missing",
                        "slide": slide_no,
                        "field": field,
                        "expected_excerpt": truncate_text(str(value), 110)[0],
                        "severity": "error",
                    })
        if item.get("notes"):
            checked += 1
            if not _norm_contains(actual_notes, str(item.get("notes"))):
                issues.append({
                    "type": "edited_notes_missing",
                    "slide": slide_no,
                    "field": "notes",
                    "severity": "warning",
                })
    return {"checked": checked, "issue_count": len(issues), "issues": issues, "passed": not any(i.get("severity") == "error" for i in issues)}


# ---------------------------------------------------------------------------
# Numeric audit
# ---------------------------------------------------------------------------

def _metadata_allowed(spec: dict[str, Any], source_index: dict[str, Any]) -> set[str]:
    allowed: set[str] = set()
    for key in ("title", "audience", "case_id", "footer"):
        allowed.update(numeric_tokens(str(spec.get(key) or "")))
    for d in source_index.get("documents", []):
        allowed.update(numeric_tokens(d.get("name", "")))
        allowed.update(numeric_tokens(d.get("title_candidate", "")))
    # Page numbers are added per slide below; do not blanket-allow 1..40.
    if spec.get("slide_count"):
        allowed.update(numeric_tokens(str(spec.get("slide_count"))))
    return allowed


def _slide_allowed_numbers(slide: dict[str, Any], spec: dict[str, Any], source_index: dict[str, Any]) -> set[str]:
    """Numbers allowed on one slide: its evidence, locators and metadata only.

    A number that exists only on another page/source is not allowed here.
    """
    allowed = _metadata_allowed(spec, source_index)
    # A slide may mention its own page number / id, but not arbitrary small integers.
    for key in ("slide", "index", "id", "slide_number", "label"):
        allowed.update(numeric_tokens(str(slide.get(key) or "")))
    for ev in slide.get("evidence") or []:
        if isinstance(ev, dict):
            allowed.update(numeric_tokens(ev.get("quote", "")))
            allowed.update(numeric_tokens(ev.get("locator", "")))
    fig = slide.get("figure")
    if isinstance(fig, dict):
        allowed.update(numeric_tokens(str(fig.get("locator") or "")))
        allowed.update(numeric_tokens(str(fig.get("caption") or "")))
    table = slide.get("table")
    if isinstance(table, dict):
        allowed.update(numeric_tokens(str(table.get("locator") or "")))
        allowed.update(numeric_tokens(str(table.get("caption") or "")))
    chart = slide.get("chart")
    if isinstance(chart, dict):
        allowed.update(numeric_tokens(str(chart.get("locator") or "")))
        allowed.update(numeric_tokens(str(chart.get("caption") or "")))
    return allowed


def _canonical_numeric(tok: str) -> str:
    t = str(tok or "").replace("％", "%").replace("−", "-").replace(",", "").replace("，", "").strip()
    if t.startswith("(") and t.endswith(")"):
        t = "-" + t[1:-1]
    return t.lstrip("~≈约")


def _numeric_keys(text: str) -> set[str]:
    return {_canonical_numeric(t) for t in numeric_tokens(text)}


def _audit_tables(slide: dict[str, Any], idx: int, source_index: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    table = slide.get("table")
    if not isinstance(table, dict) or not table.get("rows"):
        return 0, []
    rows = table.get("rows") or []
    source_tables = source_index.get("tables") or []
    matched = []
    tid = str(table.get("table_id") or table.get("id") or "")
    if tid:
        matched = [t for t in source_tables if str(t.get("id")) == tid or str(t.get("table_id")) == tid]
    if not matched and table.get("source_id"):
        matched = [t for t in source_tables if t.get("source_id") == table.get("source_id")]
    if not matched:
        matched = source_tables
    source_cells: set[str] = set()
    source_text_parts: list[str] = []
    for t in matched:
        for r in t.get("rows") or []:
            for cell in r:
                s = normalize_match(str(cell))
                if s:
                    source_cells.add(s)
                    source_text_parts.append(s)
    chunks = [normalize_match(str(c.get("text") or "")) for c in source_index.get("chunks", [])]
    source_blob = " ".join(source_text_parts + chunks)
    issues: list[dict[str, Any]] = []
    checked = 0
    for ri, row in enumerate(rows, start=1):
        for ci, cell in enumerate(row, start=1):
            val = normalize_match(str(cell))
            if not val:
                continue
            checked += 1
            exact = val in source_cells
            contained = val in source_blob
            if not exact and not contained:
                issues.append({
                    "type": "table_cell_not_in_source",
                    "slide": idx,
                    "row": ri,
                    "col": ci,
                    "cell_excerpt": truncate_text(str(cell), 80)[0],
                    "severity": "error",
                })
            elif not exact and any(ch.isdigit() for ch in str(cell)):
                # Numbers in table cells must appear in a real source table cell,
                # not merely as a substring of prose.
                cell_nums = _numeric_keys(str(cell))
                source_num_cells = [c for c in source_cells if cell_nums.issubset(_numeric_keys(c))]
                if cell_nums and not source_num_cells:
                    issues.append({
                        "type": "table_numeric_cell_not_in_source_table",
                        "slide": idx,
                        "row": ri,
                        "col": ci,
                        "cell_excerpt": truncate_text(str(cell), 80)[0],
                        "severity": "error",
                    })
    return checked, issues


def _audit_charts(slide: dict[str, Any], idx: int, source_index: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    """Audit chart values against the real source table that produced them."""
    chart = slide.get("chart")
    if not isinstance(chart, dict) or not chart.get("series"):
        return 0, []
    source_tables = source_index.get("tables") or []
    tid = str(chart.get("table_id") or chart.get("source_id") or "")
    matched = [t for t in source_tables if str(t.get("id")) == tid or str(t.get("table_id")) == tid or t.get("source_id") == chart.get("source_id")]
    if not matched:
        matched = source_tables
    source_cells: set[str] = set()
    for t in matched:
        for r in t.get("rows") or []:
            for cell in r:
                cell_s = normalize_match(str(cell))
                if cell_s:
                    source_cells.add(cell_s)
    source_numeric = set()
    for cell in source_cells:
        source_numeric.update(_numeric_keys(cell))
    issues: list[dict[str, Any]] = []
    checked = 0
    for si, series in enumerate(chart.get("series") or [], start=1):
        if not isinstance(series, dict):
            continue
        raw_values = series.get("values_raw") if isinstance(series.get("values_raw"), list) else []
        values = series.get("values") if isinstance(series.get("values"), list) else []
        for vi, value in enumerate(values, start=1):
            checked += 1
            raw = str(raw_values[vi - 1]) if vi - 1 < len(raw_values) else str(value)
            raw_norm = normalize_match(raw)
            nums = _numeric_keys(raw)
            found = raw_norm in source_cells or (bool(nums) and nums.issubset(source_numeric))
            if not found:
                issues.append({
                    "type": "chart_value_not_in_source_table",
                    "slide": idx,
                    "series": si,
                    "index": vi,
                    "value": raw[:80],
                    "severity": "error",
                })
    return checked, issues


# Kept for backward compatibility with callers that imported the old helper.
def _allowed_numbers(source_index: dict[str, Any], workorder: dict[str, Any], spec: dict[str, Any]) -> set[str]:
    allowed = _metadata_allowed(spec, source_index)
    for s in workorder.get("slides") or []:
        allowed.update(_slide_allowed_numbers(s, spec, source_index))
    return allowed


def numeric_audit(workorder: dict[str, Any], source_index: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    checked = 0
    table_checked = 0
    chart_checked = 0
    for pos, s in enumerate(workorder.get("slides") or [], start=1):
        idx = int(s.get("slide") or pos)
        if s.get("role") == "sources":
            # Source-list bullets are extraction metadata (file counts, page counts,
            # identifiers), not scientific claims; the deck still exposes them.
            continue
        allowed = _slide_allowed_numbers(s, spec, source_index)
        allowed_numeric_keys = {_canonical_numeric(t) for t in allowed}
        content_fields: list[tuple[str, str]] = [
            ("title", str(s.get("title") or "")),
            ("claim", str(s.get("claim") or "")),
        ]
        for bi, b in enumerate(s.get("bullets") or [], start=1):
            content_fields.append((f"bullet_{bi}", str(b)))
        for key, text in content_fields:
            for tok in numeric_tokens(text):
                checked += 1
                if tok not in allowed and _canonical_numeric(tok) not in allowed_numeric_keys:
                    issues.append({
                        "type": "numeric_token_not_in_source",
                        "slide": idx,
                        "field": key,
                        "token": tok,
                        "context": truncate_text(text, 130)[0],
                        "severity": "error",
                    })
        notes = str(s.get("notes") or "")
        notes_allowed = set(allowed)
        notes_allowed_keys = {_canonical_numeric(t) for t in notes_allowed}
        for tok in numeric_tokens(notes):
            checked += 1
            if tok not in notes_allowed and _canonical_numeric(tok) not in notes_allowed_keys:
                issues.append({
                    "type": "numeric_token_not_in_source_notes",
                    "slide": idx,
                    "field": "notes",
                    "token": tok,
                    "context": truncate_text(notes, 130)[0],
                    "severity": "warning",
                })
        t_checked, t_issues = _audit_tables(s, idx, source_index)
        table_checked += t_checked
        c_checked, c_issues = _audit_charts(s, idx, source_index)
        chart_checked += c_checked
        issues.extend(t_issues)
        issues.extend(c_issues)
    return {
        "checked_tokens": checked,
        "table_cells_checked": table_checked,
        "chart_values_checked": chart_checked,
        "issue_count": len(issues),
        "issues": issues,
        "allowed_token_count": sum(len(_slide_allowed_numbers(s, spec, source_index)) for s in workorder.get("slides") or []),
        "scope": "per_slide_evidence_plus_table_cells_and_chart_values",
    }


# ---------------------------------------------------------------------------
# Actual deck vs plan consistency and edit-mode evidence snapshot mapping
# ---------------------------------------------------------------------------

def _norm_contains(haystack: str, needle: str) -> bool:
    h, n = normalize_match(haystack), normalize_match(needle)
    return bool(n) and n in h


def verify_deck_consistency(snapshot: dict[str, Any], workorder: dict[str, Any]) -> dict[str, Any]:
    """Confirm the built PPTX actually contains the planned titles/claims/bullets/notes."""
    slides = (snapshot or {}).get("slides") or []
    plans = workorder.get("slides") or []
    issues: list[dict[str, Any]] = []
    if not plans:
        return {"checked": 0, "issues": [], "passed": True, "note": "edit mode or empty slide plan; snapshot diff covers changes"}
    if len(slides) != len(plans):
        issues.append({
            "type": "deck_slide_count_mismatch",
            "planned": len(plans),
            "actual": len(slides),
            "severity": "error",
        })
    checked = 0
    for i, plan in enumerate(plans):
        if i >= len(slides):
            issues.append({"type": "deck_slide_missing", "slide": i + 1, "severity": "error"})
            continue
        actual = slides[i]
        actual_text = str(actual.get("text") or "")
        actual_notes = str(actual.get("notes") or "")
        for field, value in [("title", plan.get("title")), ("claim", plan.get("claim"))]:
            if value:
                checked += 1
                if not _norm_contains(actual_text, str(value)):
                    issues.append({
                        "type": f"deck_{field}_missing",
                        "slide": i + 1,
                        "field": field,
                        "expected_excerpt": truncate_text(str(value), 110)[0],
                        "severity": "error",
                    })
        for bi, b in enumerate(plan.get("bullets") or [], start=1):
            if b:
                checked += 1
                if not _norm_contains(actual_text, str(b)):
                    issues.append({
                        "type": "deck_bullet_missing",
                        "slide": i + 1,
                        "field": f"bullet_{bi}",
                        "expected_excerpt": truncate_text(str(b), 110)[0],
                        "severity": "error",
                    })
        if plan.get("notes"):
            checked += 1
            if not _norm_contains(actual_notes, str(plan.get("notes"))):
                issues.append({
                    "type": "deck_notes_missing",
                    "slide": i + 1,
                    "field": "notes",
                    "severity": "warning",
                })
    return {
        "checked": checked,
        "issue_count": len(issues),
        "issues": issues,
        "passed": not any(i.get("severity") == "error" for i in issues),
    }


def _match_sentence_to_chunk(sentence: str, chunks: list[dict[str, Any]]) -> dict[str, Any] | None:
    q = normalize_match(sentence)
    if len(q) < 12:
        return None
    for c in chunks:
        if q in normalize_match(c.get("text", "")):
            return c
    return None


def build_edit_content_map(snapshot: dict[str, Any], source_index: dict[str, Any], workorder: dict[str, Any]) -> dict[str, Any]:
    """Map final edited-deck text back to source chunks where exact matches exist.

    A starting deck may contain unauthored text; unmatched lines are reported as
    inherited/unverified rather than silently treated as sourced.
    """
    from common import sentence_split

    chunks = source_index.get("chunks", [])
    slides_out: list[dict[str, Any]] = []
    total_items = 0
    verified_items = 0
    unmatched_total = 0
    for idx, slide in enumerate((snapshot or {}).get("slides") or [], start=1):
        title = normalize_ws(slide.get("title") or "")
        lines = [normalize_ws(x) for x in str(slide.get("text") or "").splitlines() if normalize_ws(x)]
        candidates: list[str] = []
        for line in lines:
            if title and normalize_match(line) == normalize_match(title):
                continue
            if re.match(r"^(evidence|sources?|来源|证据)\s*[:：]", line, re.I):
                continue
            if re.fullmatch(r"\d+\s*/\s*\d+", line):
                continue
            if len(normalize_match(line)) < 12:
                continue
            candidates.append(line)
        ev_list: list[dict[str, Any]] = []
        unmatched: list[str] = []
        for line in candidates:
            parts = sentence_split(line) or [line]
            for part in parts:
                part = normalize_ws(part)
                if len(normalize_match(part)) < 12:
                    continue
                c = _match_sentence_to_chunk(part, chunks)
                if c:
                    total_items += 1
                    verified_items += 1
                    ev_list.append({
                        "source_id": c.get("source_id"),
                        "locator": c.get("locator"),
                        "quote": part,
                        "role": "edit_snapshot_match",
                        "verified": True,
                        "verification_method": "exact_normalized_snapshot",
                        "matched_source_id": c.get("source_id"),
                        "matched_locator": c.get("locator"),
                        "locator_corrected": False,
                    })
                else:
                    unmatched.append(part)
                    unmatched_total += 1
        slides_out.append({
            "slide": idx,
            "id": f"S{idx}",
            "role": "edited",
            "title": title,
            "claim": candidates[0] if candidates else "",
            "evidence": ev_list,
            "figure": None,
            "evidence_optional": True,
            "verified_count": len(ev_list),
            "unverified_count": 0,
            "evidence_status": "verified" if candidates and not unmatched else ("partial" if ev_list else "inherited_unverified"),
            "unmatched_text": unmatched[:6],
        })
    map_doc = {
        "schema_version": "content-map/v1",
        "case_id": workorder.get("case_id"),
        "mode": "edit",
        "note": "Evidence is matched from the final deck snapshot against source_index; starting-deck text not present in sources is flagged as unmatched.",
        "slides": slides_out,
        "summary": {
            "slides": len(slides_out),
            "evidence_items": total_items,
            "verified_items": verified_items,
            "unverified_items": 0,
            "unmatched_text_lines": unmatched_total,
            "issues": 0,
        },
    }
    eligible = [s for s in slides_out if s.get("slide", 0) > 1 and (s.get("claim") or s.get("unmatched_text"))]
    all_verified = all(bool(s.get("evidence")) for s in eligible) if eligible else True
    verification = {
        "evidence_items": total_items,
        "verified_items": verified_items,
        "unverified_items": 0,
        "all_content_slides_verified": all_verified,
        "edit_unmatched_text_lines": unmatched_total,
        "issues": [],
        "mode": "edit_snapshot_mapping",
    }
    return map_doc, verification


# ---------------------------------------------------------------------------
# Structural checks
# ---------------------------------------------------------------------------

def _shape_text(sh: Any) -> str:
    try:
        if sh.has_text_frame:
            return sh.text_frame.text or ""
        if getattr(sh, "has_table", False) and sh.has_table:
            return "\n".join("\t".join(c.text for c in row.cells) for row in sh.table.rows)
    except Exception:
        pass
    return ""


def _iter_shapes(shapes: Any):
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    for sh in shapes:
        yield sh
        if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
            try:
                yield from _iter_shapes(sh.shapes)
            except Exception:
                pass


def _estimate_height_pt(paragraphs: list[str], width_pt: float, font_pt: float) -> float:
    import math

    from common import cjk_ratio

    total = 0.0
    for text in paragraphs:
        if not text:
            continue
        cjk = cjk_ratio(text)
        avg_w = font_pt * (0.50 + 0.50 * cjk)
        cpl = max(4, int(max(10.0, width_pt * 0.92) / avg_w))
        lines = max(1, math.ceil(len(text) / cpl))
        total += lines * font_pt * 1.22 + 4.0
    return total * 1.08


def _effective_font_size(sh: Any, is_title: bool = False) -> float:
    sizes: list[float] = []
    try:
        for p in sh.text_frame.paragraphs:
            try:
                if p.font.size is not None:
                    sizes.append(float(p.font.size.pt))
            except Exception:
                pass
            for r in p.runs:
                try:
                    if r.font.size is not None:
                        sizes.append(float(r.font.size.pt))
                except Exception:
                    pass
    except Exception:
        pass
    return max(sizes) if sizes else (30.0 if is_title else 16.0)


def structural_checks(pptx_path: str | os.PathLike[str], spec: dict[str, Any], build_info: dict[str, Any], workorder: dict[str, Any]) -> dict[str, Any]:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    prs = Presentation(str(pptx_path))
    sw, sh = int(prs.slide_width), int(prs.slide_height)
    issues: list[dict[str, Any]] = []
    slide_reports: list[dict[str, Any]] = []
    slides = list(prs.slides)
    n = len(slides)
    target = spec.get("slide_count")
    exact = bool(spec.get("slide_count_exact"))
    if spec.get("mode") in {"generate", "edit"} and exact and target and n != int(target):
        issues.append({"type": "slide_count_mismatch", "expected": int(target), "actual": n, "severity": "error"})
    if spec.get("min_slides") and n < int(spec["min_slides"]):
        issues.append({"type": "slide_count_below_min", "min": spec["min_slides"], "actual": n, "severity": "error"})
    if spec.get("max_slides") and n > int(spec["max_slides"]):
        issues.append({"type": "slide_count_above_max", "max": spec["max_slides"], "actual": n, "severity": "error"})

    for idx, slide in enumerate(slides, start=1):
        sl_issues: list[str] = []
        title = ""
        try:
            if slide.shapes.title is not None:
                title = normalize_ws(slide.shapes.title.text)
        except Exception:
            pass
        if not title:
            for shape in slide.shapes:
                try:
                    if str(getattr(shape, "name", "") or "").strip().lower() in {"title", "slide title", "标题"} and getattr(shape, "has_text_frame", False):
                        cand = normalize_ws(shape.text or "")
                        if cand:
                            title = cand
                            break
                except Exception:
                    continue
        all_texts: list[str] = []
        overflow_shapes: list[dict[str, Any]] = []
        out_of_bounds: list[dict[str, Any]] = []
        stretched: list[dict[str, Any]] = []
        text_rects: list[dict[str, Any]] = []
        tiny_text: list[dict[str, Any]] = []
        tol = int(min(sw, sh) * 0.01)
        for s in _iter_shapes(slide.shapes):
            text = _shape_text(s)
            if text.strip():
                all_texts.append(text.strip())
            left, top, width, height = int(s.left or 0), int(s.top or 0), int(s.width or 0), int(s.height or 0)
            if left < -tol or top < -tol or left + width > sw + tol or top + height > sh + tol:
                out_of_bounds.append({"name": getattr(s, "name", ""), "rect": [left, top, width, height]})
            if s.has_text_frame and text.strip() and width > 0 and height > 0:
                text_rects.append({"name": getattr(s, "name", ""), "rect": [left, top, width, height], "text": text.strip()[:80]})
                if width > int(sw * 0.12) and height > int(sh * 0.055):
                    is_title = False
                    try:
                        is_title = s == slide.shapes.title or (getattr(s, "is_placeholder", False) and str(s.placeholder_format.type).startswith("PP_PLACEHOLDER_TYPE.TITLE"))
                    except Exception:
                        pass
                    font_pt = _effective_font_size(s, is_title=is_title)
                    if font_pt < 8.0 and not is_title:
                        tiny_text.append({"name": getattr(s, "name", ""), "font_pt": round(font_pt, 1)})
                    paragraphs = [p.text for p in s.text_frame.paragraphs if p.text.strip()]
                    req = _estimate_height_pt(paragraphs, width / 12700.0, font_pt)
                    avail = height / 12700.0
                    if req > avail * 1.18 + 4.0:
                        overflow_shapes.append({"name": getattr(s, "name", ""), "required_pt": round(req, 1), "available_pt": round(avail, 1), "font_pt": font_pt})
            if s.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    iw, ih = s.image.size
                    if iw and ih and width and height:
                        src_ratio = iw / float(ih)
                        dst_ratio = width / float(height)
                        if abs(src_ratio - dst_ratio) / max(src_ratio, 1e-6) > 0.04:
                            stretched.append({"name": getattr(s, "name", ""), "source_ratio": round(src_ratio, 4), "display_ratio": round(dst_ratio, 4)})
                except Exception:
                    pass
        joined = "\n".join(all_texts)
        if not title:
            sl_issues.append("missing_title")
        if re.search(r"(click to add|单击此处添加|lorem ipsum|\bTODO\b|\bTBD\b|placeholder text)", joined, re.I):
            sl_issues.append("unresolved_placeholder_text")
        if out_of_bounds:
            sl_issues.append("shape_out_of_slide_bounds")
            issues.append({"type": "shape_out_of_slide_bounds", "slide": idx, "shapes": out_of_bounds[:5], "severity": "warning"})
        if overflow_shapes:
            sl_issues.append("possible_text_overflow")
            issues.append({"type": "possible_text_overflow", "slide": idx, "shapes": overflow_shapes[:5], "severity": "warning"})
        if stretched:
            sl_issues.append("image_aspect_distorted")
            issues.append({"type": "image_aspect_distorted", "slide": idx, "images": stretched[:3], "severity": "warning"})
        overlaps: list[dict[str, Any]] = []
        for i, a in enumerate(text_rects):
            ax, ay, aw, ah = a["rect"]
            area_a = max(1, aw * ah)
            for b in text_rects[i + 1:]:
                bx, by, bw, bh = b["rect"]
                ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
                iy = max(0, min(ay + ah, by + bh) - max(ay, by))
                if not ix or not iy:
                    continue
                area_b = max(1, bw * bh)
                ratio = (ix * iy) / float(min(area_a, area_b))
                if ratio > 0.22:
                    overlaps.append({"a": a["name"], "b": b["name"], "overlap_ratio": round(ratio, 3)})
        if overlaps:
            sl_issues.append("text_box_overlap")
            issues.append({"type": "text_box_overlap", "slide": idx, "pairs": overlaps[:4], "severity": "warning"})
        if tiny_text:
            sl_issues.append("tiny_unreadable_text")
            issues.append({"type": "tiny_unreadable_text", "slide": idx, "shapes": tiny_text[:4], "severity": "warning"})
        notes = ""
        try:
            if slide.has_notes_slide:
                notes = normalize_ws(slide.notes_slide.notes_text_frame.text or "")
        except Exception:
            pass
        if not notes:
            sl_issues.append("missing_speaker_notes")
            issues.append({"type": "missing_speaker_notes", "slide": idx, "severity": "warning"})
        if len(joined) > 2200:
            sl_issues.append("excessive_text_density")
            issues.append({"type": "excessive_text_density", "slide": idx, "chars": len(joined), "severity": "warning"})
        slide_reports.append({
            "slide": idx,
            "title": title,
            "char_count": len(joined),
            "notes_chars": len(notes),
            "shape_count": len(list(_iter_shapes(slide.shapes))),
            "issues": sl_issues,
        })

    template_ok = build_info.get("template_master_unchanged")
    if template_ok is False:
        issues.append({"type": "template_master_or_layout_changed", "detail": build_info.get("template_integrity"), "severity": "error"})
    return {
        "slide_count": n,
        "slide_count_target": target,
        "slide_count_exact": exact,
        "slides": slide_reports,
        "template_master_unchanged": template_ok,
        "template_integrity": build_info.get("template_integrity"),
        "issue_count": len(issues),
        "issues": issues,
        "passed": len([i for i in issues if i.get("severity") == "error"]) == 0,
    }


# ---------------------------------------------------------------------------
# Render / export
# ---------------------------------------------------------------------------

def _find_renderer(work_dir: Path | None = None) -> tuple[str | None, str | None]:
    explicit = os.environ.get("OFFICE_RENDERER_BIN")
    if explicit and (Path(explicit).exists() or shutil.which(explicit)):
        return explicit, "env:OFFICE_RENDERER_BIN"
    if work_dir:
        try:
            info = read_json(Path(work_dir) / "resources_detected.json") or {}
            for cand in info.get("renderer_candidates") or []:
                c = str(cand)
                if Path(c).exists():
                    return c, "environment/resources.yaml"
                w = shutil.which(c)
                if w:
                    return w, "environment/resources.yaml"
        except Exception:
            pass
    for name in ("soffice", "libreoffice", "office-renderer", "office_renderer", "office-render", "office_render", "office-renderer-cli", "pptx-renderer", "onlyoffice", "unoconv"):
        p = shutil.which(name)
        if p:
            return p, f"PATH:{name}"
    candidates = [
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        "/usr/bin/soffice",
        "/usr/bin/libreoffice",
        "/opt/libreoffice/program/soffice",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    ]
    for c in candidates:
        if Path(c).exists():
            return c, "known_path"
    return None, None


def _copy_pdf(src: Path, out_dir: Path, preferred_name: str | None = None) -> Path | None:
    if not src.exists():
        return None
    target = out_dir / (preferred_name or src.name)
    if src.resolve() != target.resolve():
        shutil.copyfile(src, target)
    return target


def _pdf_page_count(pdf_path: Path) -> tuple[int | None, str]:
    if _has_module("pypdf"):
        try:
            from pypdf import PdfReader  # type: ignore

            return len(PdfReader(str(pdf_path)).pages), "pypdf"
        except Exception as exc:
            return None, f"pypdf_failed:{exc}"
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(pdf_path))
        n = doc.page_count
        doc.close()
        return n, "pymupdf"
    except Exception as exc:
        return None, f"unavailable:{exc}"


def _pdf_to_png(pdf_path: Path, out_dir: Path, work_dir: Path, target_pages: int | None) -> tuple[list[str], str, list[str]]:
    errors: list[str] = []
    preview_dir = ensure_dir(out_dir / "previews")
    # Prefer PyMuPDF if present.
    if _has_module("fitz"):
        try:
            import fitz  # type: ignore

            doc = fitz.open(str(pdf_path))
            files: list[str] = []
            for i, page in enumerate(doc, start=1):
                pix = page.get_pixmap(matrix=fitz.Matrix(1.6, 1.6), alpha=False)
                p1 = preview_dir / f"slide_{i:02d}.png"
                pix.save(str(p1))
                p2 = out_dir / f"preview-{i:02d}.png"
                shutil.copyfile(p1, p2)
                files.append(str(p2))
            doc.close()
            return files, "pymupdf_pdf_pages", errors
        except Exception as exc:
            errors.append(f"fitz_png_failed:{exc}")
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        tmp_prefix = ensure_dir(work_dir / "render" / "pages") / "slide"
        for old in (ensure_dir(work_dir / "render" / "pages")).glob("slide-*.png"):
            try:
                old.unlink()
            except OSError:
                pass
        code, out, err = _run([pdftoppm, "-png", "-r", "120", str(pdf_path), str(tmp_prefix)], timeout=180)
        imgs = sorted((ensure_dir(work_dir / "render" / "pages")).glob("slide-*.png"), key=lambda p: int(re.search(r"(\d+)$", p.stem).group(1)) if re.search(r"(\d+)$", p.stem) else 0)
        if code == 0 and imgs:
            files = []
            for i, img in enumerate(imgs, start=1):
                p1 = preview_dir / f"slide_{i:02d}.png"
                shutil.copyfile(img, p1)
                p2 = out_dir / f"preview-{i:02d}.png"
                shutil.copyfile(p1, p2)
                files.append(str(p2))
            return files, "pdftoppm_pdf_pages", errors
        errors.append(f"pdftoppm_failed:{err[:200]}")
    return [], "none", errors + ["pdf_to_png_unavailable"]


def _pillow_font(size: int, bold: bool = False):
    from PIL import ImageFont  # type: ignore

    candidates = []
    if bold:
        candidates += [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
    candidates += [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"]
    for c in candidates:
        try:
            if Path(c).exists():
                return ImageFont.truetype(c, max(8, size))
        except Exception:
            continue
    return ImageFont.load_default()


def _wrap_text(draw: Any, text: str, font: Any, max_width: int) -> list[str]:
    lines: list[str] = []
    for para in (text or "").splitlines():
        if not para.strip():
            lines.append("")
            continue
        current = ""
        tokens = re.findall(r"[\u4e00-\u9fff]|[^\s\u4e00-\u9fff]+|\s+", para)
        for tok in tokens:
            trial = current + tok
            try:
                w = draw.textlength(trial, font=font)
            except Exception:
                w = len(trial) * max(6, getattr(font, "size", 12))
            if current and w > max_width:
                lines.append(current.rstrip())
                current = tok.lstrip()
            else:
                current = trial
        if current.strip():
            lines.append(current.rstrip())
    return lines


def _proxy_previews(pptx_path: str | os.PathLike[str], out_dir: Path, preferred_pdf_name: str | None = None) -> tuple[list[str], str, list[str], str | None]:
    if not _has_module("PIL") or not _has_module("pptx"):
        return [], "none", ["pillow_or_pptx_unavailable_for_proxy"], None
    try:
        from PIL import Image, ImageDraw  # type: ignore
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        prs = Presentation(str(pptx_path))
        sw, sh = int(prs.slide_width), int(prs.slide_height)
        target_w = 1280
        scale = target_w / float(sw)
        target_h = max(1, int(round(sh * scale)))
        preview_dir = ensure_dir(out_dir / "previews")
        files: list[str] = []
        for idx, slide in enumerate(prs.slides, start=1):
            img = Image.new("RGB", (target_w, target_h), (255, 255, 255))
            draw = ImageDraw.Draw(img)
            for s in _iter_shapes(slide.shapes):
                left, top = int((s.left or 0) * scale), int((s.top or 0) * scale)
                width, height = int((s.width or 0) * scale), int((s.height or 0) * scale)
                if width <= 0 or height <= 0:
                    continue
                if s.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    try:
                        from PIL import Image as PILImage  # type: ignore

                        pic = PILImage.open(io.BytesIO(s.image.blob)).convert("RGB")
                        pic.thumbnail((max(1, width), max(1, height)))
                        xx = left + (width - pic.width) // 2
                        yy = top + (height - pic.height) // 2
                        img.paste(pic, (xx, yy))
                    except Exception:
                        draw.rectangle([left, top, left + width, top + height], outline=(180, 180, 180))
                    continue
                if getattr(s, "has_table", False) and s.has_table:
                    rows = len(s.table.rows)
                    cols = len(s.table.columns)
                    cell_h = max(1, height // max(1, rows))
                    cell_w = max(1, width // max(1, cols))
                    for r in range(rows):
                        for c in range(cols):
                            try:
                                txt = s.table.cell(r, c).text
                            except Exception:
                                txt = ""
                            x0, y0 = left + c * cell_w, top + r * cell_h
                            draw.rectangle([x0, y0, x0 + cell_w, y0 + cell_h], outline=(190, 195, 202))
                            fscale = max(8, int(11 * scale * 12700 / 12700))
                            font = _pillow_font(fscale, bold=(r == 0))
                            draw.text((x0 + 3, y0 + 2), truncate_text(txt, 30)[0], fill=(35, 35, 35), font=font)
                    continue
                if not s.has_text_frame or not (s.text or "").strip():
                    continue
                size_pt = _effective_font_size(s, is_title=(idx == 1 and top < target_h * 0.35))
                px_size = max(8, int(round(size_pt * scale * 12700)))
                font = _pillow_font(px_size, bold=(size_pt >= 20))
                text = s.text_frame.text or ""
                lines = _wrap_text(draw, text, font, max(8, width - 6))
                y = top
                for line in lines:
                    if y > top + height:
                        break
                    draw.text((left + 3, y), line, fill=(31, 41, 55), font=font)
                    y += int(px_size * 1.25)
            # Honest watermark so proxy previews cannot be mistaken for Office renders.
            try:
                wm_font = _pillow_font(14, bold=True)
                wm = "LAYOUT PROXY — NOT OFFICE RENDER"
                tw = draw.textlength(wm, font=wm_font)
                draw.rectangle([target_w - tw - 20, target_h - 30, target_w, target_h], fill=(255, 245, 235))
                draw.text((target_w - tw - 10, target_h - 26), wm, fill=(170, 60, 30), font=wm_font)
            except Exception:
                pass
            p1 = preview_dir / f"slide_{idx:02d}.png"
            img.save(p1)
            p2 = out_dir / f"preview-{idx:02d}.png"
            shutil.copyfile(p1, p2)
            files.append(str(p2))
        proxy_pdf: str | None = None
        if files:
            try:
                from PIL import Image  # type: ignore
                imgs = [Image.open(fp).convert("RGB") for fp in files]
                proxy_pdf = str(out_dir / (preferred_pdf_name or "layout_proxy.pdf"))
                imgs[0].save(proxy_pdf, "PDF", save_all=True, append_images=imgs[1:], resolution=96.0)
                # The pages carry the explicit LAYOUT PROXY watermark; this is
                # an honest preview export, not an Office render.
            except Exception:
                proxy_pdf = None
        return files, ("layout_proxy_pdf" if proxy_pdf else "pillow_layout_proxy"), [], proxy_pdf
    except Exception as exc:
        return [], "none", [f"proxy_render_failed:{exc}"], None


def _page_sort_key(path: Path) -> tuple[int, str]:
    m = re.search(r"(\d+)", path.stem)
    return (int(m.group(1)) if m else 10**9, path.name.lower())


def _copy_rendered_images(out_dir: Path, images: list[Path], slide_count: int, preferred_pdf_name: str | None = None) -> tuple[list[str], str | None, int, list[str]]:
    """Copy real Office-rendered page images to previews and optionally assemble a PDF."""
    warnings: list[str] = []
    preview_dir = ensure_dir(out_dir / "previews")
    files: list[str] = []
    pil_images = []
    try:
        from PIL import Image  # type: ignore
    except Exception:
        Image = None  # type: ignore
    for i, src in enumerate(sorted(images, key=_page_sort_key), start=1):
        target = out_dir / f"preview-{i:02d}.png"
        copied = False
        if Image is not None:
            try:
                img = Image.open(src).convert("RGB")
                img.save(target)
                pil_images.append(img.copy())
                copied = True
            except Exception:
                copied = False
        if not copied:
            target = out_dir / f"preview-{i:02d}{src.suffix.lower() or '.png'}"
            shutil.copyfile(src, target)
        shutil.copyfile(target, preview_dir / f"slide_{i:02d}{target.suffix.lower()}")
        files.append(str(target))
    pdf_path = None
    if pil_images and len(pil_images) == len(files):
        try:
            pdf_path = str(out_dir / (preferred_pdf_name or "presentation.pdf"))
            pil_images[0].save(pdf_path, "PDF", save_all=True, append_images=pil_images[1:], resolution=120.0)
            warnings.append("pdf_assembled_from_real_office_rendered_images")
        except Exception as exc:
            warnings.append(f"pdf_assembly_failed:{exc}")
            pdf_path = None
    if len(images) != slide_count:
        warnings.append(f"rendered_image_count_mismatch:{len(images)}_vs_{slide_count}")
    return files, pdf_path, len(images), warnings


def _blank_preview_warnings(preview_files: list[str]) -> list[str]:
    warnings: list[str] = []
    try:
        from PIL import Image, ImageStat  # type: ignore
    except Exception:
        return warnings
    for i, fp in enumerate(preview_files, start=1):
        try:
            with Image.open(fp).convert("L") as im:
                stat = ImageStat.Stat(im)
                if stat.var[0] < 1.5:
                    warnings.append(f"blank_preview_page:{i}")
        except Exception:
            continue
    return warnings


def _pdf_quality_checks(pdf_path: Path, preview_files: list[str], slide_count: int) -> tuple[dict[str, Any], list[str]]:
    """Post-render checks using Poppler tools when available."""
    info: dict[str, Any] = {"pdfinfo": {}, "font_embedding": {}, "text_pages": None, "text_warnings": []}
    warnings: list[str] = []
    try:
        pdfinfo = shutil.which("pdfinfo")
        if pdfinfo:
            code, out, err = _run([pdfinfo, str(pdf_path)], timeout=45)
            if code == 0:
                parsed: dict[str, Any] = {}
                for line in out.splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        parsed[k.strip().lower().replace(" ", "_")] = v.strip()
                info["pdfinfo"] = parsed
                pages_raw = parsed.get("pages")
                if pages_raw and str(pages_raw).split()[0].isdigit() and int(str(pages_raw).split()[0]) != slide_count:
                    warnings.append(f"pdfinfo_page_count_mismatch:{pages_raw}_vs_{slide_count}")
    except Exception as exc:
        warnings.append(f"pdfinfo_check_failed:{exc}")
    try:
        pdffonts = shutil.which("pdffonts")
        if pdffonts:
            code, out, err = _run([pdffonts, str(pdf_path)], timeout=45)
            if code == 0:
                rows = [ln for ln in out.splitlines() if ln.strip()]
                # Header columns: name type encoding emb sub uni object ID
                missing: list[str] = []
                fonts: list[dict[str, Any]] = []
                for ln in rows[2:]:
                    parts = ln.split()
                    if len(parts) >= 5:
                        emb = parts[-5] if len(parts) >= 7 else parts[4]
                        fonts.append({"name": parts[0], "embedded": emb not in {"no", "No", "N"}})
                        if emb in {"no", "No", "N"}:
                            missing.append(parts[0])
                info["font_embedding"] = {"fonts": fonts[:30], "missing_embedded": missing[:20], "font_count": len(fonts)}
                if missing:
                    warnings.append("pdf_font_not_embedded:" + ",".join(missing[:8]))
                if not fonts:
                    warnings.append("pdf_font_table_empty_or_unparsed")
    except Exception as exc:
        warnings.append(f"pdffonts_check_failed:{exc}")
    try:
        pdftotext = shutil.which("pdftotext")
        if pdftotext:
            code, out, err = _run([pdftotext, "-layout", str(pdf_path), "-"], timeout=45)
            if code == 0:
                pages = [p for p in out.split("\f")]
                nonempty = sum(1 for p in pages if p.strip())
                info["text_pages"] = {"pages": len([p for p in pages if p.strip()]), "nonempty": nonempty, "chars": len(out)}
                if len(pages) > 1 and nonempty < min(slide_count, len(pages) - 1):
                    warnings.append(f"rendered_pdf_text_pages_missing:{nonempty}_vs_{slide_count}")
                if out.strip() == "" and preview_files:
                    warnings.append("rendered_pdf_has_no_extractable_text")
    except Exception as exc:
        warnings.append(f"pdftotext_check_failed:{exc}")
    return info, warnings


def _parse_render_manifest(out: str) -> dict[str, Any]:
    text = (out or "").strip()
    if not text:
        return {}
    candidates = [text]
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            candidates.append(line)
    for cand in reversed(candidates):
        try:
            import json as _json

            d = _json.loads(cand)
        except Exception:
            continue
        if isinstance(d, dict):
            def _find(keys: list[str]) -> Any:
                for k in keys:
                    if k in d:
                        return d[k]
                for v in d.values():
                    if isinstance(v, dict):
                        for k in keys:
                            if k in v:
                                return v[k]
                return None
            pages = _find(["page_count", "pages", "slide_count", "num_pages"])
            fonts = _find(["missing_fonts", "missing_font", "font_substitutions", "substituted_fonts", "missing_font_names"])
            return {
                "parsed": True,
                "keys": list(d.keys())[:20],
                "page_count": pages if isinstance(pages, (int, float, str)) or pages is None else None,
                "missing_fonts": fonts if isinstance(fonts, list) else ([fonts] if fonts else []),
            }
    return {}


def render_deck(pptx_path: str | os.PathLike[str], out_dir: str | os.PathLike[str], work_dir: str | os.PathLike[str], slide_count: int, preferred_pdf_name: str | None = None) -> dict[str, Any]:
    pptx_path = Path(pptx_path).resolve()
    out_dir = Path(out_dir)
    work_dir = Path(work_dir)
    render_dir = ensure_dir(work_dir / "render").resolve()
    render_budget = float(os.environ.get("PPT_RENDER_BUDGET_SEC", "300"))
    render_started = time.time()
    renderer, renderer_source = _find_renderer(work_dir)
    errors: list[str] = []
    warnings: list[str] = []
    pdf_path: Path | None = None
    used_renderer = None
    preview_kind = "none"
    preview_files: list[str] = []
    preview_method = "none"
    manifest_summary: dict[str, Any] = {}
    existing_render_files = {p.resolve() for p in render_dir.rglob("*") if p.is_file()}
    rendered_images: list[Path] = []
    attempt_log: list[dict[str, Any]] = []

    def _timeout(default: int = 240) -> int:
        remaining = render_budget - (time.time() - render_started)
        return max(8, min(default, int(remaining)))

    def _record_manifest(out: str) -> None:
        nonlocal manifest_summary
        parsed = _parse_render_manifest(out)
        if parsed:
            manifest_summary = parsed
            mf = parsed.get("missing_fonts") or []
            if mf:
                warnings.append("renderer_manifest_missing_fonts:" + ",".join(str(x) for x in mf[:8]))

    def _new_files(suffixes: tuple[str, ...], search_parent: bool = False) -> list[Path]:
        found: list[Path] = []
        for p in render_dir.rglob("*"):
            if p.is_file() and p.suffix.lower() in suffixes and p.resolve() not in existing_render_files:
                found.append(p)
        if search_parent:
            for p in pptx_path.parent.glob(pptx_path.stem + "*"):
                if p.is_file() and p.suffix.lower() in suffixes and p.resolve() not in existing_render_files:
                    found.append(p)
        return sorted(set(found), key=_page_sort_key)

    custom_cmd = os.environ.get("OFFICE_RENDERER_CMD")
    if custom_cmd:
        try:
            if os.name == "nt":
                # Windows paths use backslashes; posix shlex would eat them.
                parts = [p.strip('"') for p in shlex.split(custom_cmd, posix=False)]
            else:
                parts = shlex.split(custom_cmd)
            cmd = [p.format(input=str(pptx_path), outdir=str(render_dir), name=pptx_path.stem) for p in parts]
            if time.time() - render_started >= render_budget:
                errors.append("render_budget_exhausted")
                code, out, err = 999, "", "render budget exhausted"
            else:
                code, out, err = _run(cmd, timeout=_timeout(240))
                _record_manifest(out)
            attempt_log.append({"renderer": used_renderer or renderer, "mode": "custom_cmd", "exit": code, "error": (err or "")[:160]})
            if code != 0:
                errors.append(f"custom_renderer_failed:{err[:200]}")
            new_pdfs = _new_files((".pdf",), search_parent=True)
            if new_pdfs:
                pdf_path = _copy_pdf(max(new_pdfs, key=lambda p: p.stat().st_mtime), out_dir, preferred_pdf_name or (pptx_path.stem + ".pdf"))
                used_renderer = "OFFICE_RENDERER_CMD"
            else:
                rendered_images = _new_files((".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"))
                if rendered_images:
                    used_renderer = "OFFICE_RENDERER_CMD"
                    warnings.append("custom_renderer_returned_images_only")
        except Exception as exc:
            errors.append(f"custom_renderer_exception:{exc}")

    if pdf_path is None and not rendered_images and renderer:
        bname = Path(renderer).name.lower()
        attempts: list[list[str]] = []
        if "soffice" in bname or "libreoffice" in bname:
            attempts.append([renderer, "--headless", "--convert-to", "pdf", "--outdir", str(render_dir), str(pptx_path)])
        elif "unoconv" in bname:
            attempts.append([renderer, "-f", "pdf", "-o", str(render_dir), str(pptx_path)])
        elif "office-render" in bname or "office_render" in bname:
            attempts.append([renderer, "render", "--input", str(pptx_path), "--output-dir", str(render_dir)])
            attempts.append([renderer, "--input", str(pptx_path), "--output-dir", str(render_dir)])
            attempts.append([renderer, str(pptx_path), str(render_dir)])
        else:
            attempts.append([renderer, "--headless", "--convert-to", "pdf", "--outdir", str(render_dir), str(pptx_path)])
            attempts.append([renderer, str(pptx_path), "--output", str(render_dir)])
            attempts.append([renderer, "convert", str(pptx_path), "--outdir", str(render_dir)])
            attempts.append([renderer, "--input", str(pptx_path), "--output", str(render_dir)])
            attempts.append([renderer, "-i", str(pptx_path), "-o", str(render_dir)])
            attempts.append([renderer, "render", "--input", str(pptx_path), "--output-dir", str(render_dir)])
            attempts.append([renderer, str(pptx_path), str(render_dir)])
            attempts.append([renderer, str(pptx_path), str(render_dir / (pptx_path.stem + ".pdf"))])
        for cmd in attempts:
            if time.time() - render_started >= render_budget:
                errors.append("render_budget_exhausted")
                break
            code, out, err = _run(cmd, timeout=_timeout(240))
            _record_manifest(out)
            attempt_log.append({"renderer": Path(str(cmd[0])).name, "mode": "auto", "exit": code, "args": [str(x)[-80:] for x in cmd[1:4]], "error": (err or "")[:120]})
            if code != 0:
                errors.append(f"renderer_exit_{code}:{err[:200]}")
                continue
            new_pdfs = _new_files((".pdf",), search_parent=True)
            if new_pdfs:
                src = max(new_pdfs, key=lambda p: p.stat().st_mtime)
                pdf_path = _copy_pdf(src, out_dir, preferred_pdf_name or (pptx_path.stem + ".pdf"))
                used_renderer = renderer
                break
            rendered_images = _new_files((".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"))
            if rendered_images:
                used_renderer = renderer
                warnings.append("renderer_returned_images_only")
                break
            warnings.append("renderer_returned_zero_but_no_pdf_found")

    if pdf_path is None and rendered_images:
        preview_files, img_pdf, img_count, img_warnings = _copy_rendered_images(
            out_dir, rendered_images, slide_count, preferred_pdf_name or (pptx_path.stem + ".pdf")
        )
        warnings.extend(img_warnings)
        warnings.extend(_blank_preview_warnings(preview_files))
        status = "rendered" if img_count == slide_count else "rendered_with_warnings"
        return {
            "render_status": status,
            "renderer": used_renderer,
            "renderer_source": renderer_source,
            "pdf_path": img_pdf,
            "pdf_page_count": img_count,
            "page_count_method": "office_renderer_images",
            "preview_files": preview_files,
            "preview_kind": "office_render_images_pdf_assembled" if img_pdf else "office_render_images",
            "preview_method": "office_renderer_images",
            "renderer_manifest": manifest_summary,
            "renderer_attempts": attempt_log,
            "errors": errors,
            "warnings": warnings,
        }

    if pdf_path is not None and pdf_path.exists():
        page_count, count_method = _pdf_page_count(pdf_path)
        preview_files, preview_method, png_errors = _pdf_to_png(pdf_path, out_dir, work_dir, slide_count)
        errors.extend(png_errors)
        warnings.extend(_blank_preview_warnings(preview_files))
        if page_count is not None and page_count != slide_count:
            warnings.append(f"rendered_page_count_mismatch:{page_count}_vs_{slide_count}")
        pdf_quality, q_warnings = _pdf_quality_checks(pdf_path, preview_files, slide_count)
        warnings.extend(q_warnings)
        if preview_files:
            preview_kind = "office_pdf_render"
            status = "rendered" if (page_count in (None, slide_count) and len(preview_files) == slide_count) else "rendered_with_warnings"
        else:
            status = "pdf_rendered_preview_missing"
            preview_kind = "pdf_only"
        return {
            "render_status": status,
            "renderer": used_renderer,
            "renderer_source": renderer_source,
            "pdf_path": str(pdf_path),
            "pdf_page_count": page_count,
            "page_count_method": count_method,
            "preview_files": preview_files,
            "preview_kind": preview_kind,
            "preview_method": preview_method,
            "renderer_manifest": manifest_summary,
            "renderer_attempts": attempt_log,
            "pdf_quality": pdf_quality,
            "errors": errors,
            "warnings": warnings,
        }

    # No real Office render: produce an honest layout-proxy preview.
    if not renderer:
        warnings.append("office_renderer_not_found")
    preview_files, preview_kind, proxy_errors, proxy_pdf = _proxy_previews(pptx_path, out_dir, preferred_pdf_name)
    errors.extend(proxy_errors)
    if proxy_pdf:
        warnings.append("layout_proxy_pdf_not_office_render")
    return {
        "render_status": "proxy_only" if preview_files else "render_unavailable",
        "renderer": used_renderer,
        "renderer_source": renderer_source,
        "pdf_path": proxy_pdf,
        "pdf_page_count": len(preview_files) if proxy_pdf else None,
        "page_count_method": "layout_proxy_pdf_pages" if proxy_pdf else None,
        "preview_files": preview_files,
        "preview_kind": preview_kind,
        "preview_method": "pillow_layout_proxy" if preview_files else "none",
        "renderer_manifest": manifest_summary,
        "renderer_attempts": attempt_log,
        "errors": errors,
        "warnings": warnings,
    }
