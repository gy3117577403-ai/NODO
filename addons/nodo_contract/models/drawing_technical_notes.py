import re
from hmac import compare_digest
from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import hmac

from ..services.drawing_field_capture import (
    ACCESSORY_PARTS, BASIS_TYPES, FIELD_LABELS, NUMERIC_LABELS, PART_FIELDS, PARTS, accessory_suggestion, field_suggestions,
)
from ..services.quote_price import CABINET_SERIES, COATINGS, DOORS, checked_number
from ..services.technical_note_reader import NOTE_LIMIT, read_note_region


NOTE_EVIDENCE = ('id', 'page', 'rotation', 'rect', 'source', 'raw')
NOTE_KEYS = {*NOTE_EVIDENCE, 'text', 'proof'}


def _valid_note(note):
    return (isinstance(note, dict) and set(note) - {'deleted'} == NOTE_KEYS
            and isinstance(note['id'], str) and re.fullmatch('[a-f0-9]{32}', note['id'])
            and note['source'] in ('pdf', 'paddle', 'manual')
            and all(isinstance(note[key], str) and len(note[key]) <= NOTE_LIMIT for key in ('text', 'raw'))
            and isinstance(note['proof'], str) and re.fullmatch('[a-f0-9]{64}', note['proof'])
            and type(note.get('deleted', False)) is bool)


def _source_history(source):
    notes = [note for note in source.technical_notes or [] if not note.get('deleted')]
    data = source.drawing_field_sources or {}
    for key, entry in data.get('fields', {}).items():
        value = dict(COATINGS).get(entry['value'], entry['value']) if key == 'coating_type' else entry['value']
        notes.append({**entry['evidence'], 'history_key': key, 'text': f'{FIELD_LABELS[key]} · {value or "待核对"}'})
    for entry in data.get('accessories', []):
        label = ' · '.join(filter(None, (entry['name'], entry['model_code'],
                                        f"{entry['quantity']:g}{entry['unit']}" if entry['quantity'] else '')))
        notes.append({**entry['evidence'], 'history_key': entry['id'], 'text': f'附件 · {label or "待核对"}'})
        for part, evidence in entry['parts'].items():
            notes.append({**evidence, 'history_key': f"{entry['id']}-{part}",
                          'text': f'{ACCESSORY_PARTS[part]} · {entry[part] or "待核对"}'})
    return [{key: value for key, value in note.items() if key != 'proof'} for note in notes]


