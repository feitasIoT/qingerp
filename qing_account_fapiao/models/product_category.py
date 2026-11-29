from odoo import api, fields, models


class ProductCategory(models.Model):
    _inherit = 'product.category'

    qing_fapiao_eligible = fields.Boolean(compute='_compute_qing_fapiao_eligible')

    @api.depends_context('company')
    def _compute_qing_fapiao_eligible(self):
        for category in self:
            category.qing_fapiao_eligible = self.env.company.qing_cn_fiscal_company

    qing_fapiao_tax_classification_id = fields.Many2one(
        'qing.fapiao.tax.classification', string='Tax Classification', ondelete='restrict',
        domain="[('invoicing_allowed', '=', True)]",
        help='Default tax classification for products in this category and its child categories.')

    def _qing_get_fapiao_tax_classification(self):
        self.ensure_one()
        category = self
        while category:
            if category.qing_fapiao_tax_classification_id:
                return category.qing_fapiao_tax_classification_id
            category = category.parent_id
        return self.env['qing.fapiao.tax.classification']
