from odoo import models
from odoo.exceptions import UserError


class DrawLockTrial(models.Model):
    _inherit = 'nodo.draw.design'

    def _lock_editor(self, expected):
        super()._lock_editor(expected)
        if self.bom.get('lock_trial'):
            raise UserError('锁具试装副本为只读核对版本。')
