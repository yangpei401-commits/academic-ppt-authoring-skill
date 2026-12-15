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
| `numeric_token_not_in_source` | `checks.numeric_audit.issues` | Slide number not allowed by that slide's evidence/locators/metadata; remove or correct it. A number from another page is not allowed. |
| `numeric_token_not_in_source_notes` | `checks.numeric_audit.issues` | Warning only; notes contain a number not found in per-slide evidence/metadata. |
| `table_cell_not_in_source` | `checks.numeric_audit.issues` | A table cell value is not present in a real source table cell; do not fabricate table data. |
| `claim_numeric_not_in_evidence` / `claim_direction_changed` | `checks.claim_fidelity.issues` | Authored paraphrase/translation changed a number or flipped increase/decrease; restore the quote's facts. |
| `claim_negation_added` / `claim_negation_dropped` | `checks.claim_fidelity.issues` | Warning: claim changed negation/limitation around a directional statement; review against the quote. |
| `deck_title_missing` / `deck_claim_missing` / `deck_bullet_missing` | `checks.deck_consistency.issues` | Built PPTX text does not contain planned content; check builder/engine or rerun. |
| `edit_unmatched_text_lines` | `verification` / `content_map` | Edit-mode final deck text not found verbatim in source; listed per slide as `unmatched_text`. |
| `ocr_budget_exhausted` | `source_index.warnings` | OCR stopped early; treat scanned-page coverage as partial. |
| `render_budget_exhausted` | `checks.render.errors` | Renderer attempts hit the total budget; render/export may be incomplete. |
| `figure_locator_unverified` | `checks.evidence.issues` | Figure label/caption not confirmed on the cited page; verify locator. |
| `blank_preview_page:N` | `checks.render.warnings` | Rendered page is nearly blank; inspect layout. |
| `renderer_manifest_missing_fonts` | `checks.render.warnings` | Renderer reported missing fonts; check visual substitution. |
| `resources_yaml_not_found` | `checks.resources.warnings` | `environment/resources.yaml` absent; PATH/known renderer discovery used. |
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
2. `checks.json`: evidence, claim fidelity, numeric/table audit, deck consistency, structural, render, resources, template.
3. `review_report.md`: advisory quality flags and next actions.
4. `build_report.json`: engine, warnings, ops, template integrity.
5. `run_log.md`: stage timing and exceptions.
6. `deck_diff.json` / `changes.md`: what changed in edit mode.

Do not mark a run complete merely because a PPTX exists. Complete requires the requested evidence, checks, render/export and template/edit requirements to pass or be explicitly satisfied.
