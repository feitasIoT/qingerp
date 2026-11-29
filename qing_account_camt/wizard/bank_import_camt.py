from collections import Counter
from decimal import Decimal

from odoo import fields, models
from odoo.exceptions import UserError

from ..services.camt import CamtFileError, normalize_account_number, read_camt_statement


class BankImportCamt(models.TransientModel):
    _name = 'qing.bank.import.camt'
    _inherit = 'qing.bank.import'
    _description = 'CAMT.053 Bank Statement Import'

    file = fields.Binary(string='CAMT.053 XML File')
    profile_id = fields.Many2one(required=False)

    def _parse_rows(self, currency):
        try:
            entries = read_camt_statement(self.file.content if self.file else b'')
        except CamtFileError as error:
            reason = str(error)
            message = {
                'account': self.env._('The CAMT statement is missing its account identifier or statement ID.'),
                'amount': self.env._('The CAMT file contains an invalid currency or transaction amount.'),
                'booking_date': self.env._('A booked CAMT transaction has no valid booking date.'),
                'currency': self.env._('An entry currency disagrees with its CAMT statement account currency.'),
                'multiple_accounts': self.env._('Import statements for one bank account at a time.'),
                'direction': self.env._('A CAMT transaction has an invalid credit or debit direction.'),
                'no_booked_entries': self.env._('The CAMT file has no booked transactions.'),
                'status': self.env._('A CAMT transaction has an unsupported booking status.'),
            }.get(reason, self.env._('Upload a CAMT.053.001.02 or CAMT.053.001.08 XML file within 8 MiB and 2,000 entries.'))
            raise UserError(message) from None

        account = normalize_account_number(self.bank_account)
        if any(entry.account != account for entry in entries):
            raise UserError(self.env._('The account number in the CAMT statement differs from the confirmed bank account.'))
        if any(entry.currency != currency.name for entry in entries):
            raise UserError(self.env._('The CAMT statement currency differs from the journal currency.'))
        foreign_codes = {entry.foreign_currency for entry in entries if entry.foreign_currency}
        foreign_currencies = {
            item.name: item for item in self.env['res.currency'].search([('name', 'in', list(foreign_codes))])
        }
        if foreign_codes.difference(foreign_currencies):
            raise UserError(self.env._('Enable the foreign currencies shown in the CAMT file before importing.'))

        rows = []
        qualified = []
        for entry in entries:
            if Decimal(str(currency.round(float(entry.amount)))) != entry.amount:
                raise UserError(self.env._('The CAMT file contains an amount with excess currency precision.'))
            row = {
                'date': entry.booking_date, 'amount': float(entry.amount), 'payment_ref': entry.memo,
                'qing_bank_reference': f'camt:{entry.scope}:{entry.reference}',
                'partner_name': entry.counterparty, 'account_number': entry.counterparty_account,
                'foreign_currency_id': False, 'amount_currency': 0.0,
            }
            if entry.reversal:
                row['transaction_details'] = {'camt_reversal': True}
            if entry.foreign_currency:
                secondary = foreign_currencies[entry.foreign_currency]
                if Decimal(str(secondary.round(float(entry.foreign_amount)))) != entry.foreign_amount:
                    raise UserError(self.env._('The CAMT file contains a foreign amount with excess currency precision.'))
                row.update(foreign_currency_id=secondary.id, amount_currency=float(entry.foreign_amount))
            rows.append(row)
            qualified.append(f'camt:{entry.scope}.{entry.identity}:{entry.reference}')
        self._qualify_shared_references(rows, qualified)
        return rows

    def _qualify_shared_references(self, rows, qualified):
        references = Counter(row['qing_bank_reference'] for row in rows)
        domain = [
            ('journal_id', '=', self.journal_id.id),
            ('qing_bank_reference', 'in', list(references) + qualified),
        ]
        existing = {
            line.qing_bank_reference: line
            for line in self.env['account.bank.statement.line'].search(domain)
        }
        for row, qualified_reference in zip(rows, qualified, strict=True):
            reference = row['qing_bank_reference']
            legacy = existing.get(reference)
            if qualified_reference in existing or (
                references[reference] > 1 and (not legacy or not self._same_import_row(legacy, row))
            ):
                row['qing_bank_reference'] = qualified_reference

    def _preview_reference(self, reference):
        return reference.split(':', 2)[-1]

    def _preview_amount(self, row):
        if not row['foreign_currency_id']:
            return super()._preview_amount(row)
        foreign = self.env['res.currency'].browse(row['foreign_currency_id'])
        return f"{super()._preview_amount(row)} ({foreign.format(row['amount_currency'])})"

    def _suspect_with_reference(self):
        return True
