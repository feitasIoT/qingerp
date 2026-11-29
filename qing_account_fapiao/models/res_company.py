from odoo import models
from odoo.exceptions import AccessError


class ResCompany(models.Model):
    _inherit = 'res.company'

    def _qing_check_fapiao_country(self):
        if any(not company.qing_cn_fiscal_company for company in self):
            raise AccessError(self.env._('Chinese tax invoices require a company with China as its fiscal country.'))
