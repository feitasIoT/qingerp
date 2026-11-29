from decimal import Decimal

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools.binary import BinaryBytes

from ..services.camt import CamtFileError, read_camt_statement


ACCOUNT = '000123'


def statement(currency, entries, version='08', account=ACCOUNT, statement_id='STMT-2699'):
    return f"""
      <Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.{version}">
        <BkToCstmrStmt>
          <GrpHdr><MsgId>MESSAGE-2699</MsgId><CreDtTm>2026-07-18T13:00:00Z</CreDtTm></GrpHdr>
          <Stmt><Id>{statement_id}</Id><CreDtTm>2026-07-18T13:00:00Z</CreDtTm>
            <Acct><Id><Othr><Id>{account}</Id></Othr></Id><Ccy>{currency}</Ccy></Acct>
            <Bal><Tp><CdOrPrtry><Cd>CLBD</Cd></CdOrPrtry></Tp><Amt Ccy="{currency}">500</Amt>
              <CdtDbtInd>CRDT</CdtDbtInd><Dt><Dt>2026-07-17</Dt></Dt></Bal>
            {entries}
          </Stmt>
        </BkToCstmrStmt>
      </Document>
    """.encode()


def entry(currency, reference, amount='25', direction='CRDT', version='08',
          status='BOOK', foreign_currency=None, reversal=False):
    status_xml = f'<Sts><Cd>{status}</Cd></Sts>' if version == '08' else f'<Sts>{status}</Sts>'
    original = (
        f'<AmtDtls><TxAmt><Amt Ccy="{foreign_currency}">38.25</Amt></TxAmt></AmtDtls>'
        if foreign_currency else ''
    )
    partner = '<Dbtr><Pty><Nm>Sample buyer</Nm></Pty></Dbtr>' if version == '08' else '<Dbtr><Nm>Sample buyer</Nm></Dbtr>'
    reference_xml = f'<AcctSvcrRef>{reference}</AcctSvcrRef>' if reference else ''
    reversal_xml = '<RvslInd>true</RvslInd>' if reversal else ''
    return f"""
      <Ntry><Amt Ccy="{currency}">{amount}</Amt><CdtDbtInd>{direction}</CdtDbtInd>
        {reversal_xml}{status_xml}<BookgDt><DtTm>2026-07-18T00:30:00+02:00</DtTm></BookgDt>{reference_xml}
        <BkTxCd><Prtry><Cd>TO</Cd></Prtry></BkTxCd>
        <NtryDtls><TxDtls>
          {original}
          <RltdPties>{partner}<DbtrAcct><Id><Othr><Id>009101</Id></Othr></Id></DbtrAcct></RltdPties>
          <RmtInf><Ustrd>Invoice 2699</Ustrd></RmtInf>
        </TxDtls></NtryDtls>
      </Ntry>
    """


