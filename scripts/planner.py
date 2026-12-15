"""Deterministic extractive slide planning and conservative edit-op parsing.

The optional workorder generated here is a safe baseline: every claim and
bullet is a verbatim sentence from a real source chunk, and every number comes
from that sentence. An agent may replace it with a better authored workorder;
the builder/verifier still enforce the same evidence contract.
"""
from __future__ import annotations

import re
from typing import Any

from common import cjk_ratio, detect_language, normalize_match, normalize_ws, numeric_tokens, sentence_split, sha256_text, truncate_text, unique_preserve

ROLE_LABELS = {
    "en": {
        "title": "Title",
        "background": "Background & gap",
        "question": "Research question",
        "aim": "Objective & scope",
        "methods": "Approach & methods",
        "result": "Key finding",
        "evidence": "Evidence detail",
        "limitation": "Limitations & caveats",
        "conclusion": "Conclusion & take-home message",
        "sources": "Sources & evidence map",
    },
    "zh": {
        "title": "标题",
        "background": "研究背景与问题",
        "question": "研究问题",
        "aim": "研究目标与范围",
        "methods": "方法与设计",
        "result": "主要发现",
        "evidence": "证据细节",
        "limitation": "局限与注意事项",
        "conclusion": "结论与要点",
        "sources": "来源与证据索引",
    },
}

ROLE_CUES = {
    "background": r"background|however|remain|challenge|gap|problem|limited|unknown|little is known|背景|问题|挑战|不足|尚不清楚",
    "question": r"question|objective|aim|we ask|whether|研究问题|是否|目标",
    "aim": r"aim|objective|here we|we investigate|we examine|we test|purpose|this study|本研究|目的|探究",
    "methods": r"method|we used|we performed|we analyzed|participants|samples|dataset|model|measured|protocol|实验|方法|纳入|样本|数据",
    "result": r"result|show|found|increase|decrease|improve|reduce|significant|p\s*[<=>]|compared|association|correlation|表明|结果|提高|降低|显著|发现",
    "limitation": r"limitation|however|caveat|future|further work|not established|局限|不足|未来|有待",
    "conclusion": r"conclusion|conclude|suggest|imply|demonstrate|in summary|overall|结论|表明|提示|总之",
}

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "were", "was", "are", "have", "has", "had", "not",
    "but", "into", "using", "used", "our", "their", "its", "these", "those", "which", "than", "also", "can",
    "may", "more", "most", "such", "between", "among", "through", "after", "before", "during", "shown",
    "figure", "table", "results", "result", "study", "research", "paper", "we", "they", "it", "is", "of",
    "in", "to", "on", "by", "as", "at", "or", "an", "a", "be", "been", "being", "do", "does", "did",
    "我们的", "我们", "研究", "结果", "本文", "方法", "表明", "显示", "通过", "进行", "以及", "一个", "这", "该",
}


def _words(text: str) -> set[str]:
    toks = re.findall(r"[A-Za-z][A-Za-z0-9-]{3,}|[\u4e00-\u9fff]{2,}", (text or "").lower())
    out: set[str] = set()
    for t in toks:
        if t not in STOPWORDS and not t.isdigit():
            out.add(t)
    return out


def _excluded_sentence(s: str) -> bool:
    low = s.lower().strip()
    if len(low) < (12 if cjk_ratio(low) >= 0.25 else 20):
        return True
    if re.match(r"^(references?|bibliography|acknowledg(?:e)?ments?|funding|conflict of interest|author contributions|keywords?|highlights)\b", low):
        return True
    if re.match(r"^(fig(?:ure)?\.?|table)\s*\d+[a-z]?\b", low):
        return True
    if re.search(r"^(doi|https?://|www\.)", low):
        return True
    if re.search(r"(©|copyright|all rights reserved|corresponding author|e-?mail:)", low):
        return True
    if re.match(r"^\[\d+\]", low):
        return True
    return False


def _sentence_score(s: str, section: str, title: str = "") -> float:
    low = s.lower()
    score = 0.0
    if numeric_tokens(s):
        score += 4.0
    if re.search(r"\d+(?:\.\d+)?\s*[%％]", s):
        score += 1.0
    if re.search(ROLE_CUES["result"], low, re.I):
        score += 2.0
    if re.search(ROLE_CUES["conclusion"], low, re.I):
        score += 1.5
    if re.search(r"we\s+(?:show|find|found|report|demonstrate|observe)|our\s+(?:results|findings|data)|this\s+study|本研究|本文", low, re.I):
        score += 1.5
    if len(s) >= 55:
        score += 1.0
    if section and re.search(r"result|discussion|conclusion|结果|讨论|结论", section, re.I):
        score += 1.5
    if title and len(_words(s) & _words(title)) >= 2:
        score += 2.0
    if re.search(r"^(background|introduction|methods?|materials)", low):
        score -= 1.0
    return score


