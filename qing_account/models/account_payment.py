from odoo import models
from odoo.exceptions import UserError


class AccountPayment(models.Model):
    _inherit = 'account.payment'

    def _qing_bank_open_clearing(self, statement, *, raise_if_closed=True):
        clearing = self.env['account.move.line']
        if self and statement:
            self.ensure_one()
            self.check_access('read')
            direction = 1 if statement.amount > 0 else -1
            if (self.company_id == statement.company_id and self.journal_id == statement.journal_id
                    and self.move_id.state == 'posted'
                    and self.payment_type == ('inbound' if direction > 0 else 'outbound')):
                clearing = self.move_id.line_ids.filtered(lambda item: item.account_id == self.outstanding_account_id)
                if (len(clearing) == 1 and clearing.account_id.reconcile and not clearing.reconciled
                        and clearing.currency_id == self.currency_id
                        and self.currency_id.compare_amounts(direction * clearing.amount_residual_currency, 0) > 0):
                    return clearing
        if raise_if_closed:
            raise UserError(self.env._("Select a posted payment in the same bank journal with a clearing balance in the transaction direction."))
        return self.env['account.move.line']
