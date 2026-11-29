from odoo import fields, models
from odoo.exceptions import AccessError, UserError


class BankPaymentMatch(models.TransientModel):
    _name = 'qing.bank.payment.match'
    _description = 'Match Bank Transaction to Payment'

    line_id = fields.Many2one('account.bank.statement.line', required=True, readonly=True, string='Bank Transactions')
    payment_id = fields.Many2one('account.payment', required=True, string='Payment')
    payment_amount = fields.Monetary(currency_field='payment_currency_id', related='payment_id.amount', string='Payment Amount')
    payment_currency_id = fields.Many2one(related='payment_id.currency_id')
    payment_date = fields.Date(related='payment_id.date', string='Payment Date')
    payment_partner_id = fields.Many2one(related='payment_id.partner_id', string='Partner')

    def action_match(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(self.env._("Only accounting managers can match bank transactions."))
        line, payment = self.line_id, self.payment_id
        line.check_access('write')
        payment.check_access('read')
        if line.journal_id.type != 'bank' or line.move_id.inalterable_hash:
            raise UserError(self.env._("Select an unlocked bank transaction."))
        if line.company_id != self.env.company or payment.company_id != self.env.company or payment.journal_id != line.journal_id:
            raise UserError(self.env._("Use a transaction and a payment from the same journal in the current company."))
        currency = self.env.company.currency_id
        if line.currency_id != currency or payment.currency_id != currency or line.foreign_currency_id:
            raise UserError(self.env._("This action matches payments in the company currency."))
        if payment.move_id.state != 'posted' or line.move_id.state != 'posted':
            raise UserError(self.env._("Post the bank entry and the payment entry before matching."))
        suspense = line.line_ids.filtered(lambda item: item.account_id == line.journal_id.suspense_account_id)
        clearing = payment.move_id.line_ids.filtered(lambda item: item.account_id == payment.outstanding_account_id)
        if line.is_reconciled or len(suspense) != 1 or len(clearing) != 1 or clearing.reconciled:
            raise UserError(self.env._("Use an unmatched transaction and a payment with one unreconciled clearing line."))
        if clearing.matched_debit_ids or clearing.matched_credit_ids or not clearing.account_id.reconcile:
            raise UserError(self.env._("Select an unmatched payment for the full amount."))
        if not currency.is_zero(suspense.balance + clearing.balance):
            raise UserError(self.env._("The bank transaction and the payment have different amounts or directions."))
        with self.env.cr.savepoint():
            line.write({'partner_id': payment.partner_id.id})
            suspense = line.line_ids.filtered(lambda item: item.account_id == line.journal_id.suspense_account_id)
            suspense.write({'account_id': clearing.account_id.id, 'partner_id': payment.partner_id.id})
            (suspense | clearing).reconcile()
            line.write({'qing_matched_payment_id': payment.id})
        return {'type': 'ir.actions.act_window_close'}
