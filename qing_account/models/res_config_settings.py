from datetime import timedelta

from odoo import fields, models
from odoo.exceptions import AccessError, UserError


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    qing_fx_provider = fields.Selection(related='company_id.qing_fx_provider', readonly=False)
    qing_fx_last_quote_date = fields.Date(related='company_id.qing_fx_last_quote_date', readonly=True)

    def action_qing_import_ecb_rates(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(self.env._('Only accounting managers can import exchange rates.'))
        company = self.company_id
        if company != self.env.company or company.parent_id or company.qing_fx_provider != 'ecb':
            raise UserError(self.env._('Save the ECB provider in the current parent accounting company before importing.'))
        today = fields.Date.today()
        quotes = company._qing_download_ecb_rates()
        count, latest = company._qing_apply_ecb_rates(quotes, today - timedelta(days=89), today)
        return self._qing_notify(
            self.env._('Created %(count)s missing rates. The latest ECB quote is dated %(date)s.',
                       count=count, date=latest),
            title=self.env._('ECB Exchange Rates'),
            notification_type='success',
            reload=True,
        )
