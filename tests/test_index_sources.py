import json, os, asyncpg
from docai.core import Doc, Page, Source
from docai.pg import PgSchema, PostgresIndexStore
from docai.search import asearch_units, atree_search
from pathlib import Path
from docai.read import read_doc
from docai.tree import DocIndex, build_tree


async def test_postgres_scopes_and_original_revisions():
    db = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
    try:
        await db.execute(r"""CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE TEMP TABLE documents (
    id text PRIMARY KEY, filename text DEFAULT 'invoice.pdf', org_id text, category text DEFAULT 'pricing', sha256 text DEFAULT ''
);
CREATE TEMP TABLE document_units (
    id text PRIMARY KEY, document_id text, org_id text, ordinal integer, page integer, version_id text, text text,
    locator text DEFAULT '', heading text DEFAULT 'Invoice', summary text DEFAULT '', category text DEFAULT 'pricing',
    metadata jsonb DEFAULT '{"parser_version":"parse-a"}',
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('german', text)) STORED
);
CREATE TEMP TABLE document_index_nodes (
    id text PRIMARY KEY, document_id text, org_id text, parent_id text, title text DEFAULT 'Invoice', summary text DEFAULT '',
    ordinal integer DEFAULT 0, level integer DEFAULT 0, unit_ids jsonb DEFAULT '[]', key_items jsonb DEFAULT '[]',
    page_start integer DEFAULT 1, page_end integer DEFAULT 2, tsv tsvector DEFAULT ''::tsvector
);
INSERT INTO documents (id, org_id) VALUES ('d1', 'org-a'), ('d2', 'org-a'), ('d3', 'org-b');
INSERT INTO document_index_nodes (id, document_id, org_id, unit_ids) VALUES
    ('root-1', 'd1', 'org-a', '["a1","a2","b1","b2"]'),
    ('root-2', 'd2', 'org-a', '["other"]'), ('root-3', 'd3', 'org-b', '["private"]');""")
        await db.executemany(r"""INSERT INTO document_units
    (id, document_id, org_id, ordinal, page, version_id, text) VALUES ($1,$2,$3,$4,$5,$6,$7)""", [
        ('a1', 'd1', 'org-a', 0, 1, 'A', 'Invoice A'), ('a2', 'd1', 'org-a', 1, 2, 'A', 'Total 119,00 EUR'),
        ('b1', 'd1', 'org-a', 0, 1, 'B', 'Invoice B'), ('b2', 'd1', 'org-a', 1, 2, 'B', 'Total 129,00 EUR'),
        ('other', 'd2', 'org-a', 0, 1, 'A', 'Other invoice'), ('private', 'd3', 'org-b', 0, 1, 'A', 'Private invoice')])
        schema = PgSchema(tenant_col='org_id', unit_version_col='version_id', unit_metadata_col='metadata')
        store = PostgresIndexStore(db, schema=schema, scope_where='d.org_id=$1', scope_params=['org-a'], document_ids=['d1', 'd2'])
        idx = DocIndex(store)
        old_source = Source(document_id='d1', unit_id='a2', version_id='A', page=2)
        original = await idx.resolve_source(old_source)
        assert original['unit']['text'] == 'Total 119,00 EUR'
        assert original['unit']['metadata']['parser_version'] == 'parse-a'
        neighbors = await idx.read(['a2'], context=2)
        assert {u['id'] for u in neighbors} == {'a1', 'a2'}
        assert {u['version_id'] for u in neighbors} == {'A'}
        narrowed = idx.restrict(['d1'])
        assert (await narrowed.outline('d1'))['nodes'][0]['unit_ids'] == ['a1', 'a2', 'b1', 'b2']
        assert (await narrowed.outline('d2'))['nodes'] == []
        assert {n['document_id'] for n in (await narrowed.browse())['nodes']} == {'d1'}
        assert (await narrowed.browse('d2'))['nodes'] == []
        assert {u['document_id'] for u in (await narrowed.resolve_ref('invoice'))['hits']} == {'d1'}
        assert {d['id'] for d in (await narrowed.snapshot())['accessible_documents']} == {'d1'}
        assert narrowed.restrict(['d1', 'd2', 'd3']).store.document_ids == ['d1']
        assert (await narrowed.restrict(['d2']).snapshot())['total'] == 0
        assert {u['document_id'] for u in await asearch_units(idx, 'invoice', document_ids=['d2'])} == {'d2'}
        assert (await atree_search(idx, 'ZZZXQJ998877', document_ids=['d2'])).units == []
        assert (await atree_search(idx, 'invoice', document_ids=['d3'])).units == []
        legacy = DocIndex(PostgresIndexStore(db, scope_where='d.org_id=$1', scope_params=['org-a']))
        assert (await legacy.resolve_source(old_source))['status'] == 'unresolved'
        native_doc = read_doc(Path(__file__).parent/'fixtures/documents/xberg-fixture.pdf',
            document_id='d1', version_id='A', mode='vision', max_pages=1)
        async def authorized_image(document_id, page, *, version_id):
            allowed = await db.fetchval(r"""SELECT EXISTS(
    SELECT 1 FROM documents d JOIN document_units u ON u.document_id=d.id
    WHERE d.id=$1 AND d.org_id='org-a' AND u.page=$2 AND u.version_id=$3)""", document_id, page, version_id)
            return native_doc.image_loader(document_id, page, version_id=version_id) if allowed else None
        cached_index = DocIndex.from_trees([build_tree(native_doc)], image_loader=authorized_image)
        cached_source = Source(document_id='d1', unit_id=native_doc.to_units()[0].id, version_id='A', page=1)
        assert (await cached_index.resolve_source(cached_source, include_image=True))['unit']['image']
        await db.execute("UPDATE documents SET org_id='org-b' WHERE id='d1'")
        assert (await idx.resolve_source(old_source, include_image=True))['status'] == 'unresolved'
        assert (await cached_index.resolve_source(cached_source, include_image=True))['status'] == 'unresolved'
    finally: await db.close()


