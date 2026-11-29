from odoo import models

from ..services.camt import is_camt


class BankImport(models.TransientModel):
    _inherit = 'qing.bank.import'

    def _qing_bank_file_handlers(self):
        handlers = super()._qing_bank_file_handlers()
        handlers['camt'] = ('CAMT.053', 'qing.bank.import.camt')
        return handlers

    def _qing_detect_bank_file_format(self, content):
        if is_camt(content):
            return 'camt'
        return super()._qing_detect_bank_file_format(content)
