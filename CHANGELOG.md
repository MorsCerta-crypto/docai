# Release Notes

<!-- do not remove -->

## 1.1.1

- Use `docai.ground.field_matches` on indexed units to extract named regex groups with the source quote and character offsets in the original text. A single plain-text input has a text locator. PDF units retain their physical page number.

## 1.0.2

- Replaced direct git URL for `oxl` in `[project.optional-dependencies].office` with standard PEP 508 requirement `oxl>=0.1.0` (retaining `[tool.uv.sources]` for standalone development) so index-installed wheels resolve cleanly under `uv`.

## 1.0.1

- Added `asearch_units` to `docai.search` and `astructure_checklist`, `parse_register_rows`, `aextract_register`, `extract_precedence_from_text`, and `aextract_precedence` to `docai.review`.
- Extended `reconcile_register` with `register_document_id` exclusion and `unlisted` file tracking, and added optional `context` and `precedence_rules` parameters to `arun_question`/`arun_checklist`.

## 1.0.0

- Complete vectorless rebuild as a public `fastship` library with 11 numbered literate notebooks (`00_core` through `10_cli`) in a strictly ascending import DAG.
- Dual-mode PageIndex architecture (`mode="text"` and `mode="vision"`) selectable on every read, tree, search, ask, extract, and review call.
- Replaced `python-docx` with `oxml` + `mdhtml2docx` and `openpyxl` with `oxl`; kept `render_pdf` (`reportlab`) as an optional `[pdf]` utility.
- Removed embeddings, vector stores, `eu_providers`, `rules`, `boto3`, `httpx`, `sentence-transformers`, and `pandas`.
- Added hand-written `docai/skill.py` (`pyskills` entry point) and `AnswerDotAI/workflows` (`ship-ci`, `ship-docs`).
