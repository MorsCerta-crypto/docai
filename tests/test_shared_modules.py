import io, zipfile
import pytest
from docai.core import Doc, Page
from docai.extract import aclassify_pages
from docai.office import preview_xlsx_tables, render_xlsx, validate_xlsx
from docai.read import ArchiveError, ArchiveLimits, aread_doc, expand_container, inspect_archive


@pytest.mark.asyncio
async def test_selective_per_page_ocr_only_calls_unreadable_pages(monkeypatch):
    p1 = Page(1, 'This is a long, cleanly readable native text page with plenty of legal terms and numbers.')
    native = Doc(id='d1', filename='mix.pdf', pages=[p1, Page(2, '   ')])
    async def fake_xberg(data, fname, mime, **kw): return native
    monkeypatch.setattr('docai.read._read_via_xberg', fake_xberg)
    called_pages = []
    async def fake_ocr(data, mime, pages=None):
        called_pages.append(pages)
        return {1: 'Recovered scanned page 2'}
    out = await aread_doc(b'%PDF-1.4 mock', filename='mix.pdf', ocr_fn=fake_ocr)
    assert called_pages == [[1]]
    assert out.pages[0].text.startswith('This is a long')
    assert out.pages[1].text == 'Recovered scanned page 2'
    assert out.metadata['ocr_used'] is True


@pytest.mark.asyncio
async def test_full_ocr_preserves_original_page_numbers():
    async def ocr(data, mime, pages): return {0: 'First page', 2: 'Third page'}
    out = await aread_doc(b'%PDF', filename='scan.pdf', force_ocr=True, ocr_fn=ocr)
    assert [(page.number, page.text) for page in out.pages] == [(1, 'First page'), (3, 'Third page')]



def test_expand_container_rejects_traversal_and_depth_limit():
    bad_zip = io.BytesIO()
    with zipfile.ZipFile(bad_zip, 'w') as zf: zf.writestr('../evil.txt', 'x')
    with pytest.raises(ArchiveError, match='Unsafe archive') as exc: expand_container('bad.zip', bad_zip.getvalue())
    assert exc.value.code == 'unsafe_archive' and exc.value.issues
    with pytest.raises(ArchiveError) as exc: expand_container('broken.zip', b'not a zip')
    assert exc.value.code == 'invalid_archive'
    assert inspect_archive(b'not a zip', allow_non_zip=True).safe is True
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, 'w') as zf: zf.writestr('a.txt', 'ok')
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, 'w') as zf: zf.writestr('nested.zip', inner.getvalue())
    with pytest.raises(ArchiveError) as exc: expand_container('big.zip', outer.getvalue(), limits=ArchiveLimits(max_bytes=10))
    assert exc.value.code == 'archive_too_large'
    with pytest.raises(ArchiveError, match='max_depth') as exc: expand_container('outer.zip', outer.getvalue(), max_depth=1)
    assert exc.value.code == 'archive_max_depth'


def test_expand_container_eml_forwards_recursive():
    from email.message import EmailMessage
    inner, outer = io.BytesIO(), io.BytesIO()
    with zipfile.ZipFile(inner, 'w') as zf: zf.writestr('deep.txt', 'inside')
    with zipfile.ZipFile(outer, 'w') as zf:
        zf.writestr('top.txt', 'hello')
        zf.writestr('nested.zip', inner.getvalue())
    msg = EmailMessage()
    msg['Subject'] = 'Bundle'
    msg.set_content('See attachment')
    msg.add_attachment(outer.getvalue(), maintype='application', subtype='zip', filename='bundle.zip')
    raw = msg.as_bytes()
    non_rec = [name for name, _ in expand_container('mail.eml', raw, expand_email=True, recursive=False, max_depth=2)]
    assert non_rec == ['mail.eml', 'top.txt', 'nested.zip']
    rec = [name for name, _ in expand_container('mail.eml', raw, expand_email=True, recursive=True, max_depth=3)]
    assert rec == ['mail.eml', 'top.txt', 'deep.txt']


