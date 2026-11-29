def protect_existing_order_links(env):
    orders = env["sale.order"].sudo()
    orders.search([("b2b_website_id", "!=", False), ("b2b_mail_website_id", "=", False)])._b2b_protect_portal_links()
    buyers = env["res.users"].sudo().with_context(active_test=False).search([("b2b_website_id", "!=", False)])
    orders._b2b_protect_buyer_orders(buyers)
