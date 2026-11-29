from odoo import api, models


CHINA_VOUCHER = 'l10n_cn.account_voucher_cn'
CHINA_OPENING_ACTIONS = (
    'qing_account_cn.action_check_opening_entries',
    'qing_account_cn.action_compare_opening_balances',
)


class IrActions(models.Model):
    _inherit = 'ir.actions.actions'

    @api.model
    def get_bindings(self, model_name):
        bindings = super().get_bindings(model_name)
        if model_name != 'account.move' or self.env.company._qing_cn_applies():
            return bindings

        for binding_type, xmlids in (('report', (CHINA_VOUCHER,)), ('action', CHINA_OPENING_ACTIONS)):
            hidden_ids = {
                action.id for xmlid in xmlids
                if (action := self.env.ref(xmlid, raise_if_not_found=False))
            }
            if binding_type in bindings:
                bindings[binding_type] = [action for action in bindings[binding_type] if action['id'] not in hidden_ids]
        return bindings