@pytest.mark.asyncio
async def test_classify_pages_subset_reconciliation_and_uncertain_retry():
    doc = Doc.from_pages(['Invoice page', 'Ambiguous scan', 'Contract page'], filename='mix.pdf')
    calls = [0]
    async def stub_llm(prompt, schema=None, images=None):
        calls[0] += 1
        if 'target pages [2]' in prompt:
            if "'cat_0'" in prompt: return dict(pages=[dict(page=2, categories=['cat_0'], certain=True, continuation=True)])
            return dict(pages=[dict(page=2, categories=[], certain=True, continuation=False)])
        if "'cat_0'" in prompt:
            return dict(pages=[dict(page=1, categories=['cat_0'], certain=True, continuation=False),
                dict(page=2, categories=[], certain=False, continuation=False),
                dict(page=3, categories=[], certain=True, continuation=False)])
        return dict(pages=[dict(page=1, categories=[], certain=True, continuation=False),
            dict(page=2, categories=[], certain=True, continuation=False),
            dict(page=3, categories=['cat_4'], certain=True, continuation=False)])
    labels = [f'cat_{i}' for i in range(6)]
    decs, secs, unc = await aclassify_pages(doc, labels, llm=stub_llm, max_options=3)
    assert unc == []
    assert [(s.category, s.pages) for s in secs] == [('cat_0', [1, 2]), ('cat_4', [3])]


def test_validate_xlsx_blocks_macros_and_previews_visible():
    raw = render_xlsx({'Sheet1': [['A', 'B'], ['1', '2']]})
    assert validate_xlsx(raw)['visible_sheets'] == ['Sheet1']
    assert preview_xlsx_tables(raw)[0]['rows'] == [['A', 'B'], ['1', '2']]
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as src, zipfile.ZipFile(buf, 'w') as dst:
        for info in src.infolist(): dst.writestr(info, src.read(info.filename))
        dst.writestr('xl/vbaProject.bin', b'macro')
    with pytest.raises(ValueError, match='Macro'): validate_xlsx(buf.getvalue())

def test_pdf_conversion_preserves_document_and_rejects_active_packages():
    from docai.office import docx_to_pdf, render_docx
    from docai.read import read_doc
    raw = render_docx('Letterhead Example')
    pdf = docx_to_pdf(raw)
    assert 'Letterhead Example' in read_doc(pdf,filename='check.pdf').text
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as src,zipfile.ZipFile(buf,'w') as dst:
        for info in src.infolist(): dst.writestr(info,src.read(info.filename))
        dst.writestr('word/vbaProject.bin',b'macro')
    with pytest.raises(ValueError): docx_to_pdf(buf.getvalue())

@pytest.mark.asyncio
async def test_visual_fields_only_process_missing_text():
    from docai.extract import visual_fields
    from PIL import Image
    image = io.BytesIO()
    Image.new('RGB',(90,90),'black').save(image,format='PNG')
    doc = Doc(filename='sample.pdf',pages=[Page(1,'Native'),Page(2,image=image.getvalue()),Page(3,status='empty')])
    seen = []
    async def vision(prompt,schema=None,images=None):
        seen.extend(images)
        return dict(text='Read from image')
    result = await visual_fields(doc,dict,llm=vision)
    assert result=={2:dict(text='Read from image')} and len(seen)==1
    assert doc.pages[0].text=='Native' and not doc.pages[1].text


def test_xlsx_truncation_metadata_full_tables_and_query():
    from docai.read import query_xlsx_table, read_xlsx_doc, read_xlsx_tables
    rows = [['Region', 'Amount']] + [['DE' if i % 2 == 0 else 'AT', i * 10] for i in range(1, 251)]
    raw = render_xlsx({'Ledger': rows})
    doc = read_xlsx_doc(raw, 'ledger.xlsx')
    p = doc.pages[0]
    assert 'truncated preview' in p.text
    assert p.metadata['truncated'] is True and p.metadata['total_rows'] == 251 and p.metadata['total_cols'] == 2
    assert p.metadata['tables'][0]['source'] == 'Ledger!A1:B251'
    assert doc.metadata['truncated'] is True

    tables = read_xlsx_tables(raw, include_rows=True, row_limit=3)
    assert tables[0]['total_rows'] == 251 and tables[0]['columns'][1]['sum'] == sum(i * 10 for i in range(1, 251))
    assert tables[0]['tables'][0]['rows'][0]['refs'] == ['Ledger!A2', 'Ledger!B2']

    q = query_xlsx_table(raw, 'Ledger', filters=[('Region', '=', 'DE')], group_by=['Region'],
        aggs=[dict(column='Amount', op='sum', alias='total')])
    assert q['rows'][0]['values'] == ['DE', sum(i * 10 for i in range(2, 251, 2))]
    assert q['source'] == 'Ledger!A1:B251' and q['stats']['total_rows'] == 251

    col_slice = query_xlsx_table(raw, 'Ledger', columns=['Amount'], row_start=2, row_end=4)
    assert [r['values'][0] for r in col_slice['rows']] == [10, 20, 30]
    assert col_slice['rows'][0]['refs'] == ['Ledger!B2']

    prev = preview_xlsx_tables(raw, max_rows=5, max_cols=2)
    assert len(prev[0]['rows']) == 5 and prev[0]['truncated'] is True and prev[0]['total_rows'] == 251


