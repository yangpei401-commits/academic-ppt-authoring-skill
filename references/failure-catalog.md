# Failure catalog

| Signal | Where | Meaning and action |
|---|---|---|
| `case_json_missing` | `result.uncertainty` | `/input/case.json` absent; task.md or defaults used. Confirm case id and output contract. |
| `task_md_missing` | `result.uncertainty` | `/input/task.md` absent; constraints inferred from case.json/filenames. |
| `template_missing` | `partial_reasons` | Task/case references a template but none was found; bare 16:9 deck used and template inheritance unverified. |
| `template_missing_fallback` | `partial_reasons` | Builder had to fall back to bare deck, only when a template was requested. |
| `template_unusable_fallback` / `template_unusable_fallback_bare` | `partial_reasons` / `build_report.warnings` | Template existed but could not be opened; clean 16:9 deck used and `template_fallback` records the reason. |
| `layout_proxy_pdf_not_office_render` / `preview_kind=layout_proxy_pdf` | `checks.render.warnings` / `render` | No Office renderer; previews and PDF are watermarked layout proxies, not real Office output. |
| `pdf_font_not_embedded` / `rendered_page_count_mismatch` / `pdfinfo_page_count_mismatch` | `checks.render.warnings` | Post-render PDF checks found missing font embedding or page-count mismatch; inspect with a real renderer. |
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
| `figure_path_outside_allowed_roots` | validation/build warnings | Authored figure path escapes input/work/source roots; move it under an allowed root or set `PPT_ALLOW_EXTERNAL_FIGURES=1` only for a trusted caller. |
| `xlsx_xml_fallback` / `xlsx_multiple_sheets` / `xlsx_merged_cells_filled` | `source_index.documents.warnings` | openpyxl unavailable or failed; OOXML XML fallback used; multiple sheets were extracted as separate tables; merged-cell values were filled from the top-left cell. |
| `docx_image_unsupported` / `docx_image_extraction_failed` | `source_index.warnings` | DOCX media is EMF/WMF or malformed; no image inserted. |
| `pdftoppm_page_crop` / `poppler_page_crop_failed` | `figure_index` / warnings | Poppler fallback used or failed; check `pdftotext`/`pdftoppm`/Pillow availability. |
| `edited_claim_bullets_missing` / `edited_claim_missing` | `checks.deck_consistency` | `edited_claims` op did not land in final PPTX; inspect op results/build engine. |
| `edited_claims_verify_exception` | `checks.evidence.issues` | `edited_claims` validation crashed; inspect workorder shape and logs. |
| `contract_validation_failed` | `checks.contract_validation` / `partial_reasons` | Mirrored output_contract value type or nested required key mismatches the schema; inspect issue paths. |
| `contract_required_key_missing` / `contract_type_mismatch` | `checks.contract_validation.issues` | Contract mapping produced a missing/wrong-typed value. |
| `slide_count_mismatch` | `checks.structural.issues` | Deck count differs from exact requested count. |
| `missing_speaker_notes` | `checks.structural.issues` | A slide lacks notes; add notes in workorder. |
| `unresolved_placeholder_text` | `checks.structural.issues` | Text contains "Click to add", "Lorem ipsum", "TODO", "TBD". |
| `figure_missing` / `figure_insert_failed` | `partial_reasons` | Figure path missing or insertion failed; no fabricated replacement. |
| `chart_value_not_in_source_table` | `checks.numeric_audit.issues` | A plotted chart value is not in the cited source table; do not invent chart data. |
| `chart_insert_failed` | `build_report.warnings` | Native chart insertion failed; inspect chart object and deck. |
| `chart_downgraded_to_table_in_fallback` | `build_report.warnings` | Stdlib fallback cannot emit a chart part; data is preserved as a native table. |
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
