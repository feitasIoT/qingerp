from psycopg2 import IntegrityError

from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger


@tagged('post_install', '-at_install')
class TestProfitClosing(AccountTestInvoicingCommon):
    chart_template = 'cn'
    country_code = 'CN'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        chart = cls.env['account.chart.template']
        cls.bank = chart.ref('l10n_cn_common_account_100201')
        cls.revenue = chart.ref('l10n_cn_account_5001')
        cls.expense = chart.ref('l10n_cn_account_5401')
        cls.profit = chart.ref('l10n_cn_account_3103')
        cls.journal = cls.company_data['default_journal_misc']
        cls.env['qing.financial.report.scheme']._bootstrap_company(cls.company)
        cls.manager = new_test_user(
            cls.env, login='closing_manager', groups='account.group_account_manager',
            company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)], lang='en_US',
        )
        cls.Closing = cls.env['qing.cn.profit.closing'].with_user(cls.manager)
        cls.report = cls.env['qing.financial.report'].with_user(cls.manager)

    def _entry(self, debit, credit, amount, day='2026-09-10', *, post=True):
        move = self.env['account.move'].create({
            'move_type': 'entry', 'company_id': self.company.id, 'date': day, 'journal_id': self.journal.id,
            'line_ids': [
                Command.create({'account_id': debit.id, 'debit': amount, 'name': 'Closing test debit'}),
                Command.create({'account_id': credit.id, 'credit': amount, 'name': 'Closing test credit'}),
            ],
        })
        if post:
            move.action_post()
        return move

    def _closing(self, day='2026-09-30'):
        return self.Closing.create({
            'closing_date': day, 'journal_id': self.journal.id, 'profit_account_id': self.profit.id,
        })

    def test_post_and_reverse_keep_statutory_reports(self):
        self._entry(self.bank, self.revenue, 125)
        self._entry(self.expense, self.bank, 81)
        before_profit = self.report.get_report('profit', '2026-09-30')
        before_balance = self.report.get_report('balance', '2026-09-30')
        closing = self._closing()
        closing.action_preview()
        self.assertIn(self.profit.display_name, closing.preview)
        self.assertEqual(sum(line['balance'] for line in closing.preview_lines), 0)
        self.assertFalse(closing.move_id)

        closing.action_post_closing()
        move = closing.move_id
        self.assertEqual(move.state, 'posted')
        self.assertEqual(move.date, fields.Date.to_date('2026-09-30'))
        self.assertEqual({line.account_id.id: line.balance for line in move.line_ids}, {
            self.revenue.id: 125, self.expense.id: -81, self.profit.id: -44,
        })
        self.assertEqual(closing.action_post_closing()['res_id'], move.id)
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError), self.cr.savepoint():
            self._closing()
        self.assertEqual(self.report.get_report('profit', '2026-09-30')['rows'], before_profit['rows'])
        self.assertEqual(self.report.get_report('balance', '2026-09-30')['rows'], before_balance['rows'])
        with self.assertRaises(UserError), self.cr.savepoint():
            move.button_draft()
        with self.assertRaises(UserError), self.cr.savepoint():
            move._reverse_moves()
        with self.assertRaises(UserError), self.cr.savepoint():
            move.line_ids[:1].write({'amount_currency': 11})
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env['account.move'].with_user(self.manager).create({'qing_cn_profit_closing_id': closing.id})
        closing.action_reverse_closing()
        reverse = closing.reversal_move_id
        self.assertEqual(reverse.reversed_entry_id, move)
        self.assertEqual(reverse.date, move.date)
        self.assertEqual(reverse.state, 'posted')
        self.assertEqual(sum((move + reverse).line_ids.mapped('balance')), 0)
        self.assertEqual(closing.action_reverse_closing()['res_id'], reverse.id)
        self.assertEqual(self.report.get_report('profit', '2026-09-30')['rows'], before_profit['rows'])
        retry = self._closing()
        retry.action_preview()
        self.assertEqual(retry.preview_lines, closing.preview_lines)

    def test_zero_profit_closes_without_an_equity_line(self):
        self._entry(self.bank, self.revenue, 90)
        self._entry(self.expense, self.bank, 90)
        before = self.report.get_report('profit', '2026-09-30')['rows']
        closing = self._closing()
        closing.action_preview()
        closing.action_post_closing()
        self.assertEqual(len(closing.move_id.line_ids), 2)
        self.assertNotIn(self.profit, closing.move_id.line_ids.account_id)
        self.assertEqual(self.report.get_report('profit', '2026-09-30')['rows'], before)

    def test_previous_calendar_year_is_outside_closing_scope(self):
        self._entry(self.bank, self.revenue, 60, '2025-12-20')
        self._entry(self.bank, self.revenue, 31, '2026-01-10')
        closing = self._closing('2026-01-31')
        closing.action_preview()
        self.assertEqual(closing.preview_lines[-1]['balance'], -31)

    def test_company_and_forced_currency_balances_are_closed(self):
        usd = self.env.ref('base.USD')
        usd.active = True
        self.revenue.currency_id = usd
        for balance, amount in [(-110, -80), (120, 60)]:
            self.env['account.move'].create({
                'move_type': 'entry', 'company_id': self.company.id, 'date': '2026-09-10',
                'journal_id': self.journal.id,
                'line_ids': [
                    Command.create({'account_id': self.revenue.id, 'currency_id': usd.id,
                                    'balance': balance, 'amount_currency': amount}),
                    Command.create({'account_id': self.bank.id, 'balance': -balance}),
                ],
            }).action_post()

        closing = self._closing()
        closing.action_preview()
        closing.action_post_closing()
        lines = closing.move_id.line_ids.filtered(lambda line: line.account_id == self.revenue)
        self.assertEqual({(line.balance, line.amount_currency) for line in lines}, {(0, 20), (-10, 0)})
        self.assertEqual(lines.currency_id, usd)
        closing.action_reverse_closing()
        reverse = closing.reversal_move_id.line_ids.filtered(lambda line: line.account_id == self.revenue)
        self.assertEqual(sum((lines + reverse).mapped('amount_currency')), 0)
        self.assertEqual(sum((lines + reverse).mapped('balance')), 0)

    def test_stale_preview_and_draft_entries(self):
        self._entry(self.bank, self.revenue, 90)
        closing = self._closing()
        closing.action_preview()
        draft = self._entry(self.expense, self.bank, 15, post=False)
        with self.assertRaisesRegex(UserError, 'Review the draft'), self.cr.savepoint():
            closing.action_post_closing()
        draft.action_post()
        with self.assertRaisesRegex(UserError, 'changed'), self.cr.savepoint():
            closing.action_post_closing()
        self.assertFalse(closing.move_id)
        closing.action_preview()
        closing.action_post_closing()
        self.assertEqual(closing.move_id.line_ids.filtered(lambda line: line.account_id == self.profit).balance, -75)

    def test_respects_fiscal_lock_and_chronological_reversal(self):
        self._entry(self.bank, self.revenue, 175)
        september = self._closing()
        september.action_preview()
        september.action_post_closing()
        self._entry(self.bank, self.revenue, 75, '2026-10-10')
        october = self._closing('2026-10-31')
        october.action_preview()
        self.assertEqual(october.preview_lines[-1]['balance'], -75)
        october.action_post_closing()
        with self.assertRaisesRegex(UserError, 'later earnings closings'), self.cr.savepoint():
            september.action_reverse_closing()
        october.action_reverse_closing()
        self.company.fiscalyear_lock_date = '2026-09-30'
        with self.assertRaisesRegex(UserError, 'closing date is locked'), self.cr.savepoint():
            september.action_reverse_closing()
        self.assertFalse(september.reversal_move_id)

    def test_manual_closing_and_unmapped_accounts(self):
        self._entry(self.bank, self.revenue, 120)
        self._entry(self.revenue, self.profit, 120, '2026-09-30')
        closing = self._closing()
        with self.assertRaisesRegex(UserError, 'no unclosed'), self.cr.savepoint():
            closing.action_preview()
        unmapped = self.env['account.account'].create({'code': 'PC9999', 'name': 'Unmapped earnings', 'account_type': 'income'})
        self._entry(self.bank, unmapped, 70)
        with self.assertRaisesRegex(UserError, 'unmapped earnings accounts'), self.cr.savepoint():
            closing.action_preview()

    def test_other_fiscal_country_and_non_manager(self):
        foreign = self.env['res.company'].create({
            'name': 'Foreign earnings test company', 'country_id': self.env.ref('base.us').id,
        })
        self.manager.company_ids += foreign
        with self.assertRaises(UserError), self.cr.savepoint():
            self.Closing.with_company(foreign).create({'closing_date': '2026-09-30'})
        reader = new_test_user(
            self.env, login='closing_reader', groups='account.group_account_invoice',
            company_id=self.company.id, company_ids=[Command.set(self.company.ids)],
        )
        closing = self._closing()
        with self.assertRaises(AccessError), self.cr.savepoint():
            closing.with_user(reader).action_preview()
