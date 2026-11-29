from odoo import api, models


class ResUsers(models.Model):
    _inherit = "res.users"

    def _b2b_profile(self, website):
        profile = super()._b2b_profile(website)
        salesperson = self.env["qing.b2b.checkout"]._follow_up(website, self.sudo().partner_id)[1].sudo()
        if salesperson:
            # The same work contact the native customer portal shows next to an order.
            contact = salesperson.partner_id
            profile["salesperson"] = {"name": contact.name or "", "email": contact.email or "", "phone": contact.phone or ""}
        return profile


    @api.model_create_multi
    def create(self, vals_list):
        buyers = super().create(vals_list)
        self.env["sale.order"]._b2b_protect_buyer_orders(buyers.sudo())
        return buyers

    def write(self, values):
        if not {"b2b_website_id", "b2b_company_id", "active", "partner_id"}.intersection(values):
            return super().write(values)
        orders = self.env["sale.order"]
        orders._b2b_protect_buyer_orders(self.sudo())
        result = super().write(values)
        orders._b2b_protect_buyer_orders(self.sudo())
        return result
