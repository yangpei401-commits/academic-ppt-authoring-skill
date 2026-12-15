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

## Numeric audit

Numeric tokens are extracted from slide `title`, `claim`, `bullets` and `notes`.

Allowed tokens come from:

- source chunks,
- evidence quotes and locators,
- real figure locators/captions,
- task metadata such as title, audience, case id, footer,
- source document names,
- small integers `1..40` for slide/role numbering.

Numbers in the slide's own claim/title are **not** added to the allowed set, so a fabricated number in a claim is flagged. Errors have severity `error`; note-only issues have `warning`.

## Structural checks

- Exact slide count when the task requires it.
- Every slide has a title; every content slide has speaker notes (unless explicitly marked optional).
- No unresolved placeholder text such as "Click to add", "Lorem ipsum", "TODO" or "TBD".
- Text-box overflow estimate from characters, font size and box area.
- Image aspect ratio preserved; image bounds inside the slide.
- Template master/layout/theme XML hashes unchanged (generate mode).
- Edit ops that failed are reported.

## Render status

| `render_status` | Meaning |
|---|---|
| `rendered` | Real PDF converted and one PNG per slide produced |
| `rendered_with_warnings` | Real PDF exists but page count or preview count differs |
| `pdf_rendered_preview_missing` | Real PDF exists, but PDF-to-PNG conversion failed |
| `proxy_only` | No Office renderer; Pillow layout proxies only, explicitly labelled |
| `render_unavailable` | No real render and no proxy produced |
| `skipped` | `--no-render` debug flag |

Never describe `proxy_only` previews as an Office render or as the final visual check.

`preview_kind=office_render_images_pdf_assembled` means the previews came from a real Office image renderer and `presentation.pdf` was assembled from those real page images. `pdf_assembled_from_real_office_rendered_images` is recorded in `checks.render.warnings` so it is not confused with a native vector PDF export.
