# Changelog

## 0.6.0 — 2026-12-21

- Runtime page-level gold standard: `page_gold_standard.json` and `page_gold_standard.md` are now generated for every run from the actual workorder, evidence map, checks, render and final deck snapshot, with per-slide claims, evidence anchors, expected numbers, visual bindings, notes, preview links and check flags; both are exposed in `result.json` and contract aliases.
- Honest proxy export: when no Office renderer is available, the Pillow layout proxy also assembles a watermarked PDF (`layout_proxy_pdf_not_office_render`); it is explicitly labelled `preview_kind=layout_proxy_pdf` and never reported as a real Office render.
- Renderer verification: real PDFs get `pdfinfo`/`pdffonts`/`pdftotext` post-render checks (page count, embedded fonts, extracted text pages), renderer attempt logs, and honest warning-only status when checks are unavailable.
- Template robustness: invalid/unreadable templates fall back to a clean 16:9 deck with an explicit `template_fallback` record; template slot inventory and theme/font metadata are reported in `build_report.json`, `checks.json` and `result.json`.
- Edit operations: `insert_slide`, `replace_image`, `reorder_slides`, `translate_slide` and `adapt_audience` are supported as explicit or structured ops; natural-language translation/audience requests without authored text remain `requires_authored_rewrite` instead of being guessed.
- Content and visual quality: conservative binding of one real source table/chart to a content slide; charts support pie/axis labels/units/data labels; figures get alt text from captions; presenter notes cover more roles; review report adds title, bullet-count, notes, table-density and chart-axis checks.
- Verification depth: claim fidelity adds unit, association-vs-causation and modality-strength warnings; numeric audit canonicalizes comma/percent/parenthetical forms; PDF table extraction drops caption/source chrome rows; source text is scanned for prompt-injection-like instructions without altering evidence.
- Observability/security: extraction cache records hit/miss reason and extractor options in `result.json`; `stage_timings`, `tool_versions`, `renderer_attempts`, `warnings_summary`, `artifact_manifest.json` with checksums and `path_self_check` are emitted; `result.json` now includes `page_gold_standard`, `artifact_manifest`, `stage_timings`, `tool_versions`, `cache` and `warnings_summary`.
- Contract validation now supports nested `oneOf`/`anyOf`/`allOf`, `pattern`, `minLength`/`maxLength`, `minimum`/`maximum`, `minItems`/`maxItems`, `const`, and top-level `additionalProperties:false`; AB metrics include page-gold, artifact, cache, render and edit-diff fields.
- Expanded self-tests cover extended edit parsing, claim modality/units, contract keywords, runtime page gold, proxy PDF and a fake Office renderer; docs, versions and examples updated to 0.6.0.

## 0.5.0 — 2026-12-21

- Native editable charts: the deterministic planner binds a `chart` from numeric columns of a real extracted source table when the task asks for a chart/plot; `pptx_kit` emits native column/line charts; `chart` categories/series are schema-checked and every plotted value is audited against the source table (`chart_value_not_in_source_table`); stdlib fallback preserves bound data as a native table with `chart_downgraded_to_table_in_fallback`.
- Table extraction: DOCX XML fallback now extracts real tables; PDF tables use optional `pdfplumber` or a conservative `pdftotext -layout` fallback; all table paths feed the same row-level audit.
- Numeric audit is stricter: removed the blanket 1–40 allowlist; page labels and per-slide ids are tracked explicitly, and chart values are included in the audit summary.
- Page-count handling: deterministic planner accepts 1–100 requested slides instead of silently clamping to 3–20; exact slide-count enforcement applies in edit mode too.
- Extraction cache: `source_index.json`/`figure_index.json` are reused when the input content fingerprint matches; `--no-reuse-extraction` forces re-extraction.
- Edit reliability: a mid-edit exception restores the starting deck and records an explicit failure; title/slot discovery now handles named placeholders and bare textbox titles, including snapshot/structural title detection.
- Citations: literal DOI/arXiv/PMID identifiers found in source text are recorded per document and shown on the sources slide; no identifiers are invented.
- Contract validation adds enum checks; page skeletons, a baseline-vs-Skill machine metric comparator (`benchmark_ab.py`), and expanded tests/documentation added.

## 0.4.0 — 2026-12-16

