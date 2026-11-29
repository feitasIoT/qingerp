from odoo import models


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    def _qing_excluded_menu_xmlids(self):
        excluded = super()._qing_excluded_menu_xmlids()
        if not self.env.company.qing_cn_fiscal_company:
            names = (
                'menu_balance_sheet', 'menu_profit_statement', 'menu_cash_flow',
                'menu_financial_report_configuration', 'menu_profit_closing',
            )
            excluded.update(
                f'{module}.{name}' for module in ('qing_account_reports_cn', 'qing_account_reports') for name in names
            )
        return excluded
