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
        "landscape": "Landscape & taxonomy",
        "theme": "Key theme & evidence",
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
        "landscape": "研究版图与分类",
        "theme": "关键主题与证据",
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
    "landscape": r"review|survey|taxonomy|landscape|category|categories|classif|framework|approach|overview|综述|版图|分类|框架|进展|梳理",
    "theme": r"theme|evidence|studies|findings|synthesis|challenge|opportunity|promising|emerging|主题|证据|研究|进展|挑战|机会|趋势",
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
    fm = re.match(r"^(fig(?:ure)?\.?|table)\s*\d+[a-z]?\b", low)
    if fm:
        # Exclude caption-style openers ("Figure 2. ...") but keep result
        # sentences that merely reference a figure/table ("Figure 3 shows ...").
        tail = low[fm.end():].lstrip(" .:|-–—")
        if not re.match(r"^(?:show(?:s|ed|n)?|reveal(?:s|ed)?|compar(?:e|es|ed)|illustrat(?:e|es|ed)|depict(?:s|ed)?|plot(?:s|ted)?|report(?:s|ed)?|summari[sz](?:e|es|ed)|present(?:s|ed)?|indicat(?:e|es|ed))\b", tail):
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
    used_texts = [c["text"] for c in pool if c["hash"] in used]
    used_chunks = {c.get("chunk_id") for c in pool if c["hash"] in used and c.get("chunk_id")}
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
        # Diversity: penalize candidates that nearly repeat an already-reserved
        # claim and candidates drawn from the same source chunk.
        wc = _words(c["text"])
        max_ov = 0.0
        for ut in used_texts:
            wu = _words(ut)
            if wc and wu:
                max_ov = max(max_ov, len(wc & wu) / max(1, min(len(wc), len(wu))))
        if max_ov > 0.45:
            s -= 6.0 * max_ov
        if c.get("chunk_id") in used_chunks:
            s -= 1.5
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
        elif role in {"landscape", "theme"}:
            if re.search(r"review|survey|discussion|conclusion|综述|讨论|结论", section):
                s += 2.0
            if role == "landscape" and re.search(r"review|survey|taxonomy|landscape|overview|综述|版图|分类", text, re.I):
                s += 4.0
            if role == "theme" and re.search(r"studies|findings|evidence|challenge|opportunity|主题|证据|挑战|趋势", text, re.I):
                s += 3.0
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


_GENERIC_SECTION_RE = re.compile(
    r"^(?:\d+(?:\.\d+)*[.)]?\s*)?(?:abstract|introduction|background|related work|methods?|materials and methods|"
    r"experimental|results?|discussion|conclusions?|limitations?|future work|references|acknowledg(?:e)?ments?|"
    r"appendix|摘要|引言|背景|方法|结果|讨论|结论|局限|参考文献)\b",
    re.I,
)


_SUPPORT_STOP = {
    "this", "that", "these", "those", "with", "from", "have", "been", "were", "their", "there",
    "which", "while", "into", "also", "only", "more", "than", "each", "such", "using", "used",
    "slides", "slide", "paper", "study", "demonstration", "synthetic", "example", "presentation",
    "every", "often", "make", "whether", "other", "where", "when", "then", "they", "them",
    "will", "would", "could", "should", "about", "after", "before", "between", "through",
}


def _support_relevant(main: dict[str, Any], cand: dict[str, Any]) -> bool:
    """Reject adjacent-section support sentences that do not share the slide's topic."""
    if cand.get("chunk_id") == main.get("chunk_id"):
        return True
    if main.get("section") and cand.get("section") == main.get("section"):
        return True
    cand_sec = str(cand.get("section") or "").lower()
    main_sec = str(main.get("section") or "").lower()
    if cand_sec in {"abstract", "summary", "摘要"} and main_sec not in {"abstract", "summary", "摘要"}:
        return False
    main_tokens = {w for w in re.findall(r"[a-z]{4,}", str(main.get("text") or "").lower()) if w not in _SUPPORT_STOP}
    cand_tokens = {w for w in re.findall(r"[a-z]{4,}", str(cand.get("text") or "").lower()) if w not in _SUPPORT_STOP}
    if main_tokens and cand_tokens and len(main_tokens & cand_tokens) >= 2:
        return True
    # Chinese support: a shared 2-char content term is enough evidence of topic continuity.
    main_cjk_text = str(main.get("text") or "")
    cand_cjk_text = str(cand.get("text") or "")
    main_cjk = {main_cjk_text[i:i + 2] for i in range(len(main_cjk_text) - 1) if re.match(r"[\u4e00-\u9fff]{2}", main_cjk_text[i:i + 2])}
    cand_cjk = {cand_cjk_text[i:i + 2] for i in range(len(cand_cjk_text) - 1) if re.match(r"[\u4e00-\u9fff]{2}", cand_cjk_text[i:i + 2])}
    return bool(main_cjk & cand_cjk)


def _trim_title_tail(text: str, is_zh: bool) -> str:
    """Prefer a complete short clause over a mid-phrase character cut."""
    t = text.strip(" .,:;，。；：")
    if len(t) <= 36:
        return t
    if is_zh:
        for sep in ("，", "；", ";", "："):
            if sep in t:
                head = t.split(sep, 1)[0].strip()
                if len(head) >= 12:
                    return head
        return t
    # Drop a trailing relative clause / prepositional tail when the leading
    # clause can stand alone as a slide title.
    patterns = [
        r"\s+(?:that|which|who)\s+",
        r"\s+(?:whereas|while|but|although|however)\s+",
        r"\s+(?:compared with|compared to|versus|vs\.?)\s+",
        r"\s+(?:in|within|for|with|among|across|from|by|to|on|at|of)\s+",
    ]
    for pat in patterns:
        parts = re.split(pat, t, maxsplit=1, flags=re.I)
        if len(parts) == 2:
            head = parts[0].strip(" ,;:-—–")
            if len(head) >= 18:
                return head
    return t


