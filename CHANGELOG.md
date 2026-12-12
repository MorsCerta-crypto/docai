# Release Notes

<!-- do not remove -->

## Unreleased

`visual_fields` reads image-only pages through the caller's vision model and returns fields keyed by physical page. Native text and the document revision remain intact. JSON schema descriptions now accept the built-in dictionary and list types.

`docx_to_pdf` checks the document package and runs LibreOffice in a fresh profile to preserve headers, styles and page layout.

`PgSchema` keeps the public constructor and separates the names of index tables from their columns.

## 1.1.3

- Preserve every physical PDF page, including blank and scanned pages, so late pages in long documents remain searchable and addressable.
- Load page images on demand and cache them by original revision, physical page and render settings. `max_pages` now limits preloaded images; its default of `0` leaves images unloaded.
- Apply document restrictions consistently to in-memory and PostgreSQL search and navigation. Remove the empty-search fallback, keep neighboring pages within the same revision, and check original-image access again when cached images are reopened.
- Include the original revision in unit and source identities. Image-loader callbacks now receive `version_id`; stored sources without an original revision remain unresolved.
- Generate all 14 library modules from notebooks, show code export flags explicitly, and include all 15 notebooks and document fixtures in the source distribution.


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