def test_xlsx_render_formulas_diff_roles_and_audit():
    from oxl import Workbook
    from docai.diff import audit_xlsx, diff_xlsx
    b1 = render_xlsx({'Calc': [['Item', 'Net', 'Gross'], ['A', 100, None]]},
        formulas={'Calc': {'C2': '=B2*1.19'}}, col_widths={'Calc': {1: 22, 'C': 14}}, recalculate=True)
    wb = Workbook.from_bytes(b1)
    assert wb['Calc']['C2'].value == 119 and '<cols>' in str(wb['Calc'].xml)
    wb['Calc']['B2'] = 200
    stale_bytes = wb.to_bytes()
    assert any(m['ref'] == 'C2' for m in audit_xlsx(stale_bytes)['stale_mismatches'])

    wb.recalculate()
    diff = diff_xlsx(b1, wb.to_bytes(), include_audit=True)
    by_ref = {(c['sheet'], c['ref']): c for c in diff['cells']}
    assert by_ref[('Calc', 'B2')]['role'] == 'input' and by_ref[('Calc', 'B2')]['delta'] == 100
    assert by_ref[('Calc', 'C2')]['role'] == 'formula_cascade'
    assert diff['roles']['input'] == 1 and diff['roles']['formula_cascade'] == 1
    assert diff['audit']['stale_mismatches'] == []


def test_quill_delta_and_german_bundle_export():
    import json
    from oxml import Document as OxmlDoc
    from docai.office import quill_delta_to_markdown, render_docx, render_pdf
    from docai.read import read_doc
    delta = {'ops': [
        {'insert': 'Leistungskonzept'}, {'insert': '\n', 'attributes': {'header': 2}},
        {'insert': 'Wir liefern '}, {'insert': 'ISO-konform', 'attributes': {'bold': True}}, {'insert': ' [ID=fe4a8a5779504aed9f568d73fe75eed3].\n'},
        {'insert': 'Punkt A'}, {'insert': '\n', 'attributes': {'list': 'bullet'}},
        {'insert': 'Schritt 1'}, {'insert': '\n', 'attributes': {'list': 'ordered'}},
        {'insert': 'Portal', 'attributes': {'link': 'https://example.org'}}, {'insert': '\n'}]}
    md = quill_delta_to_markdown(json.dumps(delta))
    assert '## Leistungskonzept' in md and '**ISO-konform**' in md and '- Punkt A' in md and '1. Schritt 1' in md
    assert '[Portal](https://example.org)' in md and '"ops"' not in md
    assert quill_delta_to_markdown('Normaler Text') == 'Normaler Text'

    bundle = dict(title='Angebot Cloud', company='Acme IT GmbH', buyer='BMI', deadline='2027-01-15', draft=True,
        sections=[dict(title='Leistungskonzept', text=json.dumps(delta))],
        prices=dict(vat_percent='19', net='10000.00', vat='1900.00', gross='11900.00',
            items=[dict(description='Architektur', quantity='10', unit='PT', unit_price='1000.00', net='10000.00')]),
        attachments=['ISO_27001.pdf'], references=['Referenz Bund'], open_items=['Interne Warnung'], signature=True)
    docx_txt = OxmlDoc.from_bytes(render_docx(bundle)).story.text
    pdf_txt = read_doc(render_pdf(bundle), filename='out.pdf').text
    for txt in (docx_txt, pdf_txt):
        assert 'Auftraggeber' in txt and 'Preisübersicht' in txt and '10.000,00' in txt and 'Anlagenverzeichnis' in txt
        assert 'ENTWURF' in txt and 'ISO-konform' in txt
        for forbidden in ('"ops"', 'Open Items', 'References', 'Buyer:', 'fe4a8a577950', 'Interne Warnung'): assert forbidden not in txt