def _content_title(role: str, fallback: str, claim: str, section: str, language: str, index: int) -> str:
    """Derive a short, claim-informed title instead of 'Key finding 1'."""
    sec = normalize_ws(section or "")
    sec_clean = re.sub(r"^\d+(?:\.\d+)*[.)]?\s*", "", sec).strip(" .:：")
    if sec_clean and 5 <= len(sec_clean) <= 72 and not _GENERIC_SECTION_RE.match(sec_clean):
        if not re.fullmatch(r"[\W\d_]+", sec_clean):
            return sec_clean
    text = normalize_ws(claim or "")
    if not text:
        return fallback
    is_zh = bool(re.search(r"[\u4e00-\u9fff]", text))
    if is_zh:
        text = re.sub(r"^(?:结果表明|研究发现|研究表明|本研究表明|结果显示|我们发现|总之|综上(?:所述)?)[，,：:]*", "", text)
        text = re.split(r"[。；;]", text, maxsplit=1)[0]
        for sep in ("，", ","):
            if sep in text:
                head = text.split(sep, 1)[0].strip()
                if len(head) >= 12:
                    text = head
                    break
        text = text.strip(" .。；;：:")
        max_len = 34
    else:
        text = re.sub(
            r"^(?:in summary|overall|here|we|our (?:results|study|findings)|this (?:study|paper|work)|the (?:results|study|findings))"
            r"(?:\s+(?:show|shows|found|find|demonstrate|demonstrates|report|reports|suggest|suggests|indicate|indicates))?\s*[,;:]?\s*",
            "", text, flags=re.I,
        )
        text = re.split(r"[,;:.]\s+|\s+(?:whereas|while|but|although|however|compared with|compared to|versus|vs\.?)\s+", text, maxsplit=1)[0].strip()
        text = re.sub(r"\s+by\s+[-+]?\d+(?:\.\d+)?\s*%?$", "", text, flags=re.I)
        text = re.sub(r"^(?:The|This|These|Our|We)\s+", "", text, flags=re.I).strip(" .,:;")
        text = _trim_title_tail(text, False)
        max_len = 74
    if len(text) > max_len:
        cut = text[:max_len]
        if not is_zh and " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        text = cut.rstrip(" ,;:-—–").strip()
    if 12 <= len(text) <= max_len and not re.fullmatch(r"[\W\d_]+", text):
        title = text if is_zh else (text[0].upper() + text[1:])
        return title.rstrip(" .,;:")
    return fallback


def _presenter_notes(
    role: str, label: str, claim: str, claim_full: str, main: dict[str, Any],
    figure_obj: dict[str, Any] | None, table_obj: dict[str, Any] | None,
    claim_trunc: bool, language: str,
) -> str:
    locator = f"{main.get('source_id', '')} | {main.get('locator', '')}"
    evidence_kind = "figure" if figure_obj else ("table" if table_obj else "")
    if language == "zh":
        notes = (
            f"页面角色：{label}。核心主张：{claim}\n"
            f"证据定位：{locator}。原文：\"{claim_full}\"\n"
            "讲解提示：先用一句话陈述本页主张，再指向证据定位。"
        )
        if evidence_kind:
            notes += f" 页面含真实来源{'图' if evidence_kind == 'figure' else '表'}；请读图注/表注及其定位，不要口述图上未标出的数字。"
        if role == "background":
            notes += " 过渡：把本页的缺口连接到下一页的研究问题。"
        elif role in {"aim", "question"}:
            notes += " 讲解提示：把本页问题读成一个可回答的句子，并说明下一页如何回答它。"
        elif role == "methods":
            notes += " 可能被问：样本、测量或对照是什么？请引用方法定位，不要补充未记录细节。"
        elif role in {"result", "theme"}:
            notes += " 可能被问：效应大小和对照是什么？只复述证据中的数字，不现场计算新数字。"
        elif role == "limitation":
            notes += " 可能被问：这条局限限制哪一条结论？明确适用范围。"
        elif role == "conclusion":
            notes += " 回收开场问题，并用证据定位收束；不要引入新结论。"
        elif role == "landscape":
            notes += " 讲解提示：用一条主线串联主题，不要把综述页讲成逐篇摘要。"
        elif role == "evidence":
            notes += " 讲解提示：先说明本页补充证据与主结果的关系，再读定位；不要把补充材料讲成新的主结论。"
        if claim_trunc:
            notes += " 页面主张用省略号截断；完整原文保存在证据映射中。"
        return notes
    notes = (
        f"Slide role: {label}. One-sentence claim: {claim}\n"
        f"Evidence: {locator}. Source text: \"{claim_full}\"\n"
        "Presenter move: state the claim first, then point to the evidence locator."
    )
    if evidence_kind:
        notes += f" This slide uses a real source {evidence_kind}; read its caption/locator and do not voice numbers not shown in it."
    if role == "background":
        notes += " Transition: connect this gap to the research question on the next slide."
    elif role in {"aim", "question"}:
        notes += " Presenter move: read the question as one answerable sentence and preview how the next slide answers it."
    elif role == "methods":
        notes += " Likely question: what was measured, in which sample, and against what comparator? Answer from the methods locator, not memory."
    elif role in {"result", "theme"}:
        notes += " Likely question: how large is the effect and what is the comparator? Re-state only the quoted numbers; do not compute new ones live."
    elif role == "limitation":
        notes += " Likely question: which claim does this caveat constrain? State the scope explicitly."
    elif role == "conclusion":
        notes += " Return to the opening question and close with the evidence locator; introduce no new claim."
    elif role == "landscape":
        notes += " Presenter move: organize the survey around one thread rather than summarizing paper by paper."
    elif role == "evidence":
        notes += " Presenter move: explain how this supporting evidence relates to the main result, then read its locator; do not present it as a new primary conclusion."
    if claim_trunc:
        notes += " The on-slide claim is truncated with an ellipsis; the full verbatim sentence is preserved in the evidence map."
    return notes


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
            "label": label,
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
    table_obj = None
    # Table binding happens later in auto_plan; notes for it are added there.
    slide_title = label
    if role not in {"title", "sources"}:
        slide_title = _content_title(role, label, claim_full, main.get("section") or "", language, index)
    notes = _presenter_notes(role, label, claim, claim_full, main, figure_obj, table_obj, claim_trunc, language)
    return {
        "id": f"S{index}",
        "role": role,
        "title": slide_title,
        "label": label,
        "section": main.get("section") or "",
        "claim": claim,
        "bullets": bullet_texts,
        "evidence": evidence,
        "figure": figure_obj,
        "notes": notes,
        "layout_hint": "figure" if figure_obj else "content",
    }