def _candidates(source_index: dict[str, Any], spec: dict[str, Any]) -> list[dict[str, Any]]:
    title = spec.get("title") or ""
    out: list[dict[str, Any]] = []
    for ci, chunk in enumerate(source_index.get("chunks", [])):
        text = chunk.get("text", "")
        section = chunk.get("section", "")
        for si, sent in enumerate(sentence_split(text)):
            s = normalize_ws(sent)
            min_len = 16 if cjk_ratio(s) >= 0.25 else 28
            if len(s) < min_len or len(s) > 360:
                continue
            if _excluded_sentence(s):
                continue
            out.append({
                "source_id": chunk.get("source_id"),
                "locator": chunk.get("locator"),
                "page": chunk.get("page"),
                "section": section,
                "chunk_id": chunk.get("id"),
                "chunk_order": ci,
                "sentence_index": si,
                "text": s,
                "score": _sentence_score(s, section, title),
                "hash": sha256_text(normalize_match(s)),
            })
    # Deduplicate near-identical sentences while keeping the highest-scored copy.
    out.sort(key=lambda x: (-x["score"], x["chunk_order"], x["sentence_index"]))
    dedup: list[dict[str, Any]] = []
    seen: set[str] = set()
    seen_words: list[set[str]] = []
    for c in out:
        key = c["hash"]
        if key in seen:
            continue
        w = _words(c["text"])
        if w and any(len(w & sw) / max(1, len(w | sw)) > 0.88 for sw in seen_words):
            continue
        seen.add(key)
        seen_words.append(w)
        dedup.append(c)
    return dedup


def _pick(pool: list[dict[str, Any]], used: set[str], role: str, prefer_section: str | None = None) -> dict[str, Any] | None:
    cue = ROLE_CUES.get(role, "")
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for c in pool:
        if c["hash"] in used:
            continue
        s = c["score"]
        text = c["text"].lower()
        section = (c.get("section") or "").lower()
        has_role_cue = bool(cue and re.search(cue, text, re.I))
        if has_role_cue:
            s += 8.0
        if cue and re.search(cue, section, re.I):
            s += 3.0
        if prefer_section and prefer_section.lower() in section:
            s += 4.0
        if role in {"background", "question", "aim"}:
            if re.search(ROLE_CUES["result"], text) and not has_role_cue:
                s -= 4.5
            if "result" in section or "结果" in section:
                s -= 3.0
            if role == "background" and re.search(r"background|however|remain|challenge|gap|problem|limited|unknown|little is known", text, re.I):
                s += 4.0
        elif role == "methods":
            if "method" in section or "方法" in section or "experimental" in section:
                s += 4.0
            if re.search(ROLE_CUES["result"], text) and not has_role_cue:
                s -= 2.0
        elif role == "limitation":
            if not re.search(ROLE_CUES["limitation"], text + " " + section):
                s -= 3.0
            if "limitation" in section or "局限" in section:
                s += 4.0
        elif role == "conclusion":
            if "conclusion" in section or "结论" in section:
                s += 5.0
            if re.search(ROLE_CUES["conclusion"], text):
                s += 4.0
        elif role == "result":
            if "result" in section or "结果" in section:
                s += 4.0
            if "abstract" in section or "摘要" in section:
                s += 1.0
        scored.append((s, c["chunk_order"], c))
    if not scored:
        return None
    scored.sort(key=lambda x: (-x[0], x[1]))
    return scored[0][2]


def _locator_for_chunk(source_index: dict[str, Any], chunk_id: str) -> str:
    for c in source_index.get("chunks", []):
        if c.get("id") == chunk_id:
            return c.get("locator", "")
    return ""


