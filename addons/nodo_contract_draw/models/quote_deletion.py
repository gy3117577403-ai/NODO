import logging
import re
import shutil
from functools import partial

from odoo import models
from odoo.exceptions import UserError
from odoo.tools import SQL

from odoo.addons.nodo_draw.models import workbench

from .ae_selection import CABINET_SOURCE


_logger = logging.getLogger(__name__)


def remove_quote_cad_output(root, tokens):
    for token in tokens:
        try:
            directory = root / token
            if re.fullmatch(r'[0-9a-f]{32}', token) and directory.is_dir() and directory.resolve() == directory:
                shutil.rmtree(directory)
        except OSError:
            _logger.exception('Could not remove CAD output for deleted quotation, batch %s', token)


def lock_owned_records(records):
    if not records:
        return
    ids = records.env.execute_query(SQL(
        'SELECT id FROM %s WHERE id IN %s ORDER BY id FOR UPDATE SKIP LOCKED',
        SQL.identifier(records._table), tuple(records.ids),
    ))
    if len(ids) != len(records):
        raise UserError('CAD 正在更新此报价的成果，请稍后重新操作。')


def quote_cad_folder(job):
    folder = job._folder()
    if not re.fullmatch(r'[0-9a-f]{32}', job.token) or folder.resolve() != workbench.EXCHANGE.resolve() / job.token:
        raise UserError('此报价的 CAD 目录无法核实，请先核对工程资料。')
    return folder


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _nodo_quote_cad_designs(self):
        lines = set(self.order_line.ids)
        for version in self.nodo_quote_versions:
            lines.update(int(key) for key in version.nodo_handoff_snapshot or {} if str(key).isdigit())
        return self.env['nodo.draw.design'].search([
            ('company_id', '=', self.company_id.id), ('sale_assembly_preview', '=', True),
            ('source', 'in', [f'{code}/报价行/{line_id}' for line_id in lines for code in CABINET_SOURCE.values()]),
        ])

    def _nodo_quote_cad_jobs(self, designs):
        return self.env['nodo.draw.job'].search([('design_id', 'in', designs.ids)])

    def _nodo_quote_delete_blocker(self):
        if blocker := super()._nodo_quote_delete_blocker():
            return blocker
        if self.env['nodo.contract.handoff'].search_count([('order_id', '=', self.id)], limit=1):
            return '此报价已有订单技术交接，请先核对关联订单。'
        designs = self._nodo_quote_cad_designs()
        if self.env['sale.order.line'].search_count([
            ('order_id', '!=', self.id), ('nodo_draw_design_id', 'in', designs.ids),
        ], limit=1) or self.env['nodo.contract.handoff'].search_count([('design_id', 'in', designs.ids)], limit=1):
            return '此报价的工程已被其他报价或订单使用，请先核对引用。'
        for job in self._nodo_quote_cad_jobs(designs):
            folder = quote_cad_folder(job)
            state = workbench.read_json(folder / 'status.json').get('state')
            if state not in ('done', 'failed') and ((folder / 'request.json').is_file() or state == 'running'):
                return '此报价的 CAD 正在计算或等待计算，结束后可永久删除。'
        return ''

    def _nodo_lock_quote_delete_resources(self):
        cleanups = super()._nodo_lock_quote_delete_resources()
        designs = self._nodo_quote_cad_designs()
        lock_owned_records(designs)
        jobs = self._nodo_quote_cad_jobs(designs)
        lock_owned_records(jobs)
        root = workbench.EXCHANGE.resolve()
        # The blocker rechecks the same locked jobs before the delete transaction.
        return (*cleanups, partial(remove_quote_cad_output, root, tuple(jobs.mapped('token')))) if jobs else cleanups

    def _nodo_quote_delete_records(self):
        records = super()._nodo_quote_delete_records()
        designs = self._nodo_quote_cad_designs()
        owned_files = {packet['drawing']['id'] for version in self.nodo_quote_versions
                       for packet in (version.nodo_handoff_snapshot or {}).values() if packet.get('drawing', {}).get('id')}
        originals = self.env['nodo.contract.handoff.drawing'].search([
            ('company_id', '=', self.company_id.id), '|', ('line_id', 'in', self.order_line.ids),
            '&', ('line_id', '=', False), ('id', 'in', list(owned_files)),
        ])
        return [
            ('三维归档', self.env['nodo.contract.quote.model.archive'].search([('version_id', 'in', self.nodo_quote_versions.ids)])),
            ('成本试算', self.env['nodo.contract.cost.trial'].search([('line_id', 'in', self.order_line.ids)])),
            *records,
            ('交接原图副本', originals),
            ('工程核算版本', self.env['nodo.draw.quote.cost.version'].search([('design_id', 'in', designs.ids)])),
            ('CAD 批次', self._nodo_quote_cad_jobs(designs)),
            ('报价工程', designs),
        ]
