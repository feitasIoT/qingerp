from urllib.parse import urlsplit

from odoo import models
from odoo.http import request


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    @classmethod
    def _b2b_portal_destination(cls, buyer, rule_args, login_complete):
        order_id = rule_args.get("order_id")
        if order_id:
            order = request.env["sale.order"].sudo().browse(order_id).exists()
            website = buyer.b2b_website_id
            if order and order.partner_id == buyer.partner_id and order.company_id == website.company_id:
                base = urlsplit(order._b2b_ordering_url(website))
                same_host = base.netloc == request.httprequest.host
                return order._b2b_ordering_url(website, native=same_host)
        return super()._b2b_portal_destination(buyer, rule_args, login_complete)