def _match_figure(figures: list[dict[str, Any]], text: str, used_figs: set[str]) -> dict[str, Any] | None:
    labels = re.findall(r"(?:fig(?:ure)?\.?|table)\s*([0-9]+[A-Za-z]?)", text, re.I)
    label_nums = {m.lower() for m in labels}
    text_words = _words(text)
    best: tuple[float, dict[str, Any]] | None = None
    for fig in figures:
        if not fig.get("insertable", True) or fig.get("id") in used_figs:
            continue
        if fig.get("confidence") not in {"high", "medium"}:
            continue
        cap = (fig.get("caption") or "") + " " + (fig.get("label") or "")
        cap_words = _words(cap)
        overlap = len(text_words & cap_words)
        score = 0.0
        fig_label = (fig.get("label") or "").lower()
        m = re.search(r"([0-9]+[a-z]?)", fig_label)
        if m and m.group(1).lower() in label_nums:
            score += 10.0
        if fig.get("confidence") == "high":
            score += overlap * 1.5
            if cap and overlap >= 2:
                score += 2.0
        elif cap and overlap >= 3:
            score += 1.0
        if score >= 3.0 and (best is None or score > best[0]):
            best = (score, fig)
    return best[1] if best else None


def _slide_from_candidates(
    role: str,
    label: str,
    main: dict[str, Any] | None,
    supports: list[dict[str, Any]],
    source_index: dict[str, Any],
    figures: list[dict[str, Any]],
    used_figs: set[str],
    language: str,
    index: int,
) -> dict[str, Any]:
    if main is None:
        return {
            "id": f"S{index}",
            "role": role,
            "title": label,
            "claim": "",
            "bullets": [],
            "evidence": [],
            "figure": None,
            "notes": f"{label}. No directly matching source sentence was found; review the source index before presenting this slide.",
            "evidence_optional": True,
            "layout_hint": "content",
        }
    claim_full = main["text"]
    claim, claim_trunc = truncate_text(claim_full, 210)
    bullet_texts: list[str] = []
    evidence: list[dict[str, Any]] = [{
        "source_id": main["source_id"],
        "locator": main["locator"],
        "quote": claim_full,
        "role": "claim",
    }]
    for sup in supports[:2]:
        b, _ = truncate_text(sup["text"], 190)
        if normalize_match(b) in {normalize_match(x) for x in bullet_texts}:
            continue
        bullet_texts.append(b)
        evidence.append({
            "source_id": sup["source_id"],
            "locator": sup["locator"],
            "quote": sup["text"],
            "role": "support",
        })
    fig = _match_figure(figures, claim_full + " " + " ".join(bullet_texts), used_figs)
    figure_obj = None
    if fig:
        used_figs.add(fig["id"])
        figure_obj = {
            "path": fig["path"],
            "caption": fig.get("caption") or fig.get("label") or "Source figure",
            "locator": fig.get("locator") or "",
            "source_id": fig.get("source_id") or main["source_id"],
            "figure_id": fig.get("id"),
            "confidence": fig.get("confidence", "medium"),
        }
    if language == "zh":
        notes = (
            f"页面角色：{label}。核心主张：{claim}\n"
            f"证据定位：{main['source_id']}，{main['locator']}。原文：\"{claim_full}\"\n"
            "讲解提示：先陈述主张，再指向证据定位；页面中的数字保持原文写法，不取整、不补造。"
        )
    else:
        notes = (
            f"Slide role: {label}. One-sentence claim: {claim}\n"
            f"Evidence: {main['source_id']} | {main['locator']}. Source text: \"{claim_full}\"\n"
            "Presenter cue: state the claim first, then point to the evidence locator. Keep every number exactly as written in the source; do not round or extrapolate."
        )
    if claim_trunc:
        notes += " The on-slide claim is truncated with an ellipsis; the full verbatim sentence is preserved in the evidence map."
    return {
        "id": f"S{index}",
        "role": role,
        "title": label,
        "section": main.get("section") or "",
        "claim": claim,
        "bullets": bullet_texts,
        "evidence": evidence,
        "figure": figure_obj,
        "notes": notes,
        "layout_hint": "figure" if figure_obj else "content",
    }


def _role_sequence(n: int) -> list[str]:
    if n <= 3:
        return ["title", "result", "conclusion"][:n]
    if n == 4:
        return ["title", "background", "result", "conclusion"]
    if n == 5:
        return ["title", "background", "result", "result", "conclusion"]
    if n == 6:
        return ["title", "background", "methods", "result", "result", "conclusion"]
    if n == 7:
        return ["title", "background", "aim", "result", "result", "limitation", "conclusion"]
    if n == 8:
        return ["title", "background", "aim", "methods", "result", "result", "conclusion", "sources"]
    if n == 9:
        return ["title", "background", "aim", "methods", "result", "result", "result", "conclusion", "sources"]
    # n >= 10: 4 opening + (n-7) results + limitation + conclusion + sources = n
    result_count = max(1, n - 7)
    return ["title", "background", "aim", "methods"] + ["result"] * result_count + ["limitation", "conclusion", "sources"]


