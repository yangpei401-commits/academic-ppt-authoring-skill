# Failure catalog

| Signal | Where | Meaning and action |
|---|---|---|
| `case_json_missing` | `result.uncertainty` | `/input/case.json` absent; task.md or defaults used. Confirm case id and output contract. |
| `task_md_missing` | `result.uncertainty` | `/input/task.md` absent; constraints inferred from case.json/filenames. |
| `template_missing` | `partial_reasons` | No target template for generation; bare 16:9 deck used and template inheritance unverified. |
| `template_missing_fallback` | `partial_reasons` | Builder had to fall back to bare deck. |
| `template_master_changed` | `partial_reasons` | Master/layout/theme part hash changed. Inspect `template_integrity` in `checks.json`. |
| `edit_mode_without_starting_deck` | input warnings | Edit requested but no starting `.pptx` classified. Supply `--deck` or label the file clearly. |
| `edit_ops_empty` | `partial_reasons` | Edit mode but no structured/parsed op. Starting deck preserved unchanged. |
| `edit_ops_failed:N` | `partial_reasons` | One or more ops failed; see `build_report.ops` and `deck_diff`. |
| `edit_instruction_unparsed` | `exceptions` | Clause did not match conservative parser; not executed. Rephrase or provide structured `ops`. |
| `evidence_quote_not_found` | `checks.evidence.issues` | Quote not in extracted chunks. Fix source extraction or quote; do not paraphrase. |
| `slide_has_unverified_evidence` | `checks.evidence.issues` | At least one evidence item on a content slide is unverified. |
| `content_slide_missing_evidence` | `checks.evidence.issues` | Content slide has no evidence item; only allowed for title/source/appendix when marked optional. |
| `numeric_token_not_in_source` | `checks.numeric_audit.issues` | Slide number not found in source/evidence/metadata; remove or correct it. |
| `numeric_token_not_in_source_notes` | `checks.numeric_audit.issues` | Warning only; notes contain a number not found in source. |
| `slide_count_mismatch` | `checks.structural.issues` | Deck count differs from exact requested count. |
| `missing_speaker_notes` | `checks.structural.issues` | A slide lacks notes; add notes in workorder. |
| `unresolved_placeholder_text` | `checks.structural.issues` | Text contains "Click to add", "Lorem ipsum", "TODO", "TBD". |
| `figure_missing` / `figure_insert_failed` | `partial_reasons` | Figure path missing or insertion failed; no fabricated replacement. |
| `table_insert_failed` | `build_report.warnings` | Native table insertion failed; inspect deck. |
| `office_renderer_not_found` | `checks.render.warnings` | No LibreOffice/office-renderer found. Install or set `OFFICE_RENDERER_BIN`/`OFFICE_RENDERER_CMD`. |
| `renderer_exit_N` | `checks.render.errors` | Renderer command failed; try a supported invocation or set `OFFICE_RENDERER_CMD`. |
| `pillow_or_pptx_unavailable_for_proxy` | `checks.render.errors` | Neither Pillow nor python-pptx is available for layout proxies; result is `render_unavailable`. |
| `render_status:proxy_only` | `partial_reasons` | Previews are layout proxies, not Office renders. |
| `using_standard_library_fallback` | `build_report.warnings` | `python-pptx` unavailable; pure OOXML fallback used. Deck is valid but degraded. |

## Triage order

1. `result.json`: `status`, `compliance_checks.partial_reasons`, `exceptions`, `uncertainty`.
2. `checks.json`: evidence, numeric, structural, render, template.
3. `build_report.json`: engine, warnings, ops, template integrity.
4. `run_log.md`: stage timing and exceptions.
5. `deck_diff.json` / `changes.md`: what changed in edit mode.

Do not mark a run complete merely because a PPTX exists. Complete requires the requested evidence, checks, render/export and template/edit requirements to pass or be explicitly satisfied.
