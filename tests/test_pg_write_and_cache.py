import json
from types import SimpleNamespace
import pytest
from docai.core import Doc, Page
from docai.pg import PgSchema, PostgresIndexStore
from docai.read import VisionConfig, clear_page_image_cache, render_page_image_cached


class _TxConn:
    def __init__(self, log): self.log, self.tx_count = log, 0
    async def fetch(self, sql, *params):
        self.log.append(('fetch', sql, list(params)))
        return []
    async def execute(self, sql, *params): self.log.append(('exec', sql, list(params)))
    def transaction(self):
        conn = self
        class _Tx:
            async def __aenter__(self): conn.tx_count += 1
            async def __aexit__(self, *exc): return False
        return _Tx()


class _FakeSession:
    def __init__(self, log): self.log = log
    async def execute(self, stmt, bind):
        self.log.append((str(stmt), dict(bind)))
        return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: []))


@pytest.mark.asyncio
async def test_store_two_table_atomic_tx_metadata_and_conn_override(monkeypatch):
    log = []
    db = _TxConn(log)
    schema = PgSchema.two_table(tenant_col='org_id', tenant_cast='::uuid', unit_version_col='version_id', unit_metadata_col='metadata')
    store = PostgresIndexStore(db, schema=schema, scope_params=['11111111-1111-1111-1111-111111111111'])
    doc = Doc(id='d1', filename='vertrag.pdf', version_id='rev-1',
        pages=[Page(1, '# 1. Scope\nService scope.', metadata=dict(src='native')), Page(2, '# 2. Price\n100 EUR.')])
    res = await store.store(doc, metadata=dict(batch='b1'))
    assert res == dict(document_id='d1', units=2, nodes=3) and db.tx_count == 1
    assert log[0][1] == 'DELETE FROM document_index_nodes WHERE org_id=$1::uuid AND document_id=$2'
    assert log[1][1] == 'DELETE FROM document_units WHERE org_id=$1::uuid AND document_id=$2'
    unit_inserts = [e for e in log if e[1].startswith('INSERT INTO document_units')]
    node_inserts = [e for e in log if e[1].startswith('INSERT INTO document_index_nodes')]
    assert len(unit_inserts) == 2 and len(node_inserts) == 3
    assert '::text::jsonb' in unit_inserts[0][1] and '::text::jsonb' in node_inserts[0][1]
    assert json.loads(unit_inserts[0][2][-1])['batch'] == 'b1'
    assert json.loads(unit_inserts[0][2][-1])['src'] == 'native'
    # Explicit conn bypasses self.db.transaction() and works with SQLAlchemy AsyncSession
    monkeypatch.setitem(__import__('sys').modules, 'sqlalchemy', SimpleNamespace(text=lambda s: s))
    sa_log = []
    await store.store(doc, conn=_FakeSession(sa_log))
    assert db.tx_count == 1 and any('CAST(:p' in sql and 'AS uuid)' in sql and 'AS text) AS jsonb)' in sql for sql, _ in sa_log)
    assert all('::jsonb' not in sql for sql, _ in sa_log)


@pytest.mark.asyncio
async def test_store_single_table_int_ids_parent_links_and_validation():
    log = []
    async def db(sql, params):
        log.append((sql, list(params)))
        return []
    schema = PgSchema.single_table(tenant_col='group_id', unit_metadata_col='meta_data')
    store = PostgresIndexStore(db, schema=schema, scope_params=[42])
    doc = Doc.from_pages(['# Section A\nAlpha text.', '# Section B\nBeta text.'], filename='memo.pdf', id='7')
    async def llm(prompt, schema=None, images=None): return 'LLM summary'
    res = await store.store(doc, metadata=dict(render_mode='text'), llm=llm)
    assert res == dict(document_id='7', units=2, nodes=3)
    deletes = [s for s, _ in log if s.startswith('DELETE')]
    assert deletes == ['DELETE FROM document_index_nodes WHERE group_id=$1 AND document_id=$2']
    inserts = [(s, p) for s, p in log if s.startswith('INSERT INTO document_index_nodes')]
    assert len(inserts) == 5 and all(p[1] == 7 and p[2] == 42 for _, p in inserts)
    assert sum(p[3] == 'node' for _, p in inserts) == 3 and sum(p[3] == 'unit' for _, p in inserts) == 2
    assert all(p[4] is not None for _, p in inserts if p[3] == 'unit')
    with pytest.raises(ValueError, match='Invalid document id'): await store.store(Doc.from_text('x', id='not-an-int'))
    with pytest.raises(ValueError, match='requires tenant'): await PostgresIndexStore(db, schema=schema).store(doc)


@pytest.mark.asyncio
async def test_asummarize_document_respects_max_nodes_min_units_and_scope():
    log = []
    async def db(sql, params):
        log.append((sql, list(params)))
        if sql.startswith('SELECT') and "node_type='unit'" in sql:
            return [dict(id='u1', document_id=7, ordinal=0, locator='Page 1', page=1, heading='A', text='Alpha text', summary=''),
                dict(id='u2', document_id=7, ordinal=1, locator='Page 2', page=2, heading='B', text='Beta text', summary='')]
        if sql.startswith('SELECT') and "node_type='node'" in sql:
            return [dict(id='n0', document_id=7, parent_id=None, ordinal=0, level=0, title='Doc', summary='old0', key_items='[]', unit_ids='[]', page_start=1, page_end=2),
                dict(id='n1', document_id=7, parent_id='n0', ordinal=0, level=1, title='A', summary='old1', key_items='[]', unit_ids='["u1"]', page_start=1, page_end=1),
                dict(id='n2', document_id=7, parent_id='n0', ordinal=1, level=1, title='B', summary='old2', key_items='[]', unit_ids='["u2"]', page_start=2, page_end=2)]
        return []
    store = PostgresIndexStore(db, schema=PgSchema.single_table(tenant_col='group_id'), scope_params=[5], document_ids=[7])
    async def llm(prompt, schema=None, images=None): return 'New summary'
    assert await store.asummarize_document(99, llm=llm) == 0
    assert await store.asummarize_document(7, llm=llm, min_units=5) == 0
    updated = await store.asummarize_document(7, llm=llm, max_nodes=2)
    assert updated == 2
    updates = [(s, p) for s, p in log if s.startswith('UPDATE')]
    assert len(updates) == 2 and {p[2] for _, p in updates} == {'n0', 'n1'}
    assert all("node_type='node'" in s and 'node_id=$3' in s and p[3] == 'New summary' for s, p in updates)


