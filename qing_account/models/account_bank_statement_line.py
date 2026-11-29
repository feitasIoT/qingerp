import hashlib
import json
import logging

from odoo import api, fields, models
from odoo.fields import Domain
from odoo.exceptions import AccessError, LockError, UserError
from odoo.tools.bank_account_number import normalize_account_number


_logger = logging.getLogger(__name__)


class AccountBankStatementLine(models.Model):
    _inherit = 'account.bank.statement.line'

    @api.depends('is_reconciled', 'amount', 'currency_id', 'qing_matched_payment_id',
                 'line_ids.matched_debit_ids', 'line_ids.matched_credit_ids')
    def _compute_qing_edit_locked(self):
        for line in self:
            line.qing_edit_locked = bool((line.is_reconciled and not line.currency_id.is_zero(line.amount))
                                         or line.qing_matched_payment_id
                                         or line.line_ids.matched_debit_ids or line.line_ids.matched_credit_ids)

    @api.constrains('amount', 'currency_id', 'journal_id')
    def _check_qing_nonzero_amount(self):
        for line in self:
            if line.journal_id.type == 'bank' and line.currency_id.is_zero(line.amount):
                raise UserError(self.env._("Enter a nonzero bank amount, positive for money in and negative for money out."))

    def _qing_check_editable(self):
        if any(line.qing_edit_locked for line in self):
            raise UserError(self.env._("Undo the bank match before editing or deleting this transaction."))

    def _qing_workbench_access(self):
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(self.env._("Only accounting managers can use the bank reconciliation workbench."))
        self.check_access('read')
        if any(line.company_id != self.env.company or line.journal_id.type != 'bank' for line in self):
            raise AccessError(self.env._("Select a bank transaction in the current company."))

    def _qing_open_bank_suspense(self):
        self.ensure_one()
        move = self.move_id
        bank, suspense, _other_lines = self._seek_for_lines()
        if (not self.is_reconciled and move.state == 'posted' and not move.inalterable_hash
                and not move._get_violated_lock_dates(move.date, False)
                and len(bank) == 1 and len(suspense) == 1 and not suspense.matched_debit_ids
                and not suspense.matched_credit_ids and not self.payment_ids
                and not suspense.currency_id.is_zero(suspense.amount_currency)):
            return suspense
        return self.env['account.move.line']

    def _qing_rule_payment_identity(self, payment):
        partner = payment.partner_id.commercial_partner_id
        if self.partner_id and self.partner_id.commercial_partner_id != partner:
            return False, False
        bank_account = payment.partner_bank_id.sanitized_account_number or ''
        statement_account = normalize_account_number(self.account_number).upper()
        if statement_account and bank_account and statement_account != bank_account.upper():
            return False, False

        label = (self.payment_ref or '').strip().casefold()
        partner_name = (self.partner_name or '').strip().casefold()
        identified = bool(
            self.partner_id or statement_account and bank_account
            or partner_name and partner_name == (partner.name or '').strip().casefold()
            or label and label in {(payment.name or '').casefold(), (payment.memo or '').strip().casefold()}
        )
        return True, identified

    def _qing_rule_payment_plan(self, rule, suspense, automatic):
        amount = abs(suspense.amount_currency)
        currency = suspense.currency_id
        direction = 1 if self.amount > 0 else -1
        # A payment may already have a partial clearing allocation. Search the ledger residual.
        lower, upper = rule._qing_payment_residual_bounds(suspense, direction)
        domain = [
            ('company_id', '=', self.company_id.id), ('journal_id', '=', self.journal_id.id),
            ('currency_id', '=', currency.id), ('parent_state', '=', 'posted'),
            ('payment_id', '!=', False), ('reconciled', '=', False),
            ('payment_id.payment_type', '=', 'inbound' if direction > 0 else 'outbound'),
            ('amount_residual_currency', '>=', lower),
        ]
        if upper is not None:
            domain.append(('amount_residual_currency', '<=', upper))
        if self.partner_id:
            domain.append(('payment_id.partner_id.commercial_partner_id', '=', self.partner_id.commercial_partner_id.id))
        payments = self.env['account.move.line'].search(domain).payment_id
        candidates = []
        for payment in payments:
            valid, identified = self._qing_rule_payment_identity(payment)
            if not valid or automatic and not identified:
                continue
            clearing = payment._qing_bank_open_clearing(self, raise_if_closed=False)
            if not clearing:
                continue
            residual = abs(clearing.amount_residual_currency)
            fee = currency.round(direction * (residual - amount))
            if fee < 0 or currency.compare_amounts(fee, rule._qing_payment_tolerance(suspense, residual)) > 0:
                continue
            fee_line = rule._qing_bank_fee(suspense, fee) if fee else self.env['account.reconcile.model.line']
            if fee and not fee_line:
                continue
            candidates.append({
                'rule': rule, 'payment': payment, 'amount': residual, 'fee': fee,
                'fee_line': fee_line, 'identified': identified,
            })
        if any(plan['identified'] for plan in candidates):
            candidates = [plan for plan in candidates if plan['identified']]
        if any(not plan['fee'] for plan in candidates):
            candidates = [plan for plan in candidates if not plan['fee']]
        return candidates

    def _qing_bank_rule_proposal(self, automatic=False):
        self.ensure_one()
        if self.qing_edit_locked or automatic and (
            self.qing_bank_rule_auto_excluded or not self.journal_id.qing_auto_bank_rules
        ):
            return {}
        suspense = self._qing_open_bank_suspense()
        if not suspense:
            return {}
        rules = self.env['account.reconcile.model'].search([
            ('company_id', '=', self.company_id.id),
            '|', ('match_journal_ids', '=', False), ('match_journal_ids', 'in', self.journal_id.ids),
        ])
        for rule in rules:
            if automatic and rule.trigger != 'auto_reconcile' or not rule._qing_matches_bank_line(self, suspense):
                continue
            if rule.rule_type == 'matching_rule':
                candidates = self._qing_rule_payment_plan(rule, suspense, automatic)
                if len(candidates) == 1:
                    return candidates[0]
                if candidates:
                    # The manager can still pick a payment from the ordinary workbench list.
                    return {}
            elif (self.amount < 0 and rule.match_label in ('contains', 'match_regex')
                  and (fee_line := rule._qing_bank_fee(suspense, abs(suspense.amount_currency)))):
                return {
                    'rule': rule, 'payment': self.env['account.payment'], 'amount': 0,
                    'fee': abs(suspense.amount_currency), 'fee_line': fee_line,
                }
        return {}

    def _qing_apply_automatic_bank_rule(self):
        self.ensure_one()
        proposal = self._qing_bank_rule_proposal(automatic=True)
        if not proposal:
            return False
        wizard = self.env['qing.bank.allocation'].with_context(qing_automatic_bank_rule=True)._from_rule_proposal(self, proposal)
        wizard.action_preview()
        wizard.action_allocate()
        return True

    @api.model
    def _cron_qing_apply_bank_rules(self, limit=50):
        cron = self.env['ir.cron']
        lines = self.search([
            ('journal_id.type', '=', 'bank'), ('journal_id.active', '=', True),
            ('journal_id.qing_auto_bank_rules', '=', True), ('is_reconciled', '=', False),
            ('qing_bank_rule_auto_excluded', '=', False),
        ], order='qing_bank_rule_checked_at asc nulls first, id', limit=limit)
        cron._commit_progress(remaining=len(lines))
        for line in lines:
            try:
                with self.env.cr.savepoint():
                    line.with_company(line.company_id)._qing_apply_automatic_bank_rule()
                    line.qing_bank_rule_checked_at = fields.Datetime.now()
            except LockError:
                continue
            except UserError as error:
                _logger.info("Bank rule skipped statement line %s: %s", line.id, error)
                line.qing_bank_rule_checked_at = fields.Datetime.now()
            if not cron._commit_progress(1):
                break

    def _qing_workbench_line(self):
        self.ensure_one()
        return {
            'id': self.id, 'date': str(self.date), 'amount': self.amount,
            'currency': self.currency_id.name, 'memo': self.payment_ref or '',
            'open_amount': abs(self.amount_residual),
            'transaction_currency': (self.foreign_currency_id or self.currency_id).name,
            'partner': self.partner_id.display_name or self.partner_name or '',
            'account': self.account_number or '', 'journal': self.journal_id.display_name,
            'reference': self.qing_bank_reference or '', 'move_id': self.move_id.id,
            'write_date': str(self.write_date),
        }

    def _qing_workbench_payment(self, payment):
        clearing = payment.move_id.line_ids.filtered(lambda item: item.account_id == payment.outstanding_account_id)
        if (payment.company_id != self.company_id or payment.journal_id != self.journal_id
                or payment.currency_id != self.company_id.currency_id or payment.move_id.state != 'posted'
                or len(clearing) != 1 or not clearing.account_id.reconcile
                or clearing.reconciled or clearing.matched_debit_ids or clearing.matched_credit_ids
                or not self.currency_id.is_zero(clearing.balance - self.amount)):
            return None
        account = payment.partner_bank_id.account_number or ''
        reasons = ['Same amount and direction']
        score = 0
        if self.partner_id and self.partner_id == payment.partner_id:
            reasons.append(self.env._("Same partner"))
            score += 60
        elif self.partner_name and self.partner_name.strip().casefold() == (payment.partner_id.name or '').strip().casefold():
            reasons.append(self.env._("Same account holder"))
            score += 30
        if self.account_number and self.account_number.replace(' ', '') == account.replace(' ', ''):
            reasons.append(self.env._("Same partner account"))
            score += 100
        days = abs((self.date - payment.date).days)
        reasons.append(self.env._("Same day") if not days else self.env._("%s days apart", days))
        return {
            'id': payment.id, 'name': payment.display_name, 'date': str(payment.date),
            'partner': payment.partner_id.display_name, 'amount': payment.amount,
            'signed_amount': clearing.balance, 'currency': payment.currency_id.name,
            'account': account, 'reasons': reasons, 'score': score, 'days': days,
            'write_date': str(payment.write_date), 'clearing_id': clearing.id,
        }

    def _qing_workbench_token(self, payment_data):
        values = [self._qing_workbench_line(), payment_data]
        return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()

    @api.model
    def qing_workbench_queue(self, journal_id=False, date_from=False, date_to=False, offset=0):
        self._qing_workbench_access()
        offset = max(0, min(int(offset), 100000))
        Journal = self.env['account.journal']
        journal_domain = [('company_id', '=', self.env.company.id), ('type', '=', 'bank')]
        journals = Journal.search(journal_domain)
        if journal_id and journal_id not in journals.ids:
            raise AccessError(self.env._("The bank journal does not belong to the current company."))
        domain = Domain([('company_id', '=', self.env.company.id), ('journal_id.type', '=', 'bank'),
                         ('is_reconciled', '=', False)])
        if journal_id:
            domain &= Domain('journal_id', '=', journal_id)
        if date_from:
            domain &= Domain('date', '>=', fields.Date.to_date(date_from))
        if date_to:
            domain &= Domain('date', '<=', fields.Date.to_date(date_to))
        if date_from and date_to and date_from > date_to:
            raise UserError(self.env._("The start date must be on or before the end date."))
        lines = self.search(domain, order='date, id', offset=offset, limit=31)
        return {'lines': [line._qing_workbench_line() for line in lines[:30]], 'more': len(lines) > 30,
                'journals': [{'id': j.id, 'name': j.display_name} for j in journals],
                'company': self.env.company.display_name}

    def qing_workbench_rule_suggestion(self):
        self.ensure_one()
        self._qing_workbench_access()
        proposal = self._qing_bank_rule_proposal()
        return {'name': proposal['rule'].display_name} if proposal else False

    def action_qing_review_bank_rule(self):
        self.ensure_one()
        self._qing_workbench_access()
        self.check_access('write')
        proposal = self._qing_bank_rule_proposal()
        if not proposal:
            raise UserError(self.env._("There is no unambiguous rule suggestion for this bank transaction."))
        wizard = self.env['qing.bank.allocation']._from_rule_proposal(self, proposal)
        return wizard.action_preview()

    def qing_workbench_candidates(self, query=''):
        self.ensure_one()
        self._qing_workbench_access()
        reason = False
        if self.is_reconciled:
            reason = self.env._("Refresh the pending list. This transaction has already been processed.")
        elif self.currency_id != self.company_id.currency_id or self.foreign_currency_id:
            reason = self.env._("The quick match uses the company currency. Use Allocate Payment or Fee for foreign currencies.")
        elif self.qing_edit_locked:
            reason = self.env._("Use Allocate Payment or Fee to distribute the remaining bank balance.")
        elif self.move_id.state != 'posted' or self.move_id.inalterable_hash:
            reason = self.env._("The bank entry is unposted or locked and cannot be matched.")
        if reason:
            return {'line': self._qing_workbench_line(), 'candidates': [], 'notice': reason}
        domain = Domain([('company_id', '=', self.company_id.id), ('journal_id', '=', self.journal_id.id),
                         ('currency_id', '=', self.company_id.currency_id.id), ('move_id.state', '=', 'posted'),
                         ('payment_type', '=', 'inbound' if self.amount > 0 else 'outbound'),
                         ('amount', '=', abs(self.amount))])
        if query:
            query = str(query).strip()[:100]
            domain &= Domain.OR([Domain('name', 'ilike', query), Domain('partner_id.name', 'ilike', query)])
        Payment = self.env['account.payment']
        payments = Payment.search(domain, order='date desc, id desc', limit=1001)
        if len(payments) > 1000:
            return {'line': self._qing_workbench_line(), 'candidates': [], 'notice': self.env._("Over 1,000 payments have the same amount. Narrow the search by partner or payment number.")}
        candidates = []
        for payment in payments:
            item = self._qing_workbench_payment(payment)
            if item:
                item['token'] = self._qing_workbench_token(item)
                candidates.append(item)
        candidates.sort(key=lambda item: (-item['score'], item['days'], item['id']))
        notice = self.env._("Only the first 50 candidates are shown. Narrow the search by partner or payment number.") if len(candidates) > 50 else ''
        if not candidates:
            issues = self.journal_id._qing_clearing_issues('inbound' if self.amount > 0 else 'outbound')
            if issues:
                notice = self.env._("Check the bank clearing configuration.") + "\n" + "\n".join(issues)
            elif not query:
                notice = self.env._("No posted payment is eligible. Check the journal, currency, amount, and accounting entry on the payment.")
        return {'line': self._qing_workbench_line(), 'candidates': candidates[:50], 'notice': notice}

    def qing_workbench_match(self, payment_id, token):
        self.ensure_one()
        self._qing_workbench_access()
        self.check_access('write')
        payment = self.env['account.payment'].browse(payment_id).exists()
        payment.check_access('read')
        if not payment:
            raise UserError(self.env._("The payment no longer exists. Refresh the list."))
        candidate = self._qing_workbench_payment(payment)
        if not candidate or token != self._qing_workbench_token(candidate):
            raise UserError(self.env._("The transaction or payment changed. Refresh the candidates and verify the match."))
        wizard = self.env['qing.bank.payment.match'].create({'line_id': self.id, 'payment_id': payment.id})
        wizard.action_match()
        return True

    _qing_bank_reference_unique = models.Constraint(
        'UNIQUE(journal_id, qing_bank_reference)', 'A bank reference must be unique within a bank journal.')

    qing_bank_reference = fields.Char(string='Bank Reference', copy=False, index=True)
    qing_bank_rule_auto_excluded = fields.Boolean(
        string='Skip Automatic Bank Rules',
        copy=False,
        groups='account.group_account_manager',
    )
    qing_bank_rule_checked_at = fields.Datetime(copy=False, readonly=True)
    qing_edit_locked = fields.Boolean(compute='_compute_qing_edit_locked', string='Locked After Match')
    qing_import_filename = fields.Char(string='Imported File', copy=False, readonly=True)

    qing_matched_payment_id = fields.Many2one('account.payment', string='Matched Payment', copy=False, readonly=True)

    def write(self, vals):
        # Only guard transaction inputs: native reconciliation/reset must still update journal items.
        inputs = {'date', 'journal_id', 'payment_ref', 'partner_name', 'account_number',
                  'partner_id', 'amount', 'currency_id', 'foreign_currency_id', 'amount_currency',
                  'qing_bank_reference', 'statement_id', 'company_id', 'move_id'}
        if inputs.intersection(vals):
            self._qing_check_editable()
        return super().write(vals)

    def unlink(self):
        self._qing_check_editable()
        return super().unlink()

    def action_undo_reconciliation(self):
        matched_by_rule = self.filtered(lambda line: line.line_ids.reconcile_model_id)
        result = super().action_undo_reconciliation()
        self.qing_matched_payment_id = False
        if matched_by_rule:
            matched_by_rule.sudo().qing_bank_rule_auto_excluded = True
        return result

    def action_qing_match_payment(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('account.group_account_manager') or self.company_id != self.env.company:
            raise AccessError(self.env._("An accounting manager in the current company must perform this action."))
        return {'type': 'ir.actions.act_window', 'res_model': 'qing.bank.payment.match',
                'view_mode': 'form', 'target': 'new', 'context': {'default_line_id': self.id}}

    def action_qing_allocate_payments(self):
        self.ensure_one()
        self._qing_workbench_access()
        self.check_access('write')
        action = self.env['qing.bank.allocation']._window_action()
        action['context'] = {'default_line_id': self.id}
        return action

    def action_qing_undo_match(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('account.group_account_manager') or self.company_id != self.env.company:
            raise AccessError(self.env._("An accounting manager in the current company must perform this action."))
        if self.move_id.inalterable_hash or self.move_id._get_violated_lock_dates(self.date, False):
            raise UserError(self.env._("The bank entry is locked. Its match cannot be undone."))
        if not self.qing_edit_locked:
            raise UserError(self.env._("This transaction has no bank match to undo."))
        if self.payment_ids:
            raise UserError(self.env._("Use the original workflow for automatically generated payments on this transaction."))
        self.action_undo_reconciliation()
        self.qing_matched_payment_id = False
