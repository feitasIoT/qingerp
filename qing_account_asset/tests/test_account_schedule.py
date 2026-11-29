from datetime import date

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged


@tagged('post_install', '-at_install')
class TestAccountSchedule(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.journal = cls.company_data['default_journal_misc']
        cls.expense = cls.company_data['default_account_expense']
        cls.income = cls.company_data['default_account_revenue']
        cls.fixed = cls._make_account('TESTFA', 'Machinery cost', 'asset_fixed')
        cls.accumulated = cls._make_account('TESTFAC', 'Machinery accumulated depreciation', 'asset_fixed')
        cls.prepayment = cls._make_account('TESTPRE', 'Prepaid services', 'asset_prepayments')
        cls.deferred = cls._make_account('TESTDEFR', 'Deferred service revenue', 'liability_current')
        cls.offset = cls._make_account('TESTFUND', 'Opening balances clearing', 'asset_current')

    @classmethod
    def _make_account(cls, code, name, account_type, **extra):
        return cls.env['account.account'].create({
            'name': name, 'code': code, 'account_type': account_type,
            'company_ids': [Command.set(cls.company.ids)], **extra,
        })

    def _origin(self, account, balance, currency=None, amount_currency=None):
        source = {
            'name': 'Scheduled purchase or revenue',
            'balance': balance,
            'account_id': account.id,
        }
        if currency:
            source.update({'currency_id': currency.id, 'amount_currency': amount_currency})
        move = self.env['account.move'].create({
            'journal_id': self.journal.id,
            'date': '2026-01-10',
            'line_ids': [
                Command.create(source),
                Command.create({'name': 'Source offset', 'account_id': self.offset.id, 'balance': -balance}),
            ],
        })
        move.action_post()
        return move.line_ids.filtered(lambda line: line.account_id == account)

    def _schedule(self, source, **values):
        return self.env['qing.account.schedule'].create({
            'name': 'Recognition <schedule>',
            'kind': 'asset',
            'source_line_id': source.id,
            'journal_id': self.journal.id,
            'recognition_account_id': self.expense.id,
            'contra_account_id': self.accumulated.id,
            'cost': abs(source.balance),
            'first_date': '2026-01-31',
            'periods': 3,
            **values,
        })

    def _generate(self, schedule):
        schedule.action_preview()
        schedule.action_schedule()
        self.assertEqual(schedule.state, 'scheduled')
        return schedule.move_ids.sorted('qing_schedule_period')

    def test_asset_month_end_schedule_keeps_salvage(self):
        origin = self._origin(self.fixed, 1000)
        schedule = self._schedule(origin, salvage_value=100)
        moves = self._generate(schedule)
        self.assertEqual(moves.mapped('date'), [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)])
        self.assertEqual(moves.mapped('auto_post'), ['at_date'] * 3)
        self.assertEqual(moves.line_ids.filtered(lambda item: item.account_id == self.expense).mapped('balance'), [300] * 3)
        self.assertEqual(moves.line_ids.filtered(lambda item: item.account_id == self.accumulated).mapped('balance'), [-300] * 3)
        self.assertEqual(origin.balance, 1000)
        moves[0]._post(soft=False)
        self.assertEqual(schedule.recognized_amount, 300)
        self.assertEqual(schedule.remaining_amount, 700)
        with self.assertRaises(UserError):
            schedule.action_cancel()
        self.assertFalse(schedule.action_schedule())
        self.assertEqual(schedule.move_ids, moves)

    def test_deferred_expense_and_revenue_have_balanced_recognition(self):
        expense_origin = self._origin(self.prepayment, 100)
        revenue_origin = self._origin(self.deferred, -100)
        expense_moves = self._generate(self._schedule(expense_origin, kind='expense', contra_account_id=False))
        revenue_moves = self._generate(self._schedule(
            revenue_origin, kind='revenue', recognition_account_id=self.income.id, contra_account_id=False,
        ))
        self.assertEqual(expense_moves.line_ids.filtered(
            lambda line: line.account_id == self.expense).mapped('balance'), [33.33, 33.34, 33.33])
        self.assertEqual(revenue_moves.line_ids.filtered(
            lambda line: line.account_id == self.income).mapped('balance'), [-33.33, -33.34, -33.33])
        self.assertAlmostEqual(sum(expense_moves.line_ids.filtered(
            lambda line: line.account_id == self.prepayment).mapped('balance')), -100)
        self.assertAlmostEqual(sum(revenue_moves.line_ids.filtered(
            lambda line: line.account_id == self.deferred).mapped('balance')), 100)

    def test_source_cost_reservation_and_cancel(self):
        origin = self._origin(self.fixed, 1000)
        first = self._schedule(origin, cost=550)
        second = self._schedule(origin, cost=500)
        moves = self._generate(first)
        with self.assertRaisesRegex(UserError, 'scheduled costs exceed'):
            second.action_preview()
        with self.assertRaisesRegex(UserError, 'Cancel the accounting schedule'):
            moves[:1].unlink()
        first.action_cancel()
        self.assertEqual(first.state, 'canceled')
        self.assertFalse(moves.exists())
        self.assertEqual(sum(self._generate(second).mapped('amount_total')), 500)

    def test_changed_preview_and_access_control(self):
        origin = self._origin(self.fixed, 1200)
        schedule = self._schedule(origin)
        schedule.action_preview()
        schedule.periods = 4
        with self.assertRaisesRegex(UserError, 'schedule changed'):
            schedule.action_schedule()
        self.assertFalse(schedule.move_ids)
        other = self.env['res.company'].create({'name': 'Schedule other company'})
        with self.assertRaises(AccessError):
            schedule.with_company(other).action_preview()
        billing = new_test_user(self.env, login='schedule_billing', groups='account.group_account_invoice')
        with self.assertRaises(AccessError):
            schedule.with_user(billing).action_preview()

    def test_fixed_account_currency_uses_source_rate(self):
        currency = self.env.ref('base.EUR' if self.company.currency_id.name != 'EUR' else 'base.USD')
        currency.active = True
        prepaid_foreign = self._make_account(
            'TESTPREC', 'Prepaid in foreign currency', 'asset_prepayments', currency_id=currency.id,
        )
        origin = self._origin(prepaid_foreign, 75, currency=currency, amount_currency=100)
        moves = self._generate(self._schedule(origin, kind='expense', contra_account_id=False))
        foreign = moves.line_ids.filtered(lambda item: item.account_id == prepaid_foreign)
        self.assertEqual(foreign.mapped('balance'), [-25] * 3)
        self.assertEqual(foreign.mapped('amount_currency'), [-33.33, -33.34, -33.33])
        self.assertEqual(foreign.currency_id, currency)

    def test_schedule_rejects_locked_period(self):
        origin = self._origin(self.fixed, 100)
        self.company.hard_lock_date = date(2026, 1, 31)
        schedule = self._schedule(origin)
        with self.assertRaisesRegex(UserError, 'locked in accounting'):
            schedule.action_preview()

    def test_posted_reversal_updates_recognized_balance(self):
        schedule = self._schedule(self._origin(self.fixed, 600))
        move = self._generate(schedule)[0]
        move._post(soft=False)
        self.assertEqual(schedule.recognized_amount, 200)
        reversal = move._reverse_moves()
        reversal._post(soft=False)
        self.assertEqual(schedule.recognized_amount, 0)
        self.assertEqual(schedule.remaining_amount, 600)
        self.assertTrue(schedule.has_posted_entries)
