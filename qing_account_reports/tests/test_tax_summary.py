from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import tagged


@tagged('post_install', '-at_install')
class TestTaxSummary(AccountTestInvoicingCommon):

    def test_refund_and_multiple_tags_are_counted_per_tax_and_tag(self):
        tags = self.env['account.account.tag'].create([
            {'name': '2699 Base Tag A', 'applicability': 'taxes'},
            {'name': '2699 Base Tag B', 'applicability': 'taxes'},
        ])
        tax_tag = self.env['account.account.tag'].create({
            'name': '2699 Tax Amount', 'applicability': 'taxes',
        })
        tax = self.env['account.tax'].create({
            'name': '2699 Sales Tax', 'amount_type': 'percent', 'amount': 10,
            'type_tax_use': 'sale', 'company_id': self.env.company.id,
        })
        for line in tax.invoice_repartition_line_ids | tax.refund_repartition_line_ids:
            line.tag_ids = [Command.set((tags if line.repartition_type == 'base' else tax_tag).ids)]
        invoice = self._create_invoice_one_line(
            name='2699 Tax Sale', price_unit=100, tax_ids=tax, date='2025-07-01', post=True,
        )
        refund = self._create_invoice_one_line(
            name='2699 Tax Refund', price_unit=30, tax_ids=tax, date='2025-07-02',
            move_type='out_refund', post=True,
        )
        Wizard = self.env['qing.management.statement']
        dates = {'date_from': '2025-07-01', 'date_to': '2025-07-31'}
        by_tax = Wizard.create({**dates, 'statement_type': 'tax_by_tax', 'tax_id': tax.id})
        self.assertEqual(by_tax._report_values()['rows'], [(tax.display_name, -70, -7, 4)])
        domain = by_tax.action_open_tax_items()['domain']
        self.assertEqual(set(self.env['account.move.line'].search(domain).move_id.ids), {invoice.id, refund.id})

        by_tag = Wizard.create({**dates, 'statement_type': 'tax_by_tag'})
        amounts = {name: (base, value, count) for name, base, value, count in by_tag._report_values()['rows']}
        for tag in tags:
            self.assertEqual(amounts[tag.display_name], (-70, 0, 2))
        self.assertEqual(amounts[tax_tag.display_name], (0, -7, 2))


    def test_cash_basis_partial_payment_is_counted_only_at_settlement(self):
        self.env.company.tax_exigibility = True
        tax = self.env['account.tax'].create({
            'name': '2699 Cash Basis Tax', 'amount': 10.0, 'type_tax_use': 'sale',
            'tax_exigibility': 'on_payment', 'company_id': self.env.company.id,
            'cash_basis_transition_account_id': self.company_data['default_account_assets'].id,
            'invoice_repartition_line_ids': [
                Command.create({'repartition_type': 'base'}),
                Command.create({'repartition_type': 'tax', 'account_id': self.company_data['default_account_tax_sale'].id}),
            ],
            'refund_repartition_line_ids': [
                Command.create({'repartition_type': 'base'}),
                Command.create({'repartition_type': 'tax', 'account_id': self.company_data['default_account_tax_sale'].id}),
            ],
        })
        invoice = self._create_invoice_one_line(
            name='2699 Cash Basis Sale', price_unit=100, tax_ids=tax, date='2025-06-01', post=True,
        )
        Wizard = self.env['qing.management.statement']
        scope = {'statement_type': 'tax_by_tax', 'tax_id': tax.id, 'date_from': '2025-06-01'}
        self.assertEqual(Wizard.create({**scope, 'date_to': '2025-06-30'})._report_values()['rows'], [])
        journal = self.company_data['default_journal_bank']
        vals = {'journal_id': journal.id, 'payment_date': '2025-07-01', 'amount': 55}
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids,
        ).create(vals)._create_payments()
        summary = Wizard.create({**scope, 'date_to': '2025-07-31'})._report_values()
        self.assertEqual(summary['rows'], [(tax.display_name, -50, -5, 2)])
