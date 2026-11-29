import io
from datetime import date

from openpyxl import load_workbook

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError
from odoo.tests import tagged


@tagged('post_install', '-at_install')
class TestManagementStatement(AccountTestInvoicingCommon):

    def _entry(self, accounting_date, balances, posted=True):
        move = self.env['account.move'].create({
            'date': accounting_date,
            'journal_id': self.company_data['default_journal_misc'].id,
            'line_ids': [
                Command.create({'account_id': account.id, 'balance': amount})
                for account, amount in balances
            ],
        })
        if posted:
            move.action_post()

    def test_non_calendar_fiscal_year_and_earnings_already_closed(self):
        company = self.env.company
        company.write({'fiscalyear_last_month': '6', 'fiscalyear_last_day': 30})
        bank = self.company_data['default_account_assets']
        income = self.company_data['default_account_revenue']
        expense = self.company_data['default_account_expense']
        equity = self.env['account.account'].create({
            'name': 'Appropriated Earnings', 'code': 'QE2699', 'account_type': 'equity',
            'company_ids': [Command.set(company.ids)],
        })
        self._entry('2025-06-15', [(bank, 100), (income, -100)])
        self._entry('2025-07-10', [(bank, 60), (income, -60)])
        self._entry('2025-08-10', [(bank, -20), (expense, 20)])
        self._entry('2025-08-12', [(bank, 40), (income, -40)], posted=False)
        self._entry('2025-10-01', [(bank, 1), (income, -1)])
        Wizard = self.env['qing.management.statement'].with_context(lang='en_US')
        balance = Wizard.create({'statement_type': 'balance', 'date_to': '2025-09-30'})
        data = balance._report_values()
        totals = {name: amount for code, name, amount in data['rows'] if not code}
        self.assertEqual(totals['Total Assets'], 140)
        self.assertEqual(totals['Prior Years’ Unclosed Earnings'], 100)
        self.assertEqual(totals['Current Fiscal Year Unclosed Earnings'], 40)
        self.assertEqual(totals['Balance Difference'], 0)

        self._entry('2025-06-30', [(income, 100), (equity, -100)])
        totals = {name: amount for code, name, amount in balance._report_values()['rows'] if not code}
        self.assertEqual(totals['Prior Years’ Unclosed Earnings'], 0)
        self.assertEqual(totals['Current Fiscal Year Unclosed Earnings'], 40)
        self.assertEqual(totals['Posted Equity'], 100)
        self.assertEqual(totals['Balance Difference'], 0)

        profit = Wizard.create({'statement_type': 'profit', 'date_from': '2025-07-01', 'date_to': '2025-09-30'})
        self.assertEqual(profit._report_values()['rows'][-1], ('', 'Net Profit or Loss', 40))
        self.assertEqual(profit.action_generate()['res_id'], profit.id)
        self.assertIn('Net Profit or Loss', profit.result)
        self.assertEqual(profit.action_export_pdf()['type'], 'ir.actions.report')
        self.assertEqual(profit.action_export_xlsx()['type'], 'ir.actions.act_url')
        export = self.env['qing.financial.report.export'].search([], order='id desc', limit=1)
        data = list(load_workbook(io.BytesIO(export.file.content), read_only=True).active.values)
        self.assertIn((None, 'Net Profit or Loss', 40), data)

    def test_invalid_period_and_company_scope(self):
        other = self.env['res.company'].create({'name': 'Out of Report Scope'})
        Wizard = self.env['qing.management.statement']
        with self.assertRaises(UserError):
            Wizard.create({'company_id': other.id}).action_generate()
        with self.assertRaises(UserError):
            Wizard.create({
                'statement_type': 'profit', 'date_from': date(2025, 12, 1), 'date_to': date(2025, 11, 1),
            }).action_generate()


    def test_journal_general_ledger_and_cutoff_aging(self):
        bank = self.company_data['default_account_assets']
        income = self.company_data['default_account_revenue']
        receivable = self.company_data['default_account_receivable']
        self._entry('2025-06-01', [(bank, 5), (income, -5)])
        self._entry('2025-07-01', [(bank, 10), (income, -10)])
        self._entry('2025-07-02', [(bank, 12), (income, -12)], posted=False)
        Wizard = self.env['qing.management.statement'].with_context(lang='en_US')
        period = {'date_from': '2025-07-01', 'date_to': '2025-07-31'}
        general = Wizard.create({**period, 'statement_type': 'ledger'})._report_values()['rows']
        account_rows = [row for row in general if row[0] == bank.code]
        self.assertEqual([row[-1] for row in account_rows], [5, 15, 15])
        self.assertEqual(account_rows[1][-3:-1], (10, 0))
        journal_rows = Wizard.create({**period, 'statement_type': 'journal'})._report_values()['rows']
        self.assertEqual(journal_rows[-1][-2:], (10, 10))

        move = self.env['account.move'].create({
            'date': '2025-07-20', 'journal_id': self.company_data['default_journal_misc'].id,
            'line_ids': [
                Command.create({'account_id': receivable.id, 'debit': 25,
                                'partner_id': self.partner_a.id, 'date_maturity': '2025-07-25'}),
                Command.create({'account_id': income.id, 'credit': 25}),
            ],
        })
        move.action_post()
        aged = Wizard.create({
            'statement_type': 'aged_receivable', 'date_to': '2025-07-31',
            'partner_ids': [Command.set(self.partner_a.ids)],
        })._report_values()
        self.assertEqual(aged['rows'], [(self.partner_a.display_name, self.env.company.currency_id.name, 0, 25, 0, 0, 0, 0)])
