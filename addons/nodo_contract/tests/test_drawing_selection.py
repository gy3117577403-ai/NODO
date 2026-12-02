import base64
import json
from collections import Counter
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from lxml import etree
from PIL import Image
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from requests import ReadTimeout

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from ..services.drawing_page_vision import DIMENSIONS, page_readings
from ..services.drawing_page_text import _entry, _extract, read_native_text
from ..services.drawing_field_capture import field_suggestions
from ..services.drawing_selection import accessory_overlap, chinese_characters


@tagged('nodo', 'post_install', '-at_install')
class TestDrawingSelection(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.seller = new_test_user(cls.env, login='drawing-sales@nodo.test', groups='nodo_base.group_role_sales')
        cls.other = new_test_user(cls.env, login='other-drawing-sales@nodo.test', groups='nodo_base.group_role_sales')
        cls.cabinet = cls.env['product.product'].create({
            'name': 'JA 柜体', 'nodo_cabinet_series': 'JA', 'taxes_id': [Command.clear()],
        })
        cls.board = cls.env['product.product'].create({
            'name': '柜体安装板', 'nodo_quote_accessory_name': '安装板', 'default_code': 'BOARD-N7',
        })
        cls.customer = cls.env['res.partner'].create({'name': '砚汀设备'})
        cls.price = cls.env['product.pricelist'].create({
            'name': '人民币', 'currency_id': cls.env.ref('base.CNY').id,
        })

    def _new_order(self):
        return self.env['sale.order'].with_user(self.seller).with_context(nodo_quote_entry=True).create({
            'partner_id': self.customer.id, 'pricelist_id': self.price.id,
            'nodo_quote_drawing_ids': [],
        })

    def _upload(self, order, filename, content):
        return self.env['nodo.contract.drawing'].with_user(self.seller).create({
            'order_id': order.id, 'name': filename,
            'file_data': {'filename': filename, 'content': base64.b64encode(content).decode()},
        })

    def test_drawing_technical_notes_keep_source_and_old_pdf(self):
        order = self._new_order()
        output = BytesIO()
        pdf = canvas.Canvas(output, pagesize=(600, 800))
        pdf.drawString(55, 240, 'Surface smooth and level.')
        pdf.drawString(55, 195, 'Outside the selection.')
        pdf.showPage()
        pdf.drawString(55, 240, 'Second page.')
        pdf.save()
        content = output.getvalue()
        old = self._upload(order, 'AE202-A0.pdf', content)
        rotated_rect = [.285, .075, .04, .32]
        note = old.capture_technical_note(1, rotated_rect, 90)['note']
        self.assertEqual(note['source'], 'pdf')
        self.assertEqual(note['raw'], 'Surface smooth and level.')
        self.assertEqual(note['rect'], [.075, .675, .32, .04])
        with self.assertRaises(ValidationError):
            old.write({'technical_notes': [{**note, 'page': 2}]})
        old.write({'technical_notes': [{**note, 'text': 'Surface smooth and level. Check before packing.'}]})
        old.invalidate_recordset()
        saved = old.technical_notes[0]
        self.assertEqual(saved['raw'], note['raw'])
        self.assertIn('packing', saved['text'])
        with self.assertRaises(ValidationError):
            old.write({'technical_notes': [{**saved, 'raw': 'Changed source'}]})
        with self.assertRaises(AccessError):
            old.with_user(self.other).capture_technical_note(1, rotated_rect, 90)
        current = self._upload(order, 'AE202-B1.pdf', content)
        self.assertFalse(current.get_technical_note_history()[0]['archived'])
        old.unlink()
        history, = current.get_technical_note_history()
        self.assertTrue(history['archived'])
        self.assertEqual(history['name'], 'AE202-A0.pdf')
        self.assertEqual(history['notes'][0]['text'], saved['text'])
        self.assertEqual(history['notes'][0]['rect'], saved['rect'])
        archive = self.env['nodo.contract.drawing.technical.archive'].with_user(self.seller).browse(history['id'])
        self.assertEqual(archive.file_data.content, content)
        with self.assertRaises(AccessError):
            archive.with_user(self.other).check_access('read')
        with self.assertRaises(AccessError):
            archive.write({'name': 'Changed source.pdf'})

    def test_drawing_technical_notes_retain_crop_when_ocr_unavailable(self):
        order = self._new_order()
        output = BytesIO()
        pdf = canvas.Canvas(output, pagesize=(600, 800))
        pdf.rect(80, 80, 50, 50)
        pdf.save()
        drawing = self._upload(order, 'Scan.pdf', output.getvalue())
        with TemporaryDirectory() as folder, patch(
            'odoo.addons.nodo_contract.services.technical_note_reader.EXCHANGE', Path(folder),
        ):
            result = drawing.capture_technical_note(1, [.1, .8, .2, .1], 0)
        self.assertEqual(result['note']['source'], 'manual')
        self.assertIn('未就绪', result['notice'])
        drawing.write({'technical_notes': [{**result['note'], 'text': 'Surface smooth and level.'}]})
        self.assertEqual(drawing.technical_notes[0]['rect'], [.1, .8, .2, .1])

    def test_drawing_field_capture_color_and_part_scope(self):
        readings = field_suggestions('表面平整光滑，表面喷塑RAL7035。', 'display_color')
        self.assertEqual(readings, {'display_color': {'value': 'RAL7035', 'part': ''}})
        self.assertEqual(field_suggestions('箱体 SECC，1.5 mm 钢板', 'material'), {
            'material': {'value': 'SECC', 'part': 'cabinet'}, 'thickness_mm': {'value': 1.5, 'part': 'cabinet'},
        })
        self.assertEqual(field_suggestions('材料表 门板 Q235B 厚 2.0 mm 孔距 36', 'width_mm')['width_mm']['value'], None)
        self.assertEqual(field_suggestions('门板厚 2.0 mm', 'thickness_mm')['thickness_mm']['part'], 'door')
        self.assertIsNone(field_suggestions('箱壳是由1。5mm钢板制成', 'thickness_mm')['thickness_mm']['value'])
        self.assertEqual(field_suggestions('Q235B', 'material')['material']['part'], 'unknown')
        self.assertEqual(field_suggestions('RAL7035 / RAL9001', 'display_color')['display_color']['value'], None)

        order = self._new_order()
        output = BytesIO()
        pdf = canvas.Canvas(output, pagesize=(600, 800))
        pdf.drawString(55, 240, 'RAL7035')
        pdf.drawString(55, 195, 'Q235B')
        pdf.save()
        drawing = self._upload(order, 'AE202-A0.pdf', output.getvalue())
        color = drawing.capture_drawing_field('display_color', 1, [0, .676, .4, .04], 0)
        self.assertEqual(color['fields']['display_color']['value'], 'RAL7035')
        material = drawing.capture_drawing_field('material', 1, [0, .735, .4, .04], 0)
        self.assertEqual(material['fields']['material'], {'value': 'Q235B', 'part': 'unknown'})
        links = {
            'display_color': {'value': drawing.display_color, 'part': '', 'accepted': True, 'evidence': color['note']},
            'material': {'value': 'Q235B', 'part': 'unknown', 'accepted': False, 'evidence': material['note']},
        }
        drawing.write({'drawing_field_sources': {'fields': links, 'accessories': []}})
        self.assertEqual(drawing.material, 'SECC')
        links['material'] = {**links['material'], 'accepted': True}
        with self.assertRaisesRegex(ValidationError, '适用板件'):
            drawing.write({'drawing_field_sources': {'fields': links, 'accessories': []}})
        with self.assertRaises(AccessError):
            drawing.with_user(self.other).capture_drawing_field('material', 1, [0, .735, .4, .04], 0)

    def test_drawing_field_accessory_match_and_history(self):
        order = self._new_order()
        self.env['product.product'].create({'name': '五孔连接板', 'nodo_quote_accessory_name': '连接板'})
        output = BytesIO()
        pdf = canvas.Canvas(output, pagesize=(600, 800))
        pdf.drawString(55, 240, 'model BOARD-N7  2 pcs')
        pdf.save()
        content = output.getvalue()
        source = self._upload(order, 'AE202-A0.pdf', content)
        reading = source.capture_drawing_field('accessory', 1, [.06, .67, .5, .06], 0)
        accessory, note = reading['accessory'], reading['note']
        self.assertEqual([accessory[key] for key in ('name', 'model_code', 'quantity', 'basis')],
                         ['安装板', 'BOARD-N7', 2, 'unknown'])
        entry = {key: value for key, value in accessory.items() if key != 'matches'}
        entry.update(id=note['id'], evidence=note, parts={}, accepted=True)
        payload = {'fields': {}, 'accessories': [entry]}
        with self.assertRaisesRegex(ValidationError, '名称、型号和用量'):
            source.write({'drawing_field_sources': payload})
        entry['basis'] = 'per_cabinet'
        source.write({'drawing_field_sources': payload, 'accessory_selection_data': {
            'choices': {accessory['name']: True}, 'manual_names': [accessory['name']],
            'allocations': [{'name': accessory['name'], 'quantity': 2, 'model_code': accessory['model_code']}],
        }})
        self.assertEqual(source.accessory_selection_data['allocations'][0]['quantity'], 2)
        current = self._upload(order, 'AE202-B1.pdf', content)
        with self.assertRaisesRegex(ValidationError, '与当前图纸不一致'):
            current.write({'drawing_field_sources': payload})
        source.unlink()
        history, = current.get_technical_note_history()
        self.assertTrue(history['archived'])
        self.assertIn('BOARD-N7', history['notes'][0]['text'])
        self.assertEqual(history['notes'][0]['rect'], note['rect'])
        archive = self.env['nodo.contract.drawing.technical.archive'].with_user(self.seller).browse(history['id'])
        self.assertEqual(archive.file_data.content, content)

    def test_drawing_technical_note_delete_and_restore(self):
        order = self._new_order()
        output = BytesIO()
        pdf = canvas.Canvas(output, pagesize=(600, 800))
        pdf.drawString(55, 240, 'Surface smooth.')
        pdf.save()
        source = self._upload(order, 'AE202-A0.pdf', output.getvalue())
        note = source.capture_technical_note(1, [.06, .67, .5, .06], 0)['note']
        source.write({'technical_notes': [note]})
        source.write({'technical_notes': [{**note, 'deleted': True}]})
        other = self._upload(order, 'AE202-B1.pdf', output.getvalue())
        self.assertEqual(other.get_technical_note_history(), [])
        with self.assertRaises(ValidationError):
            source.write({'technical_notes': []})
        source.write({'technical_notes': [{**note, 'deleted': False}]})
        self.assertEqual(other.get_technical_note_history()[0]['notes'][0]['raw'], 'Surface smooth.')

    def test_native_quote_pdf_frames_and_confirm_same_line(self):
        defaults = self.env['sale.order'].with_user(self.seller).with_context(nodo_quote_entry=True).default_get(
            ['nodo_contract', 'quotation_document_ids'],
        )
        self.assertTrue(defaults['nodo_contract'])
        self.assertEqual(defaults['quotation_document_ids'], [])
        order = self._new_order()
        self.assertTrue(order.nodo_contract)
        self.assertIn(self.env.ref('nodo_base.group_role_sales'), self.env.ref('sale.menu_sale_quotations').group_ids)
        stream = BytesIO()
        drawing_pdf = canvas.Canvas(stream, pagesize=(600, 800))
        drawing_pdf.drawString(75, 710, 'JA')
        drawing_pdf.drawString(75, 620, 'width 900')
        drawing_pdf.drawString(75, 400, 'height 1800')
        drawing_pdf.drawString(420, 620, 'depth 400')
        drawing_pdf.save()
        drawing = self._upload(order, 'JA.pdf', stream.getvalue())
        self.assertEqual(drawing.recognition_state, 'review')
        self.assertEqual((drawing.width_mm, drawing.depth_mm, drawing.height_mm), (900, 400, 1800))
        front = drawing.get_dimension_view(1, [0.25, 0.4], rect=[0.05, 0.15, 0.4, 0.55])
        selected = {token['id']: token['value'] for token in front['tokens']}
        self.assertEqual(selected[front['horizontal']], 900)
        self.assertEqual(selected[front['vertical']], 1800)
        with self.assertRaises(ValidationError):
            order.action_nodo_submit_costing()
        with self.assertRaises(AccessError):
            drawing.with_user(self.other).get_drawing_accessory_catalog()
        self.assertFalse(drawing.cabinet_height_mm)
        with self.assertRaisesRegex(ValidationError, '柜体净高'):
            drawing.write({'cabinet_height_mm': -1})
        with self.assertRaises(AccessError):
            drawing.with_user(self.other).write({'cabinet_height_mm': 1750.5})
        drawing.write({'product_template_id': self.cabinet.product_tmpl_id.id, 'quantity': 2,
                       'cabinet_height_mm': 1750.5})
        drawing.invalidate_recordset()
        self.assertEqual((drawing.cabinet_height_mm, drawing.height_mm), (1750.5, 1800))
        self.assertEqual(drawing.active_recognition_id.review_values['cabinet_height_mm'], 1750.5)
        drawing.action_confirm_selection()
        line = drawing.order_line_id
        self.assertEqual(order.order_line, line)
        self.assertEqual((line.product_uom_qty, line.price_unit), (2, 0))
        self.assertEqual((drawing.cabinet_height_mm, line.nodo_height), (1750.5, 1800))
        drawing.write({'width_mm': 780})
        drawing.action_confirm_selection()
        self.assertEqual(order.order_line, line)
        self.assertEqual(line.nodo_effective_door, '前单开门后背板')
        self.assertEqual(order.get_selection_table()['rows'][0]['state'], 'confirmed')

    def test_pdf_without_series_is_uploaded_before_manual_selection(self):
        order = self._new_order()
        stream = BytesIO()
        pdf = canvas.Canvas(stream, pagesize=(600, 800))
        pdf.drawString(75, 710, 'Double door enclosure')
        pdf.drawString(75, 620, 'width 1000')
        pdf.drawString(75, 400, 'height 801')
        pdf.drawString(420, 620, 'depth 300')
        pdf.save()
        original = stream.getvalue()
        drawing = self._upload(order, '总装图-B1.pdf', original)
        self.assertEqual((drawing.state, drawing.recognition_state), ('pending', 'review'))
        self.assertFalse(drawing.product_series)
        self.assertEqual(drawing.file_data.content, original)
        self.assertEqual((drawing.width_mm, drawing.depth_mm, drawing.height_mm), (1000, 300, 801))
        with self.assertRaisesRegex(ValidationError, '请填写柜型'):
            drawing.action_confirm_selection()
        drawing.write({'product_series': 'JA', 'material': 'SUS304', 'base_height_mm': 60})
        self.assertEqual((drawing.product_series, drawing.material, drawing.base_height_mm), ('JA', 'SUS304', 60))
        cabinet = self.env['product.product'].create({'name': 'AE-202 双门柜', 'nodo_cabinet_series': 'JE'})
        drawing.write({'product_template_id': cabinet.product_tmpl_id.id})
        drawing.action_confirm_selection()
        self.assertEqual(drawing.order_line_id.product_id, cabinet)
        self.assertEqual(drawing.order_line_id.nodo_effective_door, '前双开门后背板')
        self.assertEqual(order.get_selection_table()['rows'][0]['state'], 'confirmed')

    def test_missing_original_ocr_keeps_image_available_for_manual_selection(self):
        order = self._new_order()
        stream = BytesIO()
        Image.new('RGB', (200, 200), 'white').save(stream, format='PNG')
        drawing = self._upload(order, '原图.png', stream.getvalue())
        self.assertEqual(drawing.recognition_state, 'failed')
        self.assertIn('运行包未配置', drawing.recognition_error)
        drawing.write({'product_template_id': self.cabinet.product_tmpl_id.id,
                       'width_mm': 900, 'depth_mm': 400, 'height_mm': 1800})
        drawing.action_confirm_selection()
        self.assertEqual(drawing.order_line_id.product_id, self.cabinet)

    def test_text_dimensions_and_accessory_matches_wait_for_review(self):
        stream = BytesIO()
        pdf = canvas.Canvas(stream, pagesize=(600, 800))
        for y, label in enumerate((
            'JA', 'width 900', 'width 800', 'depth 400', 'overall height 1900', 'cabinet height 1800',
            'base height 100', 'BOARD-N7',
        ), start=1):
            pdf.drawString(135, 710 - 45 * y, label)
        pdf.save()
        order = self._new_order()
        drawing = self._upload(order, '柜体尺寸.pdf', stream.getvalue())
        self.assertEqual((drawing.width_mm, drawing.depth_mm, drawing.height_mm), (0, 400, 0))
        result = drawing.get_dimension_view(1, [0.5, 0.5], rect=[0.1, 0.1, 0.8, 0.85])
        self.assertIsNone(result['vertical'])
        self.assertEqual({token['dimension_key'] for token in result['tokens'] if token['axis'] == 'vertical'},
                         {'total_height', 'cabinet_height', 'base_height'})
        candidate_id = drawing.active_recognition_id.id
        board, = drawing.get_drawing_accessories(candidate_id)['items']
        self.assertEqual((board['name'], board['source'], board['selected']), ('安装板', 'part_number', False))
        drawing.write({'product_template_id': self.cabinet.product_tmpl_id.id, 'width_mm': 900, 'height_mm': 1800})
        drawing.action_confirm_selection()
        self.assertFalse(drawing.order_line_id.nodo_attachments)
        drawing.write({'accessory_selection_data': {'candidate_id': candidate_id, 'choices': {'安装板': True}}})
        drawing.action_confirm_selection()
        accessory = drawing.order_line_id.nodo_attachments
        self.assertEqual(accessory.product_id, self.board)
        self.assertTrue(accessory.quantity_pending)

    def test_vision_local_region_requires_review_before_updating_quote(self):
        pdf, crop = BytesIO(), BytesIO()
        image = Image.new('RGB', (240, 200), 'white')
        image.save(pdf, format='PDF')
        image.save(crop, format='PNG')
        drawing = self._upload(self._new_order(), '局部补读.pdf', pdf.getvalue())
        drawing.write({'product_template_id': self.cabinet.product_tmpl_id.id,
                       'width_mm': 900, 'depth_mm': 400, 'height_mm': 1800})
        source = drawing.get_drawing_vision()['source']
        region = [0.2, 0.1, 0.4, 0.2]
        encoded = base64.b64encode(crop.getvalue()).decode()
        values = [
            ('width_mm', '890', 'mm', '宽 890 mm'),
            ('overall_height_mm', '1900', None, '含底座总高 1900'),
            ('thickness_mm', '105.4', 'mm', '板厚 10.54 mm'),
            ('requirement', None, None, '配焊铰链'),
            ('accessory', None, None, '配安装板'),
            ('cabinet_height_mm', '1800', 'mm', '柜体净高 1800 mm'),
            ('thickness_mm', '1.4', 'mm', '箱体料厚 1.4 mm'),
        ]
        payload = {'items': [
            {'field': field, 'value': value, 'unit': unit, 'text': text, 'status': 'explicit',
             'box': [100, 200, 400, 800]} for field, value, unit, text in values
        ]}
        response = Mock(status_code=200, headers={})
        response.json.return_value = {'status': 'completed', 'model': 'gpt-6.1-sol', 'output': [{
            'type': 'message', 'content': [{'type': 'output_text', 'text': json.dumps(payload)}],
        }]}
        with (patch.object(type(drawing), '_vision_config', return_value=('fixture-key', 'gpt-6.1-sol')),
              patch.object(type(self.env['ir.cron']), '_commit_progress', return_value=120),
              patch('odoo.addons.nodo_contract.services.drawing_vision.requests.post', return_value=response) as post):
            with self.assertRaises(AccessError):
                drawing.with_user(self.other).queue_drawing_vision(source, 1, 0, region, encoded)
            with self.assertRaises(ValidationError):
                drawing.queue_drawing_vision({**source, 'sha256': 'stale'}, 1, 0, region, encoded)
            self.assertEqual(drawing.queue_drawing_vision(source, 1, 90, region, encoded)['state'], 'queued')
            with self.assertRaises(UserError):
                drawing.queue_drawing_vision(source, 1, 90, region, encoded)
            drawing._cron_process_drawing_vision()
        post.assert_called_once()
        args = post.call_args.kwargs['json']
        image_sent, = args['input'][0]['content']
        self.assertEqual(image_sent, {'type': 'input_image', 'detail': 'high', 'image_url': 'data:image/png;base64,' + encoded})
        self.assertFalse(args['store'])
        run, = drawing.get_drawing_vision()['runs']
        self.assertNotIn('crop', drawing.sudo().vision_job)
        self.assertEqual(run['rotation'], 90)
        self.assertAlmostEqual(run['items'][0]['rect'][0], 0.24)
        self.assertEqual((drawing.width_mm, drawing.height_mm, drawing.thickness_mm), (900, 1800, 1.5))
        with self.assertRaises(UserError):
            drawing.review_drawing_vision(run['id'], '1', 'apply', 800)
        with self.assertRaises(ValidationError):
            drawing.review_drawing_vision(run['id'], '3', 'apply', 1.5)
        drawing.review_drawing_vision(run['id'], '1', 'keep')
        with self.assertRaises(ValidationError):
            drawing.review_drawing_vision(run['id'], '2', 'apply', 1800)
        with self.assertRaises(ValidationError):
            drawing.review_drawing_vision(run['id'], '3', 'apply_mm', 1.5)
        drawing.review_drawing_vision(run['id'], '2', 'apply_mm', 1800)
        drawing.review_drawing_vision(run['id'], '4', 'note')
        drawing.review_drawing_vision(run['id'], '7', 'apply', 1.5)
        self.assertIn('配焊铰链', drawing.selection_notes)
        drawing.action_confirm_selection()
        line = drawing.order_line_id
        self.assertEqual((line.nodo_width, line.nodo_height, line.price_unit), (900, 1900, 0))
        self.assertAlmostEqual(drawing.thickness_mm, 1.4)
        drawing.invalidate_recordset()
        saved_run, = drawing.get_drawing_vision()['runs']
        self.assertEqual([(entry['field'], entry.get('reviewed_value', entry['candidate'])) for entry in saved_run['items']
                          if entry['field'] in ('cabinet_height_mm', 'overall_height_mm')],
                         [('overall_height_mm', 1900), ('cabinet_height_mm', 1800)])
        self.assertEqual(saved_run['items'][1]['unit'], '')
        self.assertEqual(saved_run['items'][1]['reviewed_unit'], 'mm')
        self.assertEqual(saved_run['items'][6]['decision'], 'apply')
        self.assertFalse(line.nodo_attachments)

    def test_vision_missing_and_incomplete_do_not_offer_a_result(self):
        pdf, crop = BytesIO(), BytesIO()
        image = Image.new('RGB', (100, 100), 'white')
        image.save(pdf, format='PDF')
        image.save(crop, format='PNG')
        drawing = self._upload(self._new_order(), '扫描图.pdf', pdf.getvalue())
        review = drawing.get_drawing_vision()
        self.assertFalse(review['configured'])
        region = [0.15, 0.1, 0.4, 0.35]
        encoded = base64.b64encode(crop.getvalue()).decode()
        with self.assertRaises(UserError):
            drawing.queue_drawing_vision(review['source'], 1, 0, region, encoded)
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'incomplete'}
        with (patch.object(type(drawing), '_vision_config', return_value=('fixture-key', 'gpt-6.1-sol')),
              patch.object(type(self.env['ir.cron']), '_commit_progress', return_value=120),
              patch('odoo.addons.nodo_contract.services.drawing_vision.requests.post', return_value=response)):
            drawing.queue_drawing_vision(review['source'], 1, 0, region, encoded)
            drawing._cron_process_drawing_vision()
        review = drawing.get_drawing_vision()
        self.assertEqual(review['state'], 'failed')
        self.assertIn('未完整返回', review['error'])
        self.assertFalse(review['runs'])

    def _vision_page_response(self, fields, regions, missing=(), reread=(), accessories=(), on_dimensions=None):
        response = Mock(status_code=200, headers={'x-request-id': 'page-fixture'})
        output = {
            'productScope': 'single', 'regions': regions,
            'dimensions': [row for row in fields if row['field'] in DIMENSIONS],
            'fields': [row for row in fields if row['field'] not in DIMENSIONS],
            'accessories': list(accessories), 'missing': list(missing), 'reread': list(reread),
        }
        text = json.dumps(output)
        completed = {'status': 'completed', 'output': [
            {'type': 'message', 'content': [{'type': 'output_text', 'text': text}]},
        ]}
        response.json.return_value = completed

        def stream():
            boundary = text.index('"fields":') + len('"fields":')
            for delta in (text[:boundary - 3], text[boundary - 3:boundary]):
                yield b'data: ' + json.dumps({'type': 'response.output_text.delta', 'delta': delta}).encode()
            if on_dimensions:
                on_dimensions()
            yield b'data: ' + json.dumps({'type': 'response.completed', 'response': completed}).encode()

        response.iter_lines.side_effect = lambda **_kwargs: stream()
        return response

    @patch('odoo.addons.nodo_contract.services.drawing_page_text.worker_ready', new=lambda: False)
    def test_vision_page_uses_view_dimensions_and_reviewed_selection(self):
        pdf = BytesIO()
        Image.new('RGB', (300, 180), 'white').save(pdf, format='PDF')
        drawing = self._upload(self._new_order(), '单柜识图.pdf', pdf.getvalue())
        source = drawing.get_drawing_vision()['source']
        regions = [
            {'id': 'right-front', 'kind': 'front', 'box': [460, 100, 910, 730]},
            {'id': 'left-side', 'kind': 'side', 'box': [60, 130, 360, 740]},
            {'id': 'materials', 'kind': 'material', 'box': [430, 820, 940, 985]},
            {'id': 'size-table', 'kind': 'specification', 'box': [40, 810, 400, 985]},
            {'id': 'accessories', 'kind': 'accessories', 'box': [45, 20, 435, 90]},
        ]

        def item(field, value, text, region, box, scope='cabinet'):
            return {'field': field, 'value': value, 'text': text, 'unit': 'mm', 'scope': scope,
                    'status': 'explicit', 'region_id': region, 'box': box, 'model_code': None, 'quantity': None}

        fields = [
            item('width_mm', '1050', '1050', 'right-front', [655, 110, 723, 132]),
            item('depth_mm', '400', '400', 'left-side', [140, 142, 185, 162]),
            item('overall_height_mm', '2000', '2000', 'right-front', [880, 410, 910, 455]),
            item('width_mm', '900', '900', 'materials', [625, 850, 693, 875]),
            item('width_mm', '1100', '1100', 'right-front', [612, 870, 663, 885]),
            item('width_mm', '330', '330', 'right-front', [525, 310, 560, 338], scope='component'),
            item('depth_mm', '520', '深度 520', 'size-table', [140, 855, 265, 871]),
            item('base_height_mm', '100', '底座高度 100', 'size-table', [120, 882, 240, 904]),
        ]
        def check_first_result():
            review = drawing.get_drawing_vision()
            self.assertEqual(review['stage'], 'overview')
            self.assertEqual(review['runs'][0]['items'][0]['candidate'], 1050)
            self.assertFalse(drawing.width_mm)

        response = self._vision_page_response(
            fields, regions, missing=['cabinet_height_mm', 'requirement'], on_dimensions=check_first_result,
            accessories=[{'value': '安装板', 'text': '安装板 AP-04，每台 1 块。', 'region_id': 'accessories',
                          'box': [73, 38, 280, 63], 'status': 'explicit', 'model_code': 'AP-04', 'quantity': '1 件/台'}],
        )
        with (patch.object(type(drawing), '_vision_config', return_value=('fixture-key', 'gpt-6.1-sol')),
              patch.object(type(self.env['ir.cron']), '_commit_progress', return_value=120),
              patch('odoo.addons.nodo_contract.services.drawing_vision.requests.post', return_value=response) as post):
            with self.assertRaises(AccessError):
                drawing.with_user(self.other).queue_drawing_vision_page(source, 1, 90)
            with self.assertRaises(ValidationError):
                drawing.queue_drawing_vision_page({**source, 'sha256': 'stale'}, 1, 90)
            with self.assertRaises(ValidationError):
                drawing.queue_drawing_vision_page(source, 2, 90)
            self.assertEqual(drawing.queue_drawing_vision_page(source, 1, 90)['state'], 'queued')
            job_id = drawing.sudo().vision_job['id']
            drawing.queue_drawing_vision_page(source, 1, 90)
            self.assertEqual(drawing.sudo().vision_job['id'], job_id)
            drawing._cron_process_drawing_vision()
        post.assert_called_once()
        request = post.call_args.kwargs['json']
        self.assertEqual(request['text']['format']['name'], 'drawing_intake')
        self.assertFalse(request['store'])
        self.assertTrue(request['stream'])
        image_url = request['input'][0]['content'][1]['image_url']
        with Image.open(BytesIO(base64.b64decode(image_url.split(',')[1]))) as rendered:
            self.assertGreater(rendered.height, rendered.width)
        review = drawing.get_drawing_vision()
        self.assertEqual(review['state'], 'ready')
        run, = review['runs']
        self.assertEqual(run['rotation'], 90)
        self.assertNotIn('crop', drawing.sudo().vision_job)
        self.assertEqual(run['missing_fields'], ['cabinet_height_mm', 'requirement'])
        self.assertEqual([(row['field'], row['candidate'], row['source_kind']) for row in run['items']], [
            ('width_mm', 1050, 'front'), ('depth_mm', 400, 'side'),
            ('overall_height_mm', 2000, 'front'), ('base_height_mm', 100, 'specification'),
            ('accessory', None, 'accessories'),
        ])
        self.assertEqual((run['items'][-1]['model_code'], run['items'][-1]['quantity']), ('AP-04', '每台 1 块'))
        self.assertFalse(drawing.width_mm)
        drawing.review_drawing_vision(run['id'], '1', 'apply')
        self.assertEqual(drawing.width_mm, 1050)
        self.assertFalse(drawing.order_line_id)

    @patch('odoo.addons.nodo_contract.services.drawing_page_text.worker_ready', new=lambda: False)
    def test_vision_page_timeout_in_reread_keeps_first_candidates(self):
        pdf = BytesIO()
        Image.new('RGB', (180, 200), 'white').save(pdf, format='PDF')
        drawing = self._upload(self._new_order(), '复读超时.pdf', pdf.getvalue())
        response = self._vision_page_response(
            [{'field': 'depth_mm', 'value': '400', 'unit': 'mm', 'text': '400', 'region_id': 'side',
              'status': 'explicit', 'scope': 'cabinet', 'box': [190, 700, 248, 730]}],
            [{'id': 'side', 'kind': 'side', 'box': [100, 120, 400, 790]},
             {'id': 'front', 'kind': 'front', 'box': [460, 120, 940, 790]}],
            missing=['accessory', 'requirement'],
            reread=[{'field': 'width_mm', 'region_id': 'front', 'box': [490, 125, 910, 240]}],
        )

        def recognize(_url, **kwargs):
            if kwargs['json']['input'][0]['content'][0]['text'].startswith('核读本页'):
                return response
            review = drawing.get_drawing_vision()
            self.assertEqual(review['stage'], 'reread')
            run, = review['runs']
            drawing.review_drawing_vision(run['id'], '1', 'apply')
            raise ReadTimeout()

        with (patch.object(type(drawing), '_vision_config', return_value=('fixture-key', 'gpt-6.1-sol')),
              patch.object(type(self.env['ir.cron']), '_commit_progress', return_value=120),
              patch('odoo.addons.nodo_contract.services.drawing_vision.requests.post', side_effect=recognize) as post):
            drawing.queue_drawing_vision_page(drawing.get_drawing_vision()['source'], 1, 0)
            drawing._cron_process_drawing_vision()
        self.assertEqual(post.call_count, 2)
        review = drawing.get_drawing_vision()
        self.assertEqual(review['state'], 'ready')
        self.assertIn('保留整页', review['notice'])
        run, = review['runs']
        self.assertEqual(run['items'][0]['decision'], 'apply')
        self.assertEqual(drawing.depth_mm, 400)

    def test_openai_crop_recovers_height_and_preserves_plinth_review(self):
        pdf = BytesIO()
        Image.new('RGB', (300, 200), 'white').save(pdf, format='PDF')
        regions = [
            {'id': 'front', 'kind': 'front', 'box': [120, 60, 435, 490]},
            {'id': 'side', 'kind': 'side', 'box': [470, 80, 670, 550]},
            {'id': 'notes', 'kind': 'requirements', 'box': [100, 680, 900, 855]},
            {'id': 'base', 'kind': 'specification', 'box': [100, 890, 900, 980]},
        ]

        def mark(field, value, region, box, text=None):
            return dict(field=field, value=value, text=text or value, unit='mm', scope='cabinet',
                        status='explicit', region_id=region, box=box)

        width = mark('width_mm', '260', 'front', [240, 80, 265, 99])
        marks = [width, mark('depth_mm', '150', 'side', [548, 490, 567, 510]),
                 mark('thickness_mm', '1.5', 'notes', [140, 719, 395, 738], '箱体 1.5 mm'),
                 mark('display_color', 'RAL7035', 'notes', [140, 752, 395, 774], '喷塑 RAL7035')]
        base = mark('base_height_mm', '100', 'base', [160, 912, 298, 938], '底座高度 100')
        area = {'field': 'overall_height_mm', 'region_id': 'front', 'box': [380, 230, 430, 380]}
        height = {**mark('overall_height_mm', '260', 'crop-1', [320, 340, 600, 560]), 'unit': None}
        reread = self._vision_page_response([height], [{'id': 'crop-1', 'kind': 'front', 'box': [0, 0, 1000, 1000]}])
        rect = [.396, .281, .014, .033]
        for include_base in (False, True):
            with self.subTest(base=include_base):
                drawing = self._upload(self._new_order(), '竖排尺寸.pdf', pdf.getvalue())
                response = self._vision_page_response(marks + ([base] if include_base else []), regions,
                                                      missing=['material', 'coating'], reread=[area])
                text = response.json.return_value['output'][0]['content'][0]['text']
                response.iter_lines.side_effect = None
                response.iter_lines.return_value = [
                    b'data: ' + json.dumps({'type': 'response.output_text.delta', 'delta': text[:-1]}).encode(),
                    b'data: {"type":"response.incomplete","response":{"status":"incomplete"}}',
                ]
                with (patch.object(type(drawing), '_vision_config', return_value=('fixture-key', 'gpt-6.1-sol')),
                      patch.object(type(self.env['ir.cron']), '_commit_progress', return_value=120),
                      patch('odoo.addons.nodo_contract.services.drawing_page_text.paddle_request') as ocr,
                      patch('odoo.addons.nodo_contract.services.drawing_vision.requests.post', side_effect=[response, reread]) as post):
                    drawing.queue_drawing_vision_page(drawing.get_drawing_vision()['source'], 1, 90, True)
                    drawing._cron_process_drawing_vision()
                self.assertEqual(post.call_count, 2)
                ocr.assert_not_called()
                review = drawing.get_drawing_vision()
                self.assertEqual(review['state'], 'ready')
                run, = review['runs']
                self.assertEqual(run['provider'], 'openai')
                self.assertTrue(run['partial_overview'])
                self.assertNotIn('柜体高未读清', review['notice'])
                height, = [row for row in run['items'] if row['field'] == 'overall_height_mm']
                self.assertEqual((height['value'], [round(value, 3) for value in height['rect']], height['unit']),
                                 ('260', rect, ''))
                self.assertFalse(drawing.height_mm)
                if include_base:
                    with self.assertRaisesRegex(ValidationError, '独立底座'):
                        drawing.review_drawing_vision(run['id'], height['id'], 'apply_mm')
                    self.assertFalse(drawing.height_mm)
                else:
                    drawing.review_drawing_vision(run['id'], height['id'], 'apply_mm')
                    self.assertEqual(drawing.height_mm, 260)

    def test_openai_timeout_preserves_older_history_and_allows_retry(self):
        pdf = BytesIO()
        Image.new('RGB', (300, 200), 'white').save(pdf, format='PDF')
        drawing = self._upload(self._new_order(), '已有宽深的扫描图.pdf', pdf.getvalue())
        source = drawing.get_drawing_vision()['source']
        previous_items = [
            dict(id='1', field='width_mm', target='width_mm', value='260', text='260', unit='mm', candidate=260,
                 status='explicit', rect=[.24, .08, .024, .019], source_kind='front', reader='paddle'),
            dict(id='2', field='depth_mm', target='depth_mm', value='150', text='150', unit='mm', candidate=150,
                 status='explicit', rect=[.547, .492, .02, .019], source_kind='side', reader='paddle'),
        ]
        drawing._trusted_write({'vision_history': [dict(id='prior-run', mode='page', source=source, page=1,
                                                       rotation=90, items=previous_items)]})
        with (patch.object(type(drawing), '_vision_config', return_value=('fixture-key', 'gpt-6.1-sol')),
              patch.object(type(self.env['ir.cron']), '_commit_progress', return_value=120),
              patch('odoo.addons.nodo_contract.services.drawing_page_text.paddle_request') as ocr,
              patch('odoo.addons.nodo_contract.services.drawing_vision.requests.post', side_effect=ReadTimeout) as post):
            drawing.queue_drawing_vision_page(source, 1, 90, True)
            drawing._cron_process_drawing_vision()
            post.assert_called_once()
            self.assertGreater(post.call_args.kwargs['timeout'].total, 30)
            review = drawing.get_drawing_vision()
            self.assertEqual(review['state'], 'failed')
            self.assertIn('连接超时', review['error'])
            self.assertEqual([run['id'] for run in review['runs']], ['prior-run'])
            self.assertEqual(drawing.queue_drawing_vision_page(source, 1, 90, True)['state'], 'queued')
        ocr.assert_not_called()
        self.assertFalse(drawing.height_mm)

    def test_one_click_requires_openai_configuration(self):
        pdf = BytesIO()
        Image.new('RGB', (300, 200), 'white').save(pdf, format='PDF')
        drawing = self._upload(self._new_order(), '未配置识图.pdf', pdf.getvalue())
        with patch.object(type(drawing), '_vision_config', side_effect=UserError('当前公司尚未配置 OpenAI 识图。')):
            review = drawing.get_drawing_vision()
            self.assertFalse(review['configured'])
            self.assertIn('OpenAI', review['configuration_message'])
            with self.assertRaisesRegex(UserError, '未配置 OpenAI'):
                drawing.queue_drawing_vision_page(review['source'], 1, 0, True)
        self.assertFalse(drawing.vision_state)

    def test_openai_ae_appearance_suggestions_require_explicit_adoption(self):
        pdf = BytesIO()
        Image.new('RGB', (300, 200), 'white').save(pdf, format='PDF')
        drawing = self._upload(self._new_order(), '外观核对.pdf', pdf.getvalue())
        regions = [{'id': 'cabinet-notes', 'kind': 'requirements', 'box': [100, 450, 860, 950]}]

        def read(field, value, text, y, *, scope='cabinet', unit=None):
            return dict(field=field, value=value, text=text, box=[120, y, 510, y + 35], region_id='cabinet-notes',
                        unit=unit, status='explicit', scope=scope)

        readings = [
            read('material', 'SUS304 不锈钢', '箱体材质为 SUS 304 不锈钢板', 500),
            read('material', 'SECC', '门板材质为 SECC', 550, scope='component'),
            read('thickness_mm', '2.0', '箱体板厚 2.0 mm', 600, unit='mm'),
            read('coating', '平光喷塑', '箱体表面处理为平光喷塑', 650),
            read('display_color', 'RAL7035', '喷涂色号 RAL7035', 700),
        ]
        responses = [self._vision_page_response(readings, regions), self._vision_page_response([
            read('material', 'SUS316', '箱体材质为 SUS316', 500), *readings[1:3],
            read('coating', '橘纹', '箱体表面采用橘纹', 650), readings[-1],
        ], regions)]
        with (patch.object(type(drawing), '_vision_config', return_value=('fixture-key', 'gpt-6.1-sol')),
              patch.object(type(self.env['ir.cron']), '_commit_progress', return_value=120),
              patch('odoo.addons.nodo_contract.services.drawing_vision.requests.post', side_effect=responses) as post):
            source = drawing.get_drawing_vision()['source']
            drawing.queue_drawing_vision_page(source, 1, 0, True)
            drawing._cron_process_drawing_vision()
            review = drawing.get_drawing_vision()
            self.assertEqual(review['state'], 'ready')
            run = review['runs'][-1]
            items = {item['field']: item for item in run['items']}
            self.assertEqual(run['provider'], 'openai')
            self.assertEqual({key: item['candidate'] for key, item in items.items()},
                             {'material': 'SUS304', 'thickness_mm': 2, 'coating': 'gloss', 'display_color': 'RAL7035'})
            self.assertAlmostEqual(items['material']['rect'][1], .5)
            self.assertAlmostEqual(items['coating']['rect'][1], .65)
            self.assertEqual((drawing.material, drawing.coating_type), ('SECC', 'orange'))
            self.assertFalse((drawing.ae_selection_data or {}).get('reviewed'))
            with self.assertRaisesRegex(UserError, '选型值已变化'):
                drawing.review_drawing_vision(run['id'], items['material']['id'], 'apply', 'SUS316', True)
            drawing.review_drawing_vision(run['id'], items['material']['id'], 'apply', 'SECC', True)
            drawing.review_drawing_vision(run['id'], items['coating']['id'], 'apply', 'orange', True)
            self.assertEqual((drawing.material, drawing.coating_type), ('SUS304', 'gloss'))
            self.assertEqual(set(drawing.ae_selection_data['reviewed']), {'material', 'coating_type'})

            request = post.call_args.kwargs['json']['input'][0]['content'][0]['text']
            for label in ('箱体材质', '箱体板厚', '表面处理', '色号'):
                self.assertIn(label, request)
            drawing.queue_drawing_vision_page(source, 1, 0, True)
            drawing._cron_process_drawing_vision()
            self.assertEqual((drawing.material, drawing.coating_type), ('SUS304', 'gloss'))
            later = {item['field']: item['candidate'] for item in drawing.get_drawing_vision()['runs'][-1]['items']}
            self.assertEqual((later['material'], later['coating']), ('SUS316', 'orange'))
        self.assertEqual(post.call_count, 2)

    def test_openai_ae_appearance_keeps_uncertain_and_unsupported_options_as_evidence(self):
        regions = [{'id': 'notes', 'kind': 'requirements', 'box': [100, 500, 850, 940]}]
        payload = dict(productScope='single', regions=regions, dimensions=[], accessories=[], missing=[], reread=[], fields=[
            dict(field='material', value='Q235B', text='箱体材质 Q235B', box=[110, 540, 410, 570],
                 region_id='notes', unit=None, status='explicit', scope='cabinet'),
            dict(field='material', value='SUS304', text='图签材料 SUS304', box=[110, 590, 410, 620],
                 region_id='notes', unit=None, status='explicit', scope='unknown'),
            dict(field='coating', value='平光', text='表面平整光滑，喷塑 RAL7035', box=[110, 640, 430, 670],
                 region_id='notes', unit=None, status='explicit', scope='cabinet'),
            dict(field='coating', value='橘纹', text='箱体采用橘纹或平光', box=[110, 690, 440, 720],
                 region_id='notes', unit=None, status='explicit', scope='cabinet'),
            dict(field='coating', value='橘纹', text='箱体表面不得采用橘纹', box=[110, 740, 440, 770],
                 region_id='notes', unit=None, status='explicit', scope='cabinet'),
        ])
        items, _, _, _ = page_readings(payload)
        self.assertEqual(len(items), 5)
        self.assertTrue(all(item['candidate'] is None for item in items))
        self.assertEqual(items[1]['status'], 'unclear')
        self.assertEqual(items[0]['text'], '箱体材质 Q235B')

    @patch('odoo.addons.nodo_contract.services.drawing_page_text.worker_ready', new=lambda: False)
    def test_vision_page_keeps_partial_readings_and_retries_document_details(self):
        pdf = BytesIO()
        Image.new('RGB', (300, 200), 'white').save(pdf, format='PDF')
        regions = [
            {'id': 'front', 'kind': 'front', 'box': [110, 140, 490, 720]},
            {'id': 'notes', 'kind': 'requirements', 'box': [90, 755, 514, 970]},
        ]
        width = {'field': 'width_mm', 'value': '900', 'text': '900', 'unit': 'mm', 'scope': 'cabinet',
                 'status': 'explicit', 'region_id': 'front', 'box': [210, 152, 310, 180]}
        clause = {'field': 'requirement', 'value': None, 'text': '折边去毛刺。', 'unit': None, 'scope': 'cabinet',
                  'status': 'explicit', 'region_id': 'notes', 'box': [100, 770, 390, 798]}
        next_clause = {**clause, 'text': '2. 柜内接地处保留导电面。', 'box': [100, 810, 428, 846]}
        finish = {**clause, 'field': 'coating', 'value': '平光', 'text': '3. 柜体内外平光喷涂。',
                  'box': [100, 900, 430, 935]}
        accessory = {'value': '柜门锁', 'text': '柜门锁 MS813，每台 1 件。', 'region_id': 'notes',
                     'box': [100, 864, 428, 895], 'status': 'explicit', 'model_code': 'MS813', 'quantity': '每台 1 件'}
        prefix = json.dumps({
            'productScope': 'single', 'regions': regions, 'dimensions': [width], 'fields': [clause, finish],
        })[:-2] + ', {"field":'
        first = Mock(status_code=200, headers={'x-request-id': 'first-fixture'})
        first.iter_lines.return_value = [
            b'data: ' + json.dumps({'type': 'response.output_text.delta', 'delta': prefix}).encode(),
            b'data: {"type":"response.incomplete","response":{"status":"incomplete"}}',
        ]
        complete = Mock(status_code=200, headers={'x-request-id': 'details-fixture'})
        complete.json.return_value = {'status': 'completed', 'output': [{'type': 'message', 'content': [{
            'type': 'output_text', 'text': json.dumps({
                'productScope': 'single', 'regions': regions, 'accessories': [accessory],
                'fields': [{**clause, 'text': '１．折边去毛刺。'}, next_clause], 'missing': ['material'],
            }),
        }]}]}

        for recover in (True, False):
            with self.subTest(recover=recover):
                drawing = self._upload(self._new_order(), '附件与技术条款.pdf', pdf.getvalue())

                def recognize(_url, **kwargs):
                    schema = kwargs['json']['text']['format']['name']
                    if schema == 'drawing_intake':
                        return first
                    self.assertEqual(schema, 'drawing_details')
                    self.assertIn('技术要求', kwargs['json']['input'][0]['content'][0]['text'])
                    review = drawing.get_drawing_vision()
                    self.assertEqual(review['stage'], 'details')
                    run, = review['runs']
                    self.assertEqual([item['field'] for item in run['items']], ['width_mm', 'requirement', 'coating'])
                    drawing.review_drawing_vision(run['id'], '1', 'apply')
                    if recover:
                        return complete
                    raise ReadTimeout()

                with (patch.object(type(drawing), '_vision_config', return_value=('fixture-key', 'gpt-6.1-sol')),
                      patch.object(type(self.env['ir.cron']), '_commit_progress', return_value=120),
                      patch('odoo.addons.nodo_contract.services.drawing_vision.requests.post', side_effect=recognize) as post):
                    drawing.queue_drawing_vision_page(drawing.get_drawing_vision()['source'], 1, 0)
                    drawing._cron_process_drawing_vision()
                self.assertEqual(post.call_count, 2)
                review = drawing.get_drawing_vision()
                self.assertEqual(review['state'], 'ready')
                run, = review['runs']
                self.assertTrue(run['partial_overview'])
                self.assertEqual(drawing.width_mm, 900)
                self.assertEqual(next(item for item in run['items'] if item['id'] == '1')['decision'], 'apply')
                clauses = [item['text'] for item in run['items'] if item['field'] == 'requirement']
                if recover:
                    self.assertEqual(clauses, [clause['text'], next_clause['text'], finish['text'], accessory['text']])
                    attachment, = [item for item in run['items'] if item['field'] == 'accessory']
                    self.assertEqual((attachment['model_code'], attachment['quantity']), ('MS813', '每台 1 件'))
                    self.assertFalse(run['unread_detail_fields'])
                    self.assertEqual(run['detail_request_id'], 'details-fixture')
                    self.assertIn('material', run['missing_fields'])
                    self.assertFalse(drawing.accessory_selection_data)
                else:
                    self.assertEqual(clauses, [clause['text'], finish['text']])
                    self.assertEqual(run['unread_detail_fields'], ['accessory'])
                    self.assertIn('附件未读清', review['notice'])
                    self.assertNotIn('accessory', run['missing_fields'])

    def test_archived_pdf_sources_and_deleted_clause_protection(self):
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        output = BytesIO()
        pdf = canvas.Canvas(output, pagesize=(850, 600))
        pdf.setFont('STSong-Light', 14)
        pdf.drawString(48, 535, '整柜宽度:1000 mm 深度:300 mm 外形总高:801 mm')
        pdf.drawString(48, 470, '箱体材质:SECC 箱体板厚:1.5 mm')
        pdf.drawString(635, 470, 'Q235B')
        pdf.drawString(48, 420, '附件名称:A3 资料盒')
        pdf.drawString(48, 403, '型号:JN-ATT-010')
        pdf.drawString(48, 386, '每台2件')
        pdf.drawString(48, 350, '附件名称:铭牌')
        pdf.drawString(48, 333, '每台？件')
        pdf.drawString(48, 190, '技术要求')
        pdf.drawString(48, 172, '1.表面平整光滑，平光喷涂RAL7035。')
        pdf.drawString(48, 154, '2.折弯处去除毛刺。')
        pdf.save()
        self.env['product.product'].create({'name': 'A3 资料盒', 'nodo_quote_accessory_name': 'A3 资料盒',
                                            'default_code': 'JN-ATT-010'})
        drawing = self._upload(self._new_order(), '自动识图.pdf', output.getvalue())
        before = drawing.capture_drawing_field('display_color', 1, [.04, .69, .43, .047], 0)['note']
        links = {'accessories': [], 'fields': {'display_color': {
            'evidence': before, 'accepted': True, 'value': 'RAL7035 浅灰', 'part': '',
        }}}
        drawing.write({'drawing_field_sources': links})
        selected_before = drawing.accessory_selection_data

        def archive_previous_run():
            catalog = drawing.order_id._nodo_accessory_catalog()
            items = read_native_text(output.getvalue(), 1, 0, catalog)
            job = dict(id=f"previous-{len(drawing.vision_history or [])}", mode='page',
                       source=drawing._vision_source(), page=1, rotation=0)
            drawing._finish_drawing_vision(job, {'items': items, 'missing_fields': []})
            return drawing.get_drawing_vision()['runs'][-1]

        run = archive_previous_run()
        self.assertEqual({item['field']: item['candidate'] for item in run['items'] if item['field'] in DIMENSIONS},
                         {'width_mm': 1000, 'depth_mm': 300, 'overall_height_mm': 801})
        self.assertEqual([item['value'] for item in run['items'] if item['field'] == 'display_color'], ['RAL7035'])
        title = next(item for item in run['items'] if item['value'] == 'Q235B')
        self.assertEqual((title['status'], title['part'], title['candidate']), ('unclear', 'unknown', None))
        a3 = next(item for item in run['items'] if item['value'] == 'A3 资料盒')
        self.assertEqual((a3['model_code'], a3['quantity'], a3['status']), ('JN-ATT-010', '2 件/台', 'explicit'))
        self.assertEqual(set(a3['parts']), {'name', 'model_code', 'quantity'})
        self.assertEqual(len({tuple(rect) for rect in a3['parts'].values()}), 3)
        reviewed = drawing.get_drawing_vision_evidence(run['id'], a3['id'])
        self.assertEqual(reviewed['accessory']['basis'], 'per_cabinet')
        for evidence in [reviewed['note'], *reviewed['parts'].values()]:
            drawing._validate_field_source(evidence)
        with self.assertRaises(AccessError):
            drawing.with_user(self.other).get_drawing_vision_evidence(run['id'], a3['id'])
        plaque = next(item for item in run['items'] if item['value'] == '铭牌')
        self.assertEqual((plaque['status'], plaque['quantity']), ('unclear', None))
        self.assertEqual(drawing.accessory_selection_data, selected_before)
        self.assertFalse(drawing.width_mm)
        self.assertEqual(drawing.material, 'SECC')
        clause = next(item for item in run['items'] if item['field'] == 'requirement')
        drawing.review_drawing_vision(run['id'], clause['id'], 'note')
        note, = drawing.technical_notes
        drawing.write({'technical_notes': [{**note, 'deleted': True}]})
        rerun = archive_previous_run()
        repeated = next(item for item in rerun['items'] if item['text'] == clause['text'] and item['field'] == 'requirement')
        self.assertTrue(repeated['saved_note'])
        drawing.review_drawing_vision(rerun['id'], repeated['id'], 'note')
        self.assertEqual(drawing.technical_notes, [{**note, 'deleted': True}])
        self.assertEqual(drawing.drawing_field_sources, links)

    def test_automatic_drawing_scan_preserves_part_scope_and_literal_quantity(self):
        items = _extract([
            _entry('技术要求', [.06, .72, .07, .015], .99),
            _entry('1. 箱体采用1.5mm钢板。', [.06, .74, .18, .016], .98),
            _entry('2. 表面平整光滑，喷塑RAL7035。', [.06, .77, .31, .016], .98),
            _entry('门板板厚：2 mm', [.63, .45, .14, .017], .97),
            _entry('Q235B', [.85, .9, .05, .015], .99),
            _entry('附件名称：A3 资料盒 型号：JN-ATT-010 2件', [.19, .26, .53, .018], .97),
            _entry('供应商配铰链门锁', [.19, .32, .22, .016], .97),
        ], {'A3 资料盒': {'part_numbers': ['JN-ATT-010']}}, 'paddle')
        by_value = {item['value']: item for item in items}
        self.assertEqual(by_value['1.5']['candidate'], 1.5)
        self.assertEqual((by_value['2']['part'], by_value['2']['candidate']), ('door', None))
        self.assertEqual((by_value['Q235B']['part'], by_value['Q235B']['candidate']), ('unknown', None))
        self.assertEqual(by_value['RAL7035']['reader'], 'paddle')
        self.assertEqual(by_value['A3 资料盒']['accessory']['basis'], 'unknown')
        self.assertEqual(by_value['A3 资料盒']['status'], 'unclear')
        self.assertEqual({by_value[name]['quantity'] for name in ('铰链', '门锁')}, {None})
        self.assertEqual(len([item for item in items if item['field'] == 'requirement']), 2)

    def test_accessory_match_counts_repeated_hanzi_without_model_digits(self):
        counts = Counter(chinese_characters('安装，序号 100'))
        self.assertEqual(accessory_overlap('安装板 99', counts), {
            'text': '安装', 'matched_count': 2, 'name_count': 3, 'rate': 66.7,
        })
        self.assertIsNone(accessory_overlap('安装安装板', counts))

    def test_selection_form_keeps_review_panes_and_sales_actions(self):
        view_id = self.env.ref('nodo_contract.view_drawing_selection').id
        model = self.env['nodo.contract.drawing'].with_user(self.seller)
        arch = etree.fromstring(model.get_view(view_id, 'form')['arch'])
        self.assertEqual(arch.xpath('.//*[@data-drawing-pane]/@data-drawing-pane'),
                         ['results', 'parameters', 'vision'])
        self.assertTrue(arch.xpath('.//field[@widget="nodo_contract_drawing_sections"]'))
        self.assertTrue(arch.xpath('.//*[@data-drawing-pane="results"]//field[@widget="nodo_contract_drawing_results"]'))
        self.assertTrue(arch.xpath('./field[@name="height_mm"][@invisible="1"]'))
        self.assertTrue(arch.xpath('./field[@name="ae_selection_data"][@invisible="1"]'))
        self.assertTrue(arch.xpath('.//*[@data-drawing-pane="vision"]//field[@name="vision_state"]'))
        self.assertTrue(arch.xpath('.//footer/button[@name="action_confirm_selection"]'))
