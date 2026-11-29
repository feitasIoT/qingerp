from odoo import api, SUPERUSER_ID

from odoo.addons.qing_b2b_sale.hooks import protect_existing_order_links


def migrate(cr, version):
    protect_existing_order_links(api.Environment(cr, SUPERUSER_ID, {}))
