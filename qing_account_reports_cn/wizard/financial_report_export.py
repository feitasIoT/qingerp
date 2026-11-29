import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from odoo import api, models
from odoo.tools.binary import BinaryBytes

from ..models.balance_sheet_template import ROW_NAMES as BALANCE_ROWS
from ..models.profit_statement_template import ROW_NAMES as PROFIT_ROWS


class FinancialReportExport(models.TransientModel):
    _inherit = 'qing.financial.report.export'

    @api.model
    def _make_xlsx(self, report_type, wizard, data, metadata):
        book = Workbook()
        sheet = book.active
        sheet.title = self.env._('Balance Sheet') if report_type == 'balance' else self.env._('Profit and Loss')
        sheet.append([self.env._('Company'), metadata['company'], self.env._('Report Date'), metadata['date_to']])
        sheet.append([self.env._('Company Currency'), metadata['currency'], self.env._('Reporting Scheme'), metadata['scheme']])
        sheet.append([self.env._('Balance Sheet Rules'), metadata['balance_mapping'], self.env._('Profit and Loss Rules'), metadata['profit_mapping']])
        sheet.append([])
        if report_type == 'balance':
            headers = [self.env._('Line No.'), self.env._('Line Item'), self.env._('Fiscal Year Opening Balance'), self.env._('Closing Balance')]
            row_names = BALANCE_ROWS
        else:
            headers = [self.env._('Line No.'), self.env._('Line Item'), self.env._('Current Fiscal Year') if wizard.report_mode == 'annual' else self.env._('Fiscal Year to Date'),
                       self.env._('Previous Fiscal Year') if wizard.report_mode == 'annual' else self.env._('Current Month Amount')]
            row_names = PROFIT_ROWS
        sheet.append(headers)
        for code, name in row_names.items():
            sheet.append([code, name, *[wizard.currency_id.round(value) for value in data['amounts'][code]]])
        for cell in sheet[5]:
            cell.font = Font(bold=True)
        sheet.freeze_panes = 'C6'
        sheet.column_dimensions['A'].width = 10
        sheet.column_dimensions['B'].width = 43
        sheet.column_dimensions['C'].width = 20
        sheet.column_dimensions['D'].width = 20
        for row in sheet.iter_rows(min_row=6, min_col=3, max_col=4):
            for cell in row:
                cell.number_format = '#,##0.00;[Red](#,##0.00)'
                cell.alignment = Alignment(horizontal='right')
        detail = book.create_sheet(self.env._('Account Contribution Summary'))
        detail.append([self.env._('Account Code'), self.env._('Account Name'), self.env._('Counterparty'), self.env._('Line No.'), headers[2], headers[3]])
        account_model = self.env['account.account']
        partner_model = self.env['res.partner']
        for key, amounts in sorted(data['details'].items()):
            if report_type == 'balance':
                account_id, partner_id, code = key
                partner = partner_model.browse(partner_id)
                partner_name = partner.display_name if partner else ''
            else:
                account_id, code = key
                partner_name = ''
            account = account_model.browse(account_id)
            detail.append([
                account.code, account.name, partner_name, code,
                *[wizard.currency_id.round(value) for value in amounts],
            ])
            for cell in detail[detail.max_row][:3]:
                cell.data_type = 's'
        for cell in detail[1]:
            cell.font = Font(bold=True)
        detail.freeze_panes = 'E2'
        for key, width in [('A', 19), ('B', 43), ('C', 36), ('D', 10), ('E', 20), ('F', 20)]:
            detail.column_dimensions[key].width = width
        for worksheet in book.worksheets:
            for row in worksheet:
                for cell in row:
                    if isinstance(cell.value, str):
                        cell.data_type = 's'
        stream = io.BytesIO()
        book.save(stream)
        return BinaryBytes(stream.getvalue())

    @api.model
    def _make_cash_xlsx(self, data):
        book = Workbook()
        sheet = book.active
        sheet.title = self.env._('Cash Flow Statement')
        sheet.append([self.env._('Company'), data['company'], self.env._('Report Date'), data['date_to']])
        sheet.append([self.env._('Company Currency'), data['currency'], self.env._('Reporting Scheme'), data['scheme']])
        sheet.append([])
        sheet.append([self.env._('Line No.'), self.env._('Line Item'), *data['headers']])
        for row in data['rows']:
            sheet.append([row['code'], row['name'], *[float(value) for value in row['amounts']]])
        for cell in sheet[4]:
            cell.font = Font(bold=True)
        sheet.freeze_panes = 'C5'
        for key, width in [('A', 10), ('B', 66), ('C', 20), ('D', 20)]:
            sheet.column_dimensions[key].width = width
        for row in sheet.iter_rows(min_row=5, min_col=3, max_col=4):
            for cell in row:
                cell.number_format = '#,##0.00;[Red](#,##0.00)'
        for row in sheet:
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
        stream = io.BytesIO()
        book.save(stream)
        return BinaryBytes(stream.getvalue())
