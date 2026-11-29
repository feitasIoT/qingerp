from datetime import timedelta

from lxml import etree

from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.qing_account_sepa.models.sepa_batch import SEPA_NAMESPACE
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged


@tagged('post_install', '-at_install')
class TestSepaBatch(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.euro = cls.env.ref('base.EUR')
        cls.euro.active = True
        cls.journal = cls.company_data['default_journal_bank']
        cls.journal.currency_id = cls.euro
        cls.method = cls.journal.outbound_payment_method_line_ids[:1]
        cls.method.payment_account_id = cls.env['account.account'].create({
            'name': 'SEPA clearing tests',
            'company_ids': [Command.set(cls.company.ids)],
            'code': 'TESTSCT',
            'account_type': 'liability_current',
            'reconcile': True,
        })
        cls.company.partner_id.write({'city': 'Berlin', 'country_id': cls.env.ref('base.de').id})
        cls.journal.bank_account_id = cls.env['res.partner.bank'].create({
            'partner_id': cls.company.partner_id.id,
            'company_id': cls.company.id,
            'account_number': 'DE89370400440532013000',
            'bank_bic': 'COBADEFFXXX',
        })
        cls.partner_a.name = 'SEPA QA Supplier A & B'
        cls.partner_b.write({'city': 'London', 'country_id': cls.env['res.country'].search([('code', '=', 'GB')]).id})
        cls.bank_a = cls.env['res.partner.bank'].create({
            'partner_id': cls.partner_a.id, 'account_number': 'FR1420041010050500013M02606',
            'allow_out_payment': True,
        })
        cls.bank_b = cls.env['res.partner.bank'].create({
            'partner_id': cls.partner_b.id, 'account_number': 'GB29NWBK60161331926819',
            'bank_bic': 'NWBKGB2L', 'allow_out_payment': True,
        })

    def _payment(self, bank, amount, memo):
        payment = self.env['account.payment'].create({
            'journal_id': self.journal.id, 'payment_method_line_id': self.method.id,
            'partner_id': bank.partner_id.id, 'partner_bank_id': bank.id,
            'partner_type': 'supplier', 'payment_type': 'outbound',
            'currency_id': self.euro.id, 'amount': amount, 'memo': memo,
        })
        payment.action_post()
        return payment

    def _batch(self, payments, **extra):
        return self.env['qing.sepa.batch'].create({
            'journal_id': self.journal.id, 'payment_ids': [Command.set(payments.ids)], **extra,
        })

    def test_sepa_file_preserves_ledger_and_download(self):
        first = self._payment(self.bank_a, 123.45, 'Invoice A <123>')
        second = self._payment(self.bank_b, 17.36, 'Invoice B')
        payments = first | second
        batch = self._batch(payments)
        lines = payments.move_id.line_ids
        before = lines.read(['balance', 'amount_currency', 'reconciled'])
        batch.action_generate()
        self.assertEqual(batch.state, 'exported')
        self.assertEqual(lines.read(['balance', 'amount_currency', 'reconciled']), before)
        self.assertEqual(payments.qing_sepa_batch_id, batch)
        xml = batch.file_data.content
        document = etree.fromstring(xml)
        ns = {'s': SEPA_NAMESPACE}
        def text(xpath):
            return document.findtext(xpath, namespaces=ns)

        self.assertEqual(text('.//s:GrpHdr/s:NbOfTxs'), '2')
        self.assertEqual(text('.//s:GrpHdr/s:CtrlSum'), '140.81')
        self.assertEqual(text('.//s:ReqdExctnDt/s:Dt'), str(batch.execution_date))
        self.assertEqual(text('.//s:ChrgBr'), 'SLEV')
        self.assertEqual(text('.//s:Cdtr/s:Nm'), self.partner_a.name)
        self.assertEqual(text('.//s:Cdtr/s:PstlAdr/s:TwnNm'), 'London')
        self.assertEqual(text('.//s:Dbtr/s:PstlAdr/s:Ctry'), 'DE')
        self.assertEqual(text('.//s:RmtInf/s:Ustrd'), 'Invoice A <123>')
        self.assertEqual([element.get('Ccy') for element in document.findall('.//s:InstdAmt', ns)], ['EUR', 'EUR'])
        self.assertFalse(batch.action_generate())
        self.assertEqual(batch.action_download()['target'], 'download')
        self.assertEqual(batch.file_data.content, xml)

    def test_sepa_rejects_duplicate_and_changes(self):
        payment = self._payment(self.bank_a, 25, 'Single export')
        batch = self._batch(payment)
        duplicate = self._batch(payment)
        batch.action_generate()
        with self.assertRaisesRegex(UserError, 'unexported'):
            duplicate.action_generate()
        with self.assertRaises(UserError):
            batch.write({'execution_date': batch.execution_date + timedelta(days=1)})
        with self.assertRaises(UserError):
            batch.unlink()
        with self.assertRaises(UserError):
            payment.write({'qing_sepa_batch_id': False})
        self.assertFalse(duplicate.file_data)

    def test_sepa_checks_trust_address_and_date(self):
        payment = self._payment(self.bank_b, 23, 'Bank validation')
        batch = self._batch(payment)
        self.bank_b.allow_out_payment = False
        with self.assertRaisesRegex(UserError, 'trusted bank account'):
            batch.action_generate()
        self.bank_b.allow_out_payment = True
        self.partner_b.city = False
        with self.assertRaisesRegex(UserError, 'city and country'):
            batch.action_generate()
        self.partner_b.city = 'London'
        batch.execution_date = fields.Date.today() - timedelta(days=1)
        with self.assertRaisesRegex(UserError, 'today or later'):
            batch.action_generate()
        self.assertFalse(payment.qing_sepa_batch_id)

    def test_sepa_requires_postal_addresses_for_non_eea_territories(self):
        partner_bank = self.bank_b
        partner_bank.bank_bic = 'TESTJE22'
        partner_bank.partner_id.write({'city': False, 'country_id': self.env.ref('base.je').id})
        payment = self._payment(partner_bank, 25, 'SEPA Jersey test')
        batch = self._batch(payment)

        with self.assertRaisesRegex(UserError, 'city and country'):
            batch.action_generate()

        partner_bank.partner_id.city = 'Saint Helier'
        batch.action_generate()
        document = etree.fromstring(batch.file_data.content)
        ns = {'s': SEPA_NAMESPACE}
        self.assertEqual(document.findtext('.//s:Dbtr/s:PstlAdr/s:Ctry', namespaces=ns), 'DE')
        self.assertEqual(document.findtext('.//s:Cdtr/s:PstlAdr/s:Ctry', namespaces=ns), 'JE')

    def test_sepa_supports_albania_before_odoo_country_group_is_updated(self):
        country = self.env.ref('base.al')
        self.env.ref('base.sepa_zone').country_ids = [Command.unlink(country.id)]
        self.partner_b.write({'city': 'Tirana', 'country_id': country.id})
        bank = self.env['res.partner.bank'].create({
            'partner_id': self.partner_b.id, 'account_number': 'AL31123456780123456789012345',
            'bank_bic': 'TESTAL22', 'allow_out_payment': True,
        })
        batch = self._batch(self._payment(bank, 25, 'SEPA Albania test'))

        batch.action_generate()
        document = etree.fromstring(batch.file_data.content)
        ns = {'s': SEPA_NAMESPACE}
        self.assertEqual(
            document.findtext('.//s:CdtrAcct/s:Id/s:IBAN', namespaces=ns), bank.sanitized_account_number,
        )
        self.assertEqual(document.findtext('.//s:Cdtr/s:PstlAdr/s:Ctry', namespaces=ns), 'AL')

    def test_sepa_respects_company_and_accounting_role(self):
        batch = self._batch(self._payment(self.bank_a, 12, 'Permissions'))
        billing_user = new_test_user(self.env, login='sepa_billing_test', groups='account.group_account_invoice',
                                     company_id=self.company.id, company_ids=[Command.set(self.company.ids)])
        with self.assertRaises(AccessError):
            batch.with_user(billing_user).action_generate()
        other_company = self.env['res.company'].create({'name': 'SEPA other company'})
        with self.assertRaises(AccessError):
            batch.with_company(other_company).action_generate()
        with self.assertRaises(UserError):
            self._batch(batch.payment_ids, state='exported')
        self.assertEqual(batch.state, 'draft')
