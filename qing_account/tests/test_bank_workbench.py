from unittest.mock import patch

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import AccessError, UserError
from odoo.tests import Form, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestBankWorkbench(AccountTestInvoicingCommon):
    def _line(self, amount=-300, **values):
        return self.env['account.bank.statement.line'].create(dict({
            'journal_id': self.company_data['default_journal_bank'].id,
            'date': '2026-09-10', 'amount': amount, 'payment_ref': 'Workbench synthetic',
        }, **values))

    def _payment(self, amount=300, partner=None, date='2026-09-10', posted=True, **values):
        payment = self.env['account.payment'].create(dict({
            'partner_id': (partner or self.partner_a).id, 'partner_type': 'supplier',
            'payment_type': 'outbound', 'amount': amount, 'date': date,
            'journal_id': self.company_data['default_journal_bank'].id,
        }, **values))
        if posted:
            payment.action_post()
        return payment

    def test_candidates_filter_rank_and_confirm(self):
        line = self._line(partner_id=self.partner_a.id)
        other = self._payment(partner=self.partner_b)
        matching = self._payment(date='2026-09-09')
        self._payment(amount=400)
        self._payment(posted=False)
        self._payment(payment_type='inbound')
        result = line.qing_workbench_candidates()
        self.assertEqual([x['id'] for x in result['candidates']], [matching.id, other.id])
        self.assertIn('Same partner', result['candidates'][0]['reasons'])
        item = result['candidates'][0]
        line.qing_workbench_match(item['id'], item['token'])
        self.assertTrue(line.is_reconciled)
        self.assertFalse(any(x['id'] == line.id for x in line.qing_workbench_queue()['lines']))
        line.action_qing_undo_match()
        self.assertFalse(line.is_reconciled)

    def test_stale_payment_is_rejected(self):
        line = self._line()
        payment = self._payment()
        item = line.qing_workbench_candidates()['candidates'][0]
        payment.date = '2026-09-11'
        with self.assertRaises(UserError):
            line.qing_workbench_match(payment.id, item['token'])
        self.assertFalse(line.is_reconciled)

    def test_stale_line_is_rejected(self):
        line = self._line()
        payment = self._payment()
        item = line.qing_workbench_candidates()['candidates'][0]
        line.payment_ref = 'Updated label'
        with self.assertRaises(UserError):
            line.qing_workbench_match(payment.id, item['token'])

    def test_cleared_payment_disappears(self):
        first, second = self._line(), self._line()
        payment = self._payment()
        old = second.qing_workbench_candidates()['candidates'][0]
        item = first.qing_workbench_candidates()['candidates'][0]
        first.qing_workbench_match(payment.id, item['token'])
        self.assertFalse(second.qing_workbench_candidates()['candidates'])
        with self.assertRaises(UserError):
            second.qing_workbench_match(payment.id, old['token'])

    def test_search_and_dates(self):
        line = self._line()
        payment = self._payment()
        self.assertEqual(line.qing_workbench_candidates(query=payment.name)['candidates'][0]['id'], payment.id)
        self.assertFalse(line.qing_workbench_candidates(query='NO_MATCH_XYZ')['candidates'])
        data = line.qing_workbench_queue(date_from='2026-09-11')
        self.assertFalse(any(x['id'] == line.id for x in data['lines']))
        with self.assertRaises(UserError):
            line.qing_workbench_queue(date_from='2026-10-01', date_to='2026-09-01')

    def test_restricted_user(self):
        line = self._line()
        user = new_test_user(self.env, login='workbench_billing', groups='account.group_account_invoice')
        for method, args in [('qing_workbench_queue', []), ('qing_workbench_candidates', []),
                             ('qing_workbench_match', [1, 'invalid'])]:
            with self.assertRaises(AccessError):
                getattr(line.with_user(user), method)(*args)

    def test_cross_company_rejected(self):
        line = self._line()
        other = self.env['res.company'].create({'name': 'Workbench other'})
        with self.assertRaises(AccessError):
            line.with_company(other).qing_workbench_candidates()
        with self.assertRaises(AccessError):
            line.with_company(other).qing_workbench_queue(journal_id=line.journal_id.id)

    def test_foreign_currency_notice(self):
        foreign = self.env.ref('base.EUR')
        if foreign == self.env.company.currency_id:
            foreign = self.env.ref('base.USD')
        foreign.active = True
        line = self._line(foreign_currency_id=foreign.id, amount_currency=-200)
        self.assertIn('company currency', line.qing_workbench_candidates()['notice'])
        self.assertFalse(line.qing_workbench_candidates()['candidates'])

    def test_queue_pagination(self):
        lines = self.env['account.bank.statement.line'].create([{
            'journal_id': self.company_data['default_journal_bank'].id,
            'date': '2026-09-25', 'amount': -10, 'payment_ref': 'Page %s' % i,
        } for i in range(31)])
        first = lines.qing_workbench_queue(date_from='2026-09-25', date_to='2026-09-25')
        second = lines.qing_workbench_queue(date_from='2026-09-25', date_to='2026-09-25', offset=30)
        self.assertEqual(len(first['lines']), 30)
        self.assertTrue(first['more'])
        self.assertEqual(len(second['lines']), 1)
        self.assertFalse(second['more'])

    def test_manual_edit_delete_and_reset(self):
        line = self._line()
        move = line.move_id
        line.write({'amount': -400, 'payment_ref': 'Manual correction'})
        self.assertEqual(line.amount, -400)
        payment = self._payment(amount=400)
        item = line.qing_workbench_candidates()['candidates'][0]
        line.qing_workbench_match(payment.id, item['token'])
        self.assertTrue(line.qing_edit_locked)
        for values in [{'amount': -500}, {'payment_ref': 'Forbidden'}, {'partner_name': 'Other'},
                       {'qing_bank_reference': 'Changed'}, {'date': '2026-09-11'}]:
            with self.assertRaises(UserError):
                line.write(values)
        with self.assertRaises(UserError):
            line.unlink()
        line.action_qing_undo_match()
        self.assertFalse(line.qing_edit_locked)
        line.write({'payment_ref': 'After Reset'})
        line.unlink()
        self.assertFalse(line.exists())
        self.assertFalse(move.exists())
        self.assertTrue(payment.exists())

    def test_batch_edit_locked_is_atomic(self):
        first, second = self._line(), self._line()
        payment = self._payment()
        item = second.qing_workbench_candidates()['candidates'][0]
        second.qing_workbench_match(payment.id, item['token'])
        with self.assertRaises(UserError):
            (first | second).write({'payment_ref': 'Must not change'})
        self.assertEqual(first.payment_ref, 'Workbench synthetic')
        with self.assertRaises(UserError):
            (first | second).unlink()
        self.assertTrue(first.exists())

    def test_manager_manual_form(self):
        user = new_test_user(self.env, login='bank_manual_manager',
                             groups='account.group_account_manager',
                             company_id=self.env.company.id)
        model = self.env['account.bank.statement.line'].with_user(user)
        with Form(model, view='qing_account.view_bank_transactions_form') as form:
            form.journal_id = self.company_data['default_journal_bank']
            form.date = '2026-09-10'
            form.payment_ref = 'Manual form synthetic'
            form.amount = -100
        line = form.record
        line.write({'amount': -120})
        self.assertEqual(line.amount, -120)
        line.unlink()

    def test_zero_amount_cannot_be_saved(self):
        for amount in [0, 0.001]:
            with self.assertRaisesRegex(UserError, 'nonzero bank amount'), self.env.cr.savepoint():
                self._line(amount=amount)
        line = self._line()
        with self.assertRaisesRegex(UserError, 'nonzero bank amount'), self.env.cr.savepoint():
            line.write({'amount': 0})
        self.assertEqual(line.amount, -300)

    def test_legacy_zero_can_be_corrected_or_deleted(self):
        # Simulate records saved before the nonzero validation was introduced.
        model = self.env['account.bank.statement.line']
        checks = [check for check in model._constraint_methods
                  if check.__name__ != '_check_qing_nonzero_amount']
        with patch.object(type(model), '_constraint_methods', checks):
            line = self._line(amount=0)
            obsolete = self._line(amount=0)
        self.assertTrue(line.is_reconciled)  # Native zero-residual status is not a payment match.
        self.assertFalse(line.qing_edit_locked)
        self.assertFalse(line.qing_matched_payment_id)
        line.write({'amount': -300})
        self.assertFalse(line.is_reconciled)
        payment = self._payment()
        item = line.qing_workbench_candidates()['candidates'][0]
        line.qing_workbench_match(payment.id, item['token'])
        self.assertTrue(line.qing_edit_locked)
        line.action_qing_undo_match()
        self.assertFalse(line.qing_edit_locked)
        obsolete.unlink()
        self.assertFalse(obsolete.exists())

    def _allocation(self, line, allocations=(), fee=0):
        return self.env['qing.bank.allocation'].create({
            'line_id': line.id,
            'allocation_ids': [Command.create({
                'payment_id': payment.id, 'payment_amount': payment_amount, 'bank_amount': bank_amount,
            }) for payment, payment_amount, bank_amount in allocations],
            'fee_amount': fee,
            'fee_account_id': self.company_data['default_account_expense'].id if fee else False,
        })

    def _apply_allocation(self, wizard, remaining=0):
        wizard.action_preview()
        self.assertEqual(wizard.preview_remaining, remaining)
        wizard.action_allocate()
        self.assertEqual(abs(wizard.line_id.amount_residual), remaining)
        self.assertEqual(wizard.line_id.is_reconciled, not remaining)

    def test_allocation_splits_combines_and_undoes(self):
        bank = self._line(-182)
        first, second = self._payment(100), self._payment(100, partner=self.partner_b)
        first_item = first._qing_bank_open_clearing(bank)
        second_item = second._qing_bank_open_clearing(bank)
        self._apply_allocation(self._allocation(bank, [(first, 100, 100), (second, 70, 70)], fee=2), remaining=10)
        self.assertTrue(first_item.reconciled)
        self.assertEqual(second_item.amount_residual, -30)
        self.assertEqual(bank.qing_workbench_candidates()['line']['open_amount'], 10)
        self.assertTrue(bank.qing_edit_locked)
        self._apply_allocation(self._allocation(bank, [(second, 10, 10)]))
        other = self._line(-20)
        self._apply_allocation(self._allocation(other, [(second, 20, 20)]))
        self.assertTrue(second_item.reconciled)
        expense = bank.line_ids.filtered(lambda item: item.account_id == self.company_data['default_account_expense'])
        self.assertEqual(expense.balance, 2)
        bank.action_qing_undo_match()
        self.assertEqual(abs(bank.amount_residual), 182)
        self.assertEqual(first_item.amount_residual, -100)
        self.assertEqual(second_item.amount_residual, -80)
        self.assertTrue(other.is_reconciled)

    def test_allocation_requires_current_preview(self):
        bank = self._line(-100)
        payment = self._payment(100)
        wizard = self._allocation(bank, [(payment, 100, 100)])
        with self.assertRaisesRegex(UserError, 'Preview it again'):
            wizard.action_allocate()
        wizard.action_preview()
        wizard.allocation_ids.write({'payment_amount': 50, 'bank_amount': 50})
        with self.assertRaisesRegex(UserError, 'Preview it again'):
            wizard.action_allocate()
        with self.assertRaises(UserError):
            wizard.write({'preview_token': 'arbitrary'})
        self.assertFalse(bank.is_reconciled)

    def test_allocation_rejects_invalid_and_cross_company_inputs(self):
        bank = self._line(-100)
        payment = self._payment(100)
        incoming = self._payment(100, payment_type='inbound', partner_type='customer')
        for payments in (
            [(payment, 10, 10), (payment, 10, 10)],
            [(payment, 101, 101)],
            [(payment, 50, 51)],
            [(incoming, 100, 100)],
            [(payment, 0, 0)],
        ):
            with self.subTest(payments=payments), self.assertRaises(UserError):
                self._allocation(bank, payments).action_preview()
        other = self.env['res.company'].create({'name': 'Allocation other company'})
        with self.assertRaises(AccessError):
            self._allocation(bank, [(payment, 100, 100)]).with_company(other).action_preview()
        self.assertFalse(bank.is_reconciled)

    def test_allocation_uses_existing_bank_rate(self):
        company = self.env.company
        foreign = self.env.ref('base.EUR' if company.currency_id.name != 'EUR' else 'base.USD')
        foreign.active = True
        payment = self._payment(100)
        clearing = payment.move_id.line_ids.filtered(lambda row: row.account_id == payment.outstanding_account_id)
        bank = self._line(-102, foreign_currency_id=foreign.id, amount_currency=-120)
        self._apply_allocation(self._allocation(bank, [(payment, 100, 120)]))
        fx = bank.line_ids.filtered(lambda row: row.account_id == company.expense_currency_exchange_account_id)
        self.assertEqual(fx.balance, 2)
        self.assertTrue(clearing.reconciled)
        bank.action_qing_undo_match()
        self.assertEqual(abs(bank.amount_residual), 120)
        self.assertEqual(clearing.amount_residual, -100)

    def test_allocation_standalone_fee(self):
        bank = self._line(-3)
        with self.assertRaises(UserError):
            self._allocation(bank, fee=1).action_preview()
        self._apply_allocation(self._allocation(bank, fee=3))
        expense = bank.line_ids.filtered(lambda item: item.account_id == self.company_data['default_account_expense'])
        self.assertEqual(expense.balance, 3)
        bank.action_qing_undo_match()
        self.assertFalse(bank.is_reconciled)

    def _bank_rule(self, **values):
        return self.env['account.reconcile.model'].create({
            'name': 'Workbench rule test',
            'sequence': 1,
            'company_id': self.env.company.id,
            'rule_type': 'matching_rule',
            'trigger': 'auto_reconcile',
            'match_journal_ids': [Command.set(self.company_data['default_journal_bank'].ids)],
            'match_label': 'contains',
            'match_label_param': 'RULE-TEST',
            **values,
        })

    def test_bank_rule_review_and_audited_undo(self):
        ignored = self._bank_rule(sequence=0, match_label_param='Not the bank label')
        rule = self._bank_rule()
        bank = self._line(-100, payment_ref='RULE-TEST single', partner_id=self.partner_a.id)
        payment = self._payment(100)
        self._payment(100, partner=self.partner_b)
        self.assertEqual(bank.qing_workbench_rule_suggestion(), {'name': rule.display_name})
        self.assertFalse(bank._qing_apply_automatic_bank_rule())
        action = bank.action_qing_review_bank_rule()
        wizard = self.env['qing.bank.allocation'].browse(action['res_id'])
        self.assertEqual(wizard.reconcile_model_id, rule)
        self.assertEqual(wizard.allocation_ids.payment_id, payment)
        wizard.action_allocate()
        self.assertTrue(bank.is_reconciled)
        self.assertEqual(bank.line_ids.reconcile_model_id, rule)
        self.assertFalse(ignored.line_ids)
        bank.journal_id.qing_auto_bank_rules = True
        bank.action_qing_undo_match()
        self.assertFalse(bank.line_ids.reconcile_model_id)
        self.assertFalse(bank.is_reconciled)
        self.assertTrue(bank.qing_bank_rule_auto_excluded)
        self.assertFalse(bank._qing_apply_automatic_bank_rule())
        self.assertTrue(bank.qing_workbench_rule_suggestion())

    def test_automatic_bank_rule_skips_ambiguous_and_unidentified_payments(self):
        self._bank_rule()
        ambiguous = self._line(-100, payment_ref='RULE-TEST both payments', partner_id=self.partner_a.id)
        unidentified = self._line(-200, payment_ref='RULE-TEST no verified payee')
        ambiguous.journal_id.qing_auto_bank_rules = True
        self._payment(100)
        self._payment(100)
        self._payment(200)
        self.assertFalse(ambiguous.qing_workbench_rule_suggestion())
        self.assertFalse(ambiguous._qing_apply_automatic_bank_rule())
        self.assertTrue(unidentified.qing_workbench_rule_suggestion())
        self.assertFalse(unidentified._qing_apply_automatic_bank_rule())
        self.assertFalse((ambiguous | unidentified).filtered('is_reconciled'))

    def test_automatic_bank_rule_posts_configured_fee_with_payment(self):
        account = self.company_data['default_account_expense']
        rule = self._bank_rule(payment_tolerance=2, payment_tolerance_type='amount', line_ids=[Command.create({
            'label': 'Bank rule fee',
            'account_id': account.id,
            'amount_type': 'fixed',
            'amount_string': '-2',
        })])
        bank = self._line(-102, payment_ref='RULE-TEST wire', partner_id=self.partner_a.id)
        payment = self._payment(100)
        clearing = payment._qing_bank_open_clearing(bank)
        bank.journal_id.qing_auto_bank_rules = True
        self.assertTrue(bank._qing_apply_automatic_bank_rule())
        self.assertTrue(clearing.reconciled)
        fee = bank.line_ids.filtered(lambda item: item.account_id == account)
        self.assertEqual(fee.balance, 2)
        self.assertEqual(fee.name, 'Bank rule fee')
        self.assertEqual(fee.reconcile_model_id, rule)

    def test_manual_bank_fee_rule_and_stale_preview(self):
        account = self.company_data['default_account_expense']
        rule = self._bank_rule(rule_type='reco_model', trigger='manual', line_ids=[Command.create({
            'account_id': account.id, 'amount_type': 'percentage', 'amount_string': '100',
        })])
        bank = self._line(-3, payment_ref='RULE-TEST monthly charge')
        bank.journal_id.qing_auto_bank_rules = True
        self.assertFalse(bank._qing_apply_automatic_bank_rule())
        action = bank.action_qing_review_bank_rule()
        wizard = self.env['qing.bank.allocation'].browse(action['res_id'])
        rule.active = False
        with self.assertRaisesRegex(UserError, 'rule suggestion changed'):
            wizard.action_allocate()
        self.assertFalse(bank.is_reconciled)
        rule.active = True
        action = bank.action_qing_review_bank_rule()
        self.env['qing.bank.allocation'].browse(action['res_id']).action_allocate()
        self.assertTrue(bank.is_reconciled)
        self.assertEqual(bank.line_ids.reconcile_model_id, rule)

    def test_bank_rule_uses_payment_residual_for_percentage_tolerance(self):
        account = self.company_data['default_account_expense']
        self._bank_rule(payment_tolerance=2, payment_tolerance_type='percentage', line_ids=[Command.create({
            'account_id': account.id, 'amount_type': 'percentage', 'amount_string': '100',
        })])
        first_statement = self._line(40, payment_ref='Initial bank receipt')
        payment = self._payment(140, payment_type='inbound', partner_type='customer')
        clearing = payment._qing_bank_open_clearing(first_statement)
        self._apply_allocation(self._allocation(first_statement, [(payment, 40, 40)]))
        self.assertEqual(clearing.amount_residual, 100)
        bank = self._line(98, payment_ref='RULE-TEST final payment', partner_id=self.partner_a.id)
        bank.journal_id.qing_auto_bank_rules = True
        self.assertTrue(bank._qing_apply_automatic_bank_rule())
        self.assertTrue(clearing.reconciled)
        self.assertEqual(bank.line_ids.filtered(lambda item: item.account_id == account).balance, 2)
