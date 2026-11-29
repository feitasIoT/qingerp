from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .profit_closing import CLOSING_CONTEXT, CLOSING_TOKEN


class AccountMove(models.Model):
    _inherit = 'account.move'

    qing_cn_profit_closing_id = fields.Many2one('qing.cn.profit.closing', readonly=True, copy=False,
                                              check_company=True, ondelete='set null', index='btree_not_null')

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get(CLOSING_CONTEXT) is not CLOSING_TOKEN and (
            'default_qing_cn_profit_closing_id' in self.env.context
            or any('qing_cn_profit_closing_id' in vals for vals in vals_list)
        ):
            raise AccessError(self.env._('Closing links can only be assigned by the earnings closing actions.'))
        return super().create(vals_list)

    def _check_qing_cn_closing_edit(self):
        if self.env.context.get(CLOSING_CONTEXT) is not CLOSING_TOKEN and self.qing_cn_profit_closing_id:
            raise UserError(self.env._('Use the earnings closing record to reverse its journal entry.'))

    def write(self, values):
        if 'qing_cn_profit_closing_id' in values and self.env.context.get(CLOSING_CONTEXT) is not CLOSING_TOKEN:
            raise AccessError(self.env._('Closing links can only be assigned by the earnings closing actions.'))
        if {'state', 'journal_id', 'company_id', 'date', 'line_ids', 'reversed_entry_id'} & values.keys():
            self._check_qing_cn_closing_edit()
        return super().write(values)

    def _reverse_moves(self, default_values_list=None, cancel=False):
        self._check_qing_cn_closing_edit()
        return super()._reverse_moves(default_values_list=default_values_list, cancel=cancel)

    def unlink(self):
        self._check_qing_cn_closing_edit()
        return super().unlink()
