from collections import defaultdict

from odoo import models
from odoo.exceptions import UserError
from odoo.fields import Domain

from .ledger_reports import MAX_EXPORT_LINES


class TaxSummary(models.AbstractModel):
    _name = 'qing.tax.summary'
    _description = 'Posted Tax Summary Calculator'

    def _source_lines(self, range_domain):
        Line = self.env['account.move.line'].with_context(active_test=False)
        tax_domain = (
            Domain('tax_ids', '!=', False)
            | Domain('tax_line_id', '!=', False)
            | Domain('tax_tag_ids.applicability', '=', 'taxes')
        )
        domain = Domain(range_domain) & Line._get_tax_exigible_domain() & tax_domain
        lines = Line.search(domain, limit=MAX_EXPORT_LINES + 1)
        if len(lines) > MAX_EXPORT_LINES:
            raise UserError(self.env._('Narrow the period to at most 10,000 tax journal items.'))
        return lines

    def _sum_by_tax(self, lines, chosen_tax):
        buckets = defaultdict(lambda: [0.0, 0.0, set()])
        for line in lines:
            due = line.move_id.always_tax_exigible or line.move_id.tax_cash_basis_rec_id
            originator = line.tax_line_id
            if originator and (due or originator.tax_exigibility != 'on_payment'):
                if not chosen_tax or chosen_tax == originator:
                    buckets[originator][1] += line.balance
                    buckets[originator][2].add(line.id)

            taxes = line.tax_ids.flatten_taxes_hierarchy()
            for tax in taxes:
                if chosen_tax and tax != chosen_tax:
                    continue
                if due or tax.tax_exigibility != 'on_payment':
                    buckets[tax][0] += line.balance
                    buckets[tax][2].add(line.id)
        return buckets

    def _sum_by_tag(self, lines, chosen_tag):
        buckets = defaultdict(lambda: [0.0, 0.0, set()])
        tags = lines.tax_tag_ids.filtered(lambda tag: tag.applicability == 'taxes')
        if chosen_tag:
            tags &= chosen_tag
        tag_signs = {tag: (-1 if tag.balance_negate else 1) for tag in tags}
        for line in lines:
            for tag in line.tax_tag_ids & tags:
                column = 1 if line.tax_line_id else 0
                buckets[tag][column] += line.balance * tag_signs[tag]
                buckets[tag][2].add(line.id)
        return buckets

    def _summary(self, range_domain, currency, *, by_tag, tax, tag):
        lines = self._source_lines(range_domain)
        buckets = self._sum_by_tag(lines, tag) if by_tag else self._sum_by_tax(lines, tax)
        rows = [
            (key.display_name, currency.round(base), currency.round(amount), len(line_ids))
            for key, (base, amount, line_ids) in sorted(buckets.items(), key=lambda item: (item[0].display_name, item[0].id))
        ]
        return rows, sorted({line_id for _, _, ids in buckets.values() for line_id in ids})
