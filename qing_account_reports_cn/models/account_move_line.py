from odoo import api, models


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    @api.model_create_multi
    def create(self, vals_list):
        default_move_id = self.env.context.get('default_move_id')
        move_ids = {vals.get('move_id') or default_move_id for vals in vals_list} - {None, False}
        self.env['account.move'].browse(move_ids)._check_qing_cn_closing_edit()
        return super().create(vals_list)

    def write(self, vals):
        protected = self._get_lock_date_protected_fields()['fiscal']
        if {'move_id', 'date', 'debit', 'credit', *protected} & vals.keys():
            moves = self.move_id | self.env['account.move'].browse(vals.get('move_id'))
            moves._check_qing_cn_closing_edit()
        return super().write(vals)

    def unlink(self):
        self.move_id._check_qing_cn_closing_edit()
        return super().unlink()
