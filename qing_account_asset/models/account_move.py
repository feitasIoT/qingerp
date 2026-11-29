from odoo import api, fields, models
from odoo.exceptions import UserError


SCHEDULE_WRITE = object()
SCHEDULE_FIELDS = frozenset({'qing_schedule_id', 'qing_schedule_period'})


class AccountMove(models.Model):
    _inherit = 'account.move'

    _qing_schedule_period_unique = models.Constraint(
        'UNIQUE(qing_schedule_id, qing_schedule_period)',
        'A recognition period may be generated only once for each schedule.',
    )

    qing_schedule_id = fields.Many2one(
        'qing.account.schedule', string='Accounting Schedule', index='btree_not_null',
        copy=False, readonly=True, check_company=True, ondelete='restrict',
    )
    qing_schedule_period = fields.Integer(string='Schedule Period', copy=False, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('qing_schedule_write') is SCHEDULE_WRITE:
            return super().create(vals_list)
        if any(SCHEDULE_FIELDS.intersection(vals) for vals in vals_list):
            raise UserError(self.env._("Generate schedule entries from the asset or deferral."))
        context = {key: value for key, value in self.env.context.items() if key not in {
            'default_qing_schedule_id', 'default_qing_schedule_period',
        }}
        return super(AccountMove, self.with_context(context)).create(vals_list)

    def write(self, vals):
        if SCHEDULE_FIELDS.intersection(vals):
            raise UserError(self.env._("The origin and period of a schedule entry are fixed."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_schedule_entries(self):
        if self.qing_schedule_id and self.env.context.get('qing_schedule_write') is not SCHEDULE_WRITE:
            raise UserError(self.env._("Cancel the accounting schedule to remove its unposted entries."))
