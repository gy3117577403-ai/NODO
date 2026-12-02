from collections import defaultdict
from hashlib import sha256
from json import dumps
from pathlib import PurePosixPath
from urllib.parse import quote as url_quote

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain

from odoo.addons.nodo_contract.models.customer_archive_history import _comparison_row, _drawing_comparison
from odoo.addons.nodo_contract.models.workflow import ADMIN, SALES, has_role, require_role, workflow_change
from odoo.addons.nodo_contract_draw.models.cost_trial import PRICING_RATES
from odoo.addons.nodo_contract_draw.models.order_release import LOCKED_STATES
from odoo.addons.nodo_contract_draw.models.release_artifacts import digest, json_bytes
from odoo.addons.nodo_contract_draw.models.sale_order import AE_LOCAL_SOURCE, ENGINEERING

from .product_configuration import configuration_values, selection_options


PAGE_SIZE = 20
STATUS_FILTERS = {'', 'reusable', 'review', 'missing'}
HANDOFF_LABELS = {
    'missing': '待补交接资料', 'pending': '待技术接收', 'returned': '技术已退回',
    'review': '待补件复核', 'accepted': '技术已接收',
}
DRAWING_CATEGORIES = {'assembly': '总装图', 'part': '零件图', 'flat': '展开图', 'bom': '明细表'}


