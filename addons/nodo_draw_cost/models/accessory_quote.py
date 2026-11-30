import json
from decimal import Decimal

from odoo import models
from odoo.exceptions import AccessError, UserError
from odoo.tools import SQL

from odoo.addons.nodo_cost.models.auxiliary_price import UNITS
from odoo.addons.nodo_draw.models import sheet_settings, specification as spec

from .. import auxiliary_rules
from .auxiliary_cost import money, option_quantity


UNIT_LABELS = dict(UNITS)
PICK_FIELDS = ('model_id', 'code', 'specification', 'unit', 'quantity', 'source_index')


def price_key(row):
    return row['code'], row['specification'].lower()


def pick_key(row):
    return (row['source_index'], row['model_id'], row['unit'], *price_key(row))


class DrawDesign(models.Model):
    _inherit = 'nodo.draw.design'

    def _check_accessory_quote(self):
        self._check_read()
        if self.company_id != self.env.company:
            raise AccessError('请切换到柜体所属公司后核对附件。')

    def _quote_auxiliary_codes(self):
        book = self.env['nodo.cost.auxiliary.price'].with_context(active_test=False)
        codes = book.search([('company_id', '=', self.company_id.id)]).mapped('code')
        return set(auxiliary_rules.ITEMS) | set(codes)

    def _accessory_sources(self, auxiliary_codes):
        lines = self.bom['lines']
        sources = {}
        for index, line in enumerate(lines):
            if line['code'].strip().upper() in auxiliary_codes:
                continue
            matched = spec.match_row(self.settings, lines, self.library, index)['code'].strip().upper()
            if matched not in auxiliary_codes:
                sources[index] = dict(line, model_code=matched, source_index=index)
        return sources

    def _attachment_handoff_indices(self):
        if not self.bom['lines']:
            return set()
        book = self.env['nodo.cost.accessory.price'].with_company(self.company_id)
        known = {model.code.strip().upper() for model in book._company_models([])} | set(self.library)
        known.update(book.search([('company_id', '=', self.company_id.id)]).mapped('code'))
        linked = {row['source_index'] for row in self.settings.get('accessory_picks', [])}
        sources = self._accessory_sources(self._quote_auxiliary_codes())
        return {i for i, row in sources.items() if i in linked or row['model_code'] in known}

    def _attachment_inventory(self):
        catalog = self.env['nodo.cost.accessory.price'].list_accessory_price_catalog()
        auxiliary_codes = self._quote_auxiliary_codes()
        models_by_id = {card['id']: dict(card, code=card['code'].strip().upper()) for card in catalog['models']
                        if not card['sample'] and card['code'].strip().upper() not in auxiliary_codes}
        rates = {price_key(row): row for row in catalog['rates'] if row['active'] and row['code'] not in auxiliary_codes}
        return models_by_id, rates, self._accessory_sources(auxiliary_codes), catalog['default_specification']

    def _validated_accessory_picks(self, draft, cards, rates, sources, saved):
        if not isinstance(draft, list) or len(draft) > 100:
            raise UserError('每台柜体最多保存 100 条附件选配。')
        previous = {pick_key(row): row for row in saved}
        picks, used_sources, added = [], set(), set()
        for raw in draft:
            if not isinstance(raw, dict) or set(raw) != set(PICK_FIELDS):
                raise UserError('附件选配格式有误，请重新选择。')
            model_id, index, unit = raw['model_id'], raw['source_index'], raw['unit']
            if type(model_id) is not int or model_id < 0 or not isinstance(unit, str) or unit not in UNIT_LABELS:
                raise UserError('请核对附件型号和采购单位。')
            try:
                code = spec.label(raw['code'], '附件型号').upper()
                specification = ' '.join(spec.label(raw['specification'], '采购规格', 120).split())
                quantity = spec.number(raw['quantity'], '每台用量', .001, 10000)
            except ValueError as error:
                raise UserError(str(error)) from error
            if not option_quantity(quantity, unit):
                raise UserError('按件、套的用量须为正整数，按米最多保留三位小数。')
            if index is not None:
                if (type(index) is not int or index not in sources or index in used_sources
                        or unit != 'piece' or quantity != sources[index]['quantity']):
                    raise UserError('交接清单的行或每台件数已变化，请重新核对。')
                used_sources.add(index)
            else:
                key = (code, specification.lower())
                if key in added:
                    raise UserError('此型号的采购规格已加入，请在原行调整数量。')
                if any(source['model_code'] == code for source in sources.values()):
                    raise UserError('交接清单已包含此型号，请在对应交接行选择采购规格。')
                added.add(key)
            selection = dict(model_id=model_id, code=code, specification=specification, unit=unit,
                             quantity=quantity if unit == 'metre' else int(quantity), source_index=index)
            card, rate, prior = cards.get(model_id), rates.get(price_key(selection)), previous.get(pick_key(selection))
            if card and card['code'] == code:
                selection.update(name=card['name'], version=card['version'], model_state=card['state'])
            elif not model_id and rate:
                selection.update(name=rate['name'], version=0, model_state='unlinked')
            elif prior:
                selection.update(name=prior['name'], version=prior['version'], model_state=prior['model_state'])
            else:
                raise UserError('附件型号已停用、找不到价档或不属于当前公司。')
            if rate and rate['unit'] != unit and not prior:
                raise UserError('计价单位与附件价档不一致，请重新核对。')
            picks.append(selection)
        return picks

    def _accessory_assembly_line(self, pick, original=None):
        model = self.library.get(pick['code'])
        issue = ''
        if not pick['version']:
            issue = '待关联模型'
        elif pick['model_state'] != 'available':
            issue = '待工程核对'
        elif not model or model['version'] != pick['version']:
            issue = '设计未收录此模型版次'
        elif pick['unit'] != 'piece':
            issue = '待核对装配件数'
        face = original['face'] if original else ''
        if face and model and face not in model.get('faces', [model['face']]):
            face = ''
        return dict(code=pick['code'], name=pick['name'], quantity=pick['quantity'], face=face,
                    unit_label=UNIT_LABELS[pick['unit']], quote_specification=pick['specification'],
                    model_version=pick['version'], assembly_issue=issue)

    def _assembly_with_accessory_picks(self, picks):
        lines = list(super()._assembly_lines())
        for pick in picks:
            index = pick['source_index']
            if index is None:
                lines.append(self._accessory_assembly_line(pick))
            else:
                lines[index] = self._accessory_assembly_line(pick, lines[index])
        return lines

    def _assembly_lines(self):
        return self._assembly_with_accessory_picks(self.settings.get('accessory_picks', []))

    def _accessory_offers(self, cards, rates, default_specification):
        by_code = {}
        for card in cards.values():
            code = card['code']
            if code not in by_code or card['version'] == self.library.get(code, {}).get('version'):
                by_code[code] = card
        offers = []
        for rate in rates.values():
            card = by_code.get(rate['code'], {})
            offers.append(dict(rate, model_id=card.get('id', 0), version=card.get('version', 0),
                               mesh=card.get('mesh', False), name=card.get('name', rate['name']),
                               price=rate['price'] or None, unit_label=UNIT_LABELS[rate['unit']]))
        priced_codes = {offer['code'] for offer in offers}
        for code, card in by_code.items():
            if code in priced_codes:
                continue
            offers.append(dict(model_id=card['id'], code=code, name=card['name'], version=card['version'],
                               mesh=card.get('mesh', False), specification=card['catalog_specification'] or default_specification,
                               unit='piece', unit_label=UNIT_LABELS['piece'], price=None, basis=''))
        return offers

    def accessory_quote(self, draft=None):
        self._check_accessory_quote()
        cards, rates, sources, default = self._attachment_inventory()
        saved = self.settings.get('accessory_picks', [])
        picks = saved if draft is None else self._validated_accessory_picks(draft, cards, rates, sources, saved)
        rows, subtotal, reference = [], Decimal(0), False
        linked = {row['source_index'] for row in picks}
        known_codes = set(self.library) | {card['code'] for card in cards.values()} | {code for code, _ in rates}
        placed = {}
        if picks == saved and self._assembly_validated(self.settings):
            for instance in self.settings['instances']:
                index = instance['row']
                placed[index] = placed.get(index, 0) + 1
        for source in sources.values():
            code = source['model_code']
            if source['source_index'] not in linked and code in known_codes:
                rows.append(dict(source, key=f"source:{source['source_index']}", code=code, specification='',
                                 unit_label=UNIT_LABELS['piece'], price=None, amount=None, issue='待选采购规格'))
        next_index = len(self.bom['lines'])
        for pick in picks:
            rate = rates.get(price_key(pick))
            price = (rate['price'] or None) if rate and rate['unit'] == pick['unit'] else None
            amount = Decimal(str(price)) * Decimal(str(pick['quantity'])) if price is not None else None
            if amount is not None:
                subtotal += amount
                reference |= rate['basis'] == 'reference'
            line = self._accessory_assembly_line(pick)
            index = pick['source_index']
            key = f'source:{index}' if index is not None else 'catalog:' + json.dumps(price_key(pick), ensure_ascii=False)
            assembly_index = next_index if index is None else index
            if index is None:
                next_index += 1
            assembly_status = line['assembly_issue'] or ('已装配' if placed.get(assembly_index) == pick['quantity'] else '待装配')
            issue = '待核对采购单位' if rate and rate['unit'] != pick['unit'] else '待补价'
            rows.append(dict(pick, key=key, unit_label=UNIT_LABELS[pick['unit']], price=price,
                             amount=money(amount) if amount is not None else None, basis=rate['basis'] if price is not None else '',
                             note=rate['note'] if price is not None else '', mesh=cards.get(pick['model_id'], {}).get('mesh', False),
                             issue=issue if price is None else '', assembly_status=assembly_status))
        missing = sum(row['amount'] is None for row in rows)
        return dict(edit=self.edit_number, rows=rows, subtotal=money(subtotal), total=None if missing else money(subtotal),
                    missing=missing, reference=reference, offers=self._accessory_offers(cards, rates, default),
                    sources=list(sources.values()), saved=[{key: row[key] for key in PICK_FIELDS} for row in saved],
                    units=UNITS)

    def save_accessory_quote(self, expected, draft):
        self._check_accessory_quote()
        self._lock_editor(expected)
        cards, rates, sources, _default = self._attachment_inventory()
        saved = self.settings.get('accessory_picks', [])
        picks = self._validated_accessory_picks(draft, cards, rates, sources, saved)
        if picks == saved:
            return self.edit_number
        before, after = self._assembly_lines(), self._assembly_with_accessory_picks(picks)
        unchanged = set()
        for i, (old, new) in enumerate(zip(before, after)):
            if old == new:
                unchanged.add(i)
            elif old['quantity'] == new['quantity']:
                old_match = spec.match_row(self.settings, before, self.library, i)
                new_match = spec.match_row(self.settings, after, self.library, i)
                if not new_match['issue'] and old_match == new_match:
                    unchanged.add(i)
        settings = sheet_settings.for_editor(self.settings)
        settings['accessory_picks'] = picks
        settings['matches'] = {i: choice for i, choice in settings['matches'].items() if int(i) in unchanged}
        settings['instances'] = [item for item in settings['instances'] if item['row'] in unchanged]
        if len(unchanged) != max(len(before), len(after)):
            settings.pop('confirmed_assembly', None)
        affected = {rates[key]['id'] for key in {price_key(row) for row in saved + picks} if key in rates}
        if affected:
            book = self.env['nodo.cost.accessory.price']
            # Serialize reference changes with archive and deletion without revising the price itself.
            self.env.cr.execute(SQL('UPDATE %s SET write_date = write_date WHERE id IN %s',
                                    SQL.identifier(book._table), tuple(sorted(affected))))
        self._save_settings(settings)
        return self.edit_number
