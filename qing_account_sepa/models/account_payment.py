from odoo import api, fields, models
from odoo.exceptions import UserError


class AccountPayment(models.Model):
    _inherit = 'account.payment'

    qing_sepa_batch_id = fields.Many2one(
        'qing.sepa.batch', string='SEPA Export', copy=False, readonly=True,
        index='btree_not_null', check_company=True, ondelete='restrict',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if any('qing_sepa_batch_id' in vals for vals in vals_list):
            raise UserError(self.env._("Generate the SEPA file to link a payment to an export."))
        context = dict(self.env.context)
        context.pop('default_qing_sepa_batch_id', None)
        return super(AccountPayment, self.with_context(context)).create(vals_list)

    def write(self, vals):
        if 'qing_sepa_batch_id' in vals:
            raise UserError(self.env._("Generate the SEPA file to link a payment to an export."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_exported_payment(self):
        if self.qing_sepa_batch_id:
            raise UserError(self.env._("A payment included in a SEPA export cannot be deleted."))

    def _qing_link_sepa_export(self, batch):
        self.check_access('write')
        if self.qing_sepa_batch_id:
            raise UserError(self.env._("At least one payment is already included in a SEPA export."))
        super().write({'qing_sepa_batch_id': batch.id})
