from datetime import timedelta

from markupsafe import Markup

from odoo import api, Command, fields, models
from odoo.exceptions import AccessError, UserError


PROFIT_ACCOUNT_TYPES = ('income', 'income_other', 'expense', 'expense_depreciation', 'expense_direct_cost')
CLOSING_TOKEN = object()
CLOSING_CONTEXT = 'qing_cn_profit_closing_token'
RESULT_FIELDS = {'state', 'preview_lines', 'scheme_id', 'move_id', 'reversal_move_id'}


class ProfitClosing(models.Model):
    _name = 'qing.cn.profit.closing'
    _description = 'Chinese Earnings Closing'
    _check_company_auto = True
    _order = 'closing_date desc, id desc'
    _rec_name = 'closing_date'

    company_id = fields.Many2one('res.company', required=True, readonly=True, default=lambda self: self.env.company)
    closing_date = fields.Date(default=lambda self: fields.Date.start_of(fields.Date.context_today(self), 'month') - timedelta(days=1),
                               required=True, string='Month End')
    journal_id = fields.Many2one('account.journal', check_company=True, required=True, string='Closing Journal')
    profit_account_id = fields.Many2one('account.account', check_company=True, required=True, string='Current Year Profit Account')
    candidate_account_ids = fields.Many2many('account.account', compute='_compute_candidate_accounts')
    scheme_id = fields.Many2one('qing.financial.report.scheme', readonly=True, check_company=True, ondelete='restrict')
    move_id = fields.Many2one('account.move', readonly=True, copy=False, check_company=True, string='Closing Entry')
    reversal_move_id = fields.Many2one('account.move', readonly=True, copy=False, check_company=True, string='Reversal Entry')
    state = fields.Selection(
        [('draft', 'Draft'), ('posted', 'Posted'), ('reversed', 'Reversed')],
        default='draft', readonly=True, required=True, copy=False,
    )
    preview_lines = fields.Json(readonly=True, copy=False)
    preview = fields.Html(compute='_compute_preview')

    _active_period = models.UniqueIndex(
        "(company_id, closing_date) WHERE state != 'reversed'",
        'An active earnings closing already exists for this company and month.',
    )

    @api.model
    def default_get(self, field_names):
        values = super().default_get(field_names)
        company = self.env.company
        if company.qing_cn_fiscal_company and 'journal_id' in field_names and not values.get('journal_id'):
            journal = self.env['account.journal'].search([
                ('company_id', '=', company.id), ('type', '=', 'general'),
                ('currency_id', 'in', [False, company.currency_id.id]),
            ], order='sequence, id', limit=1)
            values['journal_id'] = journal.id
        if company.qing_cn_fiscal_company and 'profit_account_id' in field_names and not values.get('profit_account_id'):
            closing_date = fields.Date.to_date(values.get('closing_date'))
            if closing_date:
                accounts = self._profit_accounts(company, closing_date)
                current_year = accounts.filtered(lambda account: account.account_type == 'equity_unaffected')
                if len(current_year) == 1:
                    values['profit_account_id'] = current_year.id
                elif len(accounts) == 1:
                    values['profit_account_id'] = accounts.id
        return values

    def _profit_accounts(self, company, closing_date):
        scheme = self.env['qing.financial.report.scheme']._resolve(company, closing_date)
        return scheme.profit_mapping_id.closing_account_ids.filtered(
            lambda account: account.active and account.account_type in ('equity', 'equity_unaffected')
            and (not account.currency_id or account.currency_id == company.currency_id)
        )

    @api.depends('company_id', 'closing_date')
    def _compute_candidate_accounts(self):
        for closing in self:
            accounts = self.env['account.account']
            if closing.company_id == self.env.company and closing.company_id.qing_cn_fiscal_company and closing.closing_date:
                accounts = self._profit_accounts(closing.company_id, closing.closing_date)
            closing.candidate_account_ids = accounts

    @api.depends('preview_lines', 'company_id.currency_id')
    def _compute_preview(self):
        for closing in self:
            if not closing.preview_lines:
                closing.preview = False
                continue
            header = [self.env._('Account'), self.env._('Debit'), self.env._('Credit'),
                      self.env._('Currency'), self.env._('Amount in Currency')]
            headings = Markup('').join(Markup('<th>%s</th>') % value for value in header)
            rows = []
            currencies = self.env['res.currency']
            company_currency = closing.company_id.currency_id
            for line in closing.preview_lines:
                currency = currencies.browse(line['currency_id'])
                balance = line['balance']
                values = [
                    line['name'],
                    company_currency.format(max(balance, 0)),
                    company_currency.format(max(-balance, 0)),
                    currency.name,
                    currency.format(line['amount_currency']),
                ]
                rows.append(Markup('<tr>%s</tr>') % Markup('').join(Markup('<td>%s</td>') % value for value in values))
            closing.preview = Markup(
                '<table class="table table-sm"><thead><tr>%s</tr></thead><tbody>%s</tbody></table>'
            ) % (headings, Markup('').join(rows))

    @api.model
    def _check_company_permission(self, company):
        company.check_access('read')
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(self.env._('Only accounting managers can close Chinese earnings.'))
        if company != self.env.company or not company.qing_cn_fiscal_company:
            raise UserError(self.env._('Switch to the Chinese fiscal company selected for this earnings closing.'))

    def _check_scope(self):
        self.ensure_one()
        self.check_access('write')
        self._check_company_permission(self.company_id)

    @api.model_create_multi
    def create(self, vals_list):
        if any('default_' + name in self.env.context for name in RESULT_FIELDS):
            raise AccessError(self.env._('Closing results are managed by the preview and posting actions.'))
        prepared = []
        for values in vals_list:
            if RESULT_FIELDS & values.keys():
                raise AccessError(self.env._('Closing results are managed by the preview and posting actions.'))
            company = self.env['res.company'].browse(values.get('company_id') or self.env.context.get('default_company_id')) or self.env.company
            self._check_company_permission(company)
            prepared.append(dict(values, company_id=company.id))
        return super().create(prepared)

    def _lock_draft(self):
        self.check_access('write')
        for closing in self:
            closing._check_company_permission(closing.company_id)
        self.lock_for_update()
        self.invalidate_recordset(['state'])
        if any(closing.state != 'draft' for closing in self):
            raise UserError(self.env._('Posted or reversed earnings closings are kept for audit.'))

    def write(self, values):
        if (RESULT_FIELDS | {'company_id'}) & values.keys():
            raise AccessError(self.env._('Closing results and company are managed by the closing workflow.'))
        self._lock_draft()
        return super().write(dict(values, preview_lines=False, scheme_id=False))

    def unlink(self):
        self._lock_draft()
        return super().unlink()

    def _check_posting_date(self):
        if self.closing_date != fields.Date.end_of(self.closing_date, 'month') or self.closing_date > fields.Date.context_today(self):
            raise UserError(self.env._('Select a month end that has already been reached.'))
        violation = self.company_id._get_violated_lock_dates(self.closing_date, False, self.journal_id)
        if violation:
            raise UserError(self.env._(
                'The closing date is locked by %s.', self.company_id._format_lock_dates(violation)
            ))

    def _source_domain(self):
        return [
            ('company_id', '=', self.company_id.id),
            ('date', '>=', self.closing_date.replace(month=1, day=1)),
            ('date', '<=', self.closing_date),
            ('account_id.account_type', 'in', PROFIT_ACCOUNT_TYPES),
        ]

    def _prepare_lines(self):
        company = self.company_id
        currency = company.currency_id
        journal = self.journal_id
        if journal.company_id != company or journal.type != 'general' or not journal.active:
            raise UserError(self.env._('Select an active miscellaneous journal of the closing company.'))
        if journal.currency_id and journal.currency_id != currency:
            raise UserError(self.env._('The closing journal must use company currency.'))
        scheme = self.env['qing.financial.report.scheme']._resolve(company, self.closing_date)
        if not scheme:
            raise UserError(self.env._('Activate a Chinese reporting scheme valid on the closing date.'))
        if self.profit_account_id not in self._profit_accounts(company, self.closing_date):
            raise UserError(self.env._('Select an available equity closing account from the current report scheme.'))

        EntryLine = self.env['account.move.line']
        domain = self._source_domain()
        if EntryLine.search_count(domain + [('parent_state', '=', 'draft')], limit=1):
            raise UserError(self.env._('Review the draft income or expense entries through the closing date before continuing.'))
        account_amounts = EntryLine._read_group(
            domain + [('parent_state', '=', 'posted')],
            ['account_id', 'currency_id'], ['balance:sum', 'amount_currency:sum'],
        )
        by_account = {}
        for account, line_currency, balance, amount_currency in account_amounts:
            if account not in by_account:
                by_account[account] = [0.0, 0.0]
            totals = by_account[account]
            totals[0] += balance
            if account.currency_id and account.currency_id == line_currency:
                totals[1] += amount_currency

        closing_lines = []
        mapped_accounts = scheme.profit_mapping_id.line_ids.account_id
        accounts_to_review = []
        for account, (raw_balance, raw_amount) in sorted(by_account.items(), key=lambda pair: pair[0].id):
            balance = currency.round(-raw_balance)
            account_currency = account.currency_id or currency
            amount = account_currency.round(-raw_amount) if account_currency != currency else balance
            if currency.is_zero(balance) and account_currency.is_zero(amount):
                continue
            if account not in mapped_accounts or not account.active:
                accounts_to_review.append(account.display_name)
                continue
            if balance * amount < 0:
                closing_lines.append(self._preview_line(account, account_currency, 0.0, amount))
                amount = 0.0
            closing_lines.append(self._preview_line(account, account_currency, balance, amount))
        if accounts_to_review:
            raise UserError(self.env._(
                'Review the inactive or unmapped earnings accounts with a balance: %s', ', '.join(accounts_to_review)
            ))
        if not closing_lines:
            raise UserError(self.env._('There is no unclosed earnings balance through this date.'))
        net = currency.round(-sum(line['balance'] for line in closing_lines))
        if not currency.is_zero(net):
            closing_lines.append(self._preview_line(self.profit_account_id, currency, net, net))
        return scheme, closing_lines

    def _preview_line(self, account, currency, balance, amount_currency):
        return {'account_id': account.id, 'name': account.display_name, 'currency_id': currency.id,
                'balance': balance, 'amount_currency': amount_currency}

    def action_preview(self):
        self._check_scope()
        self._lock_draft()
        self._check_posting_date()
        scheme, lines = self._prepare_lines()
        super().write({'scheme_id': scheme.id, 'preview_lines': lines})
        return True

    def _lock_posting(self):
        self._check_scope()
        self.company_id._qing_cn_lock_profit_closing()
        self.lock_for_update()
        self.invalidate_recordset()

    def _check_later_closing(self):
        if self.search_count([
            ('company_id', '=', self.company_id.id),
            ('closing_date', '>', self.closing_date),
            ('closing_date', '<=', self.closing_date.replace(month=12, day=31)),
            ('state', '=', 'posted'),
        ], limit=1):
            raise UserError(self.env._('Reverse the later earnings closings in this year before changing this period.'))

    def action_post_closing(self):
        self._lock_posting()
        if self.state == 'posted':
            return self.move_id._qing_view_action('account.action_move_journal_line', 'account.view_move_form')
        if self.state != 'draft' or not self.preview_lines:
            raise UserError(self.env._('Preview the current earnings balances before posting.'))
        self._check_later_closing()
        self._check_posting_date()
        scheme, lines = self._prepare_lines()
        if scheme != self.scheme_id or lines != self.preview_lines:
            raise UserError(self.env._('The balances or report scheme changed. Refresh the preview before posting.'))
        reference = self.env._('Earnings Closing %s', fields.Date.to_string(self.closing_date))
        with self.env.cr.savepoint():
            move = self.env['account.move'].with_context(**{CLOSING_CONTEXT: CLOSING_TOKEN}).create({
                'move_type': 'entry', 'company_id': self.company_id.id, 'journal_id': self.journal_id.id,
                'date': self.closing_date, 'ref': reference, 'qing_cn_profit_closing_id': self.id,
                'line_ids': [Command.create({
                    'account_id': line['account_id'], 'currency_id': line['currency_id'],
                    'balance': line['balance'], 'amount_currency': line['amount_currency'], 'name': reference,
                }) for line in lines],
            })
            self._post_entry(move)
            super().write({'move_id': move.id, 'state': 'posted'})
        return move._qing_view_action('account.action_move_journal_line', 'account.view_move_form')

    def action_reverse_closing(self):
        self._lock_posting()
        if self.state == 'reversed':
            return self.reversal_move_id._qing_view_action('account.action_move_journal_line', 'account.view_move_form')
        if self.state != 'posted':
            raise UserError(self.env._('Post the earnings closing before reversing it.'))
        self._check_later_closing()
        self._check_posting_date()
        reference = self.env._('Reversal of %s', self.move_id.display_name)
        with self.env.cr.savepoint():
            reversal = self.move_id.with_context(**{CLOSING_CONTEXT: CLOSING_TOKEN})._reverse_moves([{
                'date': self.closing_date, 'ref': reference, 'qing_cn_profit_closing_id': self.id,
            }])
            self._post_entry(reversal)
            super().write({'reversal_move_id': reversal.id, 'state': 'reversed'})
        return reversal._qing_view_action('account.action_move_journal_line', 'account.view_move_form')

    def _post_entry(self, move):
        move.action_post()
        if move.state != 'posted' or move.date != self.closing_date:
            raise UserError(self.env._('Odoo could not post the entry on the selected month end.'))
