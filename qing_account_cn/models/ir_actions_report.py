from odoo import models
from odoo.exceptions import UserError

from .ir_actions import CHINA_VOUCHER


class IrActionsReport(models.Model):
    _inherit = 'ir.actions.report'

    def _qing_cn_check_voucher_company(self, report_ref, docids):
        voucher = self.env.ref(CHINA_VOUCHER, raise_if_not_found=False)
        if not voucher or not docids or self._get_report(report_ref).id != voucher.id:
            return

        moves = self.env['account.move'].browse(docids)
        moves.check_access('read')
        if any(not company._qing_cn_applies() for company in moves.company_id):
            raise UserError(self.env._('Select only entries from companies using Chinese accounting for this voucher.'))

    def _render_qweb_pdf_prepare_streams(self, report_ref, data, res_ids=None):
        self._qing_cn_check_voucher_company(report_ref, res_ids)
        return super()._render_qweb_pdf_prepare_streams(report_ref, data, res_ids=res_ids)

    def _render_qweb_html(self, report_ref, docids, data=None):
        self._qing_cn_check_voucher_company(report_ref, docids)
        return super()._render_qweb_html(report_ref, docids, data=data)