- Reorganized `SKILL.md` around a quality-first authoring path (packet → agent-written workorder → validate → build) with a concrete page-writing recipe for titles, claims, support bullets and speaker notes; the deterministic one-command pipeline remains the fast fallback.
- Claim-derived titles now prefer a complete leading clause and avoid mid-phrase truncation; added regression examples for English titles that previously ended on "with ..." or "in this synthetic ...".
- Support-bullet fallback rejects unrelated adjacent-section sentences using topic-token overlap and excludes Abstract summaries unless the slide itself is Abstract; same-chunk/same-section support is unchanged.
- Structural checks now also flag overlapping text boxes and tiny non-title text; overlap/tiny-text warnings are included in `checks.json` and `review_report`.
- Template absence now affects status only when the task/case actually references a template (`template_requested`); bare-deck runs for template-free tasks are no longer marked partial solely for that reason.
- Added `references/gain-measurement.md` (four-equal A/B protocol, page-level machine metrics, local regression entry points), `references/innovation-boundaries.md` (baseline comparison and capability boundaries), an illustrative page-level gold-standard checklist, and refreshed README/SUBMISSION documentation.
- Frontmatter name aligned to the runtime install name `weekly-skill`; no binary artifacts added to the package.

## 0.3.0 — 2026-12-15

- Added Poppler-only PDF page-crop fallback (`pdftotext -bbox-layout` + `pdftoppm` + Pillow), caption search inside merged bbox blocks, and configurable per-page caption cap; verified locally without PyMuPDF.
- Added DOCX embedded-image extraction with nearby Figure/Table captions and detailed locators; XLSX extraction now works without openpyxl via OOXML XML fallback, including shared strings, inline strings, multiple sheets and merged-cell header fill.
- Added edit-mode `edited_claims`: optional new claim/bullets/notes with verbatim evidence are converted to ops, then checked by evidence, claim-fidelity, numeric-audit and actual-deck consistency; `validate_workorder.py` validates them before building.
- Deterministic planner now derives claim-informed slide titles instead of generic "Key finding N", adds distinct-title dedupe, and produces role-aware presenter notes with transitions, caveats and likely Q&A.
- Authoring packet has a global char budget (`--max-total-chars`, default 30000), task-keyword prioritization and `packet_truncated` / omitted-sections metadata.
- Bare primary decks now get restrained accent chrome; standard-library fallback renders real OOXML tables instead of flattening them to text lines.
- Added media-path allowlist (`input`/work/source roots; `PPT_ALLOW_EXTERNAL_FIGURES=1` override) for generated/edited figures and validation.
- Added schema-aware `output_contract` validation (`contract_validation`, nested required keys and type checks), actionable review-report `fix` fields, and shipped `scripts/self_test.py` with fast and `--full` modes.
- Updated local smoke fixture to keep the synthetic figure inside the input root and refreshed docs/tests.

## 0.2.0 — 2026-12-15

- Added controlled paraphrase/translation contract: verbatim `evidence.quote`, verified claim numbers/direction/negation, `verify_claim_grounding`.
- Added Agent authoring workflow: `prepare_authoring_packet.py`, `validate_workorder.py`, `references/authoring-playbook.md`.
- Added semantic edit operations `set_claim`, `delete_bullet`, `compress_slide`; multi-slide ranges and whole-deck `replace_text` scope.
- Numeric audit is per-slide evidence + metadata; table cells are audited against real source table cells.
- Added actual-deck vs plan consistency check (`deck_consistency.json`) and edit-mode snapshot-to-source mapping.
- Added OCR/render total time budgets and `environment/resources.yaml` discovery.
- Added review/survey and theory slide-role sequences, diversity scoring, early-title scoring, and same-section/adjacent support selection.
- Added labelled real PDF page crops for vector/multi-panel figures, figure locator verification, renderer manifest missing-font warnings and blank-preview detection.
- Added advisory `review_report.py`, extra `result.json` fields/contract aliases, LICENSE and edit-op example.

## 0.1.0 — 2026-12-14

- Initial deterministic pipeline: template-aware PPTX generation, part-level editing, standard-library OOXML fallback, evidence/numeric/structural checks, version/rollback, Office-render/image-only export handling and local smoke test.
