"""Vectorless document intelligence with dual-mode PageIndex (`mode="text"` or `mode="vision"`), quote grounding, revision diffs, and OOXML tools (`oxml` + `oxl`).

No vector DBs or embeddings. Reading, tree, search, extraction, and review calls accept `mode="text"` (extracted text/structure) or `mode="vision"` (rendered page images straight to a multimodal LLM, no OCR needed).

- install: `uv add docai`; extras: `[llm]` (`python-fastllm`), `[office]` (`oxml`, `mdhtml2docx`, `oxl`), `[pdf]` (`mdhtml`, `typst`, `pypdf`), `[mcp]` (`mcpmini`)
- import: `import docai` or `from docai import read_doc, build_tree, build_index, tree_search, ask, extract, verify_quote, diff_docs`
- `llm` arg: any sync/async callable `(prompt, schema?, images?)` or `python-fastllm` model string; `llm=None` runs deterministic/BM25 paths

### Modules (strict ascending DAG `00` -> `11`)

Module|Role|Key APIs
-|-|-
`doc(docai.core)`|Zero-dep types|`Mode`, `Page`, `Doc`, `Unit`, `TreeNode`, `Source`, `Quote`, `stable_id`, `norm_ws`, `path_categories`
`doc(docai.read)`|Read & rasterize|`read_doc`/`aread_doc`, `read_xlsx_doc` (`oxl`), `read_docx_doc` (`oxml`), `Doc.page_images`, `render_pages`, `render_page_image`, `render_page_image_cached`, `prepare_image`, `inspect_archive`, `text_quality`
`doc(docai.llm)`|LLM bridge|`call_llm`/`acall_llm(prompt, llm=..., schema=..., images=...)`, `amap_llm`, `extract_json`, `coerce_schema`
`doc(docai.tree)`|PageIndex trees|`build_tree`/`abuild_tree`, `Doc.tree`, `DocTree` (`.to_markdown()`, `.save()`, `.load()`), `verify_tree`, `split_large_nodes`, `optimize_tree`, `asummarize_tree`, `DocIndex`, `IndexStore`, `MemoryIndexStore`, `build_index`
`doc(docai.search)`|Vectorless search|`bm25_search`, `tree_search`/`atree_search`, `ask`/`aask`, `Doc/DocTree/DocIndex.{search,ask}`, `SearchResult`, `Answer`
`doc(docai.ground)`|Quote grounding|`verify_quote`, `find_fuzzy_span`, `locate_quote`, `extract_grounded`, `reconcile_pages`
`doc(docai.extract)`|Extraction|`extract`/`aextract(doc, schema, mode=..., tree=...)`, `classify`, `split_doc`, `Doc.{extract,classify,split}`
`doc(docai.diff)`|Version diffs|`diff_docs`, `Doc.diff`, `affected_quotes`, `diff_docx` (`oxml.compare`), `diff_xlsx` (`oxl`)
`doc(docai.office)`|Office & forms|`sanitize_ooxml`, `render_docx` (`mdhtml2docx`/`oxml`), `render_xlsx` (`oxl`), `render_pdf` (`mdhtml`/`typst`), `detect_form_fields`, `fill_form`, `pack_zip`
`doc(docai.review)`|Checklist/contract|`checklist_templates` (DE/EN BGB/VOB, FIDIC), `run_checklist`/`run_question`, `reconcile_register`, `resolve_precedence`, `export_review_xlsx`
`doc(docai.cli)`|CLI & MCP|`docai {read,tree,search,ask,diff} PATH [--mode text|vision]`, `create_mcp`, `docai-mcp`
`doc(docai.pg)`|PostgreSQL store|`PgSchema` (`two_table`, `single_table`), `PostgresIndexStore` (`.store()`, `.asummarize_document()`, `.search()`, `.outline()`, `.read()`, `.find_similar()`), `pg_index`, `fts_sql`, `german_fts_sql`

### Workflows

- text PageIndex: `d = read_doc(p); t = d.tree(llm=m); d.ask(q, llm=m, mode='text')`
- vision PageIndex: `d = read_doc(p, mode='vision'); t = d.tree(llm=m, mode='vision'); d.ask(q, llm=m, mode='vision')`
- per-call switch: load `Doc` once, call `d.ask(q1, mode='text')` or `d.ask(q2, mode='vision')` (`Doc.page_images` rasterizes PDF pages lazily via `fastpdfium`)
- multi-doc package: `idx = build_index(docs, llm=m, mode=...)`; implement `IndexStore` to back `DocIndex` with a host DB
- Office forms: `plan = detect_form_fields(name, b); out, diff = fill_form(name, b, plan, vals)` (protects formulas; recalculates `.xlsx` via `oxl`)
"""

__all__ = []