def test_detect_xlsx_fields_non_yellow_price_sheet():
    from docai.office import detect_form_fields, fill_form
    rows = [['Pos', 'Rolle', 'Menge', 'Einheit', 'Tagessatz (EUR)', 'Gesamtpreis (EUR)'],
        [1, 'Senior Entwickler', 20, 'PT', None, None], [2, 'Architekt', 10, 'PT', None, None]]
    raw = render_xlsx({'Preisblatt': rows}, formulas={'Preisblatt': {'F2': '=C2*E2', 'F3': '=C3*E3'}}, recalculate=True)
    plan = detect_form_fields('02_Preisblatt_IT.xlsx', raw)
    cells = [f['target']['cell'] for f in plan['fields']]
    assert cells == ['E2', 'E3']
    filled, diffs = fill_form('02_Preisblatt_IT.xlsx', raw, plan, {plan['fields'][0]['id']: 1200})
    assert len(diffs) == 1 and diffs[0]['new_value'] == '1200'


def test_pdf_acroform_detect_and_fill():
    from pypdf import PdfReader
    from reportlab.pdfgen import canvas
    from docai.office import detect_form_fields, fill_form
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(50, 750, 'Formblatt 124')
    c.acroForm.textfield(name='company_name', tooltip='Firmenname', x=50, y=700, width=250, height=20)
    c.save()
    plan = detect_form_fields('formblatt124.pdf', buf.getvalue())
    assert len(plan['fields']) == 1 and plan['fields'][0]['label'] == 'Firmenname'
    filled, diffs = fill_form('formblatt124.pdf', buf.getvalue(), plan, {plan['fields'][0]['id']: 'Ingenieur GmbH'})
    assert diffs[0]['new_value'] == 'Ingenieur GmbH'
    assert PdfReader(io.BytesIO(filled)).get_fields()['company_name']['/V'] == 'Ingenieur GmbH'


def test_bundle_to_markdown_honors_inline_src_labels():
    from docai.office import _bundle_to_markdown
    md = _bundle_to_markdown(dict(title='Schriftsatz', company='Musterkanzlei', references=['§ 4 KSchG'],
        labels=dict(company='Kanzlei', references='Quellen und Belege')))
    assert '**Kanzlei:** Musterkanzlei' in md and '## Quellen und Belege' in md


def test_md_outline_skips_code_blocks_and_tracks_levels_and_offsets():
    from docai.read import _md_outline
    text = '# Title\n```py\n# comment\n```\n    # indented\n###### Deep\n'
    out = _md_outline(text, page=None)
    assert [(e['level'], e['title'], e['page']) for e in out] == [(1, 'Title', None), (6, 'Deep', None)]
    assert text[out[0]['char_start']:out[0]['char_end']] == '# Title'
    assert text[out[1]['char_start']:out[1]['char_end']] == '###### Deep'


def test_pdf_outline_filters_repeated_margins_without_mutating_text():
    from types import SimpleNamespace
    from docai.read import _pdf_outline
    pages = [Page(i, f'Acme Header\nBody {i}\nPage {i}') for i in (1, 2, 3)]
    item = SimpleNamespace(pages=[
        SimpleNamespace(page_number=i, hierarchy=SimpleNamespace(blocks=[
            SimpleNamespace(level='h1', text='Acme Header'),
            SimpleNamespace(level='h2', text=f'Chapter {i}'),
        ])) for i in (1, 2, 3)])
    out = _pdf_outline(item, pages)
    assert [(e['level'], e['title'], e['page']) for e in out] == [(2, 'Chapter 1', 1), (2, 'Chapter 2', 2), (2, 'Chapter 3', 3)]
    assert pages[0].text.startswith('Acme Header')


