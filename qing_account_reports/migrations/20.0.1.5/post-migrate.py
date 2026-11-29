from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    if 'qing.financial.report.scheme' in env:
        env['qing.financial.report.scheme']._bootstrap_existing_companies()
