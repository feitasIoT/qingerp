from markupsafe import Markup

from odoo import fields, models
from odoo.exceptions import AccessError, UserError


class AccrualClosing(models.TransientModel):
    _name = 'qing.accrual.closing'
    _description = 'Accrual Closing Check'

    def _check_scope(self):
        self.ensure_one()
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(self.env._('Only accounting managers can run the accrual closing check.'))
        if self.company_id != self.env.company:
            raise UserError(self.env._('Switch to the closing check company.'))

    def _issues(self):
        self._check_scope()
        today = fields.Date.context_today(self)
        domain = [('company_id', '=', self.company_id.id), ('state', 'in', ['draft', 'locked', 'prepared', 'posted'])]
        batches = self.env['qing.accrual.batch'].search(domain, limit=1001, order='id')
        if len(batches) > 1000:
            raise UserError(self.env._('More than 1,000 batches are pending. Clear drafts or process them in batches before running the check.'))
        issues = []
        for batch in batches:
            if batch.state in ('draft', 'locked', 'prepared'):
                issues.append((batch, self.env._('The batch has not been posted. Review and process it or cancel it.')))
                continue
            move = batch.draft_move_id
            if not move or move.state != 'posted' or batch.reversal_move_id:
                issues.append((batch, self.env._('Review the mismatch between the batch status and the journal entry status.')))
            if not batch.reversal_date:
                issues.append((batch, self.env._('Set the missing reversal date.')))
            elif move and batch.reversal_date < move.date:
                issues.append((batch, self.env._('Set a reversal date on or after the original entry date.')))
            elif batch.reversal_date <= today:
                issues.append((batch, self.env._('The reversal is due. Open the batch to reverse it.')))
        return batches, issues

    company_id = fields.Many2one('res.company', string='Company', required=True, readonly=True,
        default=lambda self: self.env.company)
    result = fields.Html(string='Check Results', readonly=True)

    def action_check(self):
        batches, issues = self._issues()
        body = Markup('').join(Markup('<tr><td><a href="/odoo/qing.accrual.batch/%s">%s</a></td><td>%s</td></tr>') %
            (batch.id, batch.name, message) for batch, message in issues)
        self.result = Markup(self.env._(
            '<p>Checked at %s (UTC). Company batches checked: %s. Issues: %s.</p><p>%s</p><table class="table '
            'table-bordered"><thead><tr><th>Batch</th><th>Issue to '
            'Review</th></tr></thead><tbody>%s</tbody></table>'
        )) % (
                fields.Datetime.now(), len(batches), len(issues),
                self.env._('Resolve the following issues and run the check again.') if issues else self.env._('This check found no accrual batch issues. Complete the other period-end checks separately.'), body)
        return {'type': 'ir.actions.act_window', 'name': self.env._('Accrual Closing Check'),
            'res_model': self._name, 'res_id': self.id, 'view_mode': 'form', 'target': 'new'}

    def write(self, values):
        if 'company_id' in values:
            values = dict(values, result=False)
        return super().write(values)
