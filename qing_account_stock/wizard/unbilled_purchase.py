import csv
import hashlib
import io
import json

from markupsafe import Markup

from odoo import fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.binary import BinaryBytes


MAX_PURCHASE_LINES = 1000


class UnbilledPurchase(models.TransientModel):
    _name = 'qing.unbilled.purchase'
    _description = 'Received and Unbilled Purchase Check'

    def _source_lines(self):
        self.ensure_one()
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(self.env._('Only accounting managers can check received and unbilled purchases.'))
        self.check_access('write')
        if self.company_id != self.env.company:
            raise UserError(self.env._('Switch to the wizard company before regenerating the purchase check.'))
        self.partner_ids.check_access('read')
        self.order_ids.check_access('read')
        if any(p.company_id and p.company_id != self.company_id for p in self.partner_ids):
            raise UserError(self.env._('The counterparty cannot belong to another company.'))
        if any(o.company_id != self.company_id for o in self.order_ids):
            raise UserError(self.env._('The purchase order cannot belong to another company.'))
        domain = [('company_id', '=', self.company_id.id), ('state', 'in', ['purchase', 'done']),
                  ('display_type', '=', False), ('product_id.is_storable', '=', True)]
        if self.partner_ids:
            domain.append(('partner_id', 'in', self.partner_ids.ids))
        if self.order_ids:
            domain.append(('order_id', 'in', self.order_ids.ids))
        lines = self.env['purchase.order.line'].search(domain, order='order_id, id', limit=MAX_PURCHASE_LINES + 1)
        if len(lines) > MAX_PURCHASE_LINES:
            raise UserError(self.env._('More than 1,000 purchase lines match. Narrow the scope by vendor or purchase order.'))
        # Related sources must all be readable; never silently undercount bills.
        lines.move_ids.check_access('read')
        lines.invoice_lines.check_access('read')
        lines.invoice_lines.move_id.check_access('read')
        return lines

    def _rows(self):
        rows = []
        for line in self._source_lines():
            bills = line.invoice_lines.filtered(lambda l: l.move_id.state == 'posted'
                and l.move_type in ('in_invoice', 'in_refund'))
            if any(l.company_id != self.company_id or l.product_id != line.product_id for l in bills):
                raise UserError(self.env._('A linked bill has a different company or product. Verify the source documents.'))
            invoiced = sum(l.product_uom_id._compute_quantity(l.quantity, line.uom_id, round=False)
                * (-1 if l.move_type == 'in_refund' else 1) for l in bills)
            received = line.qty_received
            gap = received - invoiced
            if line.uom_id.is_zero(gap) and not self.include_balanced:
                continue
            unit_price = line.price_subtotal / line.product_qty if line.product_qty else None
            reference = line.currency_id.round(max(gap, 0) * unit_price) if unit_price is not None else None
            status = self.env._('Received and Unbilled') if line.uom_id.compare(gap, 0) > 0 else (
                self.env._('Billed Beyond Net Receipts (Including Pending Credits)') if line.uom_id.compare(gap, 0) < 0 else self.env._('Quantities Match'))
            rows.append({'line': line, 'received': received, 'invoiced': invoiced, 'gap': gap,
                'reference': reference, 'status': status, 'bills': bills.move_id,
                'pickings': line.move_ids.filtered(lambda m: m.state == 'done').picking_id})
        return rows

    def _fingerprint_rows(self, rows):
        data = []
        for row in sorted(rows, key=lambda item: item['line'].id):
            line = row['line']
            data.append([line.id, str(line.write_date), row['received'], row['invoiced'],
                row['gap'], row['reference'], line.currency_id.id,
                [(m.id, str(m.write_date), m.state) for m in line.move_ids.sorted('id')],
                [(l.id, str(l.write_date), l.move_id.state, str(l.move_id.write_date))
                 for l in line.invoice_lines.sorted('id')]])
        return hashlib.sha256(json.dumps(data, ensure_ascii=True).encode()).hexdigest()

    def _render(self, rows):
        headers = [self.env._('Purchase Order / Line'), self.env._('Vendor'), self.env._('Product'), self.env._('Unit'), self.env._('Net Received'), self.env._('Net Billed (Posted)'),
                   self.env._('Quantity Difference'), self.env._('Currency'), self.env._('Estimated Unbilled Amount'), self.env._('Status'), self.env._('Receipts / Returns'), self.env._('Vendor Bills / Credits')]

        def links(records, model):
            return Markup('、').join(Markup('<a href="/odoo/%s/%s">%s</a>')
                % (model, r.id, r.display_name) for r in records)

        body = []
        for row in rows:
            line = row['line']
            values = [links(line.order_id, 'purchase.order') + Markup(' / %s') % line.id,
                line.partner_id.display_name, line.product_id.display_name, line.uom_id.display_name,
                row['received'], row['invoiced'], row['gap'], line.currency_id.name,
                row['reference'] if row['reference'] is not None else self.env._('Cannot Calculate'), row['status'],
                links(row['pickings'], 'stock.picking'), links(row['bills'], 'account.move')]
            body.append(Markup('<tr>%s</tr>') % Markup('').join(Markup('<td>%s</td>') % v for v in values))
        return (Markup(self.env._(
            '<p>Generated at %s (UTC). %s lines. Estimated amounts use the discounted, tax-exclusive purchase '
            'unit price in its original currency. They do not represent accrual entries or tax invoice '
            'balances.</p>'
        ))
            % (fields.Datetime.now(), len(rows)) + Markup('<div class="table-responsive"><table class="table table-bordered" style="min-width: 1500px"><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>')
            % (Markup('').join(Markup('<th>%s</th>') % h for h in headers), Markup('').join(body)))

    def _csv(self, rows):
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow([self.env._('Company'), self.env._('Purchase Order'), self.env._('Purchase Line ID'), self.env._('Vendor'), self.env._('Product'), self.env._('Unit'), self.env._('Net Received'), self.env._('Net Billed (Posted)'),
                         self.env._('Quantity Difference'), self.env._('Currency'), self.env._('Estimated Unbilled Amount'), self.env._('Status'), self.env._('Receipts / Returns'), self.env._('Vendor Bills/Credits')])
        for row in rows:
            line = row['line']
            values = [self.company_id.display_name, line.order_id.name, line.id, line.partner_id.display_name,
                line.product_id.display_name, line.uom_id.display_name, row['received'], row['invoiced'],
                row['gap'], line.currency_id.name, row['reference'], row['status'],
                ', '.join(row['pickings'].mapped('name')), ', '.join(row['bills'].mapped('name'))]
            writer.writerow(["'" + value if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@'))
                             else value for value in values])
        return ('\ufeff' + stream.getvalue()).encode('utf-8')

    company_id = fields.Many2one('res.company', string='Company', default=lambda self: self.env.company, required=True, readonly=True)
    include_balanced = fields.Boolean(string='Include Lines with Matching Quantities')
    order_ids = fields.Many2many('purchase.order', string='Purchase Order')
    partner_ids = fields.Many2many('res.partner', string='Vendor')
    result = fields.Html(string='Purchase Check Results', readonly=True)
    result_file = fields.Binary(string='Download Purchase Check CSV', readonly=True, attachment=False)
    result_filename = fields.Char(default='unbilled-purchases.csv', readonly=True)

    def action_generate(self):
        rows = self._rows()
        self.write({'result': self._render(rows), 'result_file': BinaryBytes(self._csv(rows))})
        return {'type': 'ir.actions.act_window', 'name': self.env._('Received and Unbilled Purchase Check'),
                'res_model': self._name, 'res_id': self.id, 'view_mode': 'form', 'target': 'new'}

    def write(self, values):
        if {'company_id', 'partner_ids', 'order_ids', 'include_balanced'} & values.keys():
            values = dict(values, result=False, result_file=False)
        return super().write(values)

    def action_create_batch(self):
        self.ensure_one()
        batch = self.env['qing.accrual.batch']._from_wizard(self)
        return {'type': 'ir.actions.act_window', 'name': self.env._('Accrual Preparation Batch'),
                'res_model': batch._name, 'res_id': batch.id, 'view_mode': 'form'}
