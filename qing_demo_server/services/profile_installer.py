"""Bootstrap only the database just created by the authenticated database controller."""
import subprocess
import sys
from pathlib import Path

from odoo import api
from odoo.api import SUPERUSER_ID
from odoo.modules.registry import Registry
from odoo.tools import config


def validate_database(env, profile):
    modules = env["ir.module.module"]
    domain = [("name", "=", "base"), ("state", "=", "installed")]
    base = modules.search(domain)
    if not base or bool(base.demo) != profile["native_demo"]:
        raise ValueError("基础模块或演示数据初始化不完整 / Base initialization incomplete")
    admin = env.ref("base.user_admin")
    company = admin.company_id
    if profile.get("language") and admin.lang != profile["language"]:
        raise ValueError("管理员语言初始化失败 / Administrator language mismatch")
    if profile.get("country_code") and company.country_id.code != profile["country_code"]:
        raise ValueError("公司国家初始化失败 / Company country mismatch")
    failure_model = env.get("ir.demo_failure")
    if failure_model is not None:
        domain = []
        failures = failure_model.search(domain)
        if failures:
            raise ValueError("演示数据加载失败 / Demo datasets failed: %s" %
                             ", ".join(failures.mapped("module_id.name")))


def install_profile(db_name, profile):
    registry = Registry(db_name)
    with registry.cursor() as cr:
        env = api.Environment(cr, SUPERUSER_ID, {})
        validate_database(env, profile)
        if not profile.get("root_module"):
            return
        company = env.ref("base.main_company")
        currency_model = env["res.currency"].with_context(active_test=False)
        domain = [("name", "=", profile["currency_code"])]
        currency = currency_model.search(domain, limit=1)
        if not currency:
            raise ValueError("Profile currency is not available")
        currency.active = True
        company.currency_id = currency
        params = env["ir.config_parameter"]
        metadata = {
            "enabled": "True", "profile": profile["code"],
            "profile_version": profile["version"], "language": profile["language"],
            "country": profile["country_code"], "currency": profile["currency_code"],
            "native_demo": "True", "status": "installing",
        }
        for key, value in metadata.items():
            params.set_str("qing_demo." + key, value)
        modules = env["ir.module.module"]
        modules.update_list()
        domain = [("name", "=", profile["root_module"])]
        root = modules.search(domain)
        if not root or root.state == "uninstallable":
            raise ValueError("Profile root module is not installable")
        root.button_install()
        cr.commit()
    registry = Registry.new(db_name, update_module=True)
    with registry.cursor() as cr:
        env = api.Environment(cr, SUPERUSER_ID, {})
        validate_database(env, profile)
        modules = env["ir.module.module"]
        domain = [("name", "=", profile["root_module"])]
        root = modules.search(domain)
        if root.state != "installed":
            raise ValueError("Profile root module failed to install")
        if env.ref("base.user_admin").company_id.currency_id.name != profile["currency_code"]:
            raise ValueError("Profile currency mismatch")
        env["ir.config_parameter"].set_str("qing_demo.status", "ready")
        cr.commit()



def install_formal_profile(db_name, profile, region):
    """Initialize a formal database with the selected chart before installing Qing modules."""
    from odoo.addons.qing_base.tools.region_profile import FORMAL_MODULES, configure_company_chart

    def install_modules(names):
        # The native installer runs outside the HTTP request's cursor and registry.
        command = [sys.executable, sys.argv[0]]
        if config['addons_path']:
            command += ['--addons-path=' + ','.join(config['addons_path'])]
        command += ['module', 'install', '-d', db_name, '-D', config['data_dir']]
        config_path = config['config']
        if config_path and Path(config_path).is_file():
            command += ['-c', config_path]
        subprocess.run([*command, *names], check=True)
        return Registry.new(db_name)

    registry = install_modules(['account'])
    with registry.cursor() as cr:
        env = api.Environment(cr, SUPERUSER_ID, {})
        validate_database(env, profile)
        admin = env.ref('base.user_admin')
        chart = configure_company_chart(admin.company_id, region)
        admin.tz = region.timezone
        cr.commit()

    names = region.install_modules(FORMAL_MODULES)
    registry = install_modules(names)
    with registry.cursor() as cr:
        env = api.Environment(cr, SUPERUSER_ID, {})
        validate_database(env, profile)
        company = env.ref('base.main_company')
        if company.country_id.code != region.country_code or company.chart_template != chart:
            raise ValueError('The formal profile did not initialize the selected chart.')
        if chart == 'cn' and company.currency_id.name != 'CNY':
            raise ValueError('The Chinese chart requires CNY as the company currency.')
        domain = [('name', 'in', names), ('state', '=', 'installed')]
        if env['ir.module.module'].search_count(domain) != len(names):
            raise ValueError('Formal profile modules were not fully installed.')
        env['ir.config_parameter'].set_str('qing_install.region', region.code)
        cr.commit()
