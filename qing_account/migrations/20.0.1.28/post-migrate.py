from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {'lang': 'en_US'})
    profile = env.ref('qing_account.bank_profile_standard', raise_if_not_found=False)
    old_name = '标准 CSV（收入正、支出负）'
    if not profile or profile.name != old_name:
        return

    names = {'en_US': 'Standard CSV (Positive Income, Negative Expense)'}
    if env['res.lang']._lang_get('zh_CN'):
        names['zh_CN'] = old_name
    profile.update_field_translations('name', names)
