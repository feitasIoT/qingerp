from odoo import models


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    def _qing_excluded_menu_xmlids(self):
        excluded = super()._qing_excluded_menu_xmlids()
        if not self.env.company.qing_cn_fiscal_company:
            excluded.update({
                'qing_account_fapiao.menu_fapiao_root',
                'qing_account_fapiao_service.menu_qing_fapiao_service_connection',
            })
        return excluded
