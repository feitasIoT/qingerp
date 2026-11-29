from collections import defaultdict

from odoo import api, models


BALANCE_GROUPS = ('asset', 'liability', 'equity')
PROFIT_GROUPS = ('income', 'expense')


class AccountTypeStatement(models.AbstractModel):
    _name = 'qing.account.type.statement'
    _description = 'Account Type Statement Calculator'

    def _group_balances(self, domain):
        grouped = self.env['account.move.line']._read_group(
            domain, ['account_id'], ['balance:sum'],
        )
        accounts = defaultdict(list)
        for account, balance in grouped:
            accounts[account.internal_group].append((account, balance))
        return accounts

    def _account_rows(self, accounts, factor, currency):
        return [
            (account.code, account.name, currency.round(balance * factor))
            for account, balance in sorted(accounts, key=lambda item: (item[0].code or '', item[0].id))
            if not currency.is_zero(balance)
        ]

    def _groups(self, totals, groups, labels, currency):
        rows = []
        sums = {}
        for group in groups:
            # Debit balances are positive for assets and expenses.
            factor = 1 if group in ('asset', 'expense') else -1
            accounts = self._account_rows(totals[group], factor, currency)
            sums[group] = currency.round(sum(balance for _, _, balance in accounts))
            rows.append(('', labels[group], sums[group]))
            rows.extend(accounts)
        return rows, sums

    @api.model
    def _balance_sheet(self, domain, date_to, company):
        currency = company.currency_id
        fiscal_start = company.compute_fiscalyear_dates(date_to)['date_from']
        groups = dict(asset=self.env._('Total Assets'), liability=self.env._('Total Liabilities'),
                      equity=self.env._('Posted Equity'))
        totals = self._group_balances(domain)
        rows, sums = self._groups(totals, BALANCE_GROUPS, groups, currency)
        profit_domain = domain + [('account_id.internal_group', 'in', PROFIT_GROUPS)]
        Line = self.env['account.move.line']
        opening = Line._read_group(profit_domain + [('date', '<', fiscal_start)], [], ['balance:sum'])
        current = Line._read_group(profit_domain + [('date', '>=', fiscal_start)], [], ['balance:sum'])
        prior_earnings = currency.round(-(opening[0][0] or 0.0)) if opening else 0.0
        current_earnings = currency.round(-(current[0][0] or 0.0)) if current else 0.0
        equity = currency.round(sums['equity'] + prior_earnings + current_earnings)
        total_liabilities_equity = currency.round(sums['liability'] + equity)
        rows.extend([
            ('', self.env._('Prior Years’ Unclosed Earnings'), prior_earnings),
            ('', self.env._('Current Fiscal Year Unclosed Earnings'), current_earnings),
            ('', self.env._('Total Equity'), equity),
            ('', self.env._('Total Liabilities and Equity'), total_liabilities_equity),
            ('', self.env._('Balance Difference'), currency.round(sums['asset'] - total_liabilities_equity)),
        ])
        return rows

    @api.model
    def _profit_and_loss(self, domain, currency):
        groups = dict(income=self.env._('Total Income'), expense=self.env._('Total Expenses'))
        rows, sums = self._groups(self._group_balances(domain), PROFIT_GROUPS, groups, currency)
        rows.append(('', self.env._('Net Profit or Loss'), currency.round(sums['income'] - sums['expense'])))
        return rows