def _detect_doc_type(source_index: dict[str, Any], spec: dict[str, Any]) -> str:
    chunks = source_index.get("chunks", [])
    text = " ".join(str(c.get("text") or "") for c in chunks[:80]).lower()
    sections = " ".join(str(c.get("section") or "") for c in chunks).lower()
    blob = text + " " + sections
    review_hits = len(re.findall(r"systematic review|literature review|scoping review|review article|survey|taxonomy|research landscape|综述|研究进展|文献综述|研究现状", blob, re.I))
    theory_hits = len(re.findall(r"\btheorem\b|\bproof\b|\bproposition\b|\blemma\b|\baxiom\b|\bcorollary\b|定理|证明|命题|公理|理论框架", blob, re.I))
    method_hits = len(re.findall(r"\bmethods?\b|\bexperiment\b|\bparticipants?\b|\bsamples?\b|\bwe (used|performed|collected|measured|trained)\b|方法|实验|样本|纳入|测量", blob, re.I))
    result_hits = len(re.findall(r"\bresults?\b|\bwe (found|show|observed|report)\b|结果|发现|表明", blob, re.I))
    if review_hits >= 2 and method_hits <= 2:
        return "review"
    if theory_hits >= 2 and method_hits <= 1 and result_hits <= 1:
        return "theory"
    return "empirical"