@tagged('post_install', '-at_install')
class TestBankImportCamt(AccountTestInvoicingCommon):
    def setUp(self):
        super().setUp()
        self.journal = self.company_data['default_journal_bank']
        self.company = self.env.company
        self.currency = self.journal.currency_id or self.company.currency_id
        self.code = self.currency.name
        self.foreign_currency = self.env.ref('base.USD') if self.code != 'USD' else self.env.ref('base.EUR')
        self.foreign_currency.active = True
        if not self.journal.bank_account_id:
            self.journal.bank_account_id = self.env['res.partner.bank'].create({
                'account_number': ACCOUNT, 'partner_id': self.company.partner_id.id,
                'company_id': self.company.id,
            })
        self.own = self.journal.bank_account_id.account_number

    def _wizard(self, content):
        return self.env['qing.bank.import.camt'].create({
            'journal_id': self.journal.id, 'bank_account': self.own, 'filename': 'statement.xml',
            'file': BinaryBytes(content),
        })

    def test_import_foreign_amount_and_deduplicate_new_statement_id(self):
        content = statement(self.code, entry(
            self.code, 'CAMT-LIVE-REFERENCE', foreign_currency=self.foreign_currency.name,
        ), account=self.own)
        wizard = self._wizard(content)
        wizard.action_preview()
        self.assertIn('CAMT-LIVE-REFERENCE', wizard.preview)
        self.assertIn('38.25', wizard.preview)
        domain = wizard.action_import()['domain']
        transaction = self.env['account.bank.statement.line'].search(domain).ensure_one()
        self.assertEqual(transaction.date.isoformat(), '2026-07-18')
        self.assertEqual(transaction.amount, 25)
        self.assertEqual(transaction.amount_currency, 38.25)
        self.assertEqual(transaction.foreign_currency_id, self.foreign_currency)
        self.assertEqual(transaction.payment_ref, 'Invoice 2699')
        self.assertEqual(transaction.partner_name, 'Sample buyer')
        self.assertEqual(transaction.account_number, '009101')
        self.assertEqual(transaction.move_id.state, 'posted')

        replay = self._wizard(content.replace(b'STMT-2699', b'STMT-2699-REISSUED'))
        replay.action_preview()
        self.assertEqual(replay.action_import()['domain'], [('id', 'in', [])])

    def test_legacy_version_and_booked_reversal(self):
        rows = (entry(self.code, 'BANK-02', version='02')
                + entry(self.code, 'BANK-02', version='02', direction='DBIT', reversal=True)
                + entry(self.code, 'NOT-BOOKED', version='02', status='PDNG'))
        wizard = self._wizard(statement(self.code, rows, version='02', account=self.own))
        wizard.action_preview()
        st_lines = self.env['account.bank.statement.line'].search(wizard.action_import()['domain'])
        self.assertEqual(set(st_lines.mapped('amount')), {25, -25})
        debit = st_lines.filtered(lambda transaction: transaction.amount < 0)
        self.assertTrue(debit.transaction_details['camt_reversal'])

    def test_wrong_journal_currency_date_and_status(self):
        regular = entry(self.code, 'GOOD')
        cases = [
            (statement(self.code, regular, account='000124'), 'account number'),
            (statement('JPY' if self.code != 'JPY' else 'CAD',
                       entry('JPY' if self.code != 'JPY' else 'CAD', 'WRONG'), account=self.own), 'currency'),
            (statement(self.code, regular, account=self.own).replace(b'2026-07-18T00:30', b'2026-02-31T00:30'),
             'booking date'),
            (statement(self.code, entry(self.code, 'BAD', status='BOGUS'), account=self.own), 'booking status'),
        ]
        for payload, reason in cases:
            with self.assertRaisesRegex(UserError, reason):
                self._wizard(payload).action_preview()

    def test_no_reference_stable_and_duplicate_confirmation(self):
        template = statement(self.code, entry(self.code, '') + entry(self.code, '', amount='30'), account=self.own)
        data = read_camt_statement(template)
        self.assertEqual([line.amount for line in data], [Decimal(25), Decimal(30)])
        self.assertNotEqual(data[0].reference, data[1].reference)
        imported = self._wizard(template)
        imported.action_preview()
        self.assertEqual(len(imported.action_import()['domain'][0][2]), 2)
        ambiguous = self._wizard(statement(self.code, entry(self.code, 'ANOTHER', amount='30'), account=self.own))
        ambiguous.action_preview()
        with self.assertRaisesRegex(UserError, 'possible duplicates'):
            ambiguous.action_import()
        ambiguous.allow_suspected = True
        self.assertTrue(ambiguous.action_import()['domain'][0][2])

    def test_refuses_unsafe_or_unrecognized_xml(self):
        for payload in (
            b'<!DOCTYPE Document [<!ENTITY external SYSTEM "file:///nonexistent">]><Document>&external;</Document>',
            statement(self.code, entry(self.code, 'A'), version='14', account=self.own),
            statement(self.code, entry(self.code, 'A'), account=self.own).replace(b'</BkToCstmrStmt>', b''),
        ):
            with self.assertRaises(CamtFileError):
                read_camt_statement(payload)

    def test_shared_servicer_reference_preserves_distinct_entries_and_supports_partial_replay(self):
        first = entry(self.code, 'SHARED-BOOKING', amount='25')
        second = entry(self.code, 'SHARED-BOOKING', amount='30')
        historical = self._wizard(statement(self.code, first, account=self.own))
        historical.action_preview()
        self.assertEqual(len(historical.action_import()['domain'][0][2]), 1)

        combined = self._wizard(statement(self.code, first + second, account=self.own))
        combined.action_preview()
        self.assertEqual(len(combined.action_import()['domain'][0][2]), 1)

        reissued = self._wizard(statement(self.code, second, account=self.own, statement_id='REISSUED-PART'))
        reissued.action_preview()
        self.assertEqual(reissued.action_import()['domain'], [('id', 'in', [])])

    def test_identical_bank_entries_with_shared_reference_are_rejected(self):
        transaction = entry(self.code, 'DUPLICATE-BOOKING')
        wizard = self._wizard(statement(self.code, transaction + transaction, account=self.own))
        with self.assertRaisesRegex(UserError, 'repeats a bank transaction reference'):
            wizard.action_preview()

    def test_generic_entry_routes_camt_files(self):
        content = statement(self.code, entry(self.code, 'CAMT-ROUTED'), account=self.own)
        generic = self.env['qing.bank.import'].create({
            'journal_id': self.journal.id, 'bank_account': self.own, 'filename': 'statement.xml',
            'file': BinaryBytes(content),
        })
        self.assertEqual(generic.file_format, 'camt')
        self.assertIn('CAMT.053', generic.supported_formats)
        action = generic.action_preview()
        self.assertEqual(action['res_model'], 'qing.bank.import.camt')
        routed = self.env['qing.bank.import.camt'].browse(action['res_id'])
        self.assertIn('CAMT-ROUTED', routed.preview)
        domain = routed.action_import()['domain']
        self.assertEqual(self.env['account.bank.statement.line'].search(domain).amount, 25)
