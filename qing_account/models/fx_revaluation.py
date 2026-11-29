from datetime import timedelta

from markupsafe import Markup

from odoo import api, Command, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import SQL


FX_CONTEXT = 'qing_fx_revaluation_token'
FX_TOKEN = object()
RESULT_FIELDS = {'state', 'preview_lines', 'adjustment_move_id', 'reversal_move_id'}
MONETARY_ACCOUNT_TYPES = (
    'asset_cash', 'asset_receivable', 'asset_current', 'asset_non_current',
    'liability_payable', 'liability_credit_card', 'liability_current', 'liability_non_current',
)
DEFAULT_ACCOUNT_TYPES = ('asset_cash', 'asset_receivable', 'liability_payable', 'liability_credit_card')


class ForeignCurrencyRevaluation(models.Model):
    _name = 'qing.fx.revaluation'
    _description = 'Unrealized Foreign Currency Revaluation'
    _check_company_auto = True
    _order = 'date desc, id desc'
    _rec_name = 'date'

    company_id = fields.Many2one('res.company', required=True, readonly=True, default=lambda self: self.env.company)
    date = fields.Date(
        required=True, string='Revaluation Date',
        default=lambda self: fields.Date.start_of(fields.Date.context_today(self), 'month') - timedelta(days=1),
    )
    reversal_date = fields.Date(compute='_compute_reversal_date', store=True)
    journal_id = fields.Many2one('account.journal', required=True, check_company=True, string='Adjustment Journal')
    account_ids = fields.Many2many('account.account', string='Monetary Accounts', check_company=True, required=True)
    eligible_account_ids = fields.Many2many('account.account', compute='_compute_eligible_accounts')
    gain_account_id = fields.Many2one('account.account', required=True, check_company=True, string='Unrealized Gain Account')
    loss_account_id = fields.Many2one('account.account', required=True, check_company=True, string='Unrealized Loss Account')
    state = fields.Selection([('draft', 'Draft'), ('posted', 'Posted')], default='draft', required=True,
                             readonly=True, copy=False)
    preview_lines = fields.Json(readonly=True, copy=False)
    preview = fields.Html(compute='_compute_preview')
    adjustment_move_id = fields.Many2one('account.move', string='Adjustment Entry', readonly=True, copy=False,
                                         check_company=True, ondelete='restrict')
    reversal_move_id = fields.Many2one('account.move', string='Next Period Reversal', readonly=True, copy=False,
                                       check_company=True, ondelete='restrict')
    reversal_state = fields.Selection(related='reversal_move_id.state')

    _period_identity = models.Constraint(
        'UNIQUE(company_id, date)', 'A foreign currency revaluation already exists for this company and date.',
    )

    @api.model
    def default_get(self, field_names):
        values = super().default_get(field_names)
        company = self.env.company
        defaults = {
            'journal_id': company.currency_exchange_journal_id.id,
            'gain_account_id': company.income_currency_exchange_account_id.id,
            'loss_account_id': company.expense_currency_exchange_account_id.id,
        }
        for key, value in defaults.items():
            if key in field_names and not values.get(key):
                values[key] = value
        if 'account_ids' in field_names and not values.get('account_ids'):
            values['account_ids'] = [Command.set(self._eligible_accounts(company, DEFAULT_ACCOUNT_TYPES).ids)]
        return values

    @api.model
    def _eligible_accounts(self, company, account_types=MONETARY_ACCOUNT_TYPES):
        return self.env['account.account'].search([
            ('company_ids', 'in', company.parent_ids.ids),
            ('account_type', 'in', list(account_types)),
        ])

    @api.depends('company_id')
    @api.depends_context('company')
    def _compute_eligible_accounts(self):
        for run in self:
            run.eligible_account_ids = run._eligible_accounts(run.company_id) if run.company_id == self.env.company else False

    @api.depends('date')
    def _compute_reversal_date(self):
        for run in self:
            run.reversal_date = run.date + timedelta(days=1) if run.date else False

    @api.depends('preview_lines', 'company_id.currency_id')
    def _compute_preview(self):
        for run in self:
            if not run.preview_lines:
                run.preview = False
                continue
            currency = run.company_id.currency_id
            headers = [self.env._('Account'), self.env._('Counterparty'), self.env._('Foreign Balance'),
                       self.env._('Book Value'), self.env._('Rate Date'), self.env._('Revalued Balance'),
                       self.env._('Adjustment')]
            headings = Markup('').join(Markup('<th>%s</th>') % label for label in headers)
            rows = []
            for line in run.preview_lines:
                foreign_currency = self.env['res.currency'].browse(line['currency_id'])
                values = [
                    line['account_name'], line['partner_name'], foreign_currency.format(line['foreign']),
                    currency.format(line['book']), line['rate_date'] or '',
                    currency.format(line['revalued']), currency.format(line['adjustment']),
                ]
                rows.append(
                    Markup('<tr>%s</tr>') % Markup('').join(Markup('<td>%s</td>') % value for value in values)
                )
            run.preview = Markup(
                '<table class="table table-sm"><thead><tr>%s</tr></thead><tbody>%s</tbody></table>'
            ) % (headings, Markup('').join(rows))

    @api.model
    def _check_company_permission(self, company):
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(self.env._('Only accounting managers can revalue foreign currency balances.'))
        company.check_access('read')
        if company != self.env.company:
            raise UserError(self.env._('Switch to the company selected for this revaluation.'))

    def _check_scope(self):
        self.ensure_one()
        self.check_access('write')
        self._check_company_permission(self.company_id)
        self.lock_for_update()
        self.invalidate_recordset()

    @api.model_create_multi
    def create(self, values_list):
        if any('default_' + key in self.env.context for key in RESULT_FIELDS):
            raise AccessError(self.env._('Revaluation results are generated by the preview and posting actions.'))
        prepared = []
        for values in values_list:
            if RESULT_FIELDS & values.keys():
                raise AccessError(self.env._('Revaluation results are generated by the preview and posting actions.'))
            company_id = values.get('company_id') or self.env.context.get('default_company_id') or self.env.company.id
            self._check_company_permission(self.env['res.company'].browse(company_id))
            prepared.append(dict(values, company_id=company_id))
        return super().create(prepared)

    def write(self, values):
        if (RESULT_FIELDS | {'company_id'}) & values.keys():
            raise AccessError(self.env._('The revaluation workflow sets the company and results.'))
        for run in self:
            run._check_scope()
            if run.state != 'draft':
                raise UserError(self.env._('Posted revaluations are kept for audit.'))
        return super().write(dict(values, preview_lines=False))

    def unlink(self):
        for run in self:
            run._check_scope()
            if run.state != 'draft':
                raise UserError(self.env._('Posted revaluations are kept for audit.'))
        return super().unlink()

    def _check_posting_date(self, day):
        violations = self.company_id._get_violated_lock_dates(day, False, self.journal_id)
        if violations:
            raise UserError(self.env._(
                'The accounting date %(date)s is locked by %(locks)s.',
                date=day, locks=self.company_id._format_lock_dates(violations),
            ))

    def _validate_settings(self):
        company = self.company_id
        if self.date > fields.Date.context_today(self):
            raise UserError(self.env._('Select a revaluation date on or before today.'))
        journal = self.journal_id
        if (journal.company_id != company or not journal.active or journal.type != 'general'
                or (journal.currency_id and journal.currency_id != company.currency_id)):
            raise UserError(self.env._('Select an active miscellaneous journal in the company currency.'))
        if not self.account_ids or self.account_ids - self.eligible_account_ids:
            raise UserError(self.env._('Select active monetary accounts of the current company.'))
        accounts = self.gain_account_id | self.loss_account_id
        if (
            self.gain_account_id.internal_group != 'income'
            or self.loss_account_id.internal_group != 'expense'
            or any(not account.active or (account.currency_id and account.currency_id != company.currency_id)
                   for account in accounts)
        ):
            raise UserError(self.env._('Select active income and expense accounts in the company currency.'))

    def _historical_exposures(self):
        """Aggregate authorized journal items and each side of their dated matches."""
        company = self.company_id
        MoveLine = self.env['account.move.line']
        source = MoveLine._search([
            ('company_id', '=', company.id), ('account_id', 'in', self.account_ids.ids),
            ('parent_state', '=', 'posted'), ('date', '<=', self.date),
            ('currency_id', '!=', company.currency_id.id), ('currency_id', '!=', False),
        ])
        Partial = self.env['account.partial.reconcile']
        Partial.check_access('read')
        Partial.flush_model([
            'debit_move_id', 'credit_move_id', 'amount', 'debit_amount_currency',
            'credit_amount_currency', 'max_date', 'company_id',
        ])
        table = source.table
        return self.env.execute_query(SQL("""
            WITH source AS (%(source)s),
                 partial_delta AS (
                    SELECT line_id, SUM(balance) AS balance, SUM(foreign_amount) AS foreign_amount
                      FROM (
                        SELECT source.id AS line_id, -p.amount AS balance, -p.debit_amount_currency AS foreign_amount
                          FROM source JOIN account_partial_reconcile p ON p.debit_move_id = source.id
                         WHERE p.max_date <= %(cutoff)s
                        UNION ALL
                        SELECT source.id, p.amount, p.credit_amount_currency
                          FROM source JOIN account_partial_reconcile p ON p.credit_move_id = source.id
                         WHERE p.max_date <= %(cutoff)s
                      ) as matched
                     GROUP BY line_id
                 )
            SELECT source.account_id, source.partner_id, source.currency_id,
                   SUM(source.balance + COALESCE(partial_delta.balance, 0)),
                   SUM(source.amount_currency + COALESCE(partial_delta.foreign_amount, 0))
              FROM source LEFT JOIN partial_delta ON partial_delta.line_id = source.id
             GROUP BY source.account_id, source.partner_id, source.currency_id
             ORDER BY source.account_id, source.partner_id, source.currency_id
        """, source=source.select(table.id, table.account_id, table.partner_id, table.currency_id, table.balance,
                                   table.amount_currency),
            cutoff=self.date))

    def _calculate_preview(self):
        self._validate_settings()
        self._check_posting_date(self.date)
        self._check_posting_date(self.reversal_date)
        pending = self.search_count([
            ('company_id', '=', self.company_id.id), ('reversal_date', '<=', self.date),
            ('state', '=', 'posted'), ('reversal_move_id.state', '=', 'draft'),
        ], limit=1)
        if pending:
            raise UserError(self.env._('Post the earlier revaluation reversal that falls within this period first.'))

        currency = self.company_id.currency_id
        exposures = self._historical_exposures()
        Currency = self.env['res.currency']
        foreign_ids = {currency_id for _, _, currency_id, _, _ in exposures}
        foreign_currencies = Currency.browse(foreign_ids)
        partner_ids = {partner_id for _, partner_id, _, _, _ in exposures if partner_id}
        partner_names = dict(self.env['res.partner'].browse(partner_ids).mapped(
            lambda partner: (partner.id, partner.display_name)
        ))
        account_names = dict(self.account_ids.mapped(lambda account: (account.id, account.display_name)))
        rates = (foreign_currencies | currency)._get_rates(self.company_id, self.date)
        base_rate, base_rate_date = rates[currency.id]
        missing = set()
        rows = []
        for account_id, partner_id, currency_id, raw_book, raw_foreign in exposures:
            foreign_currency = Currency.browse(currency_id)
            book = currency.round(float(raw_book))
            foreign = foreign_currency.round(float(raw_foreign))
            if foreign_currency.is_zero(foreign) and currency.is_zero(book):
                continue
            rate_date = False
            revalued = 0.0
            if not foreign_currency.is_zero(foreign):
                rate, rate_date = rates[currency_id]
                if not rate_date or rate_date > self.date:
                    missing.add(foreign_currency.name)
                    continue
                if base_rate_date and base_rate_date > self.date:
                    missing.add(currency.name)
                    continue
                revalued = currency.round(foreign * base_rate / rate)
            rows.append({
                'account_id': account_id, 'account_name': account_names[account_id],
                'partner_id': partner_id or False, 'partner_name': partner_names.get(partner_id, ''),
                'currency_id': currency_id, 'rate_date': fields.Date.to_string(rate_date) or False,
                'book': book, 'foreign': foreign, 'revalued': revalued,
                'adjustment': currency.round(revalued - book),
            })
        if missing:
            raise UserError(self.env._('Historical exchange rates are missing on or before %(date)s for %(currencies)s.',
                                       date=self.date, currencies=', '.join(sorted(missing))))
        if not rows:
            raise UserError(self.env._('There are no foreign currency balances to revalue on the selected date.'))
        return rows

    def action_preview(self):
        self._check_scope()
        if self.state != 'draft':
            raise UserError(self.env._('This revaluation is already posted.'))
        super().write({'preview_lines': self._calculate_preview()})
        return True

    def _adjustment_lines(self, rows, label):
        currency = self.company_id.currency_id
        lines = []
        gain = loss = 0.0
        for row in rows:
            amount = row['adjustment']
            if currency.is_zero(amount):
                continue
            lines.append(Command.create({
                'name': label, 'account_id': row['account_id'], 'partner_id': row['partner_id'],
                'currency_id': row['currency_id'], 'amount_currency': 0.0, 'balance': amount,
            }))
            if amount > 0:
                gain -= amount
            else:
                loss -= amount
        for account, amount in ((self.gain_account_id, gain), (self.loss_account_id, loss)):
            if not currency.is_zero(amount):
                lines.append(Command.create({
                    'name': label, 'account_id': account.id, 'currency_id': currency.id,
                    'balance': currency.round(amount),
                }))
        return lines

    def action_post_revaluation(self):
        self._check_scope()
        if self.state == 'posted':
            return self.adjustment_move_id._qing_view_action('account.action_move_journal_line', 'account.view_move_form')
        if not self.preview_lines:
            raise UserError(self.env._('Preview the foreign currency balances before posting.'))
        rows = self._calculate_preview()
        if rows != self.preview_lines:
            raise UserError(self.env._('Balances or exchange rates changed. Refresh the preview before posting.'))
        label = self.env._('Unrealized Foreign Currency Revaluation %s', self.date)
        lines = self._adjustment_lines(rows, label)
        if not lines:
            raise UserError(self.env._('The selected balances do not require an adjustment.'))

        Move = self.env['account.move'].with_context(**{FX_CONTEXT: FX_TOKEN})
        with self.env.cr.savepoint():
            move = Move.create({
                'company_id': self.company_id.id, 'move_type': 'entry', 'date': self.date,
                'journal_id': self.journal_id.id, 'ref': label,
                'qing_fx_revaluation_id': self.id, 'line_ids': lines,
            })
            move.action_post()
            if move.state != 'posted' or move.date != self.date:
                raise UserError(self.env._('Odoo could not post the adjustment on the selected date.'))

            reversal_due = self.reversal_date <= fields.Date.context_today(self)
            reversal = move._reverse_moves([{
                'date': self.reversal_date, 'ref': self.env._('Reversal of %s', label),
                'qing_fx_revaluation_id': self.id, 'auto_post': 'no' if reversal_due else 'at_date',
            }])
            if reversal_due:
                reversal.action_post()
            if reversal.date != self.reversal_date or (reversal_due and reversal.state != 'posted'):
                raise UserError(self.env._('Odoo could not record the reversal on the next period date.'))
            super().write({'adjustment_move_id': move.id, 'reversal_move_id': reversal.id, 'state': 'posted'})
        return move._qing_view_action('account.action_move_journal_line', 'account.view_move_form')