async def test_postgres_store_with_jsonb_codec():
    db = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
    try:
        await db.set_type_codec('jsonb', encoder=json.dumps, decoder=json.loads, schema='pg_catalog')
        await db.execute(r"""CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE TEMP TABLE documents (id text PRIMARY KEY, filename text DEFAULT 'v.pdf', org_id text, category text DEFAULT '', sha256 text DEFAULT '');
CREATE TEMP TABLE document_units (
    id text PRIMARY KEY, document_id text, org_id text, ordinal integer, page integer, version_id text, text text,
    locator text DEFAULT '', heading text DEFAULT '', summary text DEFAULT '', category text DEFAULT '',
    metadata jsonb DEFAULT '{}', tsv tsvector GENERATED ALWAYS AS (to_tsvector('german', text)) STORED
);
CREATE TEMP TABLE document_index_nodes (
    id text PRIMARY KEY, document_id text, org_id text, parent_id text, title text DEFAULT '', summary text DEFAULT '',
    ordinal integer DEFAULT 0, level integer DEFAULT 0, unit_ids jsonb DEFAULT '[]', key_items jsonb DEFAULT '[]',
    page_start integer DEFAULT 1, page_end integer DEFAULT 1, tsv tsvector DEFAULT ''::tsvector
);
INSERT INTO documents (id, org_id) VALUES ('d1', 'org-a');""")
        schema = PgSchema.two_table(tenant_col='org_id', unit_version_col='version_id', unit_metadata_col='metadata')
        store = PostgresIndexStore(db, schema=schema, scope_where='d.org_id=$1', scope_params=['org-a'])
        doc = Doc(id='d1', filename='vertrag.pdf', version_id='rev-1',
            pages=[Page(1, '# 1. Scope\nService scope.', metadata=dict(src='native'))])
        await store.store(doc, metadata=dict(batch='b1'))
        nt = await db.fetchrow("SELECT jsonb_typeof(unit_ids) AS u, jsonb_typeof(key_items) AS k FROM document_index_nodes WHERE document_id='d1' LIMIT 1")
        mt = await db.fetchval("SELECT jsonb_typeof(metadata) FROM document_units WHERE document_id='d1' LIMIT 1")
        assert nt['u'] == 'array' and nt['k'] == 'array' and mt == 'object'
        res = await store.search('Service', limit=5)
        assert res['hits'] and res['hits'][0]['document_id'] == 'd1'
    finally: await db.close()
