import csv
import hashlib
import io
import json
import re
from datetime import datetime
from decimal import Decimal

from markupsafe import Markup
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

FORMAT_CSV = 'csv'
FORMAT_UNKNOWN = 'unknown'
MAX_ROWS = 2000


class BankImport(models.TransientModel):
    _name = 'qing.bank.import'
    _description = 'Bank Transaction Import'

    def _check_scope(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(self.env._('Only accounting managers can import bank transactions.'))
        self.profile_id.check_access('read')
        return self.journal_id._qing_bank_import_currency(self.bank_account)

    def _qing_bank_file_handlers(self):
        """Return ``{format: (label, wizard model)}`` for files read by another wizard.

        Bank file format modules extend this together with the detection below.
        """
        return {}

    def _qing_detect_bank_file_format(self, content):
        """Identify an uploaded bank file. Markup that no installed format claims is unknown."""
        head = content[:64].lstrip(b'\xef\xbb\xbf \t\r\n').upper()
        if head.startswith((b'<', b'OFXHEADER')):
            return FORMAT_UNKNOWN
        return FORMAT_CSV

    def _qing_open_format_wizard(self):
        """Hand a non-CSV file to the wizard that reads its format, already previewed."""
        self.ensure_one()
        if self._name != 'qing.bank.import' or self.file_format in (False, FORMAT_CSV):
            return False
        handler = self._qing_bank_file_handlers().get(self.file_format)
        if not handler:
            raise UserError(self.env._(
                'This bank file format is not supported here. Upload one of the supported formats.'))
        wizard = self.env[handler[1]].create({
            'bank_account': self.bank_account, 'file': self.file,
            'filename': self.filename, 'journal_id': self.journal_id.id,
        })
        return wizard.action_preview()

    @api.depends('file')
    def _compute_file_format(self):
        handlers = self._qing_bank_file_handlers()
        labels = {FORMAT_CSV: 'CSV', FORMAT_UNKNOWN: self.env._('Not recognized')}
        for wizard in self:
            code = wizard._qing_detect_bank_file_format(wizard.file.content) if wizard.file else False
            wizard.file_format = code
            wizard.file_format_label = handlers[code][0] if code in handlers else labels.get(code, False)

    def _compute_supported_formats(self):
        labels = ['CSV'] + [label for label, _model in self._qing_bank_file_handlers().values()]
        self.supported_formats = ', '.join(labels)

    def _parse_rows(self, currency):
        profile = self.profile_id
        if not profile:
            raise UserError(self.env._('Choose an import profile for CSV files.'))
        if not self.file or self.file.size > 1024 * 1024:
            raise UserError(self.env._('Upload a CSV file of at most 1 MiB.'))
        if not 1 <= profile.header_row <= 100:
            raise UserError(self.env._('The header row number must be between 1 and 100.'))
        try:
            content = self.file.content.decode(profile.encoding)
            reader = csv.reader(
                io.StringIO(content),
                delimiter=profile._delimiter_character(),
                strict=True,
            )
            for _ in range(profile.header_row - 1):
                next(reader)
            headers = [value.strip() for value in next(reader)]
            if len(headers) != len(set(headers)) or not all(headers):
                raise UserError(self.env._('The header contains duplicate or empty columns.'))
            mapping = {
                'date': profile.date_column, 'payment_ref': profile.memo_column,
                'qing_bank_reference': profile.reference_column,
                'partner_name': profile.partner_column, 'account_number': profile.account_column,
                'currency': profile.currency_column,
            }
            amount_columns = [profile.amount_column] if profile.amount_mode == 'signed' else [profile.income_column, profile.expense_column]
            if not all(amount_columns) or any(column not in headers for column in amount_columns + [v for v in mapping.values() if v]):
                raise UserError(self.env._('The CSV header does not match the profile. Leave unused optional columns blank in the profile.'))
            rows = []
            for number, values in enumerate(reader, profile.header_row + 1):
                if not any(v.strip() for v in values):
                    continue
                if len(values) != len(headers) or len(rows) >= MAX_ROWS:
                    raise UserError(self.env._('The CSV has inconsistent column counts or more than 2,000 rows. Split the file.'))
                raw = dict(zip(headers, (v.strip() for v in values)))
                row = {key: raw[column] if column else '' for key, column in mapping.items()}
                if row.pop('currency') not in ('', currency.name):
                    raise UserError(self.env._('The CSV currency does not match the bank journal currency.'))
                row['date'] = datetime.strptime(row['date'], profile.date_format).date().isoformat()
                def amount(column):
                    value = raw[column] or '0'
                    if not re.fullmatch(r'-?\d{1,12}(\.\d{1,6})?', value):
                        raise UserError(self.env._('Amounts must be plain numbers without thousands separators, scientific notation, or currency symbols.'))
                    return Decimal(value)
                if profile.amount_mode == 'signed':
                    value = amount(profile.amount_column)
                else:
                    income, expense = amount(profile.income_column), amount(profile.expense_column)
                    if income < 0 or expense < 0 or (income and expense):
                        raise UserError(self.env._('Income and expense must be non-negative and cannot both have an amount.'))
                    value = income - expense
                if not value or Decimal(str(currency.round(float(value)))) != value:
                    raise UserError(self.env._('Amounts must be non-zero and respect the currency precision.'))
                if not row['payment_ref']:
                    raise UserError(self.env._('Each bank transaction must have a memo.'))
                row['amount'] = float(value)
                row['qing_bank_reference'] = row['qing_bank_reference'] or False
                rows.append(row)
            if not rows:
                raise UserError(self.env._('The CSV has no transactions.'))
            return rows
        except (UnicodeError, csv.Error, StopIteration, ValueError) as error:
            raise UserError(self.env._('Check the encoding, date format, and structure against the CSV profile.')) from error

    def _status_labels(self):
        return {'skip': self.env._('Already Imported (Skip)'), 'review': self.env._('Possible Duplicate (Review)'), 'ready': self.env._('Ready to Import')}

    def _preview_reference(self, reference):
        return reference or ''

    def _preview_headers(self):
        return (self.env._('Date'), self.env._('Memo'), self.env._('Amount'), self.env._('Transaction Reference'), self.env._('Check'))

    def _suspect_with_reference(self):
        return False

    def _preview_amount(self, row):
        return row['amount']

    def _same_import_row(self, line, row):
        for name, expected in row.items():
            actual = line[name]
            if name == 'date':
                actual = str(actual)
            elif line._fields[name].type == 'many2one':
                actual = actual.id
            if (actual or '') != (expected or ''):
                return False
        return True

    def _prepare_preview(self):
        currency = self._check_scope()
        rows = self._parse_rows(currency)
        Line = self.env['account.bank.statement.line']
        references = [r['qing_bank_reference'] for r in rows if r['qing_bank_reference']]
        domain = [('journal_id', '=', self.journal_id.id), ('qing_bank_reference', 'in', references)]
        existing = {line.qing_bank_reference: line for line in Line.search(domain)}
        domain = [('journal_id', '=', self.journal_id.id), ('date', 'in', [r['date'] for r in rows])]
        candidates = Line.search(domain, limit=20001)
        if len(candidates) > 20000:
            raise UserError(self.env._("Too many transactions on these dates. Import a smaller date range."))
        pairs = {(str(line.date), line.amount) for line in candidates}
        seen = set()
        statuses = []
        for row in rows:
            ref = row['qing_bank_reference']
            if ref and ref in seen:
                raise UserError(self.env._("The upload repeats a bank transaction reference. Review the file."))
            seen.add(ref)
            old = existing.get(ref)
            if old:
                if not self._same_import_row(old, row):
                    raise UserError(self.env._("A bank reference already exists with different details. Review the transaction."))
                statuses.append('skip')
            elif (not ref or self._suspect_with_reference()) and (row['date'], row['amount']) in pairs:
                statuses.append('review')
            else:
                statuses.append('ready')
            pairs.add((row['date'], row['amount']))
        token = hashlib.sha256(json.dumps([self.journal_id.id, rows, statuses], sort_keys=True).encode()).hexdigest()
        return rows, statuses, token

    allow_suspected = fields.Boolean(string='I verified that the possible duplicates are distinct transactions. Import them.')
    bank_account = fields.Char(string='Confirm Own Bank Account Number', required=True)
    file = fields.Binary(string='Bank File', required=True, attachment=False)
    file_format = fields.Char(compute='_compute_file_format')
    file_format_label = fields.Char(string='Detected Format', compute='_compute_file_format')
    filename = fields.Char()
    journal_id = fields.Many2one('account.journal', required=True, string='Bank Journal', domain="[('type', '=', 'bank')]")
    preview = fields.Html(string='Preview Results', readonly=True)
    preview_token = fields.Char(readonly=True)
    profile_id = fields.Many2one('qing.bank.import.profile', string='Import Profile')
    supported_formats = fields.Char(string='Supported Formats', compute='_compute_supported_formats')

    def action_preview(self):
        delegated = self._qing_open_format_wizard()
        if delegated:
            return delegated
        rows, statuses, token = self._prepare_preview()
        labels = self._status_labels()
        headers = Markup("").join(Markup("<th>%s</th>") % header for header in self._preview_headers())
        html_rows = [Markup('<tr><td>%s</td><td class="text-break">%s</td><td>%s</td><td class="text-break">%s</td><td>%s</td></tr>') %
                     (r['date'], r['payment_ref'], self._preview_amount(r), self._preview_reference(r['qing_bank_reference']), labels[status])
                     for r, status in zip(rows, statuses)]
        self.write({'preview_token': token, 'allow_suspected': False,
                    'preview': Markup('<table class="table"><tr>%s</tr>%s</table>') % (headers, Markup("").join(html_rows))})
        return {'type': 'ir.actions.act_window', 'name': self.env['ir.model']._get(self._name).with_env(self.env).name, 'res_model': self._name,
                'res_id': self.id, 'view_mode': 'form', 'target': 'new'}

    def action_import(self):
        self._check_scope()
        self.journal_id._qing_lock_bank_import()
        rows, statuses, token = self._prepare_preview()
        if not self.preview_token or token != self.preview_token:
            raise UserError(self.env._("The file, settings, or existing transactions have changed. Preview again."))
        if 'review' in statuses and not self.allow_suspected:
            raise UserError(self.env._("Review the possible duplicates and confirm they are distinct, or correct the file."))
        vals = [dict(row, journal_id=self.journal_id.id, qing_import_filename=self.filename)
                for row, status in zip(rows, statuses) if status != 'skip']
        lines = self.env['account.bank.statement.line'].create(vals)
        self.preview_token = False
        action = self.env['ir.actions.act_window']._for_xml_id('qing_account.action_bank_transactions')
        action['domain'] = [('id', 'in', lines.ids)]
        return action
