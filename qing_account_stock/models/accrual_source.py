from odoo import api, fields, models
from odoo.exceptions import UserError


class AccrualSource(models.Model):
    _name = 'qing.accrual.source'
    _description = 'Accrual Batch Source Reservation'

    _purchase_line_unique = models.Constraint('UNIQUE(purchase_line_id)', 'Another batch has locked this purchase line. Cancel that batch first.')

    @api.model
    def _acquire(self, batch):
        batch._check_manager()
        domain = [('purchase_line_id', 'in', batch.source_line_ids.ids)]
        if self.search_count(domain):
            raise UserError(self.env._('Other batches have locked some purchase lines. Cancel those batches first.'))
        # The database uniqueness constraint also arbitrates concurrent locks.
        return super().create([{'batch_id': batch.id, 'purchase_line_id': line.id}
                               for line in batch.source_line_ids])

    @api.model
    def _release(self, batch):
        batch._check_manager()
        domain = [('batch_id', '=', batch.id)]
        claims = self.search(domain)
        return super(AccrualSource, claims).unlink()

    batch_id = fields.Many2one('qing.accrual.batch', required=True, ondelete='cascade', readonly=True)
    company_id = fields.Many2one(related='batch_id.company_id', store=True, index=True)
    purchase_line_id = fields.Many2one('purchase.order.line', required=True, ondelete='restrict', readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        raise UserError(self.env._('Lock an accrual batch to reserve its source lines.'))

    def write(self, values):
        raise UserError(self.env._('Source reservations cannot be edited directly.'))

    def unlink(self):
        raise UserError(self.env._('Cancel the batch to release its source reservations.'))
