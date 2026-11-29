import io

from markupsafe import Markup
from openpyxl import Workbook
from openpyxl.styles import Font

from odoo import Command, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.binary import BinaryBytes


STATEMENT_TYPES = [
    ('balance', 'Management Balance Sheet'),
    ('profit', 'Management Profit and Loss'),
    ('ledger', 'General Ledger'),
    ('journal', 'Journal Report'),
    ('aged_receivable', 'Aged Receivables'),
    ('aged_payable', 'Aged Payables'),
    ('tax_by_tax', 'Tax Summary by Tax'),
    ('tax_by_tag', 'Tax Summary by Tag'),
]


TAX_STATEMENTS = ('tax_by_tax', 'tax_by_tag')
RANGE_STATEMENTS = ('profit', 'ledger', 'journal', *TAX_STATEMENTS)
AGING_TYPES = {'aged_receivable': 'asset_receivable', 'aged_payable': 'liability_payable'}


class ManagementStatement(models.TransientModel):
    _name = 'qing.management.statement'
    _description = 'Management Financial Statement'

    def _report_values(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(self.env._('Only accounting managers can generate financial statements.'))
        if self.company_id != self.env.company:
            raise UserError(self.env._('Switch to the company selected on this report.'))
        today = fields.Date.context_today(self)
        if self.date_to > today or (self.statement_type in RANGE_STATEMENTS and self.date_from > self.date_to):
            raise UserError(self.env._('Enter a valid report period ending on or before today.'))

        domain = [
            ('company_id', '=', self.company_id.id),
            ('parent_state', '=', 'posted'),
            ('account_id', '!=', False),
            ('date', '<=', self.date_to),
        ]
        Calculator = self.env['qing.account.type.statement']
        currency = self.company_id.currency_id
        headers = [self.env._('Account Code'), self.env._('Name'), self.env._('Amount')]
        period_label = str(self.date_to)
        source_line_ids = []
        if self.statement_type == 'balance':
            rows = Calculator._balance_sheet(domain, self.date_to, self.company_id)
        elif self.statement_type in AGING_TYPES:
            headers, rows = self._aging_values(currency)
        else:
            period_label = f'{self.date_from} / {self.date_to}'
            range_domain = domain + [('date', '>=', self.date_from)]
            if self.statement_type == 'profit':
                rows = Calculator._profit_and_loss(range_domain, currency)
            elif self.statement_type in TAX_STATEMENTS:
                headers, rows, source_line_ids = self._tax_values(range_domain, currency)
            else:
                headers, rows = self._ledger_values(domain, range_domain, currency)
        title = dict(self._fields['statement_type']._description_selection(self.env))[self.statement_type]
        return {
            'title': title, 'period': period_label, 'currency': currency,
            'company': self.company_id.display_name, 'rows': rows,
            'headers': headers, 'source_line_ids': source_line_ids,
        }

    def _aging_values(self, currency):
        partners = self.partner_ids
        if any(partner.company_id and partner.company_id != self.company_id for partner in partners):
            raise UserError(self.env._('Select counterparties from the current company.'))
        wizard = self.env['qing.partner.statement'].create({
            'account_type': AGING_TYPES[self.statement_type],
            'date_from': self.date_to, 'date_to': self.date_to,
            'partner_ids': [Command.set(partners.ids)],
        })
        headers = [self.env._('Counterparty'), self.env._('Original Currency'), *wizard._age_labels()[:6]]
        rows = [
            (group['partner'].display_name or self.env._('No Counterparty Set'), group['currency'].name,
             *[currency.round(balance) for balance in group['aging']])
            for group in wizard._statement_data()['groups']
            if any(not currency.is_zero(balance) for balance in group['aging'])
        ]
        return headers, sorted(rows, key=lambda row: (row[0], row[1]))

    def _ledger_values(self, domain, range_domain, currency):
        if self.journal_id:
            if self.journal_id.company_id != self.company_id:
                raise UserError(self.env._('Select a journal from the current company.'))
            journal_domain = [('journal_id', '=', self.journal_id.id)]
            domain += journal_domain
            range_domain += journal_domain
        ledger = self.env['qing.ledger.reports']
        headers = [
            self.env._('Account Code'), self.env._('Account Name'), self.env._('Date'), self.env._('Journal Entry'),
            self.env._('Journal'), self.env._('Counterparty'), self.env._('Label'), self.env._('Debit'), self.env._('Credit'),
        ]
        if self.statement_type == 'ledger':
            headers.append(self.env._('Running Balance'))
            return headers, ledger._general_ledger(domain, self.date_from, currency)
        return headers, ledger._journal_report(range_domain, currency)

    def _tax_values(self, domain, currency):
        by_tag = self.statement_type == 'tax_by_tag'
        if not by_tag and self.tax_id and self.tax_id.company_id != self.company_id:
            raise UserError(self.env._('Select a tax from the current company.'))
        if by_tag and self.tag_id and self.tag_id.applicability != 'taxes':
            raise UserError(self.env._('Select a tax tag.'))
        headers = [
            self.env._('Tax Tag') if by_tag else self.env._('Tax'),
            self.env._('Posted Tax Base'), self.env._('Posted Tax Amount'), self.env._('Journal Item Count'),
        ]
        rows, ids = self.env['qing.tax.summary']._summary(
            domain, currency, by_tag=by_tag, tax=self.tax_id, tag=self.tag_id,
        )
        return headers, rows, ids

    def _render_html(self, data):
        currency = data['currency']
        head = Markup('').join(Markup('<th scope="col">%s</th>') % label for label in data['headers'])
        rows = Markup('').join(
            Markup('<tr>%s</tr>') % Markup('').join(
                Markup('<td class="text-end">%s</td>') % f'{value:,.{currency.decimal_places}f}'
                if isinstance(value, float) else Markup('<td>%s</td>') % ('' if value is None else value)
                for value in row
            )
            for row in data['rows']
        )
        return Markup(
            '<h3>%s</h3><p>%s · %s · %s</p>'
            '<table class="table table-sm"><thead><tr>%s</tr></thead><tbody>%s</tbody></table>'
        ) % (data['title'], data['company'], data['period'], currency.name, head, rows)

    def _render_xlsx(self, data):
        book = Workbook()
        sheet = book.active
        sheet.append([data['title']])
        sheet.append([data['company'], data['period'], data['currency'].name])
        sheet.append(data['headers'])
        for row in data['rows']:
            sheet.append(row)
        for cell in sheet[3]:
            cell.font = Font(bold=True)
        for row in sheet:
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
        sheet.column_dimensions['A'].width = 23
        sheet.column_dimensions['B'].width = 46
        sheet.column_dimensions['C'].width = 19
        sheet.freeze_panes = 'A4'
        stream = io.BytesIO()
        book.save(stream)
        return BinaryBytes(stream.getvalue())

    company_id = fields.Many2one('res.company', required=True, readonly=True, default=lambda self: self.env.company)
    date_from = fields.Date(string='Start Date', required=True, default=lambda self: fields.Date.context_today(self).replace(day=1))
    date_to = fields.Date(string='End Date', required=True, default=fields.Date.context_today)
    journal_id = fields.Many2one('account.journal', string='Journal')
    partner_ids = fields.Many2many('res.partner', string='Counterparties')
    result = fields.Html(readonly=True)
    statement_type = fields.Selection(STATEMENT_TYPES, required=True, default='balance')
    tag_id = fields.Many2one('account.account.tag', string='Tax Tag')
    tax_id = fields.Many2one('account.tax', string='Tax')

    def action_generate(self):
        data = self._report_values()
        self.result = self._render_html(data)
        return {
            'name': data['title'], 'type': 'ir.actions.act_window', 'res_model': self._name,
            'res_id': self.id, 'view_mode': 'form', 'target': 'new',
        }

    def action_export_pdf(self):
        data = self._report_values()
        document = self.env['qing.financial.report.export'].create({
            'company_id': self.company_id.id, 'html': self._render_html(data),
        })
        return self.env.ref('qing_account_reports.action_financial_statement_pdf').report_action(document, config=False)

    def action_export_xlsx(self):
        data = self._report_values()
        filename = f'{self.statement_type}_{self.date_to}.xlsx'
        document = self.env['qing.financial.report.export'].create({
            'company_id': self.company_id.id, 'file': self._render_xlsx(data), 'filename': filename,
        })
        return {
            'type': 'ir.actions.act_url', 'target': 'download',
            'url': f'/web/content/{document._name}/{document.id}/file/{filename}?download=true',
        }

    def action_open_tax_items(self):
        if self.statement_type not in TAX_STATEMENTS:
            raise UserError(self.env._('Select a tax summary first.'))
        data = self._report_values()
        return {
            'name': self.env._('Tax Journal Items'), 'type': 'ir.actions.act_window',
            'res_model': 'account.move.line', 'view_mode': 'list,form',
            'domain': [('id', 'in', data['source_line_ids'])],
        }

    def write(self, values):
        if {'company_id', 'statement_type', 'date_from', 'date_to', 'journal_id', 'partner_ids', 'tag_id', 'tax_id'} & values.keys():
            values = dict(values, result=False)
        return super().write(values)
