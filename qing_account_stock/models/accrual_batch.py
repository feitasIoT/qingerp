from dateutil.relativedelta import relativedelta

from odoo import api, Command, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.binary import BinaryBytes

ACCRUAL_STATES = [('draft', 'Draft'), ('locked', 'Locked'),
                  ('prepared', 'Draft Entry Prepared'), ('posted', 'Posted'),
                  ('reversed', 'Reversed'), ('cancel', 'Cancelled')]


class AccrualBatch(models.Model):
    _name = 'qing.accrual.batch'
    _description = 'Accrual Preparation Batch'
    _order = 'id desc'

    def _check_manager(self):
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(self.env._('Only accounting managers can manage accrual preparation batches.'))
        self.check_access('write')
        if any(batch.company_id != self.env.company for batch in self):
            raise UserError(self.env._('Switch to the batch company before proceeding.'))

    @api.model
    def _from_wizard(self, wizard):
        rows = wizard._rows()
        if any(row['gap'] < 0 for row in rows):
            raise UserError(self.env._('Some lines were billed beyond the received quantity. Resolve them or narrow the scope.'))
        rows = [row for row in rows if row['line'].uom_id.compare(row['gap'], 0) > 0]
        if not rows or any(row['reference'] is None or row['reference'] < 0 for row in rows):
            raise UserError(self.env._('No positive unbilled purchase lines were found, or their estimated amount could not be calculated.'))
        return super().create({
            'name': self.env['ir.sequence'].next_by_code('qing.accrual.batch') or '/',
            'company_id': wizard.company_id.id, 'captured_at': fields.Datetime.now(),
            'source_line_ids': [Command.set([row['line'].id for row in rows])],
            'source_fingerprint': wizard._fingerprint_rows(rows),
            'snapshot_html': wizard._render(rows), 'snapshot_file': BinaryBytes(wizard._csv(rows)),
        })

    def _current_fingerprint(self):
        self.ensure_one()
        self.source_line_ids.check_access('read')
        wizard = self.env['qing.unbilled.purchase'].create({
            'company_id': self.company_id.id, 'include_balanced': True,
            'order_ids': [Command.set(self.source_line_ids.order_id.ids)],
        })
        if not self.source_line_ids:
            return False
        rows = [row for row in wizard._rows() if row['line'] in self.source_line_ids]
        return wizard._fingerprint_rows(rows)

    def _record_draft(self, move, snapshot):
        self.ensure_one()
        self._check_manager()
        super().write({'draft_move_id': move.id, 'entry_snapshot': snapshot, 'state': 'prepared'})

    def _lock_transition(self):
        self.ensure_one()
        self._check_manager()
        self.env.cr.execute('SELECT id FROM qing_accrual_batch WHERE id = %s FOR UPDATE', [self.id])
        self.invalidate_recordset()

    cancelled_at = fields.Datetime(string='Cancelled At', readonly=True)
    cancelled_by = fields.Many2one('res.users', string='Cancelled By', readonly=True)
    captured_at = fields.Datetime(string='Snapshot Time', readonly=True, required=True)
    company_id = fields.Many2one('res.company', string='Company', required=True, readonly=True, index=True)
    draft_move_id = fields.Many2one('account.move', string='Accrual Entry', readonly=True, ondelete='set null')
    entry_snapshot = fields.Json(string='Entry Generation Snapshot', readonly=True)
    locked_at = fields.Datetime(string='Locked At', readonly=True)
    locked_by = fields.Many2one('res.users', string='Locked By', readonly=True)
    name = fields.Char(string='Batch Number', readonly=True, required=True)
    notes = fields.Text(string='Notes')
    posted_at = fields.Datetime(string='Posted At', readonly=True)
    posted_by = fields.Many2one('res.users', string='Posted By', readonly=True)
    reversal_date = fields.Date(string='Reversal Date')
    reversal_move_id = fields.Many2one('account.move', string='Reversal Entry', readonly=True, ondelete='restrict')
    reversed_at = fields.Datetime(string='Reversed At', readonly=True)
    reversed_by = fields.Many2one('res.users', string='Reversed By', readonly=True)
    snapshot_file = fields.Binary(string='Download Batch CSV', readonly=True, attachment=False)
    snapshot_filename = fields.Char(default='accrual-batch.csv', readonly=True)
    snapshot_html = fields.Html(string='Purchase Check Snapshot', readonly=True)
    source_fingerprint = fields.Char(readonly=True)
    source_line_ids = fields.Many2many('purchase.order.line', string='Source Purchase Lines', readonly=True)
    state = fields.Selection(ACCRUAL_STATES,
                             default='draft', readonly=True, required=True, string='Status', index=True)

    @api.model_create_multi
    def create(self, vals_list):
        raise UserError(self.env._('Create the batch from the received and unbilled purchase check.'))

    def write(self, values):
        self._check_manager()
        if set(values) == {'reversal_date'} and all(batch.state == 'posted' for batch in self):
            return super().write(values)
        if set(values) - {'notes'} or any(batch.state != 'draft' for batch in self):
            raise UserError(self.env._('Only draft notes can be changed. Cancel and regenerate the batch if source data has changed.'))
        return super().write(values)

    def unlink(self):
        self._check_manager()
        if any(batch.state != 'draft' for batch in self):
            raise UserError(self.env._('Only unlocked draft batches can be deleted.'))
        return super().unlink()

    def action_lock(self):
        self.ensure_one()
        self._check_manager()
        if self.state != 'draft':
            raise UserError(self.env._('Only draft batches can be locked.'))
        if self._current_fingerprint() != self.source_fingerprint:
            raise UserError(self.env._('The source data has changed. Cancel this batch and regenerate it from the purchase check.'))
        with self.env.cr.savepoint():
            self.env['qing.accrual.source']._acquire(self)
            super().write({'state': 'locked', 'locked_at': fields.Datetime.now(), 'locked_by': self.env.uid})
        return True

    def action_check_sources(self):
        self.ensure_one()
        self._check_manager()
        fresh = self._current_fingerprint() == self.source_fingerprint
        message = self.env._('The source data matches the snapshot.') if fresh else \
            self.env._('The source data has changed. Cancel and regenerate the batch to reflect the current unbilled balances.')
        return self._qing_notify(message, title=self.env._('Source Check'),
                                 notification_type='success' if fresh else 'warning', sticky=True)

    def action_cancel(self):
        self._lock_transition()
        if self.state == 'cancel':
            return True
        if self.state in ('posted', 'reversed'):
            raise UserError(self.env._('Reverse the posted batch instead of cancelling it.'))
        if self.draft_move_id:
            self.draft_move_id._qing_discard_accrual()
        self.env['qing.accrual.source']._release(self)
        super().write({'state': 'cancel', 'cancelled_at': fields.Datetime.now(), 'cancelled_by': self.env.uid})
        return True

    def action_preview(self):
        self.ensure_one()
        self._check_manager()
        if self.state != 'locked':
            raise UserError(self.env._('Lock the accrual preparation batch first.'))
        return {'type': 'ir.actions.act_window', 'res_model': 'qing.accrual.preview',
                'view_mode': 'form', 'target': 'new', 'name': self.env._('Accrual Entry Preview'),
                'context': {'default_batch_id': self.id}}

    def action_post(self):
        self._lock_transition()
        move = self.draft_move_id
        if self.state != 'prepared' or not move or move.state != 'draft':
            raise UserError(self.env._('Only batches with a prepared draft entry can be posted.'))
        today = fields.Date.context_today(self)
        if move.date != today or self._current_fingerprint() != self.source_fingerprint:
            raise UserError(self.env._('The draft is not dated today or its source data has changed. Cancel and regenerate it.'))
        if self.company_id._get_violated_lock_dates(move.date, False, move.journal_id):
            raise UserError(self.env._('The posting date is in a locked period.'))
        snapshot = self.entry_snapshot
        expected = sorted((row[key], row['partner_id'], row['amount'] if key == 'debit_account_id' else -row['amount'])
            for row in snapshot['rows'] for key in ('debit_account_id', 'credit_account_id'))
        actual = sorted((line.account_id.id, line.partner_id.id, line.balance) for line in move.line_ids)
        if expected != actual or str(move.date) != snapshot['date'] or move.journal_id.id != snapshot['journal_id']:
            raise UserError(self.env._('The entry differs from the generation snapshot and cannot be posted.'))
        with self.env.cr.savepoint():
            move._qing_post_accrual()
            if move.state != 'posted' or str(move.date) != snapshot['date']:
                raise UserError(self.env._('The posted entry or its accounting date differs from the batch.'))
            super().write({'state': 'posted', 'posted_at': fields.Datetime.now(), 'posted_by': self.env.uid,
                'reversal_date': move.date + relativedelta(months=1, day=1)})
        return True

    def action_reverse(self):
        self._lock_transition()
        move = self.draft_move_id
        if self.state != 'posted' or not move or move.state != 'posted' or self.reversal_move_id:
            raise UserError(self.env._('Only posted batches that have never been reversed can be reversed.'))
        date = self.reversal_date
        if not date or date < move.date or date > fields.Date.context_today(self):
            raise UserError(self.env._('The reversal date must be between the original entry date and today.'))
        if self.company_id._get_violated_lock_dates(date, False, move.journal_id):
            raise UserError(self.env._('The reversal date is in a locked period.'))
        with self.env.cr.savepoint():
            reversal = move._qing_reverse_accrual(self, date)
            if reversal.state != 'posted' or reversal.date != date:
                raise UserError(self.env._('The reversal entry or its accounting date differs from the batch.'))
            self.env['qing.accrual.source']._release(self)
            super().write({'state': 'reversed', 'reversal_move_id': reversal.id,
                'reversed_at': fields.Datetime.now(), 'reversed_by': self.env.uid})
        return True