def _chart_number(cell: Any) -> float | None:
    s = normalize_ws(str(cell or "")).replace(",", "").replace("，", "").replace("%", "").strip()
    if not s:
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1].strip()
    if not re.fullmatch(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", s):
        return None
    try:
        v = float(s)
        return -v if neg else v
    except Exception:
        return None


def _chart_from_table(table: dict[str, Any], rows: list[list[str]], language: str, task_hint: str = "") -> dict[str, Any] | None:
    """Build a native-chart spec only from a real source table with numeric columns."""
    if len(rows) < 2 or len(rows[0]) < 2:
        return None
    header = [normalize_ws(str(c)) for c in rows[0]]
    categories: list[str] = []
    series: list[dict[str, Any]] = []
    max_rows = min(len(rows) - 1, 12)
    for ri in range(1, max_rows + 1):
        categories.append(normalize_ws(str(rows[ri][0])) if rows[ri] else "")
    for ci in range(1, min(len(header), 8)):
        name = header[ci] or f"Series {ci}"
        values: list[float] = []
        raw_values: list[str] = []
        good = 0
        for ri in range(1, max_rows + 1):
            raw = normalize_ws(str(rows[ri][ci])) if ci < len(rows[ri]) else ""
            num = _chart_number(raw)
            if num is not None:
                good += 1
                values.append(num)
                raw_values.append(raw)
            else:
                values.append(0.0)
                raw_values.append(raw)
        if good < 2 or good != max_rows:
            # Do not turn a missing/non-numeric cell into a fabricated zero.
            continue
        series.append({"name": name, "values": values, "values_raw": raw_values})
        if len(series) >= 3:
            break
    if not series:
        return None
    hint = str(task_hint or "")
    if re.search(r"\b(?:pie|donut|doughnut)\b|饼图|环图", hint, re.I) and len(series) == 1:
        kind = "pie"
    elif re.search(r"\b(?:line|trend)\b|折线|趋势", hint, re.I):
        kind = "line"
    elif re.search(r"\bbar\b|horizontal|条形图|横向", hint, re.I):
        kind = "bar"
    else:
        kind = "column"
    caption = normalize_ws(str(table.get("caption") or table.get("locator") or "Source data"))
    chart_title = series[0]["name"] if len(series) == 1 else (header[1] if len(header) > 1 else "Source data")
    units = []
    for name in [str(header[0] or "")] + [s["name"] for s in series]:
        m = re.search(r"(\(([^()]{1,12})\)|\[([^\[\]]{1,12})\]|（([^（）]{1,12})）|(%|％))", name)
        if m:
            units.append((m.group(2) or m.group(3) or m.group(4) or m.group(5) or "").strip())
    unit = units[0] if units and len(set(units)) == 1 else ""
    if unit in {"%", "％", "percent", "percentage"}:
        unit = "%"
    y_axis = (series[0]["name"] if len(series) == 1 else "Value") + (f" ({unit})" if unit and unit != "%" else "")
    return {
        "chart_id": f"{table.get('id') or table.get('table_id') or 'table'}-chart",
        "table_id": table.get("id") or table.get("table_id"),
        "source_id": table.get("source_id"),
        "locator": table.get("locator"),
        "caption": caption,
        "title": chart_title,
        "kind": kind,
        "x_axis": header[0] or "Category",
        "y_axis": y_axis,
        "unit": unit,
        "number_format": '0.0"%"' if unit == "%" else "#,##0.0##",
        "data_labels": bool(re.search(r"data\s*label|值标签|数据标签", hint, re.I)),
        "categories": categories,
        "series": series,
        "truncated": len(rows) - 1 > max_rows,
        "data_binding": {
            "source_table_id": table.get("id") or table.get("table_id"),
            "category_column": header[0] if header else "",
            "value_columns": [s["name"] for s in series],
            "value_units": {s["name"]: (unit or "") for s in series} if unit else {},
        },
    }


def _role_sequence(n: int, doc_type: str = "empirical") -> list[str]:
    if doc_type == "review":
        if n <= 3:
            return ["title", "background", "conclusion"][:n]
        if n == 4:
            return ["title", "background", "theme", "conclusion"]
        if n == 5:
            return ["title", "background", "landscape", "theme", "conclusion"]
        if n < 6:
            n = 6
        theme_count = max(0, n - 6)
        return ["title", "background", "landscape"] + ["theme"] * theme_count + ["limitation", "conclusion", "sources"]
    if doc_type == "theory":
        if n <= 3:
            return ["title", "background", "conclusion"][:n]
        if n == 4:
            return ["title", "background", "result", "conclusion"]
        if n == 5:
            return ["title", "background", "aim", "result", "conclusion"]
        if n == 6:
            return ["title", "background", "aim", "result", "limitation", "conclusion"]
        result_count = max(1, n - 6)
        return ["title", "background", "aim"] + ["result"] * result_count + ["limitation", "conclusion", "sources"]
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


def _apply_required_roles(roles: list[str], required: list[str] | None) -> list[str]:
    """Keep task-mandated roles while preserving title/opening/conclusion."""
    out = list(roles)
    protected = {"title", "conclusion", "sources"}
    for req in required or []:
        req = str(req or "").strip().lower()
        if not req or req in out:
            continue
        # Prefer replacing a generic result/evidence slot, from the end; never
        # remove the title or conclusion when another slot exists.
        candidates = [i for i, r in enumerate(out) if r not in protected]
        if not candidates:
            continue
        target = candidates[-1]
        for i in reversed(candidates):
            if out[i] in {"result", "theme", "evidence"}:
                target = i
                break
        out[target] = req
    return out


def auto_plan(spec: dict[str, Any], source_index: dict[str, Any], figure_index: dict[str, Any]) -> dict[str, Any]:
    mode = spec.get("mode", "generate")
    if mode == "edit":
        ops, unparsed = parse_edit_ops(spec.get("task_text", ""))
        all_ops = normalize_ops(normalize_ops(spec.get("case_ops", [])) + ops)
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
    requested_n = int(n)
    n = max(1, min(100, requested_n))
    language = spec.get("language", "en")
    labels = ROLE_LABELS.get(language, ROLE_LABELS["en"])
    candidates = _candidates(source_index, spec)
    figures = figure_index.get("figures", [])
    docs = source_index.get("documents", [])
    warnings: list[str] = []
    if n != requested_n:
        warnings.append(f"slide_count_limited:{requested_n}->{n}")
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

    doc_type = _detect_doc_type(source_index, spec)
    roles = _apply_required_roles(_role_sequence(n, doc_type), spec.get("required_roles"))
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

    content_roles = {"background", "question", "aim", "methods", "result", "limitation", "conclusion", "landscape", "theme"}
    role_plan: list[tuple[str, dict[str, Any] | None]] = [(role, None) for role in roles]
    used: set[str] = set()

    # Pass 1: reserve one main claim per content role before choosing any supports.
    # Reserve conclusion/limitation/background/method claims before result claims so
    # a conclusion sentence is not consumed as "Key finding 2" and a method sentence
    # is not left for the conclusion slide. Slide order in role_plan is unchanged.
    priority = {"conclusion": 0, "limitation": 1, "background": 2, "landscape": 3, "aim": 4, "methods": 5, "question": 6, "theme": 7, "result": 8}
    order = sorted(range(len(roles)), key=lambda i: priority.get(roles[i], 99))
    for pos in order:
        role = roles[pos]
        if role not in content_roles:
            continue
        preferred = {"result": "result", "methods": "method", "limitation": "limitation", "conclusion": "conclusion", "theme": "discussion", "landscape": "review"}.get(role)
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
                "notes": f"Title slide. Source materials: {', '.join(d['name'] for d in docs)}. Opening move: state the research question and one-sentence roadmap; no new result numbers on this slide.",
                "layout_hint": "title",
            })
            continue
        if role == "sources":
            bullets = []
            for d in docs:
                method = d.get("extraction_method", "unknown")
                pages = f", {d.get('pages')} pages" if d.get("pages") else ""
                title_hint = normalize_ws(str(d.get("title_candidate") or ""))
                prefix = (title_hint + " — ") if title_hint and title_hint.lower() != str(d.get("name", "")).lower() else ""
                ids = d.get("identifiers") or []
                id_text = ""
                if ids:
                    id_text = " | " + "; ".join(f"{x.get('type')}: {x.get('value')}" for x in ids[:3] if isinstance(x, dict))
                bullets.append(f"{prefix}{d['name']} — locator: {d.get('source_id', d['name'])}; {method}{pages}{id_text}")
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
                "notes": "Reference slide. Source names and locators are generated from the actual input files; no bibliographic details are invented. Do not read metadata aloud; point listeners to the page-level evidence map for exact quotes and locators.",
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
            same_section = [c for c in candidates if main.get("section") and c.get("section") == main.get("section") and c["hash"] not in used and c["hash"] != main["hash"] and c["chunk_id"] != main["chunk_id"]]
            same_section.sort(key=lambda c: -c["score"])
            adjacent = [c for c in candidates if c.get("source_id") == main.get("source_id") and abs(int(c.get("chunk_order", 0)) - int(main.get("chunk_order", 0))) <= 1 and c["hash"] not in used and c["hash"] != main["hash"] and c["chunk_id"] != main["chunk_id"] and _support_relevant(main, c)]
            adjacent.sort(key=lambda c: (abs(int(c.get("chunk_order", 0)) - int(main.get("chunk_order", 0))), -c["score"]))
            for c in same_chunk + same_section + adjacent:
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
    charts_bound = 0
    task_text = spec.get("task_text") or ""
    chart_hint = bool(re.search(r"\b(?:chart|plot|graph|visuali[sz](?:e|ation)|bar\s+chart|line\s+chart|column\s+chart|pie\s+chart|trend\s+chart)\b|柱状图|折线图|条形图|趋势图|饼图|图表|数据可视化", task_text, re.I))
    tabular_doc = any((d.get("kind") in {"table", "csv", "tsv", "xlsx", "xls"}) for d in docs)
    chosen_table = None
    if source_index.get("tables") and (tabular_doc or re.search(r"\btable\b|表格|表\s*\d", task_text, re.I) or chart_hint):
        candidates_table = []
        for t in source_index.get("tables") or []:
            raw_rows = t.get("rows") or []
            rows = [[normalize_ws("" if c is None else str(c)) for c in r] for r in raw_rows if isinstance(r, list)]
            rows = [r for r in rows if any(r)]
            if len(rows) >= 2 and 2 <= len(rows[0]) <= 6:
                numeric_cols = 0
                for ci in range(1, min(len(rows[0]), 6)):
                    vals = [r[ci] for r in rows[1:min(len(rows), 11)] if ci < len(r)]
                    if vals and all(_chart_number(v) is not None for v in vals):
                        numeric_cols += 1
                score = numeric_cols * 10 + min(len(rows), 10) * 0.1
                if t.get("extraction") == "pdftotext_layout_heuristic":
                    score -= 0.5
                candidates_table.append((score, t, rows))
        if candidates_table:
            _, chosen_table_t, chosen_rows = max(candidates_table, key=lambda x: x[0])
            chosen_table = (chosen_table_t, chosen_rows)
        if chosen_table:
            t, rows = chosen_table
            chart_obj = _chart_from_table(t, rows, language, task_text) if chart_hint else None
            target = None
            for cand in reversed(slides):
                if cand.get("role") in {"result", "evidence", "theme"} and not cand.get("figure") and not cand.get("table") and not cand.get("chart") and cand.get("claim"):
                    target = cand
                    break
            if target is None:
                for cand in reversed(slides):
                    if cand.get("role") not in {"title", "sources"} and not cand.get("figure") and not cand.get("table") and not cand.get("chart") and cand.get("claim"):
                        target = cand
                        break
            if target is not None and chart_obj:
                chart_obj["caption"] = normalize_ws(f"{t.get('source_id') or 'source'} — {t.get('locator') or 'table'}")
                target["chart"] = chart_obj
                target["layout_hint"] = "chart"
                if language == "zh":
                    target["notes"] = (target.get("notes") or "") + " 页面图表由真实来源表的数据列生成；请核对坐标、单位和来源定位，不补充表中没有的数值。"
                else:
                    target["notes"] = (target.get("notes") or "") + " This chart is generated from the real source table columns; verify axes, units and locator, and do not add values absent from the table."
                charts_bound = 1
            elif target is not None:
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
                if language == "zh":
                    target["notes"] = (target.get("notes") or "") + " 页面含真实来源表；请按表注和行列定位讲解，不补充表中没有的数字。"
                else:
                    target["notes"] = (target.get("notes") or "") + " This slide contains a real source table; read its caption and locator, and do not voice values absent from it."
                tables_bound = 1

    # Keep content-slide titles distinct when two claims share a phrase.
    seen_titles: dict[str, int] = {}
    for s in slides:
        if s.get("role") in {"title", "sources"}:
            continue
        base = normalize_ws(s.get("title") or "")
        if not base:
            continue
        count = seen_titles.get(base, 0) + 1
        seen_titles[base] = count
        if count > 1:
            s["title"] = f"{base} ({count})"

    duration = spec.get("duration_minutes")
    if duration and slides:
        per_sec = max(10, int(round(float(duration) * 60 / max(1, len(slides)))))
        for s in slides:
            if s.get("role") in {"title", "sources"}:
                continue
            if language == "zh":
                s["notes"] = (s.get("notes") or "") + f" 建议讲解时长约 {per_sec} 秒；先讲主张，再指向证据定位。"
            else:
                s["notes"] = (s.get("notes") or "") + f" Suggested pacing: about {per_sec} seconds; state the claim first, then point to the evidence locator."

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
            "doc_type": doc_type,
            "roles": roles,
            "candidate_sentences": len(candidates),
            "figures_considered": len(figures),
            "figures_bound": len([s for s in slides if s.get("figure")]),
            "tables_bound": tables_bound,
            "charts_bound": charts_bound,
            "warnings": warnings,
            "rule": "Baseline claims and bullets are verbatim source sentences; authored workorders may paraphrase only when evidence quotes stay verbatim and numeric/direction/negation fidelity passes verification.",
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
    "set_claim": "set_claim", "replace_claim": "set_claim", "rewrite_claim": "set_claim", "设置主张": "set_claim", "改写主张": "set_claim",
    "delete_bullet": "delete_bullet", "remove_bullet": "delete_bullet", "删除要点": "delete_bullet",
    "compress_slide": "compress_slide", "compress": "compress_slide", "shorten_slide": "compress_slide", "压缩页面": "compress_slide", "精简页面": "compress_slide",
    "set_notes": "set_notes", "replace_notes": "set_notes", "设置备注": "set_notes",
    "add_notes": "add_notes", "append_notes": "add_notes", "add_note": "add_notes", "添加备注": "add_notes", "备注": "add_notes",
    "delete_slide": "delete_slide", "remove_slide": "delete_slide", "删除页": "delete_slide", "删除幻灯片": "delete_slide",
    "move_slide": "move_slide", "移动页": "move_slide",
    "duplicate_slide": "duplicate_slide", "copy_slide": "duplicate_slide", "复制页": "duplicate_slide",
    "replace_image": "replace_image", "set_image": "replace_image", "替换图片": "replace_image",
    "insert_slide": "insert_slide", "add_slide": "insert_slide", "新增页": "insert_slide", "插入页": "insert_slide",
    "translate_slide": "translate_slide", "translate": "translate_slide", "翻译页面": "translate_slide",
    "adapt_audience": "adapt_audience", "change_audience": "adapt_audience", "换受众": "adapt_audience",
    "reorder_slides": "reorder_slides", "reorder": "reorder_slides", "重排页面": "reorder_slides",
}


