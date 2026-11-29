import hashlib
import json
from decimal import Decimal

from odoo import fields, models
from odoo.exceptions import AccessError, UserError

from ..services.ofx import BankFileError, read_bank_file


class BankImportOfx(models.TransientModel):
    _name = 'qing.bank.import.ofx'
    _inherit = 'qing.bank.import'
    _description = 'OFX/QFX Bank File Import'

    def _check_scope(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(self.env._("Only accounting managers can import bank files."))
        return self.journal_id._qing_bank_import_currency(self.bank_account)

    def _parse_rows(self, currency):
        try:
            identity, file_currency, entries = read_bank_file(self.file.content if self.file else b'')
        except BankFileError as error:
            if str(error) == 'correction':
                raise UserError(self.env._("This file contains a bank correction. Review the original entry with accounting before importing.")) from None
            raise UserError(self.env._("Upload an OFX or QFX file for one checking or savings account, within 1 MiB and 2,000 transactions.")) from None
        if identity[2].replace(' ', '') != self.bank_account.strip().replace(' ', ''):
            raise UserError(self.env._("The account number inside the file does not match the confirmed bank account."))
        if file_currency != currency.name:
            raise UserError(self.env._("The bank file currency does not match the journal."))
        scope = hashlib.sha256(json.dumps(identity[:3]).encode()).hexdigest()
        rows = []
        for date, amount, reference, memo in entries:
            if Decimal(str(currency.round(float(amount)))) != amount:
                raise UserError(self.env._("The file contains an amount with excess currency precision."))
            rows.append({'date': date, 'amount': float(amount), 'payment_ref': memo,
                         'qing_bank_reference': f'ofx:{scope}:{reference}',
                         'partner_name': '', 'account_number': ''})
        return rows

    def _status_labels(self):
        return {'skip': self.env._("Already imported"), 'review': self.env._("Possible duplicate"),
                'ready': self.env._("Ready")}

    def _preview_reference(self, reference):
        return reference.split(':', 2)[-1]

    def _preview_headers(self):
        return tuple([self.env._("Date"), self.env._("Description"), self.env._("Amount"),
                      self.env._("Bank reference"), self.env._("Review")])

    def _suspect_with_reference(self):
        return True

    allow_suspected = fields.Boolean(string='I verified the possible duplicates are distinct transactions')
    bank_account = fields.Char(string='Confirm bank account number')
    file = fields.Binary(string='OFX / QFX File')
    journal_id = fields.Many2one(string='Bank Journal')
    preview = fields.Html(string='Preview')
    profile_id = fields.Many2one(required=False)
