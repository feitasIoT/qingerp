"""Resolve the first-company settings shared by QingERP installation entry points."""

import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pytz import country_timezones


CHINA_MODULES = ('qing_account_cn', 'qing_account_reports_cn', 'qing_address_cn')
COUNTRY_CODE = re.compile(r'[A-Z]{2}')
LANGUAGE_CODE = re.compile(r'[a-z]{2,3}(?:_[A-Z]{2}|_[0-9]{3})?')
TEMPLATE_CODE = re.compile(r'[a-z0-9_]+')
DEFAULT_CHINA_CHART = 'cn'
FORMAL_MODULES = (
    'qing_web_ui', 'qing_partner', 'qing_product', 'qing_sale', 'qing_purchase',
    'qing_sale_purchase', 'qing_stock', 'qing_account_reports', 'qing_service_client',
    'qing_sale_stock', 'qing_account_stock',
)


@dataclass(frozen=True)
class RegionProfile:
    code: str
    country_code: str
    language: str
    timezone: str
    template: str | None

    def install_modules(self, common_modules):
        if self.code == 'china':
            return list(dict.fromkeys([*common_modules, *CHINA_MODULES]))
        return [name for name in common_modules if name not in CHINA_MODULES]


def resolve_region(country_code=None, language=None, timezone=None, template=None):
    country_code = (country_code or 'CN').upper()
    if not COUNTRY_CODE.fullmatch(country_code):
        raise ValueError('Country must be a two-letter ISO code.')

    china = country_code == 'CN'
    if not language:
        language = 'zh_CN' if china else 'en_US'
    if not LANGUAGE_CODE.fullmatch(language):
        raise ValueError('Language must be an Odoo locale code.')

    if not timezone:
        zones = country_timezones.get(country_code, ())
        timezone = 'Asia/Shanghai' if china else (zones[0] if len(zones) == 1 else 'UTC')
    try:
        ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValueError('Timezone must be an IANA timezone name.') from error

    if template and not TEMPLATE_CODE.fullmatch(template):
        raise ValueError('Invalid chart of accounts template code.')

    return RegionProfile(
        'china' if china else 'international',
        country_code, language, timezone, template or (DEFAULT_CHINA_CHART if china else None),
    )


def configure_company_chart(company, profile):
    """Select a native chart while the company still has an empty ledger."""
    if company.country_id.code != profile.country_code:
        raise ValueError('The company country differs from the selected region.')

    Chart = company.env['account.chart.template'].with_company(company)
    templates = Chart._get_chart_template_mapping()
    local = {name for name, item in templates.items() if item['country_id'] == company.country_id.id}
    if profile.template:
        if profile.template not in local and (local or profile.template != 'generic_coa'):
            raise ValueError('The chart template does not apply to the selected country.')
        expected = profile.template
    elif company.chart_template and company.chart_template in local:
        expected = company.chart_template
    elif local:
        expected = Chart._guess_chart_template(company.country_id)
    else:
        expected = 'generic_coa'

    if company.chart_template != expected:
        if company.root_id._existing_accounting():
            raise ValueError('Changing the chart would replace existing accounting data.')
        Chart.try_loading(expected, company)
    if company.chart_template != expected or not company.currency_id:
        raise ValueError('The chart of accounts or company currency was not initialized.')
    return expected
