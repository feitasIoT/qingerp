from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .fx_revaluation import FX_CONTEXT, FX_TOKEN


class AccountMove(models.Model):
    _inherit = 'account.move'

    qing_fx_revaluation_id = fields.Many2one(
        'qing.fx.revaluation', string='Foreign Currency Revaluation', index='btree_not_null',
        readonly=True, copy=False, check_company=True, ondelete='set null',
    )

    @api.model_create_multi
    def create(self, values_list):
        if self.env.context.get(FX_CONTEXT) is not FX_TOKEN and (
            any('qing_fx_revaluation_id' in values for values in values_list)
            or 'default_qing_fx_revaluation_id' in self.env.context
        ):
            raise AccessError(self.env._('Revaluation links are assigned by the revaluation workflow.'))
        return super().create(values_list)

    def _qing_fx_check_edit(self):
        if self.env.context.get(FX_CONTEXT) is not FX_TOKEN and self.qing_fx_revaluation_id:
            raise UserError(self.env._('This journal entry is managed by the foreign currency revaluation.'))

    def write(self, values):
        if 'qing_fx_revaluation_id' in values and self.env.context.get(FX_CONTEXT) is not FX_TOKEN:
            raise AccessError(self.env._('Revaluation links are assigned by the revaluation workflow.'))
        if {'state', 'company_id', 'journal_id', 'date', 'line_ids', 'reversed_entry_id'} & values.keys():
            self._qing_fx_check_edit()
        return super().write(values)

    def unlink(self):
        self._qing_fx_check_edit()
        return super().unlink()

    def _reverse_moves(self, default_values_list=None, cancel=False):
        self._qing_fx_check_edit()
        return super()._reverse_moves(default_values_list=default_values_list, cancel=cancel)

    def _post(self, soft=True):
        if self.env.context.get(FX_CONTEXT) is FX_TOKEN:
            return super()._post(soft=soft)
        managed = self.filtered('qing_fx_revaluation_id')
        if not managed:
            return super()._post(soft=soft)

        self.check_access('write')
        for reversal in managed:
            revaluation = reversal.qing_fx_revaluation_id.sudo()
            if (
                revaluation.state != 'posted' or revaluation.reversal_move_id != reversal
                or reversal.reversed_entry_id != revaluation.adjustment_move_id
                or reversal.date != revaluation.reversal_date or reversal.state != 'draft'
                or reversal.date > fields.Date.context_today(reversal)
            ):
                raise UserError(self.env._('Post the revaluation reversal on its next period date or later.'))
            revaluation._check_posting_date(reversal.date)

        with self.env.cr.savepoint():
            original_dates = {move.id: move.date for move in managed}
            guarded = self.with_context(**{FX_CONTEXT: FX_TOKEN})
            posted = super(AccountMove, guarded)._post(soft=soft)
            if any(move.state != 'posted' or move.date != original_dates[move.id] for move in managed):
                raise UserError(self.env._('Odoo could not post the reversal on the next period date.'))
        return posted.with_env(self.env)


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    @api.model_create_multi
    def create(self, values_list):
        if self.env.context.get(FX_CONTEXT) is not FX_TOKEN:
            default_move = self.env.context.get('default_move_id')
            move_ids = {values.get('move_id') or default_move for values in values_list} - {None, False}
            self.env['account.move'].browse(move_ids)._qing_fx_check_edit()
        return super().create(values_list)

    def write(self, values):
        protected = self._get_lock_date_protected_fields()['fiscal']
        if {'move_id', 'date', 'debit', 'credit', *protected} & values.keys():
            moves = self.move_id | self.env['account.move'].browse(values.get('move_id'))
            moves._qing_fx_check_edit()
        return super().write(values)

    def unlink(self):
        self.move_id._qing_fx_check_edit()
        return super().unlink()

    def _check_amls_exigibility_for_reconciliation(self, shadowed_aml_values=None):
        self.move_id._qing_fx_check_edit()
        return super()._check_amls_exigibility_for_reconciliation(shadowed_aml_values=shadowed_aml_values)


class AccountPartialReconcile(models.Model):
    _inherit = 'account.partial.reconcile'

    @api.constrains('debit_move_id', 'credit_move_id')
    def _check_qing_fx_revaluation(self):
        (self.debit_move_id | self.credit_move_id).move_id._qing_fx_check_edit()
