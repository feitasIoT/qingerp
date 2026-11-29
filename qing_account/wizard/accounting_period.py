from odoo import api, fields, models
from odoo.addons.account.models.company import LOCK_DATE_FIELDS, MONTH_SELECTION
from odoo.exceptions import AccessError, UserError


PERIOD_SETTING_FIELDS = (
    'fiscalyear_last_day',
    'fiscalyear_last_month',
    *LOCK_DATE_FIELDS,
)


class AccountingPeriod(models.TransientModel):
    _name = 'qing.accounting.period'
    _description = 'Accounting Period Controls'

    def _check_company_scope(self):
        self.ensure_one()
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(self.env._('Only accounting managers can manage periods.'))
        self.check_access('write')
        if self.company_id != self.env.company:
            raise UserError(self.env._('Switch to the company selected in this period.'))

    def _draft_entries_domain(self):
        return [
            ('company_id', '=', self.company_id.id),
            ('state', '=', 'draft'),
            ('date', '<=', self.check_date),
        ]

    def _bank_lines_domain(self):
        return [
            ('company_id', '=', self.company_id.id),
            *self.company_id._get_unreconciled_statement_lines_domain(self.check_date),
        ]

    def _review_action(self, title, model, domain):
        self._check_company_scope()
        return {
            'name': title,
            'type': 'ir.actions.act_window',
            'res_model': model,
            'view_mode': 'list,form',
            'domain': domain,
        }

    @api.depends('company_id', 'check_date')
    def _compute_checklist(self):
        for period in self:
            if period.company_id != period.env.company or not period.check_date:
                period.draft_entry_count = period.unreconciled_bank_count = 0
                continue
            period.draft_entry_count = period.env['account.move'].search_count(period._draft_entries_domain())
            period.unreconciled_bank_count = period.env['account.bank.statement.line'].search_count(period._bank_lines_domain())

    check_date = fields.Date(string='Review Through', required=True, default=fields.Date.context_today)
    company_id = fields.Many2one('res.company', required=True, readonly=True, default=lambda self: self.env.company)
    company_version = fields.Datetime(readonly=True, default=lambda self: self.env.company.write_date)
    draft_entry_count = fields.Integer(string='Draft Journal Entries', compute='_compute_checklist')
    fiscalyear_last_day = fields.Integer(string='Fiscal Year End Day', required=True)
    fiscalyear_last_month = fields.Selection(MONTH_SELECTION, string='Fiscal Year End Month', required=True)
    fiscalyear_lock_date = fields.Date(string='Lock All Entries Through')
    hard_lock_date = fields.Date(string='Hard Lock Through')
    purchase_lock_date = fields.Date(string='Lock Purchases Through')
    sale_lock_date = fields.Date(string='Lock Sales Through')
    tax_lock_date = fields.Date(string='Lock Tax Entries Through')
    unreconciled_bank_count = fields.Integer(string='Unreconciled Bank Transactions', compute='_compute_checklist')

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        company = self.env.company
        for field in PERIOD_SETTING_FIELDS:
            if field in fields_list:
                values[field] = company[field]
        return values

    def action_save_period(self):
        self._check_company_scope()
        company = self.company_id.sudo()
        company.lock_for_update()
        company.invalidate_recordset([*PERIOD_SETTING_FIELDS, 'write_date'])
        if self.company_version != company.write_date:
            raise UserError(self.env._('Company settings changed. Reopen this wizard and review the latest values.'))

        vals = {field: self[field] for field in PERIOD_SETTING_FIELDS if self[field] != company[field]}
        if vals:
            company.write(vals)
        return {'type': 'ir.actions.act_window_close'}

    def action_review_draft_entries(self):
        return self._review_action(
            self.env._('Draft Journal Entries'), 'account.move', self._draft_entries_domain(),
        )

    def action_review_bank_lines(self):
        return self._review_action(
            self.env._('Unreconciled Bank Transactions'), 'account.bank.statement.line', self._bank_lines_domain(),
        )
