from urllib.parse import urlencode

from odoo import http
from odoo.exceptions import ValidationError
from odoo.http import request

from odoo.addons.portal.controllers.mail import MailController
from odoo.addons.sale.controllers.portal import PaymentPortal
from odoo.addons.website_sale.controllers.payment import PaymentPortal as ShopPaymentPortal
from odoo.addons.website_sale.controllers.sale import CustomerPortal


def _ordering_confirmation_restricted(order_id):
    order = request.env["sale.order"].sudo().browse(order_id).exists()
    return order.b2b_website_id and order.state in ("draft", "sent")


def _portal_mutation_allowed(order_id):
    order = request.env["sale.order"].sudo().browse(order_id).exists()
    user = request.env.user
    return not order.b2b_mail_website_id or user._is_internal() or user.partner_id == order.partner_id


def _legacy_destination(order_id):
    order = request.env["sale.order"].sudo().browse(order_id).exists()
    if not order.b2b_mail_website_id:
        return None
    user = request.env.user
    if not user._is_public() and order.with_user(user).has_access("read"):
        return None
    if website := order._b2b_current_ordering_website():
        return order._b2b_ordering_url(website)
    return "/web/login?" + urlencode({"redirect": order.access_url})


class B2BSalePortal(CustomerPortal):
    @http.route()
    def portal_order_page(self, order_id, access_token=None, **kwargs):
        if access_token and (destination := _legacy_destination(order_id)):
            return request.redirect(destination, local=False, code=303)
        if _ordering_confirmation_restricted(order_id):
            kwargs.pop("payment_amount", None)
            kwargs.pop("payment_token", None)
        return super().portal_order_page(order_id, access_token=access_token, **kwargs)

    @http.route()
    def portal_quote_document(self, order_id, document_id, access_token=None):
        return super().portal_quote_document(order_id, document_id, access_token)

    @http.route()
    def portal_quote_accept(self, order_id, access_token=None, name=None, signature=None):
        if not _portal_mutation_allowed(order_id):
            return {"error": request.env._("This quotation cannot be signed from this account.")}
        return super().portal_quote_accept(order_id, access_token, name, signature)

    @http.route()
    def portal_quote_decline(self, order_id, access_token=None, decline_message=None, **kwargs):
        if not _portal_mutation_allowed(order_id):
            return request.not_found()
        return super().portal_quote_decline(order_id, access_token, decline_message, **kwargs)


class B2BSaleMail(MailController):
    @classmethod
    def _redirect_to_record(cls, model, res_id, access_token=None, **kwargs):
        if model == "sale.order" and res_id and access_token and (destination := _legacy_destination(res_id)):
            return request.redirect(destination, local=False, code=303)
        return super()._redirect_to_record(model, res_id, access_token=access_token, **kwargs)


class B2BSalePayment(PaymentPortal):
    @http.route()
    def portal_order_transaction(self, order_id, access_token, **kwargs):
        if _ordering_confirmation_restricted(order_id) or not _portal_mutation_allowed(order_id):
            raise ValidationError(request.env._("This quotation cannot be paid from this account."))
        return super().portal_order_transaction(order_id, access_token, **kwargs)


class B2BShopPayment(ShopPaymentPortal):
    @http.route()
    def shop_payment_transaction(self, order_id, access_token, amount=None, **kwargs):
        if _ordering_confirmation_restricted(order_id) or not _portal_mutation_allowed(order_id):
            raise ValidationError(request.env._("This quotation cannot be paid from this account."))
        return super().shop_payment_transaction(order_id, access_token, amount, **kwargs)
