from odoo.exceptions import UserError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('nodo', 'post_install', '-at_install')
class TestLockTrial(TransactionCase):
    def test_trial_is_readable_but_cannot_enter_the_production_workflow(self):
        engineer = new_test_user(self.env, login='lock.trial@nodo.test', groups='nodo_base.group_role_engineering')
        designs = self.env['nodo.draw.design']
        source = designs.handoff_bom(dict(source='AE-LOCK-SOURCE', title='双门柜', kind='double',
                                          width=1000, height=800, depth=300, quantity=1, lines=[]))
        original = designs.browse(source['design_id'])
        trial = original.copy(dict(source='AE-LOCK-TRIAL', bom=dict(original.bom, lock_trial={'height': 800})))
        trial = trial.with_user(engineer)
        self.assertEqual(trial.workspace()['bom']['lock_trial']['height'], 800)
        for method, args in [(trial.preview_cabinet, ({},)), (trial.preview_assembly, ({},)),
                             (trial.apply_design, ({}, 'save')), (trial.apply_design, ({}, 'generate'))]:
            with self.assertRaisesRegex(UserError, '只读核对版本'):
                method(trial.edit_number, *args)
        self.assertFalse(self.env['nodo.draw.job'].search([('design_id', '=', trial.id)]))
        original.with_user(engineer)._lock_editor(original.edit_number)