@pytest.mark.asyncio
async def test_navigate_rounds_supports_read_offset_continuations():
    from docai.core import Unit
    from docai.search import _navigate_rounds
    from docai.tree import DocIndex, MemoryIndexStore
    long_text = ('intro ' * 500) + 'TARGET-200'
    u = Unit(id='u-200', document_id='d1', filename='big.pdf', locator='Page 200', page=200, text=long_text, ordinal=0, version_id='v1')
    idx = DocIndex(MemoryIndexStore(nodes=[], units=[u]))
    calls = []
    async def fake_llm(prompt, **kw):
        calls.append(prompt)
        if len(calls) == 1: return dict(action='read', unit_ids=['u-200'], offset=0, limit=2400)
        if len(calls) == 2: return dict(action='read', unit_ids=['u-200'], offset=2400, limit=2400)
        return dict(action='finish', unit_ids=['u-200'], reasoning='Found TARGET-200')
    sr = await _navigate_rounds(idx, 'TARGET-200', 'text', fake_llm, 4, 4, [], None, None, dict(hits=[]))
    assert 'next_offset' in calls[1] and 'TARGET-200' in calls[2]
    assert sr.units[0]['id'] == 'u-200' and sr.citations[0].version_id == 'v1'


@pytest.mark.asyncio
async def test_aextract_accepts_units_preserves_ids_and_checks_scope():
    from docai.extract import aextract
    doc = Doc(id='d1', filename='inv.pdf', version_id='v1', pages=[Page(1, 'Invoice INV-42')])
    calls = 0
    async def fake_llm(prompt, **kw):
        nonlocal calls
        calls += 1
        return dict(invoice_no='INV-42', quote='INV-42')
    schema = dict(type='object', properties=dict(invoice_no=dict(type='string'), quote=dict(type='string')))
    empty = await aextract(doc, schema, llm=fake_llm, units=[])
    assert empty.data is None and calls == 0
    sel = [dict(id='unit-99', document_id='d1', version_id='v1', locator='Section 3', page=7, text='Invoice INV-42')]
    res = await aextract(doc, schema, llm=fake_llm, units=sel)
    assert res.sources[0].unit_id == 'unit-99' and res.sources[0].version_id == 'v1' and res.pages_used == [7]
    with pytest.raises(ValueError, match='revision'): await aextract(doc, schema, llm=fake_llm, units=[dict(sel[0], version_id='v-old')])
    with pytest.raises(ValueError, match='document_ids'): await aextract(doc, schema, llm=fake_llm, units=sel, document_ids=['other-doc'])


@pytest.mark.asyncio
async def test_asplit_doc_metadata_and_group_page_sections_empty_certain():
    from docai.extract import PageDecision, asplit_doc, group_page_sections
    doc = Doc(id='b1', filename='bundle.pdf', pages=[Page(1, 'Invoice 1'), Page(2, 'Invoice 2')])
    async def fake_llm(prompt, **kw):
        return dict(splits=[dict(start_page=1, title='Inv 1', doc_type='invoice', identifier='INV-1', uncertain=False),
            dict(start_page=2, title='Inv 2', doc_type='invoice', identifier='INV-2', uncertain=True)])
    parts = await asplit_doc(doc, llm=fake_llm)
    assert [(p.metadata['doc_type'], p.metadata['identifier'], p.metadata['uncertain']) for p in parts] == [
        ('invoice', 'INV-1', False), ('invoice', 'INV-2', True)]
    _, uncertain = group_page_sections([1, 2, 4], [
        PageDecision(page=1, categories=[], certain=True),
        PageDecision(page=2, categories=['invoice'], certain=False),
        PageDecision(page=4, categories=[], certain=True, continuation=True)])
    assert uncertain == [2, 4]


@pytest.mark.asyncio
async def test_aread_doc_ocr_true_with_default_none_backend():
    from pathlib import Path
    doc = await aread_doc(Path('tests/fixtures/documents/xberg-fixture.pdf'), ocr=True)
    assert doc.metadata.get('ocr_used') is False and doc.n_pages >= 1


@pytest.mark.asyncio
async def test_aread_doc_parse_cache_and_isolation():
    from docai import read as read_mod
    read_mod.clear_doc_parse_cache()
    d1 = await read_mod.aread_doc(b'Cacheable contract text', filename='a.txt', use_cache=True)
    d1.metadata['mutated'] = True
    assert len(read_mod._DOC_PARSE_CACHE) == 1
    d2 = await read_mod.aread_doc(b'Cacheable contract text', filename='b.txt', use_cache=True, document_id='host-1')
    assert len(read_mod._DOC_PARSE_CACHE) == 1 and 'mutated' not in d2.metadata and d2.id == 'host-1' and d2.filename == 'b.txt'
    read_mod.clear_doc_parse_cache()
    assert len(read_mod._DOC_PARSE_CACHE) == 0


