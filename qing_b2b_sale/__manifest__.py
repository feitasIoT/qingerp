{
    "name": "Qing B2B Sales",
    "summary": "Buyer catalog, quotations and repeat orders",
    "version": "20.0.1.0.6",
    "category": "Sales",
    "author": "Qingdao Ohm Network Technology Co., Ltd.",
    "website": "https://www.qingsolution.com/",
    "license": "LGPL-3",
    "depends": ["qing_b2b_base", "qing_sale", "qing_website_sale"],
    "data": ["data/utm_source.xml", "views/view_website_form.xml"],
    "application": True,
    "post_init_hook": "protect_existing_order_links",
}
