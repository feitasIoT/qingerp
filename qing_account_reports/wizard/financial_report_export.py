from odoo import fields, models


class FinancialReportExport(models.TransientModel):
    _name = 'qing.financial.report.export'
    _description = 'Financial Statement Export'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    file = fields.Binary(readonly=True, attachment=False)
    filename = fields.Char(readonly=True)
    html = fields.Html(readonly=True)
