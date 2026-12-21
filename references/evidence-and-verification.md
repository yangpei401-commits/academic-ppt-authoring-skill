# Evidence and verification rules

## Source index

Every extracted source chunk has:

- `source_id`: stable per input file.
- `locator`: page/paragraph/section, table rows, sheet rows, or JSON block.
- `text`: cleaned chunk text.
- `page`, `section`, `hash`.

PDF locators use `p.<page> ¶<block> §<section>` when a heading is detected. DOCX/MD/text locators use paragraph blocks plus headings. CSV/XLSX locators use row ranges or sheet names.

## Evidence map

Each content slide carries an `evidence` list. A claim item and each support bullet item contain:

```json
{
  "source_id": "paper-p1-01",
  "locator": "p.1 ¶1 §Abstract",
  "quote": "Verbatim source sentence.",
  "role": "claim"
}
```

`content_map.json` keeps the original item plus verification fields:

- `verified`: boolean.
- `verification_method`: `exact_normalized`, `ellipsis_segments`, `alnum_normalized`, or `not_found`.
- `matched_source_id`, `matched_locator`: where the quote was actually found.
- `locator_corrected`: true when the match moved to another chunk/page; the mismatch is reported.

Matching normalizes whitespace, case and punctuation before substring comparison. Ellipsis quotes (`...` or `…`) are matched segment by segment. Quotes never match by semantic similarity.

## Claim fidelity (controlled paraphrase/translation)

Evidence quotes stay verbatim. An Agent-authored `claim` may be shortened, paraphrased, translated or audience-adapted; `verify_claim_grounding()` checks the claim's `role=claim` evidence quote:

- numbers in the claim must appear in that quote/locator (error),
- increase/decrease direction must not flip (error),
- negation/limitation must not be added or dropped around a directional claim (warning),
- same-language low lexical overlap is a warning; cross-language translation is exempt from lexical overlap.

The full evidence quote is still stored in `content_map.json`, so a reader can inspect the exact source sentence behind any paraphrase.

## Numeric and table audit

Numeric tokens are extracted from slide `title`, `claim`, `bullets` and `notes`.

Allowed tokens for each slide come only from:

- that slide's evidence quotes and locators,
- that slide's real figure/table locators and captions,
- task metadata such as title, audience, case id, footer, requested slide count,
- source document names and extracted title candidates,
- the slide's own id/label and page number (no blanket small-integer range).

This is deliberately **per-slide**: a number that exists only on another page/source is not allowed here. Slide claim/title text is never added to the allowed set. Errors have severity `error`; note-only issues have `warning`. Every non-empty table cell is checked against real source table cells; every chart value is checked against the cited source table (`chart_value_not_in_source_table`). Fabricated numeric cells or plotted values are errors.

## Deck and edit-mode consistency

- `verify_deck_consistency()` compares planned title/claim/bullets/notes with the actual built PPTX snapshot (`deck_consistency.json`).
- In edit mode, `content_map.json` is rebuilt from the final deck snapshot and matched line-by-line against source chunks; unmatched inherited/edited text is listed in `unmatched_text` and counted in `verification.edit_unmatched_text_lines`, not silently treated as sourced.

## Structural checks

- Exact slide count when the task requires it.
- Every slide has a title; every content slide has speaker notes (unless explicitly marked optional).
- No unresolved placeholder text such as "Click to add", "Lorem ipsum", "TODO" or "TBD".
- Text-box overflow estimate from characters, font size and box area.
- Image aspect ratio preserved; image bounds inside the slide.
- Template master/layout/theme XML hashes unchanged (generate mode).
- Edit ops that failed are reported.
- Renderer manifest missing fonts and blank preview pages are recorded as warnings when available.
- PDF page-crop figures can come from PyMuPDF or a Poppler fallback (`pdftotext -bbox-layout` + `pdftoppm` + Pillow); both are labelled real crops. DOCX embedded media is mapped to nearby captions; XLSX uses openpyxl or an OOXML XML fallback including merged headers.
- `contract_validation` checks mirrored output-contract keys against basic JSON-schema types/required/enum nested keys; type or enum mismatches are errors.
- Extraction is cached by an input content fingerprint; `--no-reuse-extraction` forces a fresh pass. Reused extraction is logged and keeps the same `source_index.json` / `figure_index.json`.
- `PPT_OCR_BUDGET_SEC` and `PPT_RENDER_BUDGET_SEC` cap worst-case OCR/render attempts; budget exhaustion is reported explicitly.

## Render status

| `render_status` | Meaning |
|---|---|
| `rendered` | Real PDF converted and one PNG per slide produced |
| `rendered_with_warnings` | Real PDF exists but page count or preview count differs |
| `pdf_rendered_preview_missing` | Real PDF exists, but PDF-to-PNG conversion failed |
| `proxy_only` | No Office renderer; Pillow layout proxies and a watermarked `layout_proxy_pdf` only, explicitly labelled |
| `render_unavailable` | No real render and no proxy produced |
| `skipped` | `--no-render` debug flag |

Never describe `proxy_only` previews or the watermarked proxy PDF as an Office render or as the final visual check. Real PDFs are additionally checked, when tools exist, with `pdfinfo` (page count), `pdffonts` (embedded fonts) and `pdftotext` (extractable page text); unavailability is recorded as a warning, not a pass. Every run also emits a runtime `page_gold_standard.json`/`.md` derived from actual checks and deck snapshots.

`preview_kind=office_render_images_pdf_assembled` means the previews came from a real Office image renderer and `presentation.pdf` was assembled from those real page images. `pdf_assembled_from_real_office_rendered_images` is recorded in `checks.render.warnings` so it is not confused with a native vector PDF export.
