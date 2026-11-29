from datetime import date
from itertools import count

from freezegun import freeze_time
from psycopg2 import IntegrityError

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger


@tagged('post_install', '-at_install')
class TestForeignCurrencyRevaluation(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.currency = cls.company.currency_id
        usd = cls.env.ref('base.USD')
        cls.foreign = usd if usd != cls.currency else cls.env.ref('base.GBP')
        cls.second_foreign = cls.env.ref('base.JPY')
        (cls.foreign | cls.second_foreign).active = True
        cls.receivable = cls.company_data['default_account_receivable']
        cls.payable = cls.company_data['default_account_payable']
        cls.income = cls.company_data['default_account_revenue']
        cls.expense = cls.company_data['default_account_expense']
        cls.journal = cls.company_data['default_journal_misc']
        cls.bank = cls.env['account.account'].create({
            'name': 'Foreign bank', 'code': 'FXV100', 'account_type': 'asset_cash',
        })
        cls.gain = cls.env['account.account'].create({
            'name': 'Unrealized gain', 'code': 'FXV400', 'account_type': 'income_other',
        })
        cls.loss = cls.env['account.account'].create({
            'name': 'Unrealized loss', 'code': 'FXV600', 'account_type': 'expense',
        })
        cls.rate = cls.env['res.currency.rate'].create({
            'currency_id': cls.foreign.id, 'company_id': cls.company.root_id.id,
            'name': '2026-08-28', 'rate': 1.0,
        })
        cls.manager = new_test_user(
            cls.env, login='revaluation_manager', groups='account.group_account_manager',
            company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)], lang='en_US',
        )
        cls.Revaluation = cls.env['qing.fx.revaluation'].with_user(cls.manager)
        cls.label_sequence = count()

    def _post_line(self, account, balance, amount_currency, counterpart, day='2026-08-10', currency=None):
        label = f'FX revaluation test {next(self.label_sequence)}'
        move = self.env['account.move'].create({
            'company_id': self.company.id, 'move_type': 'entry', 'date': day,
            'journal_id': self.journal.id, 'ref': label,
            'line_ids': [
                Command.create({
                    'name': label, 'account_id': account.id, 'partner_id': self.partner_a.id,
                    'currency_id': (currency or self.foreign).id, 'balance': balance,
                    'amount_currency': amount_currency,
                }),
                Command.create({
                    'name': label, 'account_id': counterpart.id, 'currency_id': self.currency.id,
                    'balance': -balance,
                }),
            ],
        })
        move.action_post()
        return move.line_ids.filtered(lambda line: line.account_id == account)

    def _create_revaluation(self, day='2026-08-31', accounts=None):
        accounts = accounts if accounts is not None else self.receivable | self.payable | self.bank
        return self.Revaluation.create({
            'date': day, 'journal_id': self.journal.id, 'gain_account_id': self.gain.id,
            'loss_account_id': self.loss.id, 'account_ids': [Command.set(accounts.ids)],
        })

    def test_historical_residuals_posting_and_reversal(self):
        receivable = self._post_line(self.receivable, 80, 100, self.income)
        payment_before = self._post_line(self.receivable, -32, -40, self.bank, '2026-08-19')
        (receivable | payment_before).reconcile()
        payment_after = self._post_line(self.receivable, -48, -60, self.bank, '2026-09-05')
        (receivable | payment_after).reconcile()
        payable = self._post_line(self.payable, -64, -80, self.expense)
        payment = self._post_line(self.payable, 64, 80, self.bank, '2026-09-05')
        (payable | payment).reconcile()
        self._post_line(self.bank, 60, 75, self.income)
        self.assertTrue(receivable.reconciled)
        self.assertTrue(payable.reconciled)

        run = self._create_revaluation()
        run.action_preview()
        self.assertEqual({line['account_id']: (line['book'], line['foreign'], line['adjustment'])
                          for line in run.preview_lines},
                         {self.receivable.id: (48, 60, 12), self.payable.id: (-64, -80, -16),
                          self.bank.id: (60, 75, 15)})
        self.assertTrue(all(line['rate_date'] == '2026-08-28' for line in run.preview_lines))
        self.assertFalse(run.adjustment_move_id)
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError), self.cr.savepoint():
            self._create_revaluation()

        action = run.action_post_revaluation()
        move = run.adjustment_move_id
        reverse = run.reversal_move_id
        self.assertEqual(action['res_id'], move.id)
        self.assertEqual(move.date, date(2026, 8, 31))
        self.assertEqual(reverse.date, date(2026, 9, 1))
        self.assertEqual((move + reverse).mapped('state'), ['posted', 'posted'])
        self.assertEqual(reverse.reversed_entry_id, move)
        self.assertEqual({line.account_id.id: line.balance for line in move.line_ids}, {
            self.receivable.id: 12, self.payable.id: -16, self.bank.id: 15, self.gain.id: -27, self.loss.id: 16,
        })
        self.assertEqual(move.line_ids.filtered(lambda line: line.currency_id == self.foreign).mapped('amount_currency'),
                         [0, 0, 0])
        self.assertEqual(run.action_post_revaluation()['res_id'], move.id)
        self.assertEqual(self.env['account.move'].search_count([('qing_fx_revaluation_id', '=', run.id)]), 2)
        with self.assertRaises(UserError), self.cr.savepoint():
            move.button_draft()
        with self.assertRaises(UserError), self.cr.savepoint():
            move._reverse_moves()
        with self.assertRaises(UserError), self.cr.savepoint():
            (move.line_ids | reverse.line_ids).filtered(lambda line: line.account_id == self.receivable).reconcile()
        self.assertTrue(receivable.reconciled)
        self.assertTrue(payable.reconciled)

    def test_reconciliation_in_different_currency_uses_matching_side_amount(self):
        item = self._post_line(self.receivable, 80, 100, self.income)
        payment = self._post_line(self.receivable, -32, -3500, self.bank, currency=self.second_foreign)
        self.env['account.partial.reconcile'].create({
            'debit_move_id': item.id, 'credit_move_id': payment.id, 'amount': 32,
            'debit_amount_currency': 40, 'credit_amount_currency': 3500,
        })
        run = self._create_revaluation(accounts=self.receivable)
        run.action_preview()
        [line] = run.preview_lines
        self.assertEqual(line['currency_id'], self.foreign.id)
        self.assertEqual((line['book'], line['foreign'], line['adjustment']), (48, 60, 12))

    def test_stale_preview_and_missing_historical_rate(self):
        self._post_line(self.bank, 80, 100, self.income)
        run = self._create_revaluation()
        run.action_preview()
        self.rate.rate = 1.25
        with self.assertRaisesRegex(UserError, 'Balances or exchange rates changed'), self.cr.savepoint():
            run.action_post_revaluation()
        self.rate.name = '2026-09-04'
        with self.assertRaisesRegex(UserError, 'Historical exchange rates are missing'), self.cr.savepoint():
            run.action_preview()
        self.assertFalse(run.adjustment_move_id)

    def test_scheduled_reversal_posts_only_when_due(self):
        self._post_line(self.bank, 80, 100, self.income)
        run = self._create_revaluation()
        with freeze_time('2026-08-31 12:00:00'):
            run.action_preview()
            run.action_post_revaluation()
            reversal = run.reversal_move_id
            self.assertEqual(reversal.date, date(2026, 9, 1))
            self.assertEqual(reversal.auto_post, 'at_date')
            self.assertEqual(reversal.state, 'draft')
            with self.assertRaisesRegex(UserError, 'next period date'), self.cr.savepoint():
                reversal._post(soft=False)
        with freeze_time('2026-09-01 12:00:00'):
            reversal.with_user(self.manager)._post()
            self.assertEqual(reversal.state, 'posted')
            self.assertEqual(reversal.date, date(2026, 9, 1))

    def test_fiscal_lock_and_unapproved_inputs(self):
        self._post_line(self.bank, 80, 100, self.income)
        run = self._create_revaluation()
        run.action_preview()
        self.company.fiscalyear_lock_date = '2026-08-31'
        with self.assertRaisesRegex(UserError, 'accounting date .* is locked'), self.cr.savepoint():
            run.action_post_revaluation()
        with self.assertRaises(AccessError), self.cr.savepoint():
            run.write({'state': 'posted'})
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env['account.move'].with_user(self.manager).create({'qing_fx_revaluation_id': run.id})
        self.assertFalse(run.adjustment_move_id)

    def test_closed_company_scope_and_accountant_permissions(self):
        foreign = self.env['res.company'].create({'name': 'FX other company', 'currency_id': self.currency.id})
        self.manager.company_ids += foreign
        run = self._create_revaluation()
        with self.assertRaises(UserError), self.cr.savepoint():
            run.with_company(foreign).action_preview()
        viewer = new_test_user(
            self.env, login='revaluation_viewer', groups='account.group_account_invoice',
            company_id=self.company.id, company_ids=[Command.set(self.company.ids)],
        )
        with self.assertRaises(AccessError), self.cr.savepoint():
            run.with_user(viewer).action_preview()
