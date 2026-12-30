import asyncio, io
from dataclasses import dataclass
from PIL import Image
import pytest

from docai.core import Doc, Page, Unit
from docai.llm import acall_llm, _is_transient_error, _tool_schema_for
from docai.ground import verify_quote, aextract_grounded, crop_image_region, verify_sources
from docai.search import bm25_search, atree_search
from docai.extract import aextract, asplit_doc, aclassify_pages, _merge_extracted
from docai.review import ChecklistFinding, ChecklistQuestion, validate_finding, arun_checklist, aextract_register, aextract_precedence


def _png_bytes(w=40, h=20, color=(200, 100, 50)):
    buf = io.BytesIO()
    Image.new('RGB', (w, h), color).save(buf, format='PNG')
    return buf.getvalue()


@dataclass
class _DemoSchema:
    amount: float = 0.0
    quote: str = ''


def test_transient_error_and_fail_fast_retry():
    assert not _is_transient_error(ValueError('bad schema'))
    assert _is_transient_error(TimeoutError('slow'))
    calls = 0
    async def bad_llm(prompt, schema=None):
        nonlocal calls
        calls += 1
        raise ValueError('non-transient')
    with pytest.raises(ValueError): asyncio.run(acall_llm('hi', llm=bad_llm, retries=3))
    assert calls == 1
    name, sch = _tool_schema_for(_DemoSchema)
    assert name and 'default' not in str(sch)


def test_verify_quote_original_offsets_and_scan_grounding():
    raw = 'Rechnungsnummer:\n   RE-2026-001\t  vom 01.12.2026'
    q = verify_quote(raw, 'RE-2026-001 vom 01.12.2026')
    assert q is not None and raw[q.start:q.end] == 'RE-2026-001\t  vom 01.12.2026'

    scan_units = [dict(id='u1', page=1, text='', image=_png_bytes(), read_status='vision_only')]
    async def mock_llm(prompt, schema=None, images=None): return dict(value='42', quote='hallucinated quote')
    gr = asyncio.run(aextract_grounded(scan_units, 'extract', llm=mock_llm, mode='vision', max_retries=0))
    assert gr.unverified == ['hallucinated quote']

    crop = crop_image_region(_png_bytes(40, 20), (0, 0, 15, 10), page=7, rotation=90)
    assert crop['page'] == 7 and crop['size'] == (20, 40)


def test_bm25_german_stemming_and_search_budget_status():
    units = [
        Unit(id='u1', document_id='d1', filename='v.pdf', locator='Page 1', page=1, ordinal=0,
            text='Es gelten Vertragsstrafen von maximal 5% bei Verzug.'),
        Unit(id='u2', document_id='d1', filename='v.pdf', locator='Page 2', page=2, ordinal=1,
            text='Zahlungsbedingungen: 30 Tage netto.')]
    res = bm25_search(units, 'Vertragsstrafe')
    assert res['hits'] and res['hits'][0]['unit_id'] == 'u1'

    doc = Doc(id='d1', filename='v.pdf', pages=[Page(number=i, text=f'Inhalt Seite {i}') for i in range(1, 6)])
    async def read_loop_llm(prompt, schema=None, images=None): return dict(action='read', unit_ids=[doc.to_units()[2].id], context=2)
    sr = asyncio.run(atree_search(doc, 'Inhalt', llm=read_loop_llm, max_rounds=1, read_limit=2))
    assert len(sr.units) <= 2 and sr.status == 'budget_exhausted'


def test_extract_no_fallback_merge_tables_and_nested_evidence():
    doc = Doc(id='d1', filename='long.pdf', pages=[Page(number=i, text=f'Seite {i}') for i in range(1, 10)])
    async def empty_sel(prompt, schema=None, images=None): return {'pages': []}
    res = asyncio.run(aextract(doc, dict, llm=empty_sel, max_pages=3))
    assert res.data is None and res.status == 'no_pages_selected'

    merged = _merge_extracted(dict(positionen=[dict(pos='1', artikel='Rohr'), dict(pos='2', artikel='Rohr')]),
        dict(positionen=[dict(pos='2', artikel='Rohr'), dict(pos='3', artikel='Rohr')]), row_key='pos')
    assert [r['pos'] for r in merged['positionen']] == ['1', '2', '3']


def test_split_recheck_and_classify_page_status():
    doc = Doc(id='bundle', filename='b.pdf', pages=[Page(number=i, text=f'Doc text {i}') for i in range(1, 5)])
    async def split_llm(prompt, schema=None, images=None):
        if 'Only report start pages within [3]' in prompt:
            return dict(splits=[dict(start_page=3, title='Rechnung 2', doc_type='invoice', uncertain=False)])
        return dict(splits=[dict(start_page=1, title='Rechnung 1', doc_type='invoice', uncertain=False),
            dict(start_page=3, title='Rechnung 2', doc_type='invoice', uncertain=True)])
    parts = asyncio.run(asplit_doc(doc, llm=split_llm, batch_size=4))
    assert len(parts) == 2 and parts[1].metadata['uncertain'] is False

    async def cls_llm(prompt, schema=None, images=None): return dict(pages=[dict(page=1, categories=[], certain=True, continuation=False)])
    decs, _, unc = asyncio.run(aclassify_pages(Doc(id='c1', filename='c.pdf', pages=[Page(number=1, text='blank')]),
        ['invoice'], llm=cls_llm))
    assert decs[0].status == 'no_match' and unc == []