SAFE_RANGE_OPS = {
    "set_title", "set_subtitle", "replace_text", "set_bullets", "append_bullets",
    "set_notes", "add_notes", "replace_image", "set_claim", "delete_bullet", "compress_slide",
    "translate_slide", "adapt_audience",
}


def _expand_slide_values(val: Any) -> list[int]:
    if val is None or isinstance(val, bool):
        return []
    if isinstance(val, int):
        return [val] if val >= 1 else []
    if isinstance(val, list):
        out: list[int] = []
        for x in val:
            out.extend(_expand_slide_values(x))
        return out
    if isinstance(val, str):
        s = val.strip()
        if s.lower() in {"all", "*", "all_slides", "全部"}:
            return []
        m = re.search(r"(\d+)\s*[-–—~到至]\s*(\d+)", s)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a <= b and b - a <= 50:
                return list(range(a, b + 1))
        return [int(x) for x in re.findall(r"\d+", s)]
    return []


def normalize_ops(raw_ops: list[Any] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in raw_ops or []:
        if not isinstance(raw, dict):
            continue
        op_raw = raw.get("op") or raw.get("operation") or raw.get("action") or raw.get("type") or ""
        op = OP_ALIASES.get(str(op_raw).strip().lower(), OP_ALIASES.get(str(op_raw).strip(), str(op_raw).strip().lower()))
        item = dict(raw)
        item["op"] = op
        raw_slide = raw.get("slide", raw.get("slide_number", raw.get("page", raw.get("slideIndex"))))
        if isinstance(raw_slide, str) and raw_slide.strip().lower() in {"all", "*", "all_slides", "全部", "整个演示文稿"}:
            item.pop("slide", None)
            item["scope"] = "all"
            out.append(item)
            continue
        slides = _expand_slide_values(raw_slide)
        if slides:
            if op in SAFE_RANGE_OPS and len(slides) > 1:
                for s in slides:
                    it = dict(item)
                    it["slide"] = s
                    out.append(it)
                continue
            item["slide"] = slides[0]
        if "to" in raw:
            to = _parse_slide_no(raw.get("to"))
            if to is not None:
                item["to"] = to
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
    page_re = re.compile(r"(?:第\s*(\d+)\s*(?:页|张)|(?:slides?|pages?|p\.)\s*(\d+))", re.I)
    range_re = re.compile(r"(?:(?:slides?|pages?)\s*(\d+)\s*[-–—~到至]\s*(\d+)|第\s*(\d+)\s*[-–—~到至]\s*(\d+)\s*(?:页|张))", re.I)
    edit_verb_re = re.compile(
        r"改|换|替换|删除|删去|删掉|移除|去掉|移动|移到|移至|添加|增加|插入|复制|备注|讲稿|标题|图片|要点|压缩|精简|缩短|主张|观点|"
        r"翻译|译成|英文|中文|受众|重排|排序|合并|拆分|"
        r"\b(?:edit|replace|remove|delete|move|add|duplicate|copy|insert|set|change|update|append|retitle|subtitle|notes?|bullets?|image|title|compress|shorten|condense|claim|translate|audience|reorder|merge|split)\b",
        re.I,
    )
    action_re = re.compile(
        r"标题|副标题|替换|删除|删去|删掉|移除|去掉|移动|移到|移至|复制|备注|讲稿|图片|要点|插入|压缩|精简|缩短|主张|观点|翻译|受众|重排|排序|合并|拆分|"
        r"\b(?:title|subtitle|replace|delete|remove|move|duplicate|copy|notes?|image|bullets?|insert|append|set|change|compress|shorten|condense|claim|translate|audience|reorder|merge|split)\b",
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
        rm = range_re.search(piece)
        if not pm and not rm:
            # A global "insert a new slide ..." request has no source slide;
            # append it and let the explicit after/before target move it.
            if re.search(r"(?:插入|新增|添加|加)\s*(?:一页|一个|1\s*页|新的?)?\s*(?:幻灯片|slide|页)|"
                         r"\b(?:insert|add|create)\s+(?:a\s+|one\s+|new\s+)?(?:slide|page)\b", piece, re.I):
                qtitle = quote_re.search(piece)
                title_m = re.search(r"(?:标题(?:为|是|设为|改成)?|titled?|title\s*[:=]?)\s*[:：]?\s*([^,，。;；\n]+)", piece, re.I)
                title_new = (qtitle.group(1).strip() if qtitle else (title_m.group(1).strip(" .,，。;；") if title_m else "New slide"))
                bullets = [q.strip() for q in quote_re.findall(piece)]
                if qtitle and bullets and bullets[0] == title_new:
                    bullets = bullets[1:]
                op_new: dict[str, Any] = {"op": "insert_slide", "title": title_new, "bullets": bullets[:6], "reason": piece}
                after_m = re.search(r"(?:after|before|之后|之前)\s*(?:slide|page|第)?\s*(\d+)", piece, re.I)
                pos_m = re.search(r"(?:at|to|position|slot|位置)\s*(?:slide|page|第)?\s*(\d+)", piece, re.I)
                if after_m:
                    op_new["after"] = int(after_m.group(1))
                elif pos_m:
                    op_new["to"] = int(pos_m.group(1))
                ops.append(op_new)
                continue
            gm = re.search(r"(?:replace|change)\s+(.+?)\s+(?:with|to)\s+(.+)$", piece, re.I)
            if not gm:
                gm = re.search(r"(?:将|把)?\s*(.+?)\s*(?:替换为|替换成|改成|改为)\s*(.+)$", piece, re.I)
            if gm and re.search(r"(all\s+slides?|whole\s+deck|entire\s+deck|全篇|全部|整个演示|所有页)", piece, re.I) and re.search(r"(替换|replace|change|改为|改成)", piece, re.I):
                find, repl = gm.group(1).strip(" “”\"'「」『』"), gm.group(2).strip(" .,，。;；:：“”\"'「」『』")
                qfind, qrepl = quote_re.search(gm.group(1)), quote_re.search(gm.group(2))
                if qfind:
                    find = qfind.group(1)
                if qrepl:
                    repl = qrepl.group(1)
                if find:
                    ops.append({"op": "replace_text", "scope": "all", "find": find, "replace": repl, "reason": piece})
                    continue
            # Only report clauses that look actionable; skip generic task prose.
            if action_re.search(piece):
                unparsed.append(piece)
            continue
        if rm:
            a = rm.group(1) or rm.group(3)
            b = rm.group(2) or rm.group(4)
            slide_targets = list(range(int(a), int(b) + 1)) if a and b and int(a) <= int(b) else [int(pm.group(1) or pm.group(2)) if pm else 1]
            slide = slide_targets[0]
            span = rm.span()
        else:
            slide = int(pm.group(1) or pm.group(2))
            slide_targets = [slide]
            span = pm.span()
        before = piece[:span[0]].rstrip(" ，,：:")
        before = re.sub(r"\b(?:on|for|in|at|to)\s*$", "", before, flags=re.I).strip()
        after = piece[span[1]:].strip(" ，,：:的")
        rest = (before + " " + after).strip(" ，,：:。.;；")

        def emit(op_obj: dict[str, Any]) -> None:
            targets = slide_targets if op_obj.get("op") in SAFE_RANGE_OPS else [slide]
            for target in targets:
                o = dict(op_obj)
                o["slide"] = target
                ops.append(o)

        # Insert a new slide. Keep this before set_title so "insert a slide
        # titled ..." is not mistaken for editing the source slide's title.
        if re.search(r"(?:插入|新增|添加|加)\s*(?:一页|一个|1\s*页|新的?)?\s*(?:幻灯片|slide|页)|"
                     r"\b(?:insert|add|create)\s+(?:a\s+|one\s+|new\s+)?(?:slide|page)\b", rest, re.I) and not re.search(r"(备注|notes?|要点|bullet)", rest, re.I):
            after_m = re.search(r"(?:after|before|之后|之前)\s*(?:slide|page|第)?\s*(\d+)", piece, re.I)
            pos_m = re.search(r"(?:at|to|position|slot|位置)\s*(?:slide|page|第)?\s*(\d+)", piece, re.I)
            qtitle = quote_re.search(rest)
            title_m = re.search(r"(?:标题(?:为|是|设为|改成)?|titled?|title\s*[:=]?)\s*[:：]?\s*([^,，。;；\n]+)", rest, re.I)
            title_new = (qtitle.group(1).strip() if qtitle else (title_m.group(1).strip(" .,，。;；") if title_m else "New slide"))
            bullets = [q.strip() for q in quote_re.findall(rest)]
            if qtitle and bullets and bullets[0] == title_new:
                bullets = bullets[1:]
            op_new: dict[str, Any] = {"op": "insert_slide", "title": title_new, "bullets": bullets[:6], "reason": piece}
            if after_m:
                op_new["after"] = int(after_m.group(1))
            elif pos_m:
                op_new["to"] = int(pos_m.group(1))
            else:
                op_new["after"] = slide
            ops.append(op_new)
            continue

        # Replace a real image on a slide with a supplied image path.
        if re.search(r"(图片|图像|\bimage\b|\bfigure\b)", rest, re.I) and re.search(r"(替换|更换|改成|改为|\breplace\b|\bchange\b|\bset\b)", rest, re.I):
            q = quote_re.search(rest)
            path_m = re.search(r"(?:with|to|为|成)\s*[:：]?\s*([^\s,，。;；]+\.(?:png|jpg|jpeg|webp|bmp|tiff?|svg))", rest, re.I)
            image_path = (q.group(1).strip() if q else (path_m.group(1).strip(" .,，。;；") if path_m else ""))
            if image_path:
                emit({"op": "replace_image", "path": image_path, "reason": piece})
                continue

        if re.search(r"(翻译|译成|translate|英文|中文|换受众|受众|audience)", rest, re.I):
            # Translation/audience rewriting needs an authored claim or
            # edited_claims entry; never fake it by copying the old words.
            unparsed.append("requires_authored_rewrite: " + piece)
            continue

        # Reorder/merge/split requests are intentionally not guessed: they
        # need explicit target slides or structured ops.
        if re.search(r"(重排|排序|reorder|merge|合并|split|拆分)", rest, re.I):
            unparsed.append(piece)
            continue

        # Delete slide
        if (re.search(r"^(?:删除|删去|删掉|移除|去掉)", rest) or re.search(r"^(?:delete|remove)\b", rest, re.I)) and not re.search(r"(要点|文字|备注|图片|bullet|text|note|image|claim)", rest, re.I):
            emit({"op": "delete_slide", "reason": piece})
            continue
        # Move slide
        if re.search(r"(移动|移到|移至|\bmove\b)", rest, re.I):
            targets = [int(x) for pair in page_re.findall(rest) for x in pair if x]
            if not targets:
                m = re.search(r"(?:to|到|至)\s*(?:position|slot|index|位置|第)?\s*(\d+)\s*(?:页|张)?", rest, re.I)
                if m:
                    targets = [int(m.group(1))]
            targets = [t for t in targets if t != slide]
            if targets:
                emit({"op": "move_slide", "to": targets[-1], "reason": piece})
                continue
        # Duplicate slide
        if re.search(r"(复制|\b(?:duplicate|copy)\b)", rest, re.I):
            emit({"op": "duplicate_slide", "reason": piece})
            continue
        # Compress/shorten a slide (deterministic: drop excess bullets, optionally
        # byte-limit the claim; never invents replacement content).
        if re.search(r"(压缩|精简|缩短|\b(?:compress|shorten|condense)\b)", rest, re.I):
            m = re.search(r"(?:to|为|到)?\s*(\d+)\s*(?:bullets?|条|点)", rest, re.I)
            if not m:
                m = re.search(r"(?:to|为|到)\s*(\d+)", rest, re.I)
            max_bullets = max(0, int(m.group(1))) if m else 2
            mc = re.search(r"(\d+)\s*(?:chars?|characters?|字符|字)", rest, re.I)
            op_obj: dict[str, Any] = {"op": "compress_slide", "max_bullets": max_bullets, "reason": piece}
            if mc:
                op_obj["max_chars"] = max(40, int(mc.group(1)))
            emit(op_obj)
            continue
        # Delete one bullet by index or quoted text.
        if re.search(r"(要点|\bbullets?\b)", rest, re.I) and re.search(r"(删除|删去|移除|\b(?:delete|remove)\b)", rest, re.I):
            idx_m = re.search(r"(?:第\s*(\d+)\s*(?:条|个)?|(?:bullet|要点)\s*#?\s*(\d+)|(?:delete|remove)\s+(\d+)(?:st|nd|rd|th)?)", rest, re.I)
            q = quote_re.search(rest)
            if idx_m:
                idx_val = int(idx_m.group(1) or idx_m.group(2) or idx_m.group(3))
                emit({"op": "delete_bullet", "index": idx_val, "reason": piece})
                continue
            if q:
                emit({"op": "delete_bullet", "text": q.group(1).strip(), "reason": piece})
                continue
        # Set/replace the main claim.
        if re.search(r"(\bclaim\b|核心主张|主要观点|主张|核心句|main\s+message|key\s+message)", rest, re.I) and re.search(r"(改|换|替换|设为|设置为|变成|replace|set|change|update|rewrite|to|as)", rest, re.I):
            q = quote_re.search(rest)
            if q:
                new_text = q.group(1).strip()
            else:
                m = re.search(r"(?:改为|改成|改作|替换为|设为|设置为|变成|to|as)\s*[:：]?\s*(.+)$", rest, re.I)
                new_text = m.group(1).strip(" .,，。;；") if m else ""
            if new_text:
                emit({"op": "set_claim", "text": new_text, "reason": piece})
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
                emit({"op": "set_subtitle", "text": new_text, "reason": piece})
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
                emit({"op": "set_title", "text": new_text, "reason": piece})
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
                emit({"op": op, "text": note_text, "reason": piece})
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
                emit({"op": "replace_text", "find": find, "replace": repl, "reason": piece})
                continue
        # Bullets
        if re.search(r"(要点|正文|\bbullets?\b|\bcontent\b)", rest, re.I):
            qs = [q.strip() for q in quote_re.findall(rest)]
            if qs:
                op = "set_bullets" if re.search(r"(改为|改成|替换|\bset\b|\breplace\b)", rest, re.I) else "append_bullets"
                emit({"op": op, "bullets": qs, "reason": piece})
                continue
        unparsed.append(piece)
    return ops, unparsed