def auto_plan(spec: dict[str, Any], source_index: dict[str, Any], figure_index: dict[str, Any]) -> dict[str, Any]:
    mode = spec.get("mode", "generate")
    if mode == "edit":
        ops, unparsed = parse_edit_ops(spec.get("task_text", ""))
        all_ops = normalize_ops(spec.get("case_ops", [])) + ops
        return {
            "schema_version": "slide-workorder/v1",
            "case_id": spec.get("case_id"),
            "mode": "edit",
            "language": spec.get("language", "en"),
            "title": spec.get("title") or spec.get("case_id") or "Academic Presentation",
            "audience": spec.get("audience") or "",
            "slide_count": spec.get("slide_count"),
            "slide_count_exact": False,
            "slides": [],
            "ops": all_ops,
            "ops_unparsed": unparsed,
            "planning": {"generated_by": "deterministic_edit_op_parser", "source_chunks": len(source_index.get("chunks", []))},
        }

    n = spec.get("slide_count") or 8
    n = max(3, min(20, int(n)))
    language = spec.get("language", "en")
    labels = ROLE_LABELS.get(language, ROLE_LABELS["en"])
    candidates = _candidates(source_index, spec)
    figures = figure_index.get("figures", [])
    docs = source_index.get("documents", [])
    warnings: list[str] = []
    if not candidates:
        warnings.append("no_scientific_sentences_extracted")
        # Fallback: build a skeleton title + source-status slides without invented claims.
        slides: list[dict[str, Any]] = []
        title_text = spec.get("title") or spec.get("case_id") or "Academic Presentation"
        slides.append({
            "id": "S1", "role": "title", "title": title_text,
            "subtitle": spec.get("audience") or "",
            "claim": "", "bullets": [], "evidence": [], "figure": None, "evidence_optional": True,
            "notes": "Title slide. No extractable source text was found; review the input files and add evidence before presenting.",
            "layout_hint": "title",
        })
        for i in range(2, n + 1):
            slides.append({
                "id": f"S{i}", "role": "evidence", "title": labels["sources"] if i == n else f"Material check {i - 1}",
                "claim": "", "bullets": [f"{d['name']} — extraction method: {d.get('extraction_method')}" for d in docs],
                "evidence": [], "figure": None, "evidence_optional": True,
                "notes": "Source extraction did not yield usable scientific sentences. Do not invent content; inspect the actual files.",
                "layout_hint": "content",
            })
        return {
            "schema_version": "slide-workorder/v1", "case_id": spec.get("case_id"), "mode": "generate",
            "language": language, "title": title_text, "audience": spec.get("audience") or "",
            "slide_count": n, "slide_count_exact": spec.get("slide_count_exact", False),
            "slides": slides, "ops": [], "planning": {"generated_by": "deterministic_extractive_planner", "warnings": warnings},
        }

    roles = _role_sequence(n)
    used: set[str] = set()
    used_figs: set[str] = set()
    slides: list[dict[str, Any]] = []
    result_idx = 0
    evidence_idx = 0
    title_text = spec.get("title") or ""
    if not title_text:
        # Prefer a real document title candidate over generic section headings such as "Abstract".
        generic = re.compile(r"^(abstract|introduction|background|methods?|materials and methods|results?|discussion|conclusions?|摘要|引言|方法|结果|讨论|结论)$", re.I)
        for d in docs:
            cand = normalize_ws(d.get("title_candidate") or "")
            if 4 <= len(cand) <= 180 and not generic.match(cand):
                title_text = cand
                break
    if not title_text:
        for c in source_index.get("chunks", []):
            cand = normalize_ws(c.get("section") or "")
            if cand and len(cand) >= 8 and not re.match(r"^(abstract|introduction|background|methods?|results?|discussion|conclusions?|摘要|引言|方法|结果|讨论|结论)$", cand, re.I):
                title_text = cand
                break
    if not title_text:
        title_text = docs[0]["name"].rsplit(".", 1)[0].replace("_", " ").replace("-", " ") if docs else "Academic Presentation"

    content_roles = {"background", "question", "aim", "methods", "result", "limitation", "conclusion"}
    role_plan: list[tuple[str, dict[str, Any] | None]] = [(role, None) for role in roles]
    used: set[str] = set()

    # Pass 1: reserve one main claim per content role before choosing any supports.
    # Reserve conclusion/limitation/background/method claims before result claims so
    # a conclusion sentence is not consumed as "Key finding 2" and a method sentence
    # is not left for the conclusion slide. Slide order in role_plan is unchanged.
    priority = {"conclusion": 0, "limitation": 1, "background": 2, "aim": 3, "methods": 4, "question": 5, "result": 6}
    order = sorted(range(len(roles)), key=lambda i: priority.get(roles[i], 99))
    for pos in order:
        role = roles[pos]
        if role not in content_roles:
            continue
        preferred = {"result": "result", "methods": "method", "limitation": "limitation", "conclusion": "conclusion"}.get(role)
        main = _pick(candidates, used, role, prefer_section=preferred)
        if main is None:
            main = _pick(candidates, used, "result")
        if main is not None:
            used.add(main["hash"])
        role_plan[pos] = (role, main)

    # Pass 2: build slides and add supporting bullets from remaining same-chunk/
    # same-section candidates only.
    for idx, (role, main) in enumerate(role_plan, start=1):
        if role == "title":
            subtitle_parts = []
            if spec.get("audience"):
                subtitle_parts.append(spec["audience"])
            if docs:
                subtitle_parts.append(", ".join(d["name"] for d in docs[:3]))
            slides.append({
                "id": f"S{idx}",
                "role": "title",
                "title": title_text,
                "subtitle": " | ".join(subtitle_parts),
                "claim": "",
                "bullets": [],
                "evidence": [],
                "figure": None,
                "evidence_optional": True,
                "notes": f"Title slide. Source materials: {', '.join(d['name'] for d in docs)}. Present the research question and roadmap in one sentence.",
                "layout_hint": "title",
            })
            continue
        if role == "sources":
            bullets = []
            for d in docs:
                method = d.get("extraction_method", "unknown")
                pages = f", {d.get('pages')} pages" if d.get("pages") else ""
                bullets.append(f"{d['name']} — extraction: {method}{pages}; chunks: {d.get('chunk_count', 0)}")
            if not bullets:
                bullets = ["No source documents were found."]
            slides.append({
                "id": f"S{idx}",
                "role": "sources",
                "title": labels["sources"],
                "claim": "",
                "bullets": bullets,
                "evidence": [],
                "figure": None,
                "evidence_optional": True,
                "notes": "Reference slide. Source names and locators are generated from the actual input files; no bibliographic details are invented. The page-level evidence map lists exact quotes and locators.",
                "layout_hint": "content",
            })
            continue
        if role in content_roles and main is None:
            role = "evidence"
        if role == "evidence":
            remaining = [c for c in candidates if c["hash"] not in used]
            main = remaining[0] if remaining else None
            if main:
                used.add(main["hash"])
            evidence_idx += 1
            label = f"{labels['evidence']} {evidence_idx}"
        elif role == "result":
            result_idx += 1
            label = f"{labels['result']} {result_idx}"
        else:
            label = labels.get(role, role.title())

        supports: list[dict[str, Any]] = []
        if main:
            # All main claims are already reserved in `used`; only leftover
            # same-paragraph or same-section sentences may be used as supports.
            same_chunk = [c for c in candidates if c["chunk_id"] == main["chunk_id"] and c["hash"] not in used and c["hash"] != main["hash"]]
            same_chunk.sort(key=lambda c: abs(c["sentence_index"] - main["sentence_index"]))
            same_section = [c for c in candidates if c.get("section") == main.get("section") and c["hash"] not in used and c["hash"] != main["hash"] and c["chunk_id"] != main["chunk_id"]]
            same_section.sort(key=lambda c: -c["score"])
            for c in same_chunk + same_section:
                if len(supports) >= 2:
                    break
                if c["hash"] in used:
                    continue
                supports.append(c)
                used.add(c["hash"])
        slide = _slide_from_candidates(role, label, main, supports, source_index, figures, used_figs, language, idx)
        slide["layout_hint"] = "figure" if slide.get("figure") else ("content")
        slides.append(slide)

    # If exact count is required and some fallback slides were dropped, fill with remaining evidence candidates.
    while len(slides) < n:
        remaining = [c for c in candidates if c["hash"] not in used]
        main = remaining[0] if remaining else None
        if main:
            used.add(main["hash"])
        evidence_idx += 1
        slide = _slide_from_candidates("evidence", f"{labels['evidence']} {evidence_idx}", main, [], source_index, figures, used_figs, language, len(slides) + 1)
        slides.append(slide)
    slides = slides[:n]
    for i, s in enumerate(slides, start=1):
        s["id"] = f"S{i}"

    # Optionally bind one real source table to a content slide. This is conservative:
    # only 2-6 columns, at most 10 rows, and only when the materials are tabular or
    # the task explicitly mentions a table. Rows are copied from source_index, never invented.
    tables_bound = 0
    task_text = spec.get("task_text") or ""
    tabular_doc = any((d.get("kind") in {"table", "csv", "tsv", "xlsx", "xls"}) for d in docs)
    if source_index.get("tables") and (tabular_doc or re.search(r"\btable\b|表格|表\s*\d", task_text, re.I)):
        chosen_table = None
        for t in source_index.get("tables") or []:
            raw_rows = t.get("rows") or []
            rows = [[normalize_ws("" if c is None else str(c)) for c in r] for r in raw_rows if isinstance(r, list)]
            rows = [r for r in rows if any(r)]
            if len(rows) >= 2 and 2 <= len(rows[0]) <= 6:
                chosen_table = (t, rows)
                break
        if chosen_table:
            t, rows = chosen_table
            target = None
            for cand in reversed(slides):
                if cand.get("role") in {"result", "evidence"} and not cand.get("figure") and not cand.get("table") and cand.get("claim"):
                    target = cand
                    break
            if target is None:
                for cand in reversed(slides):
                    if cand.get("role") not in {"title", "sources"} and not cand.get("figure") and not cand.get("table") and cand.get("claim"):
                        target = cand
                        break
            if target is not None:
                truncated = len(rows) > 10
                rows_show = rows[:10]
                if truncated:
                    rows_show[0] = list(rows_show[0])
                caption = normalize_ws(f"{t.get('source_id') or 'source'} — {t.get('locator') or 'table'}")
                if truncated:
                    caption += " (first 10 rows)"
                target["table"] = {
                    "table_id": t.get("id"),
                    "source_id": t.get("source_id"),
                    "locator": t.get("locator"),
                    "caption": caption,
                    "rows": rows_show,
                    "truncated": truncated,
                }
                target["layout_hint"] = "table"
                tables_bound = 1

    return {
        "schema_version": "slide-workorder/v1",
        "case_id": spec.get("case_id"),
        "mode": "generate",
        "language": language,
        "title": title_text,
        "audience": spec.get("audience") or "",
        "slide_count": len(slides),
        "slide_count_exact": spec.get("slide_count_exact", False),
        "slides": slides,
        "ops": [],
        "planning": {
            "generated_by": "deterministic_extractive_planner",
            "candidate_sentences": len(candidates),
            "figures_considered": len(figures),
            "figures_bound": len([s for s in slides if s.get("figure")]),
            "tables_bound": tables_bound,
            "warnings": warnings,
            "rule": "All claims and bullets are verbatim source sentences; no paraphrase or invented numeric values.",
        },
    }


