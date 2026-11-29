from urllib.parse import urlencode, urlsplit, urlunsplit

from odoo import api, fields, models
from odoo.fields import Domain


class SaleOrder(models.Model):
    _inherit = "sale.order"

    _b2b_request_unique = models.Constraint(
        "UNIQUE(company_id, partner_id, b2b_request_id)",
        "This ordering request already has a quotation.",
    )

    def _b2b_is_storefront_cart(self):
        self.ensure_one()
        return self.state == "draft" and self.website_id and not self.b2b_website_id

    def _b2b_current_ordering_website(self, *, include_inactive=False):
        self.ensure_one()
        if self._b2b_is_storefront_cart():
            return self.env["website"]
        # Match the ordering history: exact buyer contact and selling company.
        users = self.env["res.users"].sudo().with_context(active_test=not include_inactive)
        domain = Domain("partner_id", "=", self.partner_id.id) & Domain(
            "b2b_company_id", "=", self.company_id.id,
        ) & Domain("b2b_website_id.company_id", "=", self.company_id.id)
        if not include_inactive:
            domain &= Domain("b2b_website_id.b2b_enabled", "=", True)
        buyers = users.search(domain, order="id")
        sites = buyers.filtered(lambda buyer: buyer._is_portal()).b2b_website_id
        if self.b2b_website_id and self.b2b_website_id in sites:
            return self.b2b_website_id
        return sites[:1]

    def _b2b_protect_portal_links(self):
        for order in self.sudo().filtered(lambda order: not order.b2b_mail_website_id):
            website = order._b2b_current_ordering_website(include_inactive=True) or order.b2b_website_id
            if website:
                # Invalidate legacy links, including the hash used by portal chatter.
                order.write({"b2b_mail_website_id": website.id, "access_token": False})

    @api.model
    def _b2b_protect_buyer_orders(self, buyers):
        orders = self.sudo()
        domain = Domain.OR([
            Domain("partner_id", "=", partner.id) & Domain("company_id", "in", users.b2b_company_id.ids)
            for partner, users in buyers.filtered("b2b_website_id").grouped("partner_id").items()
        ])
        orders.search(domain & Domain("b2b_mail_website_id", "=", False))._b2b_protect_portal_links()

    def _b2b_ordering_url(self, website, *, native=False):
        self.ensure_one()
        query = {"order": self.id}
        if native:
            query["native"] = 1
        base = urlsplit(website.domain or website.get_base_url())
        return urlunsplit((base.scheme, base.netloc, "/b2b", urlencode(query), ""))

    def _portal_ensure_token(self):
        self.ensure_one()
        if self.sudo().b2b_mail_website_id:
            return False
        return super()._portal_ensure_token()

    def _get_share_url(self, redirect=False, signup_partner=False, pid=None, share_token=True):
        self.ensure_one()
        if self.sudo().b2b_mail_website_id:
            return super()._get_share_url(redirect=redirect, share_token=False)
        return super()._get_share_url(redirect=redirect, signup_partner=signup_partner, pid=pid, share_token=share_token)

    @api.model
    def _get_thread_with_access(self, thread_id, **kwargs):
        if self.sudo().browse(thread_id).exists().b2b_mail_website_id:
            kwargs = {key: value for key, value in kwargs.items() if key not in ("hash", "pid", "token")}
        return super()._get_thread_with_access(thread_id, **kwargs)

    def _notify_get_recipients_groups(self, message, model_description):
        groups = super()._notify_get_recipients_groups(message, model_description)
        if self and (website := self._b2b_current_ordering_website()):
            url = self._b2b_ordering_url(website)
            for _, _, options in groups:
                if options.get("has_button_access"):
                    options.setdefault("button_access", {})["url"] = url
        return groups

    def _has_to_be_signed(self):
        self.ensure_one()
        return not self.b2b_website_id and super()._has_to_be_signed()

    def _has_to_be_paid(self):
        self.ensure_one()
        if self.b2b_website_id and self.state in ("draft", "sent"):
            return False
        return super()._has_to_be_paid()

    def _is_confirmation_amount_reached(self):
        self.ensure_one()
        if self.b2b_website_id and self.state in ("draft", "sent"):
            return False
        return super()._is_confirmation_amount_reached()

    b2b_checkout_digest = fields.Char(copy=False, readonly=True)
    b2b_mail_website_id = fields.Many2one("website", copy=False, readonly=True, ondelete="restrict")
    b2b_request_id = fields.Char(copy=False, readonly=True)
    b2b_website_id = fields.Many2one("website", string="B2B Ordering Website",
                                    copy=False, readonly=True, ondelete="restrict", index=True)

    @api.model_create_multi
    def create(self, vals_list):
        orders = super().create(vals_list)
        orders._b2b_protect_portal_links()
        return orders

    def write(self, values):
        result = super().write(values)
        if {"partner_id", "company_id", "website_id", "b2b_website_id", "state"}.intersection(values):
            self._b2b_protect_portal_links()
        return result

    def get_portal_url(self, suffix=None, report_type=None, download=None, query_string=None, anchor=None, share_token=True):
        return super().get_portal_url(
            suffix, report_type, download, query_string, anchor,
            share_token=share_token and not self.sudo().b2b_mail_website_id,
        )
