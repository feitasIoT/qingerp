from odoo import models

from ..services.ofx import is_ofx


class BankImport(models.TransientModel):
    _inherit = 'qing.bank.import'

    def _qing_bank_file_handlers(self):
        handlers = super()._qing_bank_file_handlers()
        handlers['ofx'] = ('OFX / QFX', 'qing.bank.import.ofx')
        return handlers

    def _qing_detect_bank_file_format(self, content):
        if is_ofx(content):
            return 'ofx'
        return super()._qing_detect_bank_file_format(content)