@pytest.mark.asyncio
async def test_aread_doc_container_path_units():
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, 'w') as zf: zf.writestr('docs/a.txt', 'alpha clause')
    zdoc = await aread_doc(zbuf.getvalue(), filename='bundle.zip')
    zunits = zdoc.to_units()
    assert zunits[0].metadata['container_path'] == 'bundle.zip/docs/a.txt'
    assert zunits[0].id == (await aread_doc(zbuf.getvalue(), filename='bundle.zip')).to_units()[0].id
    from email.message import EmailMessage
    msg = EmailMessage()
    msg['Subject'] = 'Offer'
    msg.set_content('See attachment.')
    msg.add_attachment(b'Attached terms', maintype='text', subtype='plain', filename='note.txt')
    edoc = await aread_doc(msg.as_bytes(), filename='mail.eml')
    paths = [u.metadata['container_path'] for u in edoc.to_units()]
    assert paths == ['mail.eml', 'mail.eml/note.txt'] and 'Attached terms' in edoc.pages[1].text


def test_verify_sources_marks_scan_units():
    from docai.ground import verify_sources
    units = [dict(id='scan-1', document_id='d1', version_id='rev-1', page=1, text='', image=b'png')]
    kept, rejected = verify_sources([dict(page=1, revision_id='rev-1', bbox=[0.1, 0.1, 0.5, 0.5])], units, mode='vision')
    assert not rejected and kept[0]['unit_id'] == 'scan-1' and kept[0]['is_scan'] is True


@pytest.mark.asyncio
async def test_invoke_fastllm_handles_real_completion_text_and_tool_calls(monkeypatch):
    from dataclasses import dataclass
    from aidialog.msg_parts import Completion, Msg, Text, ToolUse
    import fastllm.acomplete as fa
    from docai.llm import acall_llm

    @dataclass
    class _Inv:
        number: str
        total: float

    seen = []
    async def fake_acomplete(msgs, model, **kw):
        seen.append((model, msgs, kw))
        if kw.get('tools') and model == 'm-tool':
            return Completion(model, Msg(role='assistant', content=[ToolUse(id='c1', name='_Inv', arguments=dict(number='RE-1', total=99.5))]))
        if kw.get('tools') and model == 'm-fallback': return Completion(model, Msg(role='assistant', content=[Text('no tool call')]))
        if model == 'm-fallback': return Completion(model, Msg(role='assistant', content=[Text('{"number": "RE-2", "total": 42.0}')]))
        return Completion(model, Msg(role='assistant', content=[Text('plain answer')]))

    monkeypatch.setattr(fa, 'acomplete', fake_acomplete)
    assert await acall_llm('hello', llm='m-plain') == 'plain answer'
    assert await acall_llm('read', llm='m-tool', schema=_Inv) == _Inv('RE-1', 99.5)
    assert seen[-1][2]['tools'] and seen[-1][2]['tool_choice'] == '_Inv'
    assert await acall_llm('read', llm='m-fallback', schema=_Inv) == _Inv('RE-2', 42.0)


def test_verify_quote_handles_german_eszett_casefold_expansion():
    from docai.ground import verify_quote
    raw = 'Gemäß § 5 VOB/B gilt für die Maßnahme eine Frist von 50 Werktagen ohne Ausnahme und Ausschluss nach Straße.'
    q1 = verify_quote(raw, 'AUSSCHLUSS NACH STRASSE.')
    assert q1 is not None and q1.matched == 'Ausschluss nach Straße.' and raw[q1.start:q1.end] == 'Ausschluss nach Straße.'
    q2 = verify_quote(raw, 'Frist von 50 Werktagen ohne Ausnahme und Ausschluss nach Strasse.')
    assert q2 is not None and raw[q2.start:q2.end] == q2.matched and 'Straße.' in q2.matched


