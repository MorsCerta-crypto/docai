import io, zipfile
import httpx, pytest
from docai.core import Doc, Page
from docai.extract import aclassify_pages
from docai.office import preview_xlsx_tables, render_xlsx, validate_xlsx
from docai.read import ArchiveError, ArchiveLimits, aread_doc, expand_container, inspect_archive, make_mistral_ocr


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


@pytest.mark.asyncio
async def test_mistral_ocr_retries_transient_503():
    attempts = [0]
    def handler(req):
        attempts[0] += 1
        if attempts[0] == 1: return httpx.Response(503, text='busy')
        return httpx.Response(200, json=dict(pages=[dict(index=0, markdown='Retried OK')]))
    ocr_fn = make_mistral_ocr(api_key='secret', max_retries=2, transport=httpx.MockTransport(handler))
    res = await ocr_fn(b'%PDF-1.4 fake', 'application/pdf', [0])
    assert attempts[0] == 2
    assert res == {0: 'Retried OK'}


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