def _digest(value):
    return sha256(dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _configuration_items(items):
    return sorted([
        [row.get('category') or '', row.get('code') or row.get('name') or '',
         row.get('specification') or '', row.get('quantity'), row.get('unit'),
         row.get('model_code'), row.get('model_version')]
        for row in items
    ], key=lambda row: tuple(map(str, row)))


class ProductArchive(models.Model):
    _name = 'nodo.product.archive'
    _description = '报价产品档案'
    _order = 'sent_at desc, id desc'
    _check_company_auto = True

    version_id = fields.Many2one('nodo.contract.quote.version', required=True, ondelete='restrict', check_company=True, index=True)
    order_id = fields.Many2one(related='version_id.order_id', store=True, index=True)
    company_id = fields.Many2one(related='version_id.company_id', store=True, index=True)
    sent_at = fields.Datetime(related='version_id.sent_at', store=True, index=True)
    accepted_at = fields.Datetime(related='version_id.accepted_at', store=True)
    customer_id = fields.Many2one('res.partner', required=True, check_company=True, index=True, ondelete='restrict')
    customer_matches = fields.Boolean(compute='_compute_customer_matches', store=True)
    product_id = fields.Many2one('product.product', required=True, check_company=True, index=True, ondelete='restrict')
    source_line_id = fields.Integer(required=True)
    name = fields.Char(required=True)
    product_name = fields.Char(required=True)
    model_code = fields.Char(required=True, index=True)
    original_model = fields.Char()
    series = fields.Char(required=True, index=True)
    original_series = fields.Char()
    specification = fields.Char()
    material = fields.Char()
    door = fields.Char()
    drawing_label = fields.Char()
    drawing_number = fields.Char()
    identity_key = fields.Char(required=True, index=True)
    revision_key = fields.Char(required=True, index=True)
    unit_price = fields.Float()
    currency_code = fields.Char()
    tax_included = fields.Boolean()
    model_archive_id = fields.Many2one('nodo.contract.quote.model.archive', check_company=True, ondelete='set null')
    model_state = fields.Selection(related='model_archive_id.archive_kind', store=True)
    draft_selection = fields.Json(groups=ADMIN)
    ae_options = fields.Json(groups=ADMIN)
    selection_ready = fields.Boolean()

    _one_per_quote_line = models.Constraint(
        'UNIQUE(version_id, source_line_id)', '该报价版本的产品行已归档。',
    )

    @api.depends('customer_id', 'order_id.partner_id.commercial_partner_id')
    def _compute_customer_matches(self):
        for entry in self:
            entry.customer_matches = entry.customer_id == entry.order_id.partner_id.commercial_partner_id

    @api.model
    def _index_history(self):
        versions = self.env['nodo.contract.quote.version'].sudo()
        last_id = 0
        while batch := versions.search([('id', '>', last_id), ('approved_at', '!=', False), ('sent_at', '!=', False)],
                                       order='id', limit=200):
            for version in batch:
                self._index_version(version)
            last_id = batch[-1].id

    @api.model
    def _index_version(self, version, *, just_issued=False):
        version = version.sudo()
        if not version.approved_at or not version.sent_at:
            return
        order = version.order_id
        customer = order.partner_id.commercial_partner_id
        document = version.customer_document or {}
        packets = version.nodo_handoff_snapshot or {}
        if not customer or not packets or document.get('buyer') != order.partner_id.with_context(lang='zh_CN').name:
            return
        entries = self.sudo().with_company(order.company_id)
        existing_lines = set(entries.search([('version_id', '=', version.id)]).mapped('source_line_id'))
        originals = {row.id: row for row in order.order_line if not row.display_type}
        models_by_line = {row.source_line_id: row.id
                          for row in self.env['nodo.contract.quote.model.archive']._for_version(version)}
        current = just_issued
        if not current and version.accepted_at and version == order.nodo_active_version_id:
            try:
                current = version.fingerprint == order._nodo_fingerprint()
            except UserError:
                current = False
        rows = []
        for quoted in document.get('lines') or ():
            line_id = quoted.get('line_id')
            packet = packets.get(str(line_id))
            line = originals.get(line_id)
            if line_id in existing_lines or not packet or not line or not line.product_id.nodo_cabinet_series:
                continue
            product = line.product_id.with_context(lang='zh_CN')
            # For historical imports the original line may have been repurposed. Its current SKU is
            # only evidence when the frozen name agrees or the exact approved selection still matches.
            if not current and packet.get('product') not in (product.name, product.nodo_cabinet_model, product.default_code):
                continue
            rows.append(entries._index_values(version, document, quoted, packet, line, product, customer,
                                             models_by_line.get(line_id), current))
        if rows:
            entries.create(rows)

    def _index_values(self, version, document, quoted, packet, line, product, customer, model_id, current):
        original_series = product.nodo_cabinet_series
        model = 'AE-202' if product.product_tmpl_id.nodo_draw_profile == 'ae_202' else (
            product.nodo_cabinet_model or product.default_code or product.name)
        series = 'AE' if model == 'AE-202' else original_series
        dimensions = packet.get('dimensions') or {}
        specs = [dimensions.get(axis) for axis in ('width', 'depth', 'height')]
        material, door = packet.get('material'), packet.get('door')
        identity = _digest([customer.id, product.id, *specs, material, door])
        drawing = packet.get('drawing') or {}
        recipe = packet.get('recipe') or {}
        settings = recipe.get('settings') or {}
        revision = _digest([identity, packet.get('finish'), packet.get('plinth'), packet.get('requirements'),
                            drawing.get('digest'), settings, recipe.get('auxiliary_choices'),
                            _configuration_items(packet.get('items') or [])])
        selection = line.with_context(lang='zh_CN')._nodo_selection_values() if current else {}
        # Reusing the commercial selection can rebuild the usual assembly. A workbench-only
        # override needs an engineer to carry it over rather than silently dropping it.
        workbench_override = bool(settings.get('holes') or settings.get('matches')) and not model_id
        ready = bool(selection and all(specs) and drawing.get('id') and not workbench_override)
        kind = line._nodo_sale_assembly_kind()
        options = selection_options(kind, line.nodo_ae_stock_snapshot or {}) if current and kind else False
        return {
            'version_id': version.id, 'customer_id': customer.id, 'product_id': product.id,
            'source_line_id': line.id, 'name': f'{version.name} · {model}', 'product_name': product.name,
            'model_code': model, 'original_model': product.default_code or product.nodo_cabinet_model,
            'series': series, 'original_series': original_series, 'specification': packet.get('dimensions_label') or quoted.get('specification'),
            'material': material, 'door': door, 'drawing_number': drawing.get('number'),
            'drawing_label': ' / '.join(filter(None, (drawing.get('number'), drawing.get('revision')))),
            'identity_key': identity, 'revision_key': revision,
            'unit_price': quoted.get('unit_price') or 0, 'currency_code': document.get('currency'),
            'tax_included': bool(document.get('tax_included')), 'model_archive_id': model_id,
            'selection_ready': ready, 'draft_selection': selection if all(specs) else False, 'ae_options': options,
        }

    @api.model
    def _catalog_domain(self):
        return Domain('company_id', '=', self.env.company.id) & Domain('customer_matches', '=', True)

    @api.model
    def _entry(self, archive_id):
        if type(archive_id) is not int or archive_id <= 0:
            raise UserError('请选择一条产品档案。')
        entry = self.search(self._catalog_domain() & Domain('id', '=', archive_id), limit=1)
        if not entry:
            raise UserError('当前公司或账号找不到这条产品档案。')
        return entry

    def _reuse_ready(self):
        return bool(self.selection_ready and self.accepted_at and self.model_state and self.customer_id.active
                    and self.product_id.active and self.product_id.sale_ok and self.order_id.state != 'cancel')

    def _copy_ready(self):
        return bool(self.sudo().draft_selection and self.accepted_at and self.customer_id.active and self.product_id.active
                    and self.product_id.sale_ok and self.order_id.state != 'cancel')

    def _archive_header(self):
        selection = self.sudo().draft_selection or {}
        return {
            'id': self.id, 'quote_id': self.version_id.id, 'reference': self.version_id.name,
            'version': f'V{self.version_id.number}', 'configuration': f'P-{self.revision_key[:8].upper()}',
            'issued_at': fields.Datetime.to_string(self.sent_at), 'accepted': bool(self.accepted_at),
            'order_id': self.order_id.id, 'order': self.order_id.name, 'drawing': self.drawing_label,
            'model_state': self.model_state or False, 'unit_price': self.unit_price,
            'exact': bool(self._reuse_ready() and self._engineering_packet().get('measurements')),
            'copy_ready': self._copy_ready(),
            'dimensions': {axis: selection.get(axis) for axis in ('width_mm', 'depth_mm', 'height_mm')},
            'currency': self.currency_code, 'tax_label': '含税' if self.tax_included else '未税',
        }

    def _catalog_row(self, history):
        latest = history[0]
        return {
            **self._archive_header(), 'series': self.series, 'model': self.model_code,
            'name': self.product_name, 'specification': self.specification, 'material': self.material, 'door': self.door,
            'customer': self.customer_id.name, 'customer_id': self.customer_id.id, 'customer_code': self.customer_id.ref,
            'versions': len(history), 'configurations': len(set(history.mapped('revision_key'))),
            'reusable': self._reuse_ready(), 'last_reference': latest.version_id.name,
        }

    @api.model
    @api.readonly
    def get_catalog(self, filters=None):
        filters = filters or {}
        if not isinstance(filters, dict):
            raise UserError('产品筛选条件无效。')
        query = str(filters.get('query') or '').strip()[:100]
        customer, series, status = (filters.get(key) or default for key, default in (
            ('customer', 0), ('series', ''), ('status', ''),
        ))
        page = filters.get('page', 1)
        if (type(page) is not int or page < 1 or type(customer) is not int or customer < 0
                or not isinstance(series, str) or not isinstance(status, str) or status not in STATUS_FILTERS):
            raise UserError('产品筛选条件无效。')
        base = self._catalog_domain()
        filters_domain = base
        if customer:
            filters_domain &= Domain('customer_id', '=', customer)
        if series:
            filters_domain &= Domain('series', '=', series)
        if query:
            filters_domain &= Domain.OR(Domain(name, 'ilike', query) for name in (
                'model_code', 'original_model', 'product_name', 'original_series', 'specification', 'material',
                'door', 'customer_id.name', 'customer_id.ref', 'customer_id.nodo_customer_alias', 'order_id.name',
                'drawing_number',
            ))
        groups = defaultdict(list)
        identities = {}
        for entry in self.search(filters_domain):
            source_line = (entry.order_id.id, entry.source_line_id)
            groups[identities.setdefault(source_line, entry.identity_key)].append(entry.id)
        rows = []
        counts = dict(all=len(groups), reusable=0, review=0, missing=0)
        for ids in groups.values():
            history = self.browse(ids)
            representative = next((item for item in history if item.accepted_at), history[0])
            reusable = representative._reuse_ready()
            counts['reusable' if reusable else 'review'] += 1
            counts['missing'] += not representative.model_state
            if not status or (status == 'missing' and not representative.model_state) or (
                status == ('reusable' if reusable else 'review')
            ):
                rows.append((representative, history))
        total = len(rows)
        page = min(page, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))
        start = (page - 1) * PAGE_SIZE
        customers = [group for group, in self._read_group(base, ['customer_id'])]
        return {
            'rows': [entry._catalog_row(history) for entry, history in rows[start:start + PAGE_SIZE]],
            'counts': counts, 'total': total, 'page': page, 'page_size': PAGE_SIZE,
            'customers': sorted([
                {'id': item.id, 'name': item.name, 'code': item.ref or f'档案 {item.id}'} for item in customers
            ], key=lambda item: (item['name'], item['code'])),
            'series': sorted(group for group, in self._read_group(base, ['series'])),
        }

    def _source_snapshot(self):
        version = self.version_id
        source = f'/nodo/contract/customer-archive/{self.customer_id.id}/{self.order_id.id}/{version.id}'
        company = f'?company_id={self.company_id.id}'
        snapshot = version._nodo_archive_snapshot()
        document = snapshot['quote'] or {}
        lines = [line for line in document.get('lines', []) if line['line_id'] == self.source_line_id]
        cabinet = next(iter(version._nodo_order_archive_cabinets(lines)), False)
        drawing = next((item for item in snapshot['drawings'] if item['key'] == str(self.source_line_id)), False)
        if drawing and drawing['available']:
            drawing['src'] = f"{source}/drawing/{drawing['id']}{company}"
        return {
            'quote': {**document, 'lines': lines},
            'pdf': f'{source}/quote{company}' if snapshot['quote_pdf'] else False,
            'drawing': drawing, 'cabinet': cabinet,
            'costs': next(iter(version._nodo_order_archive_costs(lines) or []), {}).get('entries', []),
            'can_read_costs': version.has_field_access(version._fields['pricing_data'], 'read'),
        }

    def _cost_evidence(self):
        version = self.version_id
        if not version.has_field_access(version._fields['pricing_data'], 'read'):
            return False
        result = (version.pricing_data or {}).get(str(self.source_line_id), {})
        if result.get('source') != AE_LOCAL_SOURCE or not result.get('cost_version_id'):
            return False
        trial = self.env['nodo.contract.cost.trial'].search([
            ('id', '=', result['cost_version_id']), ('line_id', '=', self.source_line_id),
            ('company_id', '=', self.company_id.id),
        ], limit=1)
        return {'values': trial.payload, 'basis': trial.basis_snapshot,
                'rates': trial.payload.get('pricing', {}).get('rates', PRICING_RATES),
                'date': fields.Datetime.to_string(trial.create_date)} if trial else False

    def _archived_recipe(self):
        return (self.version_id.sudo().nodo_handoff_snapshot or {}).get(str(self.source_line_id), {}).get('recipe', {})

    def _engineering_packet(self):
        return next((packet for packet in self.version_id.sudo().nodo_quote_engineering or []
                     if packet['line'] == self.source_line_id), {})

    def _flat_entries(self):
        version = self.version_id
        packet = self._engineering_packet()
        root = f'/nodo/contract/quote-workbench/{self.order_id.id}/version/{version.id}/source'
        entries = []
        for index, row in enumerate(packet.get('drawings', [])):
            file = version.sudo()._nodo_workbench_source(row['attachment_id'])
            if file:
                keys = packet.get('flat_keys') or []
                key = keys[index] if len(keys) > index else ''
                url = f'{root}/{file.id}'
                entries.append(dict(id=file.id, key=key, name=file.name, url=url, preview=f'{url}?preview=1'))
        return entries

    def _engineering_bundle(self):
        packet = self._engineering_packet()
        model = self.sudo().model_archive_id
        if (not model.archive_kind or not packet.get('measurements') or model.design_edit != packet['edit']
                or model.manifest['job_id'] != packet['model'] or not (body := model._published_mesh())):
            return {}, b'', {}
        flats = {}
        for key, row in zip(packet['flat_keys'], packet['drawings']):
            file = self.version_id.sudo()._nodo_workbench_source(row['attachment_id'])
            data = file.raw.content if file.raw else b''
            if not data or digest(data) != row['sha256']:
                return {}, b'', {}
            flats[key] = (f'{key}.svg', data)
        if not flats or set(flats) != {row['key'] for row in packet['measurements']['rows']}:
            return {}, b'', {}
        return dict(packet, parameters=model.payload['parameters']), body, flats

    def _template_capture(self):
        self.ensure_one()
        entry = self.sudo()
        packet = (entry.version_id.nodo_handoff_snapshot or {}).get(str(entry.source_line_id), {})
        if not entry.draft_selection or packet.get('kind') not in ('single', 'double'):
            raise UserError('该报价版本缺已保存的选型，暂不能作为模板基准。')
        selected = configuration_values(entry.draft_selection)
        options = entry.ae_options or selection_options(packet['kind'], {})
        basis, body, flats = self._engineering_bundle()
        model = entry.model_archive_id
        files = []
        if not body and model.archive_kind:
            body = model._published_mesh()
        if body:
            basis.update(batch=model.manifest['job_id'], edit=model.design_edit, hardware=model.manifest.get('hardware', []))
            files.append(('mesh', '柜体装配.json', body))
        for key, (name, data) in flats.items():
            files.append((key, name, data))
        basis['items'] = (model.manifest or {}).get('items') or packet.get('items', [])
        basis['profile'] = basis.get('sheet_profile', {})
        if basis.get('parameters'):
            files.append(('source', '参数化出图配置.json', json_bytes(
                {key: basis.get(key) for key in ('parameters', 'sheet_profile', 'coating')})))
            files.append(('bom', '基准核算与装配清单.json', json_bytes(
                dict(sheets=basis['measurements']['rows'], assembly=basis['items']))))
        costs = entry._cost_evidence() or {}
        prices = dict(costs, reference=entry.version_id.name, quote=entry.unit_price, currency=entry.currency_code,
                      tax_label='含税' if entry.tax_included else '未税',
                      date=costs.get('date') or fields.Datetime.to_string(entry.sent_at))
        return dict(company_id=entry.company_id.id, customer_id=entry.customer_id.id, source_archive_id=entry.id,
                    product_id=entry.product_id.id, selection=selected, options=options, color=selected['display_color'],
                    baseline=basis, price_snapshot=prices), files

    def _drawing_evidence(self):
        handoffs = self.env['nodo.contract.handoff']
        releases = self.env['nodo.draw.order.release']
        handoff = handoffs.browse()
        can_read_handoff = handoffs.has_access('read')
        can_read_release = releases.has_access('read')
        if can_read_handoff:
            handoff = handoffs.search([
                ('company_id', '=', self.company_id.id), ('version_id', '=', self.version_id.id),
                ('line_id', '=', self.source_line_id),
            ], limit=1)
        records = releases.browse()
        if handoff and can_read_release:
            records = releases.search([('company_id', '=', self.company_id.id), ('handoff_id', '=', handoff.id)])
        release_labels = dict(releases._fields['state']._description_selection(self.env))
        return {
            'handoff': {
                'state': handoff.state,
                'label': HANDOFF_LABELS[handoff.state],
                'note': handoff.return_note if handoff.state == 'returned' else False,
                'received_at': fields.Datetime.to_string(handoff.received_at),
                'received_by': handoff.received_by.name,
            } if handoff else False,
            'can_read_handoff': can_read_handoff, 'can_read_release': can_read_release,
            'releases': [self._release_evidence(record, release_labels[record.state]) for record in records],
            'flats': self._flat_entries(),
        }

    @api.model
    def _release_evidence(self, record, label):
        evidence = {
            'id': record.id, 'name': record.name, 'state': record.state, 'label': label,
            'design_edit': record.design_edit, 'released_at': fields.Datetime.to_string(record.released_at),
            'released_by': record.released_by.name, 'drawings': [],
        }
        if record.state not in LOCKED_STATES:
            return evidence
        manifest = record.manifest or {}
        files = manifest.get('files') or {}
        base = record.action_download_release()['url'].rsplit('/', 1)[0]
        evidence['bundle'] = f'{base}/bundle' if record.archive_digest else False
        evidence['bom'] = f'{base}/bom' if 'bom' in files and evidence['bundle'] else False
        if not evidence['bundle']:
            return evidence
        for row in manifest.get('drawings') or []:
            key = row['key']
            drawing = {
                'key': key, 'title': row['title'], 'category': DRAWING_CATEGORIES.get(row['category'], '图纸'),
                'files': [],
            }
            for file_key in (key, key + 'p', key + 'c'):
                if file_key in files:
                    path = PurePosixPath(files[file_key]['path'])
                    drawing['files'].append({
                        'name': path.name, 'format': path.suffix.lstrip('.').upper(),
                        'url': f'{base}/{url_quote(file_key, safe="")}',
                    })
            if drawing['files']:
                evidence['drawings'].append(drawing)
        return evidence

    @api.model
    @api.readonly
    def get_detail(self, archive_id):
        entry = self._entry(archive_id)
        same_quote_line = Domain('order_id', '=', entry.order_id.id) & Domain('source_line_id', '=', entry.source_line_id)
        history = self.search(self._catalog_domain() & (Domain('identity_key', '=', entry.identity_key) | same_quote_line))
        return {
            'header': entry._catalog_row(history), 'versions': [row._archive_header() for row in history],
            'can_create': has_role(self.env, SALES), 'snapshot': entry._source_snapshot(),
            'drawings': entry._drawing_evidence(), 'cost_evidence': entry._cost_evidence(),
            'can_save_template': has_role(self.env, ENGINEERING) and bool(entry.sudo().draft_selection),
        }

    @api.model
    @api.readonly
    def compare_versions(self, before_id, after_id):
        before, after = self._entry(before_id), self._entry(after_id)
        same_quote = before.order_id == after.order_id and before.source_line_id == after.source_line_id
        if before == after or (before.identity_key != after.identity_key and not same_quote):
            raise UserError('请选择同一产品或报价明细的两个不同版本。')
        first, second = before._source_snapshot(), after._source_snapshot()
        drawings = _drawing_comparison(*[[dict(item['drawing'], key='product')] if item['drawing'] else []
                                         for item in (first, second)])
        basis_matches = (before.tax_included, before.currency_code) == (after.tax_included, after.currency_code)
        amount = _comparison_row('unit-price', '报价单价', before.unit_price, after.unit_price, money=True)
        if not basis_matches:
            amount.update(state='review', detail='两版币种或含税口径不同。')
        old, new = (item['cabinet'] or {} for item in (first, second))
        rows = drawings + [amount]
        for key, label in (('specification', '外形尺寸'), ('material', '材质与板厚'), ('door', '门型'),
                           ('finish', '颜色与表面'), ('plinth', '底座')):
            rows.append(_comparison_row(key, label, old.get(key), new.get(key)))
        old_items, new_items = ({
            (row.get('category') or '', row.get('code') or row['name'], row.get('specification') or ''): row
            for row in cabinet.get('items') or []
        } for cabinet in (old, new))
        for index, key in enumerate(dict.fromkeys([*new_items, *old_items])):
            a, b = old_items.get(key, {}), new_items.get(key, {})
            rows.append(_comparison_row(f'part-{index}', (b or a)['name'], self._part_label(a), self._part_label(b),
                                        target='part'))
        return {
            'before': before._archive_header(), 'after': after._archive_header(),
            'rows': [row for row in rows if row['state'] != 'same'],
            'drawings': [first['drawing'], second['drawing']],
        }

    @api.model
    def _part_label(self, item):
        if not item:
            return '—'
        quantity = f"{item['quantity']:g} {item['unit']}" if item.get('quantity') is not None else '用量待核对'
        faces = list(dict.fromkeys(part.get('face') for part in item.get('instances') or [] if part.get('face')))
        return ' · '.join(filter(None, (quantity, '、'.join(faces), '待核对' if item.get('review') else '')))

    @api.model
    def create_quote(self, archive_id, options=None):
        require_role(self.env, SALES)
        entry = self._entry(archive_id)
        if not options and not entry._reuse_ready():
            raise UserError('此版本的客户确认、图纸或配置尚未达到复用条件。')
        if options and not entry._copy_ready():
            raise UserError('此版本的客户确认或柜体选型尚未达到复用条件。')
        action = entry.customer_id.action_nodo_new_customer_quote()
        order = self.env['sale.order'].with_context(action['context']).create({
            'nodo_contract': True, 'partner_id': entry.customer_id.id, 'company_id': entry.company_id.id,
        })
        order.apply_product_source('history', entry.id, options or {'mode': 'configuration'})
        with workflow_change():
            order.sudo().write({'nodo_product_source_id': entry.id})
        return dict(action, res_id=order.id, target='current')
