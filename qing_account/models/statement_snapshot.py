from odoo import api, fields, models
from odoo.exceptions import AccessError
from odoo.tools.binary import BinaryBytes


class StatementSnapshot(models.Model):
    _name = 'qing.statement.snapshot'
    _description = 'Partner Statement Snapshot'
    _order = 'id desc'

    @api.model
    def _from_wizard(self, wizard):
        wizard.ensure_one()
        data = wizard._statement_data()
        captured = fields.Datetime.now()
        return super().create({
            'name': self.env._('Statement Snapshot %s — %s') % (wizard.date_from, wizard.date_to),
            'company_id': wizard.company_id.id, 'captured_at': captured,
            'captured_by': self.env.user.id, 'captured_by_name': self.env.user.display_name,
            'date_from': wizard.date_from, 'date_to': wizard.date_to,
            'account_type': dict(wizard._fields['account_type'].selection)[wizard.account_type],
            'partner_scope': '、'.join(wizard.partner_ids.mapped('display_name')) or self.env._('All Partners'),
            'result': wizard._statement_html(data, frozen=True),
            'result_file': BinaryBytes(wizard._statement_csv(data)),
        })

    account_type = fields.Char(string='Counterparty Type', readonly=True, required=True)
    captured_at = fields.Datetime(string='Captured At', readonly=True, required=True)
    captured_by = fields.Many2one('res.users', string='Captured By', readonly=True, ondelete='restrict', required=True)
    captured_by_name = fields.Char(string='Captured By Name at the Time', readonly=True, required=True)
    company_id = fields.Many2one('res.company', string='Company', readonly=True, required=True, index=True, ondelete='restrict')
    date_from = fields.Date(string='Start Date', readonly=True, required=True)
    date_to = fields.Date(string='Cutoff Date', readonly=True, required=True)
    name = fields.Char(string='Name', readonly=True, required=True)
    partner_scope = fields.Text(string='Counterparty Scope at the Time', readonly=True, required=True)
    result = fields.Html(string='Statement and Aging Snapshot', readonly=True)
    result_file = fields.Binary(string='Download Snapshot Details (CSV)', readonly=True, attachment=False)
    result_filename = fields.Char(default='partner-statement-snapshot.csv', readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(self.env._('Save the snapshot from the partner statement wizard.'))

    def write(self, vals):
        raise AccessError(self.env._('Saved statement snapshots are immutable. Generate and save a new snapshot.'))

    def unlink(self):
        raise AccessError(self.env._('Statement snapshots cannot be deleted.'))

    def copy(self, default=None):
        raise AccessError(self.env._('Statement snapshots cannot be duplicated. Generate a new one from the wizard.'))
