import hashlib
import json
from math import isfinite

from odoo import api, Command, fields, models
from odoo.exceptions import UserError


class BankAllocation(models.TransientModel):
    _name = 'qing.bank.allocation'
    _description = 'Allocate Bank Transaction'

    @api.model_create_multi
    def create(self, vals_list):
        self._check_preview_fields(set().union(*(vals.keys() for vals in vals_list)))
        return super().create(vals_list)

    def write(self, vals):
        self._check_preview_fields(vals)
        return super().write(vals)

    def _check_preview_fields(self, fields_to_write):
        if {'preview_token', 'preview_remaining', 'preview_fee', 'preview_text'}.intersection(fields_to_write):
            raise UserError(self.env._("Use Preview to update the bank allocation summary."))

    @api.depends('line_id.amount_residual', 'line_id.currency_id', 'line_id.foreign_currency_id')
    def _compute_statement_details(self):
        for wizard in self:
            line = wizard.line_id
            wizard.transaction_currency_id = line.foreign_currency_id or line.currency_id
            wizard.unallocated_amount = abs(line.amount_residual)

    def _window_action(self, res_id=False):
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("Allocate Bank Transaction"),
            'res_model': self._name,
            'view_mode': 'form',
            'views': [(False, 'form')],
            'res_id': res_id,
            'target': 'new',
        }

    @api.model
    def _from_rule_proposal(self, statement, proposal):
        allocations = []
        if proposal['payment']:
            allocations.append(Command.create({
                'payment_id': proposal['payment'].id,
                'payment_amount': proposal['amount'],
                'bank_amount': proposal['amount'],
            }))
        return self.create({
            'line_id': statement.id,
            'allocation_ids': allocations,
            'fee_amount': proposal['fee'],
            'fee_account_id': proposal['fee_line'].account_id.id,
            'reconcile_model_id': proposal['rule'].id,
        })

    def _get_open_suspense(self):
        self.check_access('write')
        line = self.line_id
        line._qing_workbench_access()
        line.check_access('write')
        suspense = line._qing_open_bank_suspense()
        if not suspense:
            raise UserError(self.env._("Select a posted, unlocked bank transaction with an open suspense balance."))
        return suspense

    def _check_rule_proposal(self, currency):
        if not self.reconcile_model_id:
            return {}
        proposal = self.line_id._qing_bank_rule_proposal(automatic=self.env.context.get('qing_automatic_bank_rule', False))
        row = self.allocation_ids
        if (not proposal or proposal['rule'] != self.reconcile_model_id
                or currency.compare_amounts(proposal['fee'], self.fee_amount)
                or proposal['fee_line'].account_id != self.fee_account_id
                or len(row) != bool(proposal['payment']) or row.payment_id != proposal['payment']
                or row and (currency.compare_amounts(row.payment_amount, proposal['amount'])
                            or currency.compare_amounts(row.bank_amount, proposal['amount']))):
            raise UserError(self.env._("The rule suggestion changed. Reopen the suggestion before confirming."))
        return proposal

    def _check_fee_account(self, account, suspense, company):
        account.check_access('read')
        if (not account or not account.active or account == suspense.account_id or account.reconcile
                or not account.account_type.startswith('expense')
                or (account.currency_id and account.currency_id != company.currency_id)
                or not self.env['account.account'].search_count([
                    ('id', '=', account.id), *account._check_company_domain(company),
                ])):
            raise UserError(self.env._("Choose an active expense account available to this company."))

    def _get_amounts(self, suspense):
        transaction = self.line_id
        currency = suspense.currency_id
        company = transaction.company_id
        company_currency = company.currency_id
        direction = 1 if transaction.amount > 0 else -1
        proposal = self._check_rule_proposal(currency)

        if len(self.allocation_ids) != len(self.allocation_ids.payment_id):
            raise UserError(self.env._("Select each payment only once."))
        allocations = []
        ledger_inputs = []
        for row in self.allocation_ids.sorted('id'):
            clearing = row.payment_id._qing_bank_open_clearing(transaction)
            payment_amount = row._rounded_positive_amount(row.payment_amount, clearing.currency_id)
            bank_amount = row._rounded_positive_amount(row.bank_amount, currency)
            if clearing.currency_id.compare_amounts(payment_amount, abs(clearing.amount_residual_currency)) > 0:
                raise UserError(self.env._("The allocation exceeds the open balance on %s.", row.payment_id.display_name))
            if currency == clearing.currency_id and currency.compare_amounts(bank_amount, payment_amount):
                raise UserError(self.env._("Use the same amount in both columns when the currencies are the same."))
            allocations.append((clearing, payment_amount, bank_amount))
            ledger_inputs.append((clearing.id, clearing.account_id.id, clearing.currency_id.id,
                                  clearing.amount_residual, clearing.amount_residual_currency,
                                  str(clearing.date), clearing.partner_id.id, payment_amount, bank_amount))

        fee = self.fee_amount
        if not isfinite(fee) or fee < 0:
            raise UserError(self.env._("Enter a nonnegative bank fee."))
        fee = currency.round(fee)
        fee_account = self.fee_account_id
        if fee:
            self._check_fee_account(fee_account, suspense, company)

        open_bank_amount = abs(suspense.amount_currency)
        net = currency.round(sum(bank_amount for _clearing, _payment, bank_amount in allocations) - direction * fee)
        if (not allocations and (direction > 0 or currency.compare_amounts(fee, open_bank_amount))
                or currency.compare_amounts(net, 0) <= 0
                or currency.compare_amounts(net, open_bank_amount) > 0):
            raise UserError(self.env._("The net allocation must be positive and within the open bank balance. A fee on its own must cover the entire debit."))

        remaining = currency.round(open_bank_amount - net)
        ratio = abs(suspense.balance) / open_bank_amount
        absorbed = company_currency.round(net * ratio) if remaining else abs(suspense.balance)
        fee_balance = company_currency.round(fee * ratio)
        if fee and not fee_balance:
            raise UserError(self.env._("The fee is below the minimum amount in the company currency."))
        gross = company_currency.round(absorbed + direction * fee_balance)
        if allocations and gross <= 0:
            raise UserError(self.env._("The allocation is below the minimum amount in the company currency."))

        inputs = [transaction.id, suspense.id, str(transaction.date), transaction.payment_ref, direction,
                  suspense.balance, suspense.amount_currency, currency.id, ledger_inputs, fee, fee_account.id,
                  company.income_currency_exchange_account_id.id, company.expense_currency_exchange_account_id.id]
        fee_line = proposal.get('fee_line')
        if proposal:
            inputs.extend([self.reconcile_model_id.id, str(self.reconcile_model_id.write_date),
                           fee_line.id, fee_line.label, fee_line.partner_id.id, str(fee_line.write_date)])
        token = hashlib.sha256(json.dumps(inputs).encode()).hexdigest()
        return {
            'allocations': allocations, 'direction': direction, 'fee': fee, 'fee_balance': fee_balance,
            'gross': gross, 'ratio': ratio, 'absorbed': absorbed, 'remaining': remaining, 'token': token,
            'fee_line': fee_line,
        }

    def _prepare_bank_items(self, suspense, amounts):
        transaction = self.line_id
        direction = amounts['direction']
        company = transaction.company_id
        currency = company.currency_id
        commands = []
        assigned = running_amount = explicit_exchange = 0
        for index, (clearing, payment_amount, bank_amount) in enumerate(amounts['allocations']):
            running_amount += bank_amount
            cumulative = (amounts['gross'] if index == len(amounts['allocations']) - 1
                          else currency.round(running_amount * amounts['ratio']))
            bank_balance = currency.round(cumulative - assigned)
            assigned = cumulative
            if bank_balance <= 0:
                raise UserError(self.env._("Each allocation must have a positive value in the company currency."))
            counterpart_balance = payment_amount if clearing.currency_id == currency else bank_balance
            explicit_exchange += direction * (counterpart_balance - bank_balance)
            commands.append(Command.create({
                'name': transaction.payment_ref,
                'account_id': clearing.account_id.id,
                'partner_id': clearing.partner_id.id,
                'currency_id': clearing.currency_id.id,
                'balance': -direction * counterpart_balance,
                'amount_currency': -direction * payment_amount,
                'reconcile_model_id': self.reconcile_model_id.id,
            }))

        if amounts['fee_balance']:
            fee_line = amounts['fee_line']
            commands.append(Command.create({
                'name': (fee_line.label if fee_line else False) or self.env._("Bank fee"),
                'reconcile_model_id': self.reconcile_model_id.id,
                'partner_id': fee_line.partner_id.id if fee_line else False,
                'account_id': self.fee_account_id.id,
                'currency_id': currency.id,
                'balance': amounts['fee_balance'],
                'amount_currency': amounts['fee_balance'],
            }))
        explicit_exchange = currency.round(explicit_exchange)
        if explicit_exchange:
            account = (company.expense_currency_exchange_account_id if explicit_exchange > 0
                       else company.income_currency_exchange_account_id)
            if not account:
                raise UserError(self.env._("Configure the company's exchange gain and loss accounts before allocating."))
            commands.append(Command.create({
                'name': self.env._("Bank exchange difference"),
                'account_id': account.id,
                'currency_id': currency.id,
                'balance': explicit_exchange,
                'amount_currency': explicit_exchange,
            }))

        if not amounts['remaining']:
            commands.append(Command.delete(suspense.id))
        else:
            commands.append(Command.update(suspense.id, {
                'balance': currency.round(suspense.balance + direction * amounts['absorbed']),
                'amount_currency': -direction * amounts['remaining'],
            }))
        return commands, explicit_exchange

    allocation_ids = fields.One2many('qing.bank.allocation.line', 'allocation_id', string='Payments')
    company_id = fields.Many2one(related='line_id.company_id')
    fee_account_id = fields.Many2one('account.account', string='Fee Account')
    fee_amount = fields.Monetary(string='Bank Fee', currency_field='transaction_currency_id')
    journal_id = fields.Many2one(related='line_id.journal_id')
    line_id = fields.Many2one('account.bank.statement.line', string='Bank Transaction', required=True, readonly=True)
    payment_type = fields.Selection([('inbound', 'Receive'), ('outbound', 'Send')], compute='_compute_payment_type')
    preview_fee = fields.Monetary(string='Fee to Book', currency_field='transaction_currency_id', readonly=True)
    preview_remaining = fields.Monetary(string='Remaining After Allocation', currency_field='transaction_currency_id', readonly=True)
    preview_text = fields.Text(string='Allocation Summary', readonly=True)
    preview_token = fields.Char(readonly=True)
    reconcile_model_id = fields.Many2one('account.reconcile.model', string='Matching Rule', readonly=True)
    transaction_currency_id = fields.Many2one('res.currency', compute='_compute_statement_details')
    unallocated_amount = fields.Monetary(string='Open Bank Amount', currency_field='transaction_currency_id',
                                         compute='_compute_statement_details')

    @api.depends('line_id.amount')
    def _compute_payment_type(self):
        for wizard in self:
            wizard.payment_type = 'inbound' if wizard.line_id.amount > 0 else 'outbound'

    def action_preview(self):
        self.ensure_one()
        self.env.flush_all()
        suspense = self._get_open_suspense()
        amounts = self._get_amounts(suspense)
        _commands, exchange = self._prepare_bank_items(suspense, amounts)
        currency = self.transaction_currency_id
        lines = [self.env._("%(payment)s: %(payment_amount)s against %(bank_amount)s",
                            payment=clearing.move_id.display_name,
                            payment_amount=clearing.currency_id.format(payment_amount),
                            bank_amount=currency.format(bank_amount))
                 for clearing, payment_amount, bank_amount in amounts['allocations']]
        if currency != self.company_id.currency_id:
            lines.append(self.env._("Bank amount at the recorded rate: %s",
                                    self.company_id.currency_id.format(amounts['absorbed'])))
        if exchange:
            lines.append(self.env._("Exchange difference in the bank entry: %s", self.company_id.currency_id.format(exchange)))
        super().write({
            'preview_token': amounts['token'],
            'preview_remaining': amounts['remaining'],
            'preview_fee': amounts['fee'],
            'preview_text': '\n'.join(lines),
        })
        return self._window_action(self.id)

    def action_allocate(self):
        self.ensure_one()
        self.env.flush_all()
        suspense = self._get_open_suspense()
        amounts = self._get_amounts(suspense)
        if not self.preview_token or self.preview_token != amounts['token']:
            raise UserError(self.env._("The allocation changed. Preview it again before confirming."))
        statement = self.line_id
        move = statement.move_id
        clearing_lines = self.env['account.move.line'].browse([item.id for item, _payment, _bank in amounts['allocations']])
        # Serialize the ledger edits with other allocations of the same transactions or payments.
        if self.env.context.get('qing_automatic_bank_rule'):
            statement.journal_id.lock_for_update(allow_referencing=True)
        self.reconcile_model_id.lock_for_update(allow_referencing=True)
        self.reconcile_model_id.line_ids.lock_for_update(allow_referencing=True)
        (move | clearing_lines.move_id).lock_for_update(allow_referencing=True)
        (move.line_ids | clearing_lines).lock_for_update(allow_referencing=True)
        self.env.invalidate_all()
        suspense = self._get_open_suspense()
        amounts = self._get_amounts(suspense)
        if self.preview_token != amounts['token']:
            raise UserError(self.env._("The allocation changed. Preview it again before confirming."))
        commands, _exchange = self._prepare_bank_items(suspense, amounts)
        before = move.line_ids
        with self.env.cr.savepoint():
            move.with_context(force_delete=True, skip_readonly_check=True, skip_account_move_synchronization=True).write({
                'line_ids': commands,
            })
            new_items = (move.line_ids - before).sorted('id')
            for counterpart, (clearing, _payment, _bank) in zip(new_items, amounts['allocations']):
                (counterpart | clearing).reconcile()
                if not counterpart.reconciled:
                    raise UserError(self.env._("The payment could not be reconciled for the specified amount."))
            move.set_moves_checked()
        return {'type': 'ir.actions.act_window_close', 'infos': {'bank_allocation_done': True}}