class DrawingTechnicalNotes(models.Model):
    _inherit = 'nodo.contract.drawing'

    technical_notes = fields.Json(string='框取的技术要求', copy=False)
    drawing_field_sources = fields.Json(string='图纸字段来源', copy=False)

    def _technical_note_signature(self, note):
        evidence = {**note, 'rect': [float(value) for value in note['rect']]}
        return hmac(self.env(su=True), 'nodo-drawing-note', (
            self.order_id.id, self.id, self.sha256, *(evidence[key] for key in NOTE_EVIDENCE),
        ))

    def _check_note_region(self, page, rect, rotation):
        if (self.file_kind != 'pdf' or type(page) is not int or not 1 <= page <= self.page_count
                or type(rotation) is not int or rotation not in (0, 90, 180, 270)
                or not isinstance(rect, list) or len(rect) != 4 or not all(map(checked_number, rect))
                or min(rect[:2]) < 0 or min(rect[2:]) < .002
                or rect[0] + rect[2] > 1.000001 or rect[1] + rect[3] > 1.000001):
            raise ValidationError('原图页码或选框无效，请重新框取。')

    @api.readonly
    def capture_technical_note(self, page, rect, rotation):
        self.ensure_one()
        self._check_editable()
        return self._capture_pdf_region(page, rect, rotation)

    def _capture_pdf_region(self, page, rect, rotation):
        self._check_note_region(page, rect, rotation)
        baseline, source, text, notice = read_note_region(self.file_data.content, page, rect, rotation)
        note = {'id': uuid4().hex, 'page': page, 'rotation': rotation, 'rect': list(baseline),
                'source': source, 'raw': text, 'text': text}
        note['proof'] = self._technical_note_signature(note)
        return {'note': note, 'notice': notice}

    @api.readonly
    def capture_drawing_field(self, field, page, rect, rotation, part=''):
        self.ensure_one()
        self._check_editable()
        if (not isinstance(field, str) or field not in (*FIELD_LABELS, 'accessory')
                or not isinstance(part, str) or part and (field != 'accessory' or part not in ACCESSORY_PARTS)):
            raise ValidationError('请选择支持框取的图纸字段。')
        result = self._capture_pdf_region(page, rect, rotation)
        text = result['note']['raw']
        if field == 'accessory':
            catalog = self.order_id._nodo_accessory_catalog()
            return {**result, 'accessory': accessory_suggestion(text, catalog, part),
                    'catalog': [{'name': name, 'codes': item['part_numbers']} for name, item in catalog.items()]}
        return {**result, 'fields': field_suggestions(text, field)}

    def _validate_field_source(self, evidence):
        if not _valid_note(evidence) or evidence.get('deleted'):
            raise ValidationError('选区记录无效，请重新框取。')
        self._check_note_region(evidence['page'], evidence['rect'], evidence['rotation'])
        if not compare_digest(evidence['proof'], self._technical_note_signature(evidence)):
            raise ValidationError('框取的位置与当前图纸不一致，请重新框取。')

    def _validate_drawing_field_sources(self, data, selections):
        if not isinstance(data, dict) or set(data) != {'fields', 'accessories'}:
            raise ValidationError('图纸字段来源无效。')
        field_links, accessories = data['fields'], data['accessories']
        if (not isinstance(field_links, dict) or set(field_links) - FIELD_LABELS.keys()
                or not isinstance(accessories, list) or len(accessories) > 100):
            raise ValidationError('图纸字段来源无效。')
        choices = {'product_series': dict(CABINET_SERIES), 'coating_type': dict(COATINGS),
                   'door_type': [value[0] for value in DOORS.values()]}
        for key, entry in field_links.items():
            if not isinstance(entry, dict) or set(entry) != {'evidence', 'value', 'part', 'accepted'}:
                raise ValidationError('图纸字段来源无效。')
            value, part, accepted = entry['value'], entry['part'], entry['accepted']
            valid_value = ((checked_number(value) and 0 <= value <= 100_000) if key in (*NUMERIC_LABELS, 'quantity')
                           else (isinstance(value, str) and 0 < len(value) <= 120 and (key not in choices or value in choices[key])))
            if (type(accepted) is not bool or part not in (tuple(PARTS) if key in PART_FIELDS else ('',))
                    or (value is not None and not valid_value)
                    or accepted and (not valid_value or key in PART_FIELDS and part != 'cabinet')):
                raise ValidationError('请核对图纸取值和适用板件后再保存。')
            self._validate_field_source(entry['evidence'])
        previous = {entry['id']: entry for entry in (self.drawing_field_sources or {}).get('accessories', [])}
        allocations = selections.get('allocations', []) if isinstance(selections, dict) else []
        seen = set()
        for entry in accessories:
            keys = {'id', 'evidence', 'parts', 'name', 'model_code', 'quantity', 'unit', 'basis', 'catalog_name', 'accepted'}
            if (not isinstance(entry, dict) or set(entry) != keys or not isinstance(entry['parts'], dict)
                    or set(entry['parts']) - ACCESSORY_PARTS.keys()
                    or any(not isinstance(entry[key], str) or len(entry[key]) > 120
                           for key in ('id', 'name', 'model_code', 'unit', 'catalog_name'))
                    or entry['basis'] not in BASIS_TYPES or type(entry['accepted']) is not bool
                    or (entry['quantity'] is not None and (not checked_number(entry['quantity']) or not 0 < entry['quantity'] <= 100_000))
                    or entry['accepted'] and not (entry['catalog_name'] and entry['basis'] == 'per_cabinet' and entry['quantity'])):
                raise ValidationError('请核对附件名称、型号和用量。')
            self._validate_field_source(entry['evidence'])
            if entry['id'] != entry['evidence']['id'] or entry['id'] in seen:
                raise ValidationError('附件选区记录重复，请重新核对。')
            if entry['accepted'] and previous.get(entry['id']) != entry and not any(
                isinstance(row, dict) and row.get('name') == entry['catalog_name'] and row.get('selected', True)
                and row.get('quantity') == entry['quantity'] and row.get('model_code', '') == entry['model_code']
                for row in allocations
            ):
                raise ValidationError('附件框取记录与当前选配不一致，请核对每台用量。')
            seen.add(entry['id'])
            for evidence in entry['parts'].values():
                self._validate_field_source(evidence)

    def _validate_technical_notes(self, notes):
        if not isinstance(notes, list) or len(notes) > 100:
            raise ValidationError('每份图纸最多保存 100 条框取记录。')
        previous = {note['id']: note for note in self.technical_notes or []}
        seen = set()
        for note in notes:
            if not _valid_note(note) or note['id'] in seen:
                raise ValidationError('技术要求记录无效，请重新框取。')
            self._check_note_region(note['page'], note['rect'], note['rotation'])
            saved = previous.get(note['id'])
            if saved:
                valid = all(note[key] == saved[key] for key in (*NOTE_EVIDENCE, 'proof'))
            else:
                valid = compare_digest(note['proof'], self._technical_note_signature(note))
            if not valid:
                raise ValidationError('原文和图纸位置来自该次框取，请对照原图编辑内容。')
            seen.add(note['id'])
        if previous.keys() - seen:
            raise ValidationError('这份图纸的框取记录已变化，请重开图纸后继续。')

    def _archive_technical_notes(self):
        archive = self.env['nodo.contract.drawing.technical.archive'].sudo()
        for drawing in self.filtered(lambda row: row.technical_notes or row.drawing_field_sources):
            archive.create({
                'order_id': drawing.order_id.id, 'original_drawing_id': drawing.id, 'name': drawing.name,
                'sha256': drawing.sha256, 'file_data': drawing.file_data, 'technical_notes': drawing.technical_notes,
                'drawing_field_sources': drawing.drawing_field_sources,
            })

    @api.readonly
    def get_technical_note_history(self):
        self.ensure_one()
        self.check_access('read')
        domain = [('order_id', '=', self.order_id.id), '|', ('technical_notes', '!=', False), ('drawing_field_sources', '!=', False)]
        drawings = self.search([*domain, ('id', '!=', self.id)], order='id desc')
        archive = self.env['nodo.contract.drawing.technical.archive'].search(domain)
        return sorted([
            {'id': source.id, 'archived': source._name == archive._name, 'name': source.name,
             'number': source.original_drawing_id if source._name == archive._name else source.id,
             'notes': notes}
            for source in [*drawings, *archive] if (notes := _source_history(source))
        ], key=lambda item: item['number'], reverse=True)


class DrawingTechnicalArchive(models.Model):
    _name = 'nodo.contract.drawing.technical.archive'
    _description = '图纸技术要求归档'
    _check_company_auto = True

    order_id = fields.Many2one('sale.order', required=True, ondelete='cascade', check_company=True, index=True)
    company_id = fields.Many2one(related='order_id.company_id', store=True, index=True)
    original_drawing_id = fields.Integer(required=True)
    name = fields.Char(required=True)
    sha256 = fields.Char(required=True)
    file_data = fields.Binary(attachment=True, required=True, copy=False)
    technical_notes = fields.Json(copy=False)
    drawing_field_sources = fields.Json(copy=False)
