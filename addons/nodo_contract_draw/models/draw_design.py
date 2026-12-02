from decimal import Decimal

from odoo import fields, models
from odoo.exceptions import UserError

from odoo.addons.nodo_cost.models.coating_price import COATING_FINISHES
from odoo.addons.nodo_draw_cost.models.auxiliary_cost import money
from odoo.addons.nodo_draw_cost.models.coating import coating_report


class DrawDesign(models.Model):
    _inherit = 'nodo.draw.design'

    sale_assembly_preview = fields.Boolean(string='销售装配核对版', readonly=True, copy=False)
    sale_assembly_rows = fields.Json(string='销售装配选配快照', readonly=True, copy=False)
    sale_sheet_usage_id = fields.Many2one(
        'nodo.draw.job', string='报价板料用量', check_company=True, readonly=True, copy=False,
    )

    def _sale_model_job(self):
        return self.env['nodo.draw.job'].search([
            ('design_id', '=', self.id), ('operation', '=', 'preview'),
            ('edit_number', '=', self.edit_number), ('preview_user_id', '=', False),
            ('company_id', '=', self.company_id.id),
        ], order='id desc', limit=1)

    def _create_sale_model_job(self):
        self.ensure_one()
        job = self.env['nodo.draw.job'].create(dict(
            design_id=self.id, company_id=self.company_id.id, operation='preview', edit_number=self.edit_number,
            version=0, payload=self._job_payload(self.settings, 'preview', 0),
        ))
        self.env.ref('nodo_draw.cron_dispatch')._trigger()
        return job

    def _prepare_sale_sheet_usage(self, job):
        self.ensure_one()
        if self._current_sale_usage(job):
            return
        info = job._info()
        if info.get('state') == 'done' and not info.get('issues') and 'mesh' in info.get('files', ()):
            try:
                with self.env.cr.savepoint():
                    self._request_sale_sheet_usage()
            except UserError:
                # The current batch can still be previewed. The explicit measurement action exposes its error.
                return

    def _request_sale_sheet_usage(self):
        self.ensure_one()
        model = self._sale_model_job()
        if not model:
            raise UserError('待生成当前报价行的柜体预览。')
        payload = self._sheet_usage_payload(model)
        self.flush_recordset(['sale_sheet_usage_id'])
        self.env.cr.execute('SELECT id FROM nodo_draw_design WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset(['sale_sheet_usage_id'], flush=False)
        usage = self.sale_sheet_usage_id
        if usage and usage.payload == payload and usage._info()['state'] != 'failed':
            return usage.id
        usage = self.env['nodo.draw.job'].create({
            'design_id': self.id, 'company_id': self.company_id.id, 'operation': 'sheet_usage',
            'edit_number': self.edit_number, 'version': 0, 'payload': payload,
        })
        self.write({'sale_sheet_usage_id': usage.id})
        self.env.ref('nodo_draw.cron_dispatch')._trigger()
        return usage.id

    def _sale_sheet_costs(self, model, info):
        return self._cabinet_sheet_costs(model, info, self.sale_sheet_usage_id, shared=True)

    def _cabinet_sheet_costs(self, model, info, usage, *, shared):
        self.ensure_one()
        if info.get('state') != 'done':
            label = '柜体预览失败' if info.get('state') == 'failed' else '待柜体预览'
            return dict(state='pending', label=label, amount=None)
        if info.get('issues') or 'mesh' not in info.get('files', ()):
            return dict(state='pending', label='柜体预览待核对', amount=None)
        if not usage or usage.payload.get('model_token') != model.token:
            return dict(state='measure', label='待后台取量', amount=None)
        state = usage._info()['state']
        if state in ('queued', 'running'):
            label = '等待后台取量' if state == 'queued' else '后台取量中'
            return dict(state=state, label=label, amount=None)
        if state != 'done':
            return dict(state='failed', label='板料取量失败', amount=None)
        try:
            prices, snapshot = self._sheet_calculation(usage.id, shared=shared)
        except UserError as error:
            return dict(state='pending', label=str(error), amount=None)
        review = sum(bool(row['needs_review']) for row in snapshot['rows'])
        labels = []
        if prices['missing']:
            labels.append(f"{prices['missing']} 项待补价")
        if prices['trial']:
            labels.append('含试算价')
        if review:
            labels.append(f'{review} 项面积待校核')
        return dict(state='priced', label=' · '.join(labels), amount=prices['total'],
                    billable=snapshot['billable_weight'], waste_factor=snapshot['waste_factor'],
                    pieces=snapshot['pieces'], rows=snapshot['rows'],
                    trial_count=prices['trial'], review_count=review)

    def _sale_cost_report(self, model, info, accessories, accessory_amount, accessory_missing, auxiliary_items=()):
        sheet = self._sale_sheet_costs(model, info)
        auxiliary = self._cabinet_auxiliary_costs(standard_only=True, selection=auxiliary_items)
        accessory_label = ''
        if accessory_missing:
            accessory_label = f'{accessory_missing} 项待补价'
        elif any(row['price_state'] == '参考价' for row in accessories):
            accessory_label = '含参考价'
        elif not accessories:
            accessory_label = '未选配'
        accessory = dict(amount=accessory_amount, label=accessory_label)
        coating = self._sale_coating_costs(model)
        return self._cabinet_cost_rollup(sheet, auxiliary, accessory, coating, accessory_missing)

    def _cabinet_auxiliary_costs(self, *, standard_only, selection=()):
        result = self._auxiliary_calculation(None, {'items': list(selection), 'lock': None} if standard_only else None)
        labels = list(result['issues'])
        if result['missing']:
            labels.append(f"{result['missing']} 项待补价或核对")
        if result['reference_count']:
            labels.append('含参考价')
        rows = result['standard'] if standard_only and not selection else result['standard'] + result['optional']
        return dict(amount=result['total'], label=' · '.join(labels), rows=rows,
                    reference_count=result['reference_count'])

    def _cabinet_cost_rollup(self, sheet, auxiliary, accessory, coating, accessory_missing):
        amounts = [sheet['amount'], auxiliary['amount'], accessory['amount']]
        subtotal = None if accessory_missing or None in amounts else money(sum(Decimal(str(amount)) for amount in amounts))
        total = money(Decimal(str(subtotal)) + Decimal(str(coating['amount']))) if (
            subtotal is not None and coating['amount'] is not None) else None
        return dict(sheet=sheet, auxiliary=auxiliary, accessory=accessory, coating=coating, subtotal=subtotal, total=total)

    def _lock_coating_design(self, expected):
        if self.sale_assembly_preview:
            self._lock_design_revision(expected)
        else:
            super()._lock_coating_design(expected)

    def _coating_source(self, **domain):
        source = super()._coating_source(**domain)
        if self.sale_assembly_preview and source != self._sale_model_job():
            raise UserError('请在当前报价行的三维版本核对喷涂面。')
        return source

    def _coating_plan_values(self, geometry, plan, model_token):
        updated = super()._coating_plan_values(geometry, plan, model_token)
        # Persist the selected measurements with the plan, independently of private preview jobs.
        key = 'sale_measurement' if self.sale_assembly_preview else 'cost_measurement'
        updated[key] = dict(signature=geometry['signature'], parts=[
            dict(id=part['id'], name=part['name'], code=part['code'], faces=[
                {key: face[key] for key in ('id', 'side', 'area_mm2')}
                for face in part['faces'] if face['id'] in plan['parts'].get(part['id'], {})
            ]) for part in geometry['parts']
        ])
        return updated

    def _sale_coating_costs(self, model):
        stored = self.coating_plan or {}
        return self._cabinet_coating_costs(model, stored.get('sale_measurement'))

    def _cabinet_coating_costs(self, model, measured):
        stored = self.coating_plan or {}
        empty = dict(amount=None, area=None, colors=[], issues=[])
        if not measured:
            return dict(empty, label='待确认喷涂面')
        if not model or stored.get('model_token') != model.token or stored.get('geometry') != measured['signature']:
            return dict(empty, label='三维版次待核对')
        rates = self.env['nodo.cost.coating.price'].with_context(active_test=True)._coating_rates(self.company_id)
        report = coating_report(measured, stored['plan'], rates)
        finishes = dict(COATING_FINISHES)
        scopes = {}
        for row in report['rows']:
            if row['faces']:
                scopes.setdefault(row['rate_key'], set()).update(row['scope'].split('、'))
        for group in report['colors']:
            code, _, finish = group['key'].partition('|')
            group.update(code=code, finish=finishes.get(finish, ''),
                         scope='、'.join(side for side in ('外侧', '内侧', '正面', '背面', '其他面')
                                        if side in scopes[group['key']]))
        labels = []
        if report['pending']:
            labels.append(f"{report['pending']} 件待选面")
        if any(not group['key'] for group in report['colors']):
            labels.append('有喷涂面待选色')
        missing = sum(bool(group['key']) and not group['rate'] for group in report['colors'])
        if missing:
            labels.append(f'{missing} 个色价待补')
        if report['reference']:
            labels.append('含参考价')
        if report['total'] == 0 and not report['area']:
            labels.append('已确认免喷')
        issues = [dict(key=row['key'], name=row['name'], scope=row['scope'], issue=row['issue'])
                  for row in report['rows'] if row['issue']]
        return dict(amount=report['total'], area=report['area'], colors=report['colors'], issues=issues,
                    revision=self.coating_revision, label=' · '.join(labels), reference_count=report['reference'])

    def _lock_editor(self, expected):
        super()._lock_editor(expected)
        if self.sale_assembly_preview:
            raise UserError('这是销售选型生成的装配核对版。请在对应报价调整选配，生产图须另经技术确认。')

    def _current_sale_usage(self, model):
        usage = self.sale_sheet_usage_id
        return usage if (model and usage and usage.design_id == self and usage.edit_number == self.edit_number
                         and usage.payload.get('model_token') == model.token) else self.env['nodo.draw.job']

    def request_sheet_usage(self, expected, model_job_id):
        if not self.sale_assembly_preview:
            return super().request_sheet_usage(expected, model_job_id)
        self._check_read()
        model = self._sale_model_job()
        usage = self._current_sale_usage(model)
        if expected != self.edit_number or model_job_id != model.id or not usage:
            raise UserError('请从关联报价核对当前版本并发起板料取量。')
        return usage.id

    def cabinet_preview_status(self, job_id):
        if self.sale_assembly_preview and job_id == self.sale_sheet_usage_id.id:
            self._check_read()
            if usage := self._current_sale_usage(self._sale_model_job()):
                return usage._info()
        return super().cabinet_preview_status(job_id)

    def current_sheet_costs(self, usage_id):
        if not self.sale_assembly_preview:
            return super().current_sheet_costs(usage_id)
        self._check_read()
        usage = self._current_sale_usage(self._sale_model_job())
        if not usage or usage_id != usage.id:
            raise UserError('请重新打开关联报价行的板料用量。')
        return dict(self._sheet_calculation(usage_id, shared=True)[0], shared=True)

    def workspace(self):
        result = super().workspace()
        result['sale_assembly_preview'] = self.sale_assembly_preview
        return result


class DrawJob(models.Model):
    _inherit = 'nodo.draw.job'

    def _dispatch(self):
        jobs = super()._dispatch()
        previews = jobs.sudo().filtered(
            lambda job: job.final_state == 'done' and job.operation == 'preview' and job.design_id.sale_assembly_preview
                       and not job.preview_user_id,
        )
        if not previews:
            return jobs
        lines = self.env['sale.order.line'].sudo().search([
            ('nodo_draw_design_id', 'in', previews.design_id.ids),
            ('order_id.nodo_quote_stage', '=', 'costing'), ('order_id.nodo_customer_feedback', '!=', 'lost'),
            ('order_id.state', '!=', 'cancel'),
        ])
        for design in lines.nodo_draw_design_id:
            job = design._sale_model_job()
            if job in previews:
                design._prepare_sale_sheet_usage(job)
        return jobs