def _parse_slide_no(val: Any) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        m = re.search(r"(\d+)", val)
        if m:
            return int(m.group(1))
    return None


OP_ALIASES = {
    "set_title": "set_title", "retitle": "set_title", "change_title": "set_title", "改标题": "set_title", "标题": "set_title",
    "set_subtitle": "set_subtitle", "subtitle": "set_subtitle",
    "replace_text": "replace_text", "replace": "replace_text", "替换文本": "replace_text", "替换": "replace_text",
    "set_bullets": "set_bullets", "replace_bullets": "set_bullets", "set_body": "set_bullets", "修改正文": "set_bullets",
    "append_bullets": "append_bullets", "add_bullets": "append_bullets", "添加要点": "append_bullets",
    "set_notes": "set_notes", "replace_notes": "set_notes", "设置备注": "set_notes",
    "add_notes": "add_notes", "append_notes": "add_notes", "add_note": "add_notes", "添加备注": "add_notes", "备注": "add_notes",
    "delete_slide": "delete_slide", "remove_slide": "delete_slide", "删除页": "delete_slide", "删除幻灯片": "delete_slide",
    "move_slide": "move_slide", "移动页": "move_slide",
    "duplicate_slide": "duplicate_slide", "copy_slide": "duplicate_slide", "复制页": "duplicate_slide",
    "replace_image": "replace_image", "set_image": "replace_image", "替换图片": "replace_image",
    "insert_slide": "insert_slide", "add_slide": "insert_slide", "新增页": "insert_slide", "插入页": "insert_slide",
}