def test_render_page_image_cached_hits_policy_keys_sha256_and_lru(monkeypatch):
    clear_page_image_cache()
    calls = []
    def fake_render(data, mime_type, page=1, *, dpi=150, max_dim=1568, policy=None):
        calls.append((data, page, dpi, max_dim, policy))
        return f'{data.decode()}:p{page}:d{dpi}'.encode(), 'image/jpeg'
    monkeypatch.setattr('docai.read.render_page_image', fake_render)
    r1 = render_page_image_cached(b'aaaa', 'application/pdf', page=1, max_entries=2)
    r2 = render_page_image_cached(b'aaaa', 'application/pdf', page=1, max_entries=2)
    assert r1 == r2 and len(calls) == 1
    # Same byte length, different content -> SHA-256 distinguishes them
    r3 = render_page_image_cached(b'bbbb', 'application/pdf', page=1, max_entries=2)
    assert r3 != r1 and len(calls) == 2
    # Refresh 'aaaa' so 'bbbb' becomes LRU, then insert third key with different policy
    assert render_page_image_cached(b'aaaa', 'application/pdf', page=1, max_entries=2) == r1 and len(calls) == 2
    p_hi = VisionConfig(dpi=200, max_width=1024)
    r4 = render_page_image_cached(b'aaaa', 'application/pdf', page=1, policy=p_hi, max_entries=2)
    assert r4[0] == b'aaaa:p1:d200' and len(calls) == 3
    # 'aaaa' (default) is still cached, 'bbbb' was evicted
    assert render_page_image_cached(b'aaaa', 'application/pdf', page=1, max_entries=2) == r1 and len(calls) == 3
    render_page_image_cached(b'bbbb', 'application/pdf', page=1, max_entries=2)
    assert len(calls) == 4
    clear_page_image_cache()


@pytest.mark.asyncio
async def test_search_uses_single_node_hits_cte_and_indexable_trgm_predicates():
    log = []
    async def db(sql, params):
        log.append((sql, list(params)))
        return []
    single = PostgresIndexStore(db, schema=PgSchema.single_table(tenant_col='group_id'), scope_params=[7])
    await single.search('Kündigungsfrist', limit=10)
    sql, params = log[-1]
    assert 'WITH node_hits AS (' in sql and ', matched AS (' in sql
    assert 'EXISTS (SELECT 1 FROM' not in sql
    assert "COALESCE(u.summary, '') ILIKE" not in sql and "COALESCE(n.summary, '') ILIKE" not in sql
    assert 'u.summary ILIKE' in sql and 'n.summary ILIKE' in sql
    assert '$2 <% u.title' in sql and '$2 <% n.title' in sql and "n.node_type='node'" in sql
    assert params[0] == 7 and params[1] == 'Kündigungsfrist'

    two = PostgresIndexStore(db, schema=PgSchema.two_table(tenant_col='org_id'), scope_params=['org-1'])
    await two.search('Haftung', categories=['legal'], document_id='d1')
    sql2, _ = log[-1]
    cte_part, outer_part = sql2.split(', matched AS (', 1)
    assert 'u.category' not in cte_part and 'n.category' not in cte_part and 'u.category = ANY(' in outer_part
    assert 'n.document_id=$2' in cte_part

    await single.search('')
    assert 'WITH node_hits AS (' not in log[-1][0]


@pytest.mark.asyncio
async def test_atree_search_prioritizes_bm25_hits_beyond_catalog_limit_and_pages_outline():
    from docai.search import atree_search
    from docai.tree import DocIndex, build_tree

    trees = []
    for i in range(1, 51):
        did = f'doc-{i:03d}'
        body = '# Vertrag\nSonderkündigungsklausel beträgt 14 Tage.' if i == 48 else f'# Akte {i}\nStandardtext Nummer {i}.'
        trees.append(build_tree(Doc.from_pages([body], filename=f'{did}.pdf', id=did)))
    idx = DocIndex.from_trees(trees)
    seen = []

    async def nav_llm(prompt, schema=None, images=None):
        seen.append(prompt)
        if len(seen) == 1: return dict(action='outline', document_id=None, offset=40, limit=10)
        return dict(action='finish', unit_ids=[], reasoning='checked catalog paging')

    res = await atree_search(idx, 'Sonderkündigungsklausel', llm=nav_llm, max_rounds=3)
    cat = res.trace[0]['result']
    assert len(cat['documents']) == 40 and cat['total'] == 50 and cat['has_more'] is True and cat['next_offset'] == 40
    assert cat['documents'][0]['document_id'] == 'doc-048'
    paged = res.trace[2]['result']
    assert len(paged['documents']) == 10 and paged['documents'][0]['document_id'] == 'doc-041' and paged['next_offset'] is None
    assert res.units and res.units[0]['document_id'] == 'doc-048'
