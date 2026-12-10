"""Vectorless document intelligence with text-based and vision-based PageIndex

# docai

> Vectorless document intelligence with text-based and vision-based PageIndex.

`docai` reads documents, builds hierarchical PageIndex trees, retrieves evidence by reasoning over outlines and BM25, extracts source-grounded schemas, diffs revisions, and works with Office files (`.docx` via `oxml`, `.xlsx` via `oxl`) without vector databases or embeddings.

Every reading, indexing, search, extraction, and review call lets you pick `mode="text"` (native text and structure) or `mode="vision"` (rendered page images sent straight to a multimodal LLM, no OCR required)."""

__version__ = "1.1.2"

from .core import *
from .read import *
from .llm import *
from .tree import *
from .search import *
from .ground import *
from .extract import *
from .diff import *
from .office import *
from .review import *
from .cli import *
from .pg import *