def normalize_ops(raw_ops: list[Any] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in raw_ops or []:
        if not isinstance(raw, dict):
            continue
        op_raw = raw.get("op") or raw.get("operation") or raw.get("action") or raw.get("type") or ""
        op = OP_ALIASES.get(str(op_raw).strip().lower(), OP_ALIASES.get(str(op_raw).strip(), str(op_raw).strip().lower()))
        item = dict(raw)
        item["op"] = op
        slide = _parse_slide_no(raw.get("slide", raw.get("slide_number", raw.get("page", raw.get("slideIndex")))))
        if slide is not None:
            item["slide"] = slide
        if "to" in raw:
            to = _parse_slide_no(raw.get("to"))
            if to is not None:
                item["to"] = to
        if "slide_count" not in raw and op == "insert_slide":
            pass
        out.append(item)
    return out


def parse_edit_ops(task_text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Conservatively parse common natural-language edit clauses.

    Unrecognized clauses are returned in `unparsed` and later reported as a
    limitation instead of being silently guessed. Multiple English/Chinese
    sentences are split before parsing so one line can contain several ops.
    """
    ops: list[dict[str, Any]] = []
    unparsed: list[str] = []
    text = task_text or ""
    page_re = re.compile(r"(?:第\s*(\d+)\s*(?:页|张)|(?:slide|page|p\.)\s*(\d+))", re.I)
    edit_verb_re = re.compile(
        r"改|换|替换|删除|删去|移除|移动|移到|移至|添加|增加|插入|复制|备注|讲稿|标题|图片|要点|"
        r"\b(?:edit|replace|remove|delete|move|add|duplicate|copy|insert|set|change|update|append|retitle|subtitle|notes?|bullets?|image|title)\b",
        re.I,
    )
    action_re = re.compile(
        r"标题|副标题|替换|删除|删去|移除|移动|移到|移至|复制|备注|讲稿|图片|要点|插入|"
        r"\b(?:title|subtitle|replace|delete|remove|move|duplicate|copy|notes?|image|bullets?|insert|append|set|change)\b",
        re.I,
    )
    quote_re = re.compile(r"[“\"「『']([^”\"」』']+)[”\"」』']")

    # Split into sentences first. Protect common abbreviations and decimal points.
    pieces: list[str] = []
    for line in text.splitlines():
        line = line.strip(" -*\t")
        if not line or len(line) > 2000 or line.startswith("#"):
            continue
        if not edit_verb_re.search(line):
            continue
        protected = line
        for abbr in ("e.g.", "i.e.", "et al.", "Fig.", "Figs.", "Eq.", "vs.", "Dr.", "Prof.", "No."):
            protected = protected.replace(abbr, abbr.replace(".", "\u2024"))
        parts = re.split(r"[；;。]+|(?<=[.!?])\s+(?=[A-Z\u4e00-\u9fff“\"'(])", protected)
        for part in parts:
            part = part.replace("\u2024", ".").strip(" -*\t")
            if not part:
                continue
            if page_re.search(part) or action_re.search(part):
                pieces.append(part)

    for piece in pieces:
        pm = page_re.search(piece)
        if not pm:
            # Only report clauses that look actionable; skip generic task prose.
            if action_re.search(piece):
                unparsed.append(piece)
            continue
        slide = int(pm.group(1) or pm.group(2))
        before = piece[:pm.start()].rstrip(" ，,：:")
        before = re.sub(r"\b(?:on|for|in|at|to)\s*$", "", before, flags=re.I).strip()
        after = piece[pm.end():].strip(" ，,：:的")
        rest = (before + " " + after).strip(" ，,：:。.;；")

        # Delete slide
        if re.search(r"^(?:删除|删去|移除|delete|remove)\b", rest, re.I) and not re.search(r"(要点|文字|备注|图片|bullet|text|note|image)", rest, re.I):
            ops.append({"op": "delete_slide", "slide": slide, "reason": piece})
            continue
        # Move slide
        if re.search(r"(移动|移到|移至|\bmove\b)", rest, re.I):
            targets = [int(x) for pair in page_re.findall(rest) for x in pair if x]
            if not targets:
                m = re.search(r"(?:to|到|至)\s*(?:第\s*)?(\d+)\s*(?:页|张)?", rest, re.I)
                if m:
                    targets = [int(m.group(1))]
            targets = [t for t in targets if t != slide]
            if targets:
                ops.append({"op": "move_slide", "slide": slide, "to": targets[-1], "reason": piece})
                continue
        # Duplicate slide
        if re.search(r"(复制|\b(?:duplicate|copy)\b)", rest, re.I):
            ops.append({"op": "duplicate_slide", "slide": slide, "reason": piece})
            continue
        # Subtitle (check before title because "subtitle" contains "title")
        if re.search(r"(副标题|subtitle)", rest, re.I) and re.search(r"(改|换|设为|设置为|变成|replace|set|change|update|to|as)", rest, re.I):
            q = quote_re.search(rest)
            if q:
                new_text = q.group(1).strip()
            else:
                m = re.search(r"(?:改为|改成|改作|替换为|设为|设置为|变成|to|as)\s*[:：]?\s*(.+)$", rest, re.I)
                new_text = m.group(1).strip(" ，,。") if m else ""
            if new_text:
                ops.append({"op": "set_subtitle", "slide": slide, "text": new_text, "reason": piece})
                continue
        # Title
        if re.search(r"(标题|\btitle\b)", rest, re.I) and re.search(r"(改|换|设为|设置为|变成|replace|set|change|update|retitle|to|as)", rest, re.I):
            q = quote_re.search(rest)
            if q:
                new_text = q.group(1).strip()
            else:
                m = re.search(r"(?:改为|改成|改作|替换为|设为|设置为|变成|to|as)\s*[:：]?\s*(.+)$", rest, re.I)
                new_text = m.group(1).strip(" .,，。;；") if m else ""
            if new_text:
                ops.append({"op": "set_title", "slide": slide, "text": new_text, "reason": piece})
                continue
        # Notes
        if re.search(r"(备注|讲稿|\bnotes?\b)", rest, re.I):
            q = quote_re.search(rest)
            if q:
                note_text = q.group(1).strip()
            elif re.search(r"[:：]", rest):
                note_text = re.split(r"[:：]", rest, maxsplit=1)[1].strip(" .,，。;；")
            else:
                note_text = re.sub(
                    r"^(?:增加|添加|设置|修改|写入|append|add|set|replace|update)?\s*(?:speaker\s*)?(?:notes?|备注|讲稿)\s*(?:to|for|on)?\s*",
                    "", rest, flags=re.I,
                ).strip(" .,，。;；")
            if note_text:
                op = "set_notes" if re.search(r"(改为|改成|设置|\bset\b|\breplace\b|\bupdate\b)", rest, re.I) else "add_notes"
                ops.append({"op": op, "slide": slide, "text": note_text, "reason": piece})
                continue
        # General replace_text: A 替换为 B / replace A with B / change A to B
        m = re.search(r"(?:replace|change)\s+(.+?)\s+(?:with|to)\s+(.+)$", rest, re.I)
        if not m:
            m = re.search(r"(?:将|把)?\s*(.+?)\s*(?:替换为|替换成|改成|改为)\s*(.+)$", rest, re.I)
        if m and re.search(r"(替换|replace|change|改为|改成)", rest, re.I):
            find, repl = m.group(1).strip(" “”\"'「」『』"), m.group(2).strip(" .,，。;；:：“”\"'「」『』")
            qfind = quote_re.search(m.group(1))
            qrepl = quote_re.search(m.group(2))
            if qfind:
                find = qfind.group(1)
            if qrepl:
                repl = qrepl.group(1)
            if find:
                ops.append({"op": "replace_text", "slide": slide, "find": find, "replace": repl, "reason": piece})
                continue
        # Bullets
        if re.search(r"(要点|正文|\bbullets?\b|\bcontent\b)", rest, re.I):
            qs = [q.strip() for q in quote_re.findall(rest)]
            if qs:
                op = "set_bullets" if re.search(r"(改为|改成|替换|\bset\b|\breplace\b)", rest, re.I) else "append_bullets"
                ops.append({"op": op, "slide": slide, "bullets": qs, "reason": piece})
                continue
        unparsed.append(piece)
    return ops, unparsed
