from odoo import api, fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    qing_cn_fiscal_company = fields.Boolean(compute='_compute_qing_cn_fiscal_company', store=True)

    @api.depends('account_fiscal_country_id.code', 'country_id', 'partner_id.country_id.code')
    def _compute_qing_cn_fiscal_company(self):
        for company in self:
            country = company.account_fiscal_country_id or company.country_id
            company.qing_cn_fiscal_company = country.code == 'CN'
