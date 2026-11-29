from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    qing_cn_profit_closing_revision = fields.Integer(readonly=True)

    def _qing_cn_lock_profit_closing(self):
        self.ensure_one()
        self.lock_for_update(allow_referencing=True)
        # Advance the row version so competing repeatable-read snapshots retry
        # before generating a closing for another month of the same company.
        self.env.cr.execute("""
            UPDATE res_company
               SET qing_cn_profit_closing_revision = COALESCE(qing_cn_profit_closing_revision, 0) + 1
             WHERE id = %s
        """, [self.id])
        self.invalidate_recordset(['qing_cn_profit_closing_revision'])
