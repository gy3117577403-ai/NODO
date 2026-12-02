from base64 import b64encode
from io import BytesIO

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

from odoo.addons.nodo_contract.tests.customer_sales_fixture import CustomerSalesFixture


HISTORY_REFERENCE = 'AE-202 跨年确认'


def _page(stream, title, reference):
    pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
    page = Canvas(stream, pagesize=(610, 440), invariant=True)
    page.setFillColorRGB(.12, .31, .27)
    page.setFont('STSong-Light', 21)
    page.drawString(38, 397, title)
    page.setFont('STSong-Light', 12)
    page.drawRightString(572, 397, reference)
    page.setStrokeColorRGB(.78, .83, .81)
    page.line(38, 380, 572, 380)
    return page


def drawing_pdf(revision, side):
    stream = BytesIO()
    page = _page(stream, 'AE-202 双门柜 · 正视图', f'AE-202-GA / {revision}')
    page.setStrokeColorRGB(.22, .33, .30)
    page.rect(145, 88, 320, 260)
    page.rect(151, 94, 152, 248)
    page.rect(307, 94, 152, 248)
    page.line(290, 167, 290, 190)
    page.line(319, 167, 319, 190)
    page.setFillColorRGB(.20, .27, .25)
    page.drawCentredString(225, 206, '左门')
    page.drawCentredString(385, 206, '右门')
    page.line(145, 66, 465, 66)
    for x in (145, 465):
        page.line(x, 60, x, 77)
    page.drawCentredString(305, 49, '1000 mm')
    page.line(490, 88, 490, 348)
    for y in (88, 348):
        page.line(484, y, 497, y)
    page.drawString(500, 215, '801 mm')
    x = 198 if side == 'left' else 356
    page.setFillColorRGB(.97, .87, .67)
    page.setStrokeColorRGB(.62, .40, .13)
    page.rect(x, 285, 56, 24, fill=1)
    page.setFillColorRGB(.39, .24, .07)
    page.drawCentredString(x + 28, 293, '铭牌')
    page.save()
    return stream.getvalue()


def _document_pdf(title, reference, lines):
    stream = BytesIO()
    page = _page(stream, title, reference)
    for index, (label, value) in enumerate(lines):
        y = 344 - index * 45
        page.setFillColorRGB(.34, .40, .38)
        page.drawString(42, y, label)
        page.setFillColorRGB(.12, .17, .15)
        page.drawString(158, y, value)
        page.line(38, y - 15, 572, y - 15)
    page.save()
    return stream.getvalue()


class CustomerArchiveHistoryFixture(CustomerSalesFixture):
    def __init__(self, env, password=None):
        super().__init__(env, password)
        self.product.nodo_draw_profile = 'ae_202'

    def issue(self, quote, untaxed, when):
        history = quote.client_order_ref == HISTORY_REFERENCE
        revised = history and bool(quote.sudo().nodo_quote_versions)
        if history:
            quote.date_order = when
            revision = 'B1' if revised else 'A0'
            drawing = drawing_pdf(revision, 'right' if revised else 'left')
            quote.env['nodo.contract.handoff.upload'].create({
                'order_id': quote.id, 'line_id': quote.order_line.id,
                'drawing_number': 'AE-202-GA', 'drawing_revision': revision,
                'filename': f'AE-202-GA-{revision}.pdf', 'file_data': b64encode(drawing).decode(),
                'requirements': '铭牌从左门移到右门。' if revised else '铭牌安装于左门。',
            }).action_submit()
        super().issue(quote, untaxed, when)
        if revised:
            version = quote.sudo().nodo_active_version_id
            data = version.customer_document
            pdf = _document_pdf('客户报价单', version.name, [
                ('买方', data['buyer']), ('名称', data['lines'][0]['name']),
                ('规格', '1000 × 300 × 801 mm'), ('数量', '1 台'),
                ('含税合计', f"人民币 {data['total']:,.2f} 元"), ('客户图版', 'AE-202-GA / B1'),
            ])
            version.nodo_archive_quote_pdf_id = self.env['ir.attachment'].create({
                'name': f'{quote.name}-V2-客户报价.pdf', 'raw': pdf, 'mimetype': 'application/pdf',
                'res_model': version._name, 'res_id': version.id, 'company_id': quote.company_id.id,
            })

    def signing_pdf(self, agreement):
        if agreement.order_id.client_order_ref != HISTORY_REFERENCE:
            return super().signing_pdf(agreement)
        return _document_pdf('合同签订件', agreement.name, [
            ('合同编号', agreement.name), ('需方', agreement.buyer_name),
            ('对应报价', agreement.source_reference), ('客户图版', 'AE-202-GA / B1'),
            ('含税合同额', f'人民币 {agreement.amount:,.2f} 元'), ('归档状态', '已签订'),
        ])
