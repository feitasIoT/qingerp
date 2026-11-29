from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools.binary import BinaryBytes

from ..services.ofx import BankFileError, read_bank_file


def statement(currency, transactions, legacy=False, account='000123'):
    body = f"""<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><CURDEF>{currency}</CURDEF>
<BANKACCTFROM><BANKID>021000021</BANKID><ACCTID>{account}</ACCTID><ACCTTYPE>CHECKING</ACCTTYPE></BANKACCTFROM>
<BANKTRANLIST>{transactions}</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>"""
    if legacy:
        body = body.replace('</CURDEF>', '').replace('</ACCTID>', '').replace('</DTPOSTED>', '').replace('</NAME>', '')
        return ('OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\nENCODING:USASCII\nCHARSET:1252\n\n' + body).encode('cp1252')
    return ('<?xml version="1.0"?>\n<?OFX OFXHEADER="200" VERSION="220"?>\n' + body).encode()


def row(ref, amount, correction=''):
    return f"""<STMTTRN><DTPOSTED>20261127090000.000[-5:EST]</DTPOSTED><TRNAMT>{amount}</TRNAMT>
<FITID>{ref}</FITID><NAME>Café</NAME>{correction}</STMTTRN>"""


@tagged('post_install', '-at_install')
class TestBankImportOfx(AccountTestInvoicingCommon):
    def _wizard(self, rows, legacy=False, account='000123', currency=None):
        journal = self.company_data['default_journal_bank']
        journal.bank_account_id = self.env['res.partner.bank'].create({
            'account_number': '000123', 'partner_id': self.env.company.partner_id.id,
            'company_id': self.env.company.id,
        }) if not journal.bank_account_id else journal.bank_account_id
        currency = currency or (journal.currency_id or self.env.company.currency_id).name
        return self.env['qing.bank.import.ofx'].create({
            'journal_id': journal.id, 'bank_account': journal.bank_account_id.account_number,
            'filename': 'synthetic.qfx' if legacy else 'synthetic.ofx',
            'file': BinaryBytes(statement(currency, rows, legacy, account)),
        })

    def test_xml_preview_and_legacy_retry(self):
        rows = row('ref-1', '20') + row('ref-2', '-15.25')
        wizard = self._wizard(rows)
        wizard.action_preview()
        self.assertIn('ref-1', wizard.preview)
        self.assertNotIn('ofx:', wizard.preview)
        line_model = self.env['account.bank.statement.line']
        action = wizard.action_import()
        lines = line_model.search(action['domain'])
        self.assertEqual(set(lines.mapped('amount')), {20, -15.25})
        self.assertEqual(set(lines.mapped('move_id.state')), {'posted'})
        self.assertEqual(set(lines.mapped('payment_ref')), {'Café'})
        retry = self._wizard(rows, legacy=True)
        retry.action_preview()
        self.assertEqual(retry.action_import()['domain'], [('id', 'in', [])])

    def test_file_identity_currency_correction_and_xxe(self):
        for wizard in (
            self._wizard(row('a', '20'), account='000321'),
            self._wizard(row('a', '20'), currency='XXX'),
            self._wizard(row('a', '20', '<CORRECTFITID>prior</CORRECTFITID><CORRECTACTION>DELETE</CORRECTACTION>')),
        ):
            with self.assertRaises(UserError):
                wizard.action_preview()
        with self.assertRaises(BankFileError):
            read_bank_file(b'<!DOCTYPE OFX [<!ENTITY test SYSTEM "file:///etc/hosts">]><OFX>&test;</OFX>')

    def test_cross_source_requires_confirmation(self):
        first = self._wizard(row('a', '20'))
        first.action_preview()
        first.action_import()
        second = self._wizard(row('b', '20'))
        second.action_preview()
        with self.assertRaises(UserError):
            second.action_import()
        second.allow_suspected = True
        self.assertTrue(second.action_import()['domain'][0][2])

    def test_generic_entry_routes_ofx_files(self):
        for legacy in (False, True):
            typed = self._wizard(row(f'route-{legacy}', '20'), legacy=legacy)
            generic = self.env['qing.bank.import'].create({
                'journal_id': typed.journal_id.id, 'bank_account': typed.bank_account,
                'filename': typed.filename, 'file': typed.file,
            })
            self.assertEqual(generic.file_format, 'ofx')
            self.assertIn('OFX', generic.supported_formats)
            action = generic.action_preview()
            self.assertEqual(action['res_model'], 'qing.bank.import.ofx')
            routed = self.env['qing.bank.import.ofx'].browse(action['res_id'])
            self.assertIn(f'route-{legacy}', routed.preview)
            self.assertFalse(generic.preview)
