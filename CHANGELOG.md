# Changelog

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
