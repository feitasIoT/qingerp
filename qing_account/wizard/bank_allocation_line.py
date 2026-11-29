from math import isfinite

from odoo import api, fields, models
from odoo.exceptions import UserError


class BankAllocationLine(models.TransientModel):
    _name = 'qing.bank.allocation.line'
    _description = 'Bank Allocation Payment'

    def _rounded_positive_amount(self, amount, currency):
        if not isfinite(amount) or currency.compare_amounts(amount, 0) <= 0:
            raise UserError(self.env._("Enter positive payment and bank amounts."))
        return currency.round(amount)

    allocation_id = fields.Many2one('qing.bank.allocation', required=True, ondelete='cascade')
    bank_amount = fields.Monetary(currency_field='transaction_currency_id')
    open_payment_amount = fields.Monetary(currency_field='payment_currency_id', compute='_compute_open_payment_amount')
    payment_amount = fields.Monetary(currency_field='payment_currency_id')
    payment_currency_id = fields.Many2one(related='payment_id.currency_id')
    payment_id = fields.Many2one('account.payment', required=True)
    transaction_currency_id = fields.Many2one('res.currency', compute='_compute_transaction_currency')

    def _get_statement(self):
        return self.allocation_id.line_id or self.env['account.bank.statement.line'].browse(
            self.env.context.get('qing_bank_statement_id', False),
        )

    @api.depends('allocation_id.transaction_currency_id')
    @api.depends_context('qing_bank_statement_id')
    def _compute_transaction_currency(self):
        for row in self:
            statement = row._get_statement()
            row.transaction_currency_id = statement.foreign_currency_id or statement.currency_id

    @api.depends('payment_id.move_id.line_ids.amount_residual_currency', 'allocation_id.line_id')
    @api.depends_context('qing_bank_statement_id')
    def _compute_open_payment_amount(self):
        for row in self:
            clearing = row.payment_id._qing_bank_open_clearing(row._get_statement(), raise_if_closed=False)
            row.open_payment_amount = abs(clearing.amount_residual_currency) if clearing else 0

    @api.onchange('payment_id')
    def _onchange_payment_id(self):
        self.payment_amount = self.open_payment_amount
        self.bank_amount = self.payment_amount if self.payment_currency_id == self.transaction_currency_id else 0
