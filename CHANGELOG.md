# Changelog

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