def test_docx_forms_nested_vertical_units_and_checkboxes():
    from oxml import Document, w
    from docai.office import detect_form_fields, fill_form, render_docx
    W, W14 = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main', 'http://schemas.microsoft.com/office/word/2010/wordml'
    doc = Document.from_bytes(render_docx('Formular'))
    body = next(iter(doc.main.xml.elements(w.Body)))
    body.append_xml(f'''<w:tbl xmlns:w="{W}">
<w:tr><w:tc><w:p><w:r><w:t>Baumaßnahme</w:t></w:r></w:p></w:tc><w:tc><w:p/></w:tc></w:tr>
<w:tr><w:tc><w:p><w:r><w:t>Neubau Stadthaus</w:t></w:r></w:p></w:tc></w:tr>
<w:tr><w:tc><w:p><w:r><w:t>Umsatz</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Euro</w:t></w:r></w:p></w:tc></w:tr>
<w:tr><w:tc><w:p/></w:tc><w:tc><w:p><w:r><w:t>Euro</w:t></w:r></w:p></w:tc></w:tr>
<w:tr><w:tc><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Ort:</w:t></w:r></w:p></w:tc><w:tc><w:p/></w:tc></w:tr></w:tbl></w:tc><w:tc><w:p/></w:tc></w:tr>
</w:tbl>'''.encode())
    body.append_xml(f'<w:tbl xmlns:w="{W}"><w:tr><w:tc><w:p><w:r><w:t>Unternehmensbezeichnung</w:t></w:r></w:p></w:tc></w:tr><w:tr><w:tc><w:p/></w:tc></w:tr></w:tbl>'.encode())
    body.append_xml(f'''<w:p xmlns:w="{W}"><w:r><w:fldChar w:fldCharType="begin"><w:ffData><w:name w:val="cb1"/><w:checkBox><w:default w:val="0"/></w:checkBox></w:ffData></w:fldChar></w:r>
<w:r><w:fldChar w:fldCharType="end"/></w:r><w:r><w:t>Bieter</w:t></w:r></w:p>'''.encode())
    body.append_xml(f'''<w:p xmlns:w="{W}" xmlns:w14="{W14}"><w:sdt><w:sdtPr><w:alias w:val="Tariftreue"/><w14:checkbox><w14:checked w14:val="0"/></w14:checkbox></w:sdtPr>
<w:sdtContent><w:r><w:t>☐</w:t></w:r></w:sdtContent></w:sdt></w:p>'''.encode())
    body.append_xml(f'<w:p xmlns:w="{W}"><w:r><w:t>☐ Eigenerklärung</w:t></w:r></w:p>'.encode())
    raw = doc.bytes()
    plan = detect_form_fields('vvb_test.docx', raw)
    by_lbl = {f['label']: f for f in plan['fields']}
    assert 'Baumaßnahme' not in by_lbl
    assert set(by_lbl) == {'Umsatz', 'Umsatz (2)', 'Ort:', 'Unternehmensbezeichnung', 'Bieter', 'Tariftreue', 'Eigenerklärung'}
    filled, diffs = fill_form('vvb_test.docx', raw, plan, {
        by_lbl['Umsatz']['id']: '14.200.000', by_lbl['Umsatz (2)']['id']: '13.400.000 Euro',
        by_lbl['Ort:']['id']: 'Frankfurt', by_lbl['Unternehmensbezeichnung']['id']: 'RheinMain TGA GmbH',
        by_lbl['Bieter']['id']: True, by_lbl['Tariftreue']['id']: 'ja', by_lbl['Eigenerklärung']['id']: 'x'})
    assert len(diffs) == 7
    out_doc = Document.from_bytes(filled)
    txt = out_doc.story.text
    assert 'Neubau Stadthaus' in txt and '14.200.000 Euro' in txt and '13.400.000 Euro' in txt and 'Euro Euro' not in txt
    assert 'Frankfurt' in txt and 'RheinMain TGA GmbH' in txt and '☒ Eigenerklärung' in txt
    cb = next(iter(out_doc.main.xml.elements(w.CheckBox)))
    assert any(c.qname[1] == 'checked' and c.attribute(W, 'val') == '1' for c in cb.children)
    sdt = next(iter(out_doc.main.xml.elements(w.SdtRun)))
    assert '☒' in ''.join(t.value or '' for t in sdt.elements(w.Text))
