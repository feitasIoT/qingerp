from odoo import fields, models

ENCODINGS = [('utf-8-sig', 'UTF-8'), ('gb18030', 'GB18030')]
SEPARATORS = [('comma', 'Comma'), ('semicolon', 'Semicolon'), ('tab', 'Tab')]
SEPARATOR_CHARACTERS = {'comma': ',', 'semicolon': ';', 'tab': '\t'}
MODES = [('signed', 'Single amount column: income positive, expense negative'),
         ('split', 'Separate income and expense columns')]


class BankImportProfile(models.Model):
    _name = 'qing.bank.import.profile'
    _description = 'Bank CSV Profiles'

    account_column = fields.Char(string='Counterparty Account Column', default='account_number')
    amount_column = fields.Char(string='Amount Column', default='amount')
    amount_mode = fields.Selection(MODES, default='signed', required=True, string='Amount Format')
    currency_column = fields.Char(string='Currency Column', default='currency')
    date_column = fields.Char(string='Date Column', default='date', required=True)
    date_format = fields.Char(string='Date Format', default='%Y-%m-%d', required=True)
    delimiter = fields.Selection(SEPARATORS, default='comma', required=True, string='Delimiter')
    encoding = fields.Selection(ENCODINGS, default='utf-8-sig', required=True, string='Text Encoding')
    expense_column = fields.Char(string='Expense Column', default='expense')
    header_row = fields.Integer(string='Header Row Number', default=1, required=True)
    income_column = fields.Char(string='Income Column', default='income')
    memo_column = fields.Char(string='Memo Column', default='memo', required=True)
    name = fields.Char(required=True, string='Profile Name', translate=True)
    partner_column = fields.Char(string='Counterparty Name Column', default='partner_name')
    reference_column = fields.Char(string='Bank Reference Column', default='transaction_id')

    def _delimiter_character(self):
        self.ensure_one()
        return SEPARATOR_CHARACTERS[self.delimiter]
