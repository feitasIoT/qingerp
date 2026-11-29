from odoo import api, fields, models
from odoo.exceptions import UserError


class FinancialReport(models.AbstractModel):
    _name = 'qing.financial.report'
    _description = 'Financial Statement Read Service'

    def _trial_balance_wizard(self, date_from=False, date_to=False):
        values = {}
        if date_from:
            values['date_from'] = date_from
        if date_to:
            values['date_to'] = date_to
        return self.env['qing.trial.balance'].create(values)

    def _trial_balance_report(self, date_from=False, date_to=False):
        wizard = self._trial_balance_wizard(date_from, date_to)
        data = wizard._report_data()
        rows = [
            {
                'code': row['code'],
                'name': row['name'],
                'amounts': [wizard._amount(row[key]) for key in (
                    'opening_debit', 'opening_credit', 'debit', 'credit',
                    'closing_debit', 'closing_credit',
                )],
            }
            for row in data['rows']
        ]
        totals = [wizard._amount(data['totals'][key]) for key in (
            'opening_debit', 'opening_credit', 'debit', 'credit',
            'closing_debit', 'closing_credit',
        )]
        return {
            'status': 'ready',
            'report_type': 'trial_balance',
            'company': wizard.company_id.display_name,
            'currency': wizard.currency_id.name,
            'date_from': str(wizard.date_from),
            'date_to': str(wizard.date_to),
            'generated_at': str(fields.Datetime.now()),
            'headers': wizard._headers(),
            'rows': rows,
            'totals': totals,
            'differences': [wizard._amount(value) for value in data['differences']],
            'difference_label': self.env._('Opening / period / closing debit-credit difference'),
            'empty': not bool(rows),
            'empty_message': self.env._('No posted ledger entries were found for the selected date range.'),
        }

    @api.model
    def open_trial_balance_lines(self, date_from=False, date_to=False):
        wizard = self._trial_balance_wizard(date_from, date_to)
        return wizard.action_open_lines()

    @api.model
    def get_report(self, report_type, date_to=False, report_mode='monthly', date_from=False):
        if report_type != 'trial_balance':
            raise UserError(self.env._('Select a supported financial statement.'))
        return self._trial_balance_report(date_from, date_to)

    @api.model
    def export_csv(self, report_type, date_to, report_mode='monthly', date_from=False):
        if report_type != 'trial_balance':
            raise UserError(self.env._('Select a supported financial statement.'))
        wizard = self._trial_balance_wizard(date_from, date_to)
        wizard.action_generate()
        return {
            'type': 'ir.actions.act_url',
            'target': 'download',
            'url': '/web/content/%s/%s/result_file/%s?download=true' % (
                wizard._name, wizard.id, wizard.result_filename,
            ),
        }
