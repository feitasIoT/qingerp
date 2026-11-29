from datetime import date

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import AccessError, RedirectWarning, UserError
from odoo.tests import new_test_user, tagged


@tagged('post_install', '-at_install')
class TestAccountingPeriod(AccountTestInvoicingCommon):

    def _period(self, **values):
        return self.env['qing.accounting.period'].create(values)

    def test_accounting_manager_sets_fiscal_year_end_and_lock(self):
        company = self.env.company
        manager = new_test_user(
            self.env, login='period_manager', groups='account.group_account_manager',
            company_id=company.id, company_ids=[Command.set(company.ids)],
        )
        wizard = self.env['qing.accounting.period'].with_user(manager).create({
            'fiscalyear_last_month': '6',
            'fiscalyear_last_day': 30,
            'fiscalyear_lock_date': date(2025, 6, 30),
        })
        wizard.action_save_period()
        self.assertEqual(company.fiscalyear_last_month, '6')
        self.assertEqual(company.fiscalyear_last_day, 30)
        self.assertEqual(company.fiscalyear_lock_date, date(2025, 6, 30))

    def test_non_manager_and_another_company_cannot_change_locks(self):
        user = new_test_user(self.env, login='period_billing', groups='account.group_account_invoice')
        with self.assertRaises(AccessError):
            self.env['qing.accounting.period'].with_user(user).create({})
        other = self.env['res.company'].create({'name': 'Other Period Company'})
        with self.assertRaises(UserError):
            self._period(company_id=other.id).action_save_period()

    def test_checklist_and_native_hard_lock_validation(self):
        cutoff = date(2025, 3, 31)
        company = self.env.company
        move = self.env['account.move'].create({
            'date': cutoff,
            'journal_id': self.company_data['default_journal_misc'].id,
            'line_ids': [
                Command.create({'account_id': self.company_data['default_account_expense'].id, 'debit': 10}),
                Command.create({'account_id': self.company_data['default_account_revenue'].id, 'credit': 10}),
            ],
        })
        wizard = self._period(check_date=cutoff, hard_lock_date=cutoff)
        self.assertIn(move, self.env['account.move'].search(wizard.action_review_draft_entries()['domain']))
        self.assertGreaterEqual(wizard.draft_entry_count, 1)
        with self.assertRaises(RedirectWarning):
            wizard.action_save_period()

        move.action_post()
        self._period(hard_lock_date=cutoff).action_save_period()
        self.assertEqual(company.hard_lock_date, cutoff)
        with self.assertRaises(UserError):
            self._period(hard_lock_date=date(2025, 3, 30)).action_save_period()
