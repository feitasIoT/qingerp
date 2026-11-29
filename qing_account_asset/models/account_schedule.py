import hashlib
import json
from calendar import monthrange
from math import isfinite

from markupsafe import Markup

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import SQL

from .account_move import SCHEDULE_WRITE


SOURCE_TYPES = {
    'asset': {'asset_fixed', 'asset_non_current'},
    'expense': {'asset_prepayments', 'asset_current', 'asset_non_current'},
    'revenue': {'liability_current', 'liability_non_current'},
}
EXPENSE_TYPES = frozenset({'expense', 'expense_depreciation', 'expense_direct_cost'})
REVENUE_TYPES = frozenset({'income', 'income_other'})
MANAGED_FIELDS = frozenset({'company_id', 'move_ids', 'preview_html', 'preview_token', 'state'})
SCHEDULE_KINDS = [
    ('asset', 'Fixed Asset'),
    ('expense', 'Expense Deferral'),
    ('revenue', 'Revenue Deferral'),
]


class AccountSchedule(models.Model):
    _name = 'qing.account.schedule'
    _description = 'Asset and Deferral Schedule'
    _order = 'id desc'
    _check_company_auto = True

    @api.depends('move_ids.state', 'move_ids.line_ids.balance', 'move_ids.line_ids.account_id',
                 'move_ids.reversal_move_ids.state', 'move_ids.reversal_move_ids.line_ids.balance',
                 'kind', 'recognition_account_id', 'cost')
    def _compute_book_amounts(self):
        for schedule in self:
            moves = schedule.move_ids
            posted = moves.filtered(lambda entry: entry.state == 'posted')
            entries = posted | posted.reversal_move_ids.filtered(lambda entry: entry.state == 'posted')
            lines = entries.line_ids
            schedule.has_posted_entries = bool(posted)
            direction = -1 if schedule.kind == 'revenue' else 1
            recognized = direction * sum(lines.filtered(
                lambda line: line.account_id == schedule.recognition_account_id,
            ).mapped('balance'))
            schedule.recognized_amount = schedule.currency_id.round(recognized)
            schedule.remaining_amount = schedule.currency_id.round(schedule.cost - recognized)

    def _check_schedule_access(self):
        self.check_access('write')
        if not self.env.user.has_group('account.group_account_manager') or any(
            schedule.company_id != self.env.company for schedule in self
        ):
            raise AccessError(self.env._("An accounting manager in the current company must manage the schedule."))

    def _accounts_for_schedule(self):
        source = self.source_line_id.account_id
        if self.kind == 'asset':
            return self.recognition_account_id, self.contra_account_id
        if self.kind == 'expense':
            return self.recognition_account_id, source
        return source, self.recognition_account_id

    def _check_accounts_and_source(self):
        source = self.source_line_id
        source.check_access('read')
        if (source.company_id != self.company_id or source.parent_state != 'posted'
                or source.account_id.account_type not in SOURCE_TYPES[self.kind]
                or self.currency_id.compare_amounts(source.balance, 0) != (-1 if self.kind == 'revenue' else 1)):
            raise UserError(self.env._("Select a posted source journal item with the appropriate account and balance."))

        journal = self.journal_id
        if (not journal.active or journal.company_id != self.company_id or journal.type != 'general'
                or journal.currency_id and journal.currency_id != self.currency_id):
            raise UserError(self.env._("Select an active miscellaneous journal in the company currency."))

        expected_types = REVENUE_TYPES if self.kind == 'revenue' else EXPENSE_TYPES
        if self.recognition_account_id.account_type not in expected_types:
            raise UserError(self.env._("Select an appropriate expense or income recognition account."))
        if self.kind == 'asset' and (self.contra_account_id.account_type not in SOURCE_TYPES['asset']
                                     or self.contra_account_id == source.account_id):
            raise UserError(self.env._("Select a separate accumulated depreciation account."))
        debit, credit = self._accounts_for_schedule()
        if any(not account.active for account in debit | credit):
            raise UserError(self.env._("Use active accounts to generate the schedule."))
        currencies = (debit | credit).currency_id - self.currency_id
        if currencies and (currencies != source.currency_id or not source.amount_currency):
            raise UserError(self.env._("A fixed account currency must match the currency recorded on the source journal item."))

    def _schedule_amount(self):
        self._check_accounts_and_source()
        currency = self.currency_id
        if (not isfinite(self.cost) or not isfinite(self.salvage_value)
                or currency.compare_amounts(self.cost, 0) <= 0
                or self.salvage_value < 0 or self.kind != 'asset' and self.salvage_value
                or currency.compare_amounts(self.salvage_value, self.cost) >= 0):
            raise UserError(self.env._("Enter a positive cost and a salvage value smaller than the asset cost."))
        if self.periods <= 0:
            raise UserError(self.env._("Enter at least one monthly period."))
        if self.first_date < self.source_line_id.date:
            raise UserError(self.env._("The schedule cannot start before the source journal item's date."))

        source = self.source_line_id
        allocated, = self._read_group([
            ('source_line_id', '=', source.id), ('state', '=', 'scheduled'),
        ], aggregates=['cost:sum'])[0]
        if currency.compare_amounts(currency.round(self.cost) + (allocated or 0), abs(source.balance)) > 0:
            raise UserError(self.env._("The scheduled costs exceed the company-currency balance of the source journal item."))
        return currency.round(currency.round(self.cost) - currency.round(self.salvage_value))

    def _prepare_periods(self, amount):
        currency = self.currency_id
        first = self.first_date
        month_end = first.day == monthrange(first.year, first.month)[1]
        try:
            final_date = fields.Date.add(first, months=self.periods - 1)
        except (OverflowError, ValueError) as error:
            raise UserError(self.env._("The selected number of months exceeds the supported date range.")) from error
        if final_date < first:
            raise UserError(self.env._("The selected number of months exceeds the supported date range."))

        periods = []
        accrued = 0.0
        for index in range(self.periods):
            day = fields.Date.add(first, months=index)
            if month_end:
                day = day.replace(day=monthrange(day.year, day.month)[1])
            if self.company_id._get_violated_lock_dates(day, False, self.journal_id):
                raise UserError(self.env._("The period date %s is locked in accounting.", day))
            cumulative = currency.round(amount * (index + 1) / self.periods)
            installment = currency.round(cumulative - accrued)
            accrued = cumulative
            remaining = currency.round(self.cost - accrued)
            periods.append((index + 1, day, installment, remaining))
        return periods

    def _preview_fingerprint(self, periods):
        source = self.source_line_id
        data = [
            self.kind, self.name, self.journal_id.id, self.recognition_account_id.id, self.contra_account_id.id,
            self.cost, self.salvage_value, source.id, source.account_id.id, str(source.date), source.balance,
            source.currency_id.id, source.amount_currency, source.partner_id.id, self.currency_id.id,
            self.recognition_account_id.currency_id.id, self.contra_account_id.currency_id.id,
            [tuple(str(value) for value in period) for period in periods],
        ]
        return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()

    def _prepare_installment_line(self, account, balance, label, source_share):
        return {
            'account_id': account.id,
            'partner_id': self.source_line_id.partner_id.id,
            'name': label,
            'currency_id': (account.currency_id or self.currency_id).id,
            'balance': balance,
            'amount_currency': source_share if account.currency_id and account.currency_id != self.currency_id else balance,
        }

    def _prepare_installment_moves(self, periods):
        debit, credit = self._accounts_for_schedule()
        source = self.source_line_id
        foreign_currency = (debit | credit).currency_id - self.currency_id
        ratio = abs(source.amount_currency / source.balance) if foreign_currency else 0
        previous_foreign = cumulative = 0
        moves = []
        for index, date, amount, _remaining in periods:
            if not amount:
                continue
            cumulative += amount
            allocated_foreign = foreign_currency.round(cumulative * ratio) if foreign_currency else 0
            foreign_installment = foreign_currency.round(allocated_foreign - previous_foreign) if foreign_currency else 0
            previous_foreign = allocated_foreign
            label = self.env._("%(schedule)s (%(period)s/%(total)s)", schedule=self.name, period=index, total=self.periods)
            moves.append({
                'move_type': 'entry',
                'company_id': self.company_id.id,
                'journal_id': self.journal_id.id,
                'date': date,
                'ref': label,
                'auto_post': 'at_date',
                'qing_schedule_id': self.id,
                'qing_schedule_period': index,
                'line_ids': [
                    Command.create(self._prepare_installment_line(debit, amount, label, foreign_installment)),
                    Command.create(self._prepare_installment_line(credit, -amount, label, -foreign_installment)),
                ],
            })
        return moves

    company_id = fields.Many2one('res.company', required=True, readonly=True, default=lambda self: self.env.company)
    contra_account_id = fields.Many2one('account.account', check_company=True, string='Accumulated Depreciation Account')
    cost = fields.Monetary(required=True, string='Scheduled Cost')
    currency_id = fields.Many2one(related='company_id.currency_id')
    first_date = fields.Date(required=True, string='First Recognition Date', default=fields.Date.context_today)
    has_posted_entries = fields.Boolean(compute='_compute_book_amounts')
    journal_id = fields.Many2one('account.journal', required=True, check_company=True)
    kind = fields.Selection(SCHEDULE_KINDS, required=True, default='asset', string='Schedule Type')
    move_ids = fields.One2many('account.move', 'qing_schedule_id', string='Recognition Entries', readonly=True, copy=False)
    name = fields.Char(required=True)
    periods = fields.Integer(required=True, default=12, string='Monthly Periods')
    preview_html = fields.Html(readonly=True, copy=False)
    preview_token = fields.Char(readonly=True, copy=False)
    recognition_account_id = fields.Many2one('account.account', required=True, check_company=True)
    recognized_amount = fields.Monetary(compute='_compute_book_amounts')
    remaining_amount = fields.Monetary(compute='_compute_book_amounts')
    salvage_value = fields.Monetary()
    source_line_id = fields.Many2one(
        'account.move.line', string='Source Journal Item', required=True, check_company=True, ondelete='restrict',
    )
    state = fields.Selection([
        ('draft', 'Draft'), ('scheduled', 'Scheduled'), ('canceled', 'Canceled'),
    ], required=True, default='draft', readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if (MANAGED_FIELDS - {'company_id'}).intersection(vals) or vals.get('company_id', self.env.company.id) != self.env.company.id:
                raise UserError(self.env._("Create a draft schedule in the current company."))
        context = {key: value for key, value in self.env.context.items()
                   if not key.startswith('default_') or key[8:] not in MANAGED_FIELDS}
        return super(AccountSchedule, self.with_context(context)).create(vals_list)

    def write(self, vals):
        self._check_schedule_access()
        if MANAGED_FIELDS.intersection(vals) or any(schedule.state != 'draft' for schedule in self):
            raise UserError(self.env._("Only draft schedules can be edited."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_draft(self):
        self._check_schedule_access()
        if any(schedule.state != 'draft' for schedule in self):
            raise UserError(self.env._("Only draft schedules can be deleted."))

    @api.onchange('source_line_id')
    def _onchange_source_line_id(self):
        if self.source_line_id:
            self.cost = abs(self.source_line_id.balance)
            if not self.name:
                self.name = self.source_line_id.name or self.source_line_id.move_id.name
            if not self.first_date or self.first_date < self.source_line_id.date:
                self.first_date = self.source_line_id.date

    def action_preview(self):
        self.ensure_one()
        self._check_schedule_access()
        if self.state != 'draft':
            raise UserError(self.env._("Only draft schedules can be previewed."))
        periods = self._prepare_periods(self._schedule_amount())
        rows = Markup('').join(
            Markup('<tr><td>{}</td><td>{}</td><td>{}</td></tr>').format(
                day, self.currency_id.format(amount), self.currency_id.format(remaining),
            ) for _period, day, amount, remaining in periods
        )
        preview = Markup(
            '<table class="table table-sm"><thead><tr><th>{}</th><th>{}</th><th>{}</th></tr></thead><tbody>{}</tbody></table>'
        ).format(self.env._("Accounting Date"), self.env._("Recognition"), self.env._("Remaining Balance"), rows)
        super().write({'preview_token': self._preview_fingerprint(periods), 'preview_html': preview})
        return False

    def action_schedule(self):
        self.ensure_one()
        self._check_schedule_access()
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset()
        if self.state == 'scheduled':
            return False
        if self.state != 'draft' or not self.preview_token:
            raise UserError(self.env._("Preview a draft schedule before generating its entries."))
        source = self.source_line_id
        source.check_access('read')
        source.lock_for_update(allow_referencing=True)
        # Write the source row so a concurrent share of the same balance cannot use a stale snapshot.
        self.env.cr.execute(SQL("UPDATE account_move_line SET write_date = write_date WHERE id = %s", source.id))
        self.env.invalidate_all()
        periods = self._prepare_periods(self._schedule_amount())
        if self.preview_token != self._preview_fingerprint(periods):
            raise UserError(self.env._("The schedule changed. Preview it again before generating entries."))
        moves = self._prepare_installment_moves(periods)
        with self.env.cr.savepoint():
            self.env['account.move'].with_context(qing_schedule_write=SCHEDULE_WRITE).create(moves)
            super().write({'state': 'scheduled'})
        return False

    def action_cancel(self):
        self.ensure_one()
        self._check_schedule_access()
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset()
        if self.state != 'scheduled':
            raise UserError(self.env._("Select a scheduled asset or deferral."))
        moves = self.move_ids
        moves.lock_for_update(allow_referencing=True)
        moves.invalidate_recordset()
        if moves.filtered(lambda move: move.state == 'posted'):
            raise UserError(self.env._("A schedule with posted entries cannot be canceled."))
        moves.with_context(qing_schedule_write=SCHEDULE_WRITE).unlink()
        super().write({'state': 'canceled'})
        return False
