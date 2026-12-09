import ast, inspect
from pathlib import Path
import docai

ORDER = ['core', 'read', 'llm', 'tree', 'search', 'ground', 'extract', 'diff', 'office', 'review', 'cli', 'pg']
FORBIDDEN_IMPORTS = {'boto3', 'sentence_transformers', 'docx', 'openpyxl', 'pandas'}
FORBIDDEN_WORDS = ('EmbeddingConfig', 'BedrockTitan', 'XbergEmbeddingAdapter', 'eu_providers', 'SentenceTransformer')


def test_ascending_import_dag():
    pkg = Path(docai.__file__).parent
    rank = {name: i for i, name in enumerate(ORDER)}
    for name in ORDER:
        tree = ast.parse((pkg / f'{name}.py').read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith('docai.'):
                target = node.module.split('.')[1]
                assert target in rank, f'Unexpected internal import {target!r} in {name}.py'
                assert rank[target] < rank[name], f'Non-ascending import: {name} -> {target}'
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split('.')[0] not in FORBIDDEN_IMPORTS, f'Forbidden dep {alias.name} in {name}.py'
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split('.')[0] not in FORBIDDEN_IMPORTS, f'Forbidden dep {node.module} in {name}.py'


def test_vectorless_and_no_legacy_symbols():
    pkg = Path(docai.__file__).parent
    for name in ORDER:
        txt = (pkg / f'{name}.py').read_text()
        for bad in FORBIDDEN_WORDS: assert bad not in txt, f'Legacy symbol {bad!r} in {name}.py'
        assert 'embed' not in Path(pkg / f'{name}.py').name


def test_dual_mode_contract():
    for fn in (docai.aread_doc, docai.abuild_tree, docai.asummarize_tree, docai.abuild_index,
        docai.atree_search, docai.aask, docai.aextract_grounded, docai.aextract,
        docai.aclassify, docai.aclassify_pages, docai.asplit_doc, docai.arun_question, docai.arun_checklist):
        sig = inspect.signature(fn)
        assert 'mode' in sig.parameters, f'{fn.__name__} missing `mode` parameter'
        assert sig.parameters['mode'].default == 'text', f'{fn.__name__} `mode` should default to "text"'
