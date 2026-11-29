import json
import re
from math import isfinite

from odoo import models
from odoo.tools import html2plaintext


class AccountReconcileModel(models.Model):
    _inherit = 'account.reconcile.model'

    def _qing_matches_bank_line(self, statement, suspense):
        self.ensure_one()
        if (not self.active or self.company_id != statement.company_id
                or self.match_journal_ids and statement.journal_id not in self.match_journal_ids
                or self.match_partner_ids and statement.partner_id.commercial_partner_id
                not in self.match_partner_ids.commercial_partner_id):
            return False

        amount = abs(suspense.amount_currency)
        currency = suspense.currency_id
        if self.match_amount in ('greater', 'between') and currency.compare_amounts(amount, self.match_amount_min) < 0:
            return False
        if self.match_amount in ('lower', 'between') and currency.compare_amounts(amount, self.match_amount_max) > 0:
            return False
        if not self.match_label:
            return True
        if not self.match_label_param:
            return False
        labels = [statement.payment_ref or '', html2plaintext(statement.narration or ''),
                  json.dumps(statement.transaction_details or {}, ensure_ascii=False)]
        if self.match_label == 'match_regex':
            return any(re.search(self.match_label_param, label) for label in labels)
        found = any(self.match_label_param.casefold() in label.casefold() for label in labels)
        return not found if self.match_label == 'not_contains' else found

    def _qing_bank_fee(self, suspense, residual):
        self.ensure_one()
        line = self.line_ids
        if len(line) != 1 or line.tax_ids or line.analytic_distribution or not isfinite(line.amount):
            return self.env['account.reconcile.model.line']
        account = line.account_id
        if (not account.active or account.reconcile or not account.account_type.startswith('expense')
                or account.currency_id and account.currency_id != self.company_id.currency_id):
            return self.env['account.reconcile.model.line']

        currency = suspense.currency_id
        balance = abs(suspense.amount_currency)
        if line.amount_type == 'fixed' and line.amount < 0 and suspense.balance:
            amount = -line.amount * balance / abs(suspense.balance)
        elif line.amount_type == 'percentage':
            amount = residual * line.amount / 100
        elif line.amount_type == 'percentage_st_line':
            amount = balance * abs(line.amount) / 100
        else:
            return self.env['account.reconcile.model.line']
        return line if amount > 0 and not currency.compare_amounts(amount, residual) else self.env['account.reconcile.model.line']

    def _qing_payment_residual_bounds(self, suspense, direction):
        self.ensure_one()
        amount = abs(suspense.amount_currency)
        currency = suspense.currency_id
        ratio = self.payment_tolerance / 100
        if self.payment_tolerance_type == 'percentage' and 0 < ratio <= 1:
            # Leave room for currency rounding when searching; the precise tolerance is checked per payment.
            if direction > 0:
                return amount, currency.round((amount + currency.rounding) / (1 - ratio)) if ratio < 1 else None
            cutoff = currency.round((amount - currency.rounding) / (1 + ratio))
            return -amount, -max(cutoff, currency.rounding)

        tolerance = self._qing_payment_tolerance(suspense, amount)
        if direction > 0:
            return amount, currency.round(amount + tolerance)
        return -amount, min(-currency.round(amount - tolerance), -currency.rounding)

    def _qing_payment_tolerance(self, suspense, payment_amount):
        self.ensure_one()
        amount = abs(suspense.amount_currency)
        if not isfinite(self.payment_tolerance):
            return 0
        if self.payment_tolerance_type == 'percentage':
            return suspense.currency_id.round(payment_amount * self.payment_tolerance / 100)
        if not suspense.balance:
            return 0
        return suspense.currency_id.round(self.payment_tolerance * amount / abs(suspense.balance))
