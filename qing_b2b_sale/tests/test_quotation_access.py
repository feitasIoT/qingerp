from odoo import Command
from odoo.tests import TransactionCase, tagged

from odoo.addons.qing_api.api import ApiError


@tagged("post_install", "-at_install")
class TestB2BQuotationAccess(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        env["res.config.settings"].create({"group_product_pricelist": True}).execute()
        company = env.company
        website_values = {
            "name": "B2B Quotation Test",
            "company_id": company.id,
            "b2b_enabled": True,
            "b2b_salesperson_id": env.user.id,
        }
        if "warehouse_id" in env["website"]._fields:
            warehouse = env["stock.warehouse"].search([("company_id", "=", company.id)], limit=1)
            website_values["warehouse_id"] = warehouse.id
        cls.website = env["website"].create(website_values)
        cls.customer = env["res.partner"].create({"name": "Quote Customer", "is_company": True})
        cls.owner = cls._portal_user("quote-owner")
        cls.peer = cls._portal_user("quote-peer", cls.website)
        cls.product = env["product.product"].create({"name": "Quote Item", "list_price": 20})

    @classmethod
    def _portal_user(cls, login, website=None):
        partner = cls.env["res.partner"].create({"name": login, "parent_id": cls.customer.id})
        return cls.env["res.users"].with_context(no_reset_password=True).create({
            "login": login,
            "partner_id": partner.id,
            "group_ids": [Command.set(cls.env.ref("base.group_portal").ids)],
            "b2b_website_id": website.id if website else False,
        })

    def _quote(self, *, mobile=False, partner=None):
        return self.env["sale.order"].create({
            "partner_id": (partner or self.owner.partner_id).id,
            "require_signature": True,
            "b2b_website_id": self.website.id if mobile else False,
            "order_line": [Command.create({"product_id": self.product.id, "price_unit": 20})],
        })

    def test_grant_and_restore_keep_old_tokens_retired(self):
        manual = self._quote()
        self.assertTrue(manual._portal_ensure_token())
        self.owner.b2b_website_id = self.website
        self.assertEqual(manual.b2b_mail_website_id, self.website)
        self.assertFalse(manual.access_token)
        self.assertTrue(manual._has_to_be_signed())
        self.owner.action_b2b_restore_portal()
        self.assertFalse(self.owner.b2b_website_id)
        self.assertTrue(self.owner.active)
        self.assertTrue(manual.with_user(self.owner).has_access("read"))
        self.assertFalse(manual._portal_ensure_token())
        self.assertNotIn("access_token", manual.get_portal_url())

    def test_other_buyer_cannot_cancel_and_confirmed_order_stays_confirmed(self):
        self.owner.b2b_website_id = self.website
        mobile = self._quote(mobile=True)
        self.assertFalse(mobile._has_to_be_signed())
        self.assertFalse(mobile._is_confirmation_amount_reached())
        service = self.env["qing.b2b.checkout"]
        with self.assertRaises(ApiError):
            service.with_user(self.peer)._cancel_quotation(self.website, mobile.id)
        self.assertEqual(mobile.state, "draft")
        mobile.action_confirm()
        self.assertEqual(mobile.state, "sale")
        with self.assertRaises(ApiError):
            service.with_user(self.owner)._cancel_quotation(self.website, mobile.id)
        self.assertEqual(mobile.state, "sale")

    def test_cancel_my_unconfirmed_quote_and_retry(self):
        self.owner.b2b_website_id = self.website
        quote = self._quote(mobile=True)
        service = self.env["qing.b2b.checkout"].with_user(self.owner)
        result = service._cancel_quotation(self.website, quote.id)
        self.assertEqual(result["state"], "cancel")
        self.assertFalse(result["can_cancel"])
        self.assertEqual(service._cancel_quotation(self.website, quote.id)["state"], "cancel")
        self.owner.action_b2b_disable_portal()
        self.assertFalse(self.owner.active)
        self.assertFalse(self.owner.b2b_website_id)
        self.assertFalse(quote._portal_ensure_token())
