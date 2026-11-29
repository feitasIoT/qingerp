from odoo import api, models
from odoo.http import request


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    def load_web_menus(self, debug):
        # The menu HTTP request has no ORM context from the web client. Match the
        # company selector, after checking every cookie value against this user.
        if request:
            cookie = request.httprequest.cookies.get('cids', '')
            selectors = cookie.replace(',', '-').split('-')
            allowed_ids = {str(company_id): company_id for company_id in self.env.user._get_company_ids()}
            if all(selector in allowed_ids for selector in selectors):
                self = self.with_context(allowed_company_ids=[allowed_ids[selector] for selector in selectors])
        return super().load_web_menus(debug)

    def _qing_excluded_menu_xmlids(self):
        return set()

    @api.model
    def load_menus(self, debug):
        menus = super().load_menus(debug)
        excluded_xmlids = self._qing_excluded_menu_xmlids()
        if not excluded_xmlids:
            return menus

        pending = [menu_id for menu_id, menu in menus.items() if menu.get('xmlid') in excluded_xmlids]
        if not pending:
            return menus

        hidden_ids = set()
        while pending:
            menu_id = pending.pop()
            hidden_ids.add(menu_id)
            pending.extend(menus[menu_id]['children'])

        # The native menu dictionary is cached across all companies of this user.
        return {
            menu_id: dict(menu, children=[child for child in menu['children'] if child not in hidden_ids])
            for menu_id, menu in menus.items()
            if menu_id not in hidden_ids
        }