def test_review_vision_validation_parallel_checklist_and_llm_register():
    img = _png_bytes()
    units = [dict(id='u1', document_id='d1', page=1, locator='Page 1', text='Vertragsstrafe 5%', image=img, read_status='vision_only')]
    kept, rej = verify_sources([dict(locator='Page 1', quote='')], units, mode='text')
    assert not kept and len(rej) == 1
    f_vis = ChecklistFinding(question_id='q1', outcome='observation', mode='vision', sources=[dict(page=99, quote='')])
    assert validate_finding(f_vis, units).outcome == 'unclear'

    doc = Doc(id='reg', filename='reg.pdf', pages=[Page(number=1, text='Anlagenverzeichnis: Anlage A Baubeschreibung Rev 2. Rangfolge: Vertrag vor AGB.')])
    progress = []
    async def mock_llm(prompt, schema=None, images=None):
        if 'Extract all listed documents' in prompt:
            return dict(entries=[dict(listed_ref='Anlage A', listed_title='Baubeschreibung', listed_revision='Rev 2')])
        if 'Extract contract document precedence' in prompt: return dict(rules=[dict(rank_order=1, label='Vertrag')])
        if 'Reply ONLY with a JSON object for one action' in prompt: return dict(action='finish', unit_ids=[], reasoning='done')
        return dict(outcome='not_found', observation='none', sources=[])
    reg = asyncio.run(aextract_register(doc, llm=mock_llm))
    prec = asyncio.run(aextract_precedence(doc, llm=mock_llm))
    qs = [ChecklistQuestion(id='q1', instruction='Test 1'), ChecklistQuestion(id='q2', instruction='Test 2')]
    findings = asyncio.run(arun_checklist(doc, qs, llm=mock_llm, on_progress=lambda s, d, t: progress.append((s, d, t))))
    assert len(reg) == 1 and reg[0].listed_ref == 'Anlage A'
    assert len(prec) == 1 and prec[0].label == 'Vertrag'
    assert len(findings) == 2 and progress[-1] == ('checklist', 2, 2)


def test_sectionwise_toc_alignment_restarting_and_shifted_offsets():
    from docai.tree import _align_toc, build_nodes, split_large_nodes
    pages = ['Cover', 'Inhaltsverzeichnis\n1. Lagebericht 1\n2. Konzernabschluss 101\n3. Anhang Abschluss 194\nAnlage A 1\nAnlage B 5'] + ['Body'] * 208
    pages[4] = '1. Lagebericht\nWirtschaftsbericht.'
    pages[106] = '2. Konzernabschluss\nBilanz und GuV.'
    pages[199] = '3. Anhang Abschluss\nAngaben zum Konzernabschluss.'
    pages[201] = 'Anlage A\nBeginnt bei Seite 1.'
    pages[205] = 'Anlage B\nFortsetzung der Anlage.'
    units = Doc.from_pages(pages, filename='annual_report.pdf').to_units()
    rows = (('1. Lagebericht', 1), ('1.5 Risiko', 50), ('2. Konzernabschluss', 101),
        ('3. Anhang Abschluss', 194), ('Anlage A', 1), ('Anlage B', 5))
    toc = [dict(level=1, title=t, page=p) for t, p in rows]
    _align_toc(toc, units)
    assert [e['page'] for e in toc] == [5, 54, 107, 200, 202, 206]

    same_pg = Doc.from_pages(['Vorwort', '1. Scope\n2. Pricing', 'Schlussseite'], filename='same.pdf').to_units()
    nodes = build_nodes('same', same_pg, title='same.pdf',
        headings=[dict(level=1, title='1. Scope', page=2), dict(level=1, title='2. Pricing', page=2)], optimize=False)
    titles = [n.title for n in nodes]
    assert 'Introduction' in titles and '1. Scope' in titles and '2. Pricing' in titles
    covered = {uid for n in nodes for uid in n.unit_ids}
    assert {u.id for u in same_pg} <= covered

    long_pages = [f'Page {i}' for i in range(1, 15)]
    long_pages[8] = '# Section B\nStarts on page 9.'
    long_units = Doc.from_pages(long_pages, filename='long.pdf').to_units()
    from docai.core import TreeNode
    root = TreeNode('r', None, 'Report', unit_ids=[u.id for u in long_units], level=0)
    parts = split_large_nodes([root], long_units, max_pages=10)
    assert [(n.page_start, n.page_end) for n in parts if n.parent_id == 'r'] == [(1, 8), (9, 14)]
