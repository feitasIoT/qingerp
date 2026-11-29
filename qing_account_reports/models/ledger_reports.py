from collections import defaultdict

from odoo import models
from odoo.exceptions import UserError


MAX_EXPORT_LINES = 10000


class LedgerReports(models.AbstractModel):
    _name = 'qing.ledger.reports'
    _description = 'General Ledger and Journal Report Calculator'

    def _period_lines(self, domain, order):
        Line = self.env['account.move.line']
        lines = Line.search(domain, order=order, limit=MAX_EXPORT_LINES + 1)
        if len(lines) > MAX_EXPORT_LINES:
            raise UserError(self.env._('Narrow the filters to at most 10,000 journal items.'))
        return lines

    def _journal_details(self, line, currency):
        return (
            str(line.date), line.move_id.name, line.journal_id.display_name,
            line.partner_id.display_name or '', line.name or '',
            currency.round(line.debit), currency.round(line.credit),
        )

    def _general_ledger(self, domain, date_from, currency):
        Line = self.env['account.move.line']
        opening = dict(Line._read_group(domain + [('date', '<', date_from)], ['account_id'], ['balance:sum']))
        lines = self._period_lines(domain + [('date', '>=', date_from)], 'account_id, date, move_id, id')
        by_account = defaultdict(list)
        for line in lines:
            by_account[line.account_id].append(line)

        rows = []
        accounts = sorted(opening.keys() | by_account.keys(), key=lambda account: (account.code or '', account.id))
        for account in accounts:
            account_columns = (account.code, account.name)
            balance = currency.round(opening.get(account, 0.0))
            account_lines = by_account[account]
            if not account_lines and currency.is_zero(balance):
                continue
            rows.append((*account_columns, '', '', '', '', self.env._('Opening Balance'), None, None, balance))
            debit = credit = 0.0
            for line in account_lines:
                balance += line.balance
                debit += line.debit
                credit += line.credit
                rows.append((*account_columns, *self._journal_details(line, currency), currency.round(balance)))
            rows.append((
                *account_columns, '', '', '', '', self.env._('Closing Balance'),
                currency.round(debit), currency.round(credit), currency.round(balance),
            ))
        return rows

    def _journal_report(self, domain, currency):
        lines = self._period_lines(domain, 'journal_id, date, move_id, id')
        rows = [
            (line.account_id.code, line.account_id.name, *self._journal_details(line, currency))
            for line in lines
        ]
        rows.append((
            '', '', '', '', '', '', self.env._('Total'),
            currency.round(sum(lines.mapped('debit'))), currency.round(sum(lines.mapped('credit'))),
        ))
        return rows
