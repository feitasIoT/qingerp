from markupsafe import Markup

from odoo import Command, fields, models
from odoo.exceptions import UserError


class AccrualPreview(models.TransientModel):
    _name = 'qing.accrual.preview'
    _description = 'Accrual Entry Preview'

    def _rows(self):
        self.ensure_one()
        batch = self.batch_id
        batch._check_manager()
        if batch.state != 'locked':
            raise UserError(self.env._('Lock the accrual preparation batch first.'))
        if batch._current_fingerprint() != batch.source_fingerprint:
            raise UserError(self.env._('The source data has changed. Cancel the old batch and regenerate it.'))
        company = batch.company_id
        credit = self.liability_account_id
        credit.check_access('read')
        if not credit or company not in credit.company_ids or not credit.active or credit.account_type != 'liability_current':
            raise UserError(self.env._(
                'Select an active current-liability account in this company for accrued liabilities. Exclude '
                'accounts payable.'
            ))
        wizard = self.env['qing.unbilled.purchase'].create({
            'order_ids': [Command.set(batch.source_line_ids.order_id.ids)],
        })
        result = []
        for row in wizard._rows():
            line = row['line']
            if line not in batch.source_line_ids:
                continue
            if line.currency_id != company.currency_id:
                raise UserError(self.env._('This preview supports accruals only when the purchase currency matches the company currency.'))
            valuation = line.product_id.categ_id.property_stock_valuation_account_id or company.account_stock_valuation_id
            debit = valuation.account_stock_variation_id or company.expense_account_id
            (valuation | debit).check_access('read')
            if not valuation or not valuation.active or company not in valuation.company_ids or not debit or company not in debit.company_ids or not debit.active or debit == valuation or debit.account_type not in ('expense', 'expense_direct_cost'):
                raise UserError(self.env._(
                    'Check the stock valuation and stock variation or expense accounts. The preview does not debit the '
                    'inventory account directly.'
                ))
            amount = company.currency_id.round(row['reference'])
            if amount <= 0:
                raise UserError(self.env._('Some accrual sources have zero or negative amounts. Check the purchase prices.'))
            result.append({'source': line, 'debit': debit, 'credit': credit, 'amount': amount})
        if not result:
            raise UserError(self.env._('There are no accrual sources to preview.'))
        return result

    batch_id = fields.Many2one('qing.accrual.batch', string='Preparation Batch', required=True, readonly=True)
    company_id = fields.Many2one(related='batch_id.company_id', string='Company')
    entry_date = fields.Date(string='Accounting Date', default=fields.Date.context_today)
    journal_id = fields.Many2one('account.journal', string='Accrual Journal', domain="[('company_id', '=', company_id), ('type', '=', 'general')]")
    liability_account_id = fields.Many2one('account.account', string='Accrued Liability Account', required=True,
        domain="[('company_ids', 'in', [company_id]), ('active', '=', True), ('account_type', '=', 'liability_current')]")
    result = fields.Html(string='Journal Entry Preview', readonly=True)

    def action_preview(self):
        rows = self._rows()
        precision = self.company_id.currency_id.decimal_places
        body = Markup('').join(Markup('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>') % (
            row['source'].order_id.name, row['source'].partner_id.display_name,
            row['debit'].display_name, row['credit'].display_name, f"{row['amount']:.{precision}f}") for row in rows)
        self.result = Markup(self.env._(
            '<p>Previewed at %s (UTC). Company currency: %s. Debit and credit totals: %s each.</p><table '
            'class="table table-bordered"><thead><tr><th>Purchase '
            'Order</th><th>Vendor</th><th>Debit</th><th>Credit</th><th>Amount</th></tr></thead><tbody>%s</tbody></table>'
        )) % (
            fields.Datetime.now(), self.company_id.currency_id.name, f"{sum(row['amount'] for row in rows):.{precision}f}", body)
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'target': 'new', 'name': self.env._('Accrual Entry Preview')}

    def write(self, values):
        if {'batch_id', 'liability_account_id'} & values.keys():
            values = dict(values, result=False)
        return super().write(values)

    def action_create_draft(self):
        self.ensure_one()
        batch = self.batch_id
        batch._check_manager()
        self.env.cr.execute('SELECT id FROM qing_accrual_batch WHERE id = %s FOR UPDATE', [batch.id])
        batch.invalidate_recordset(['state', 'draft_move_id'])
        rows = self._rows()
        today = fields.Date.context_today(self)
        captured_date = fields.Datetime.context_timestamp(self, batch.captured_at).date()
        if self.entry_date != today or captured_date != today:
            raise UserError(self.env._(
                "Create today's draft from today's snapshot. Current balances cannot be backdated to a historical "
                'closing date.'
            ))
        journal = self.journal_id
        journal.check_access('read')
        if not journal or journal.company_id != self.company_id or journal.type != 'general' or not journal.active:
            raise UserError(self.env._('Select an active miscellaneous journal in this company.'))
        if journal.currency_id and journal.currency_id != self.company_id.currency_id:
            raise UserError(self.env._('The accrual journal currency must match the company currency.'))
        if self.company_id._get_violated_lock_dates(self.entry_date, False, journal):
            raise UserError(self.env._('The accounting date is in a locked period. Check the lock dates.'))
        lines = []
        snapshot = {'date': str(self.entry_date), 'journal_id': journal.id,
                    'currency_id': self.company_id.currency_id.id, 'rows': []}
        for row in rows:
            source = row['source']
            partner = source.partner_id
            for account, debit, credit in [(row['debit'], row['amount'], 0), (row['credit'], 0, row['amount'])]:
                lines.append(Command.create({'account_id': account.id, 'partner_id': partner.id,
                    'name': '%s / %s' % (batch.name, source.order_id.name), 'debit': debit, 'credit': credit}))
            snapshot['rows'].append({'purchase_line_id': source.id, 'partner_id': partner.id,
                'debit_account_id': row['debit'].id, 'credit_account_id': row['credit'].id, 'amount': row['amount']})
        with self.env.cr.savepoint():
            move = self.env['account.move']._qing_create_accrual(batch, {
                'company_id': self.company_id.id, 'journal_id': journal.id, 'date': self.entry_date,
                'ref': batch.name, 'move_type': 'entry', 'auto_post': 'no', 'line_ids': lines})
            batch._record_draft(move, snapshot)
        return {'type': 'ir.actions.act_window', 'res_model': 'account.move', 'res_id': move.id,
                'view_mode': 'form', 'target': 'current'}
