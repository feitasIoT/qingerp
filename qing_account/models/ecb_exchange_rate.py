from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import logging

from lxml import etree
import requests

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


_logger = logging.getLogger(__name__)
ECB_URL = 'https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml'
ECB_NS = '{http://www.ecb.int/vocabulary/2002-08-01/eurofxref}'
ECB_MAX_BYTES = 512 * 1024
ECB_IMPORT_TOKEN = object()
SOURCE_CONTEXT = 'qing_ecb_import_token'
RATE_FIELDS = {'name', 'currency_id', 'company_id', 'rate', 'company_rate', 'inverse_company_rate'}


class ResCurrencyRate(models.Model):
    _inherit = 'res.currency.rate'

    qing_rate_source = fields.Selection([('ecb', 'European Central Bank')], readonly=True, copy=False,
                                      string='Rate Source')

    @api.model_create_multi
    def create(self, values_list):
        if self.env.context.get(SOURCE_CONTEXT) is not ECB_IMPORT_TOKEN and (
            any('qing_rate_source' in values for values in values_list)
            or 'default_qing_rate_source' in self.env.context
        ):
            raise AccessError(self.env._('Automatic rate sources are assigned by the provider.'))
        return super().create(values_list)

    def write(self, values):
        if self.env.context.get(SOURCE_CONTEXT) is not ECB_IMPORT_TOKEN:
            if 'qing_rate_source' in values:
                raise AccessError(self.env._('Automatic rate sources are assigned by the provider.'))
            if RATE_FIELDS & values.keys():
                values = dict(values, qing_rate_source=False)
        return super().write(values)


class ResCompany(models.Model):
    _inherit = 'res.company'

    qing_fx_provider = fields.Selection(
        [('manual', 'Manual'), ('ecb', 'European Central Bank')], default='manual', required=True,
        string='Exchange Rate Provider', groups='account.group_account_manager',
    )
    qing_fx_last_quote_date = fields.Date(readonly=True, copy=False, string='Last ECB Quote Date',
                                        groups='account.group_account_manager')

    @api.constrains('qing_fx_provider', 'parent_id')
    def _check_qing_fx_provider(self):
        if any(company.parent_id and company.qing_fx_provider == 'ecb' for company in self):
            raise ValidationError(self.env._('Set the exchange rate provider on the parent accounting company.'))

    @api.model
    def _qing_parse_ecb_rates(self, payload):
        try:
            tree = etree.fromstring(payload, parser=etree.XMLParser(resolve_entities=False, no_network=True))
            if tree.getroottree().docinfo.doctype:
                raise ValueError('Unexpected document type')
            quotes = {}
            for node in tree.iterfind(f'.//{ECB_NS}Cube[@time]'):
                day = date.fromisoformat(node.attrib['time'])
                if day in quotes:
                    raise ValueError('Duplicate rate date')
                rates = {'EUR': Decimal(1)}
                for child in node.findall(f'{ECB_NS}Cube'):
                    code = child.attrib['currency']
                    rate = Decimal(child.attrib['rate'])
                    if len(code) != 3 or not code.isascii() or not code.isalpha() or not code.isupper() or code in rates:
                        raise ValueError('Invalid currency code')
                    if not rate.is_finite() or not Decimal('0.000000001') <= rate < 10 ** 9:
                        raise ValueError('Invalid exchange rate')
                    rates[code] = rate
                if len(rates) == 1:
                    raise ValueError('Missing ECB quotes')
                quotes[day] = rates
            if not quotes:
                raise ValueError('Missing ECB rate dates')
        except (etree.XMLSyntaxError, ValueError, KeyError, InvalidOperation) as error:
            raise UserError(self.env._('The European Central Bank returned an invalid exchange rate feed.')) from error
        return quotes

    @api.model
    def _qing_download_ecb_rates(self):
        try:
            with requests.get(ECB_URL, timeout=(5, 15), stream=True, allow_redirects=False) as response:
                if response.status_code != requests.codes.ok:
                    raise requests.HTTPError(str(response.status_code))
                payload = bytearray()
                for chunk in response.iter_content(chunk_size=16384):
                    payload.extend(chunk)
                    if len(payload) > ECB_MAX_BYTES:
                        raise UserError(self.env._('The European Central Bank exchange rate feed is too large.'))
        except requests.RequestException as error:
            raise UserError(self.env._('Unable to download exchange rates from the European Central Bank.')) from error
        return self._qing_parse_ecb_rates(bytes(payload))

    def _qing_apply_ecb_rates(self, quotes, date_from, date_to):
        self.ensure_one()
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset(['qing_fx_provider', 'currency_id', 'qing_fx_last_quote_date'])
        if self.parent_id or self.qing_fx_provider != 'ecb':
            raise UserError(self.env._('Enable the European Central Bank provider on the parent accounting company.'))

        company_currency = self.currency_id
        company_code = company_currency.name
        eligible_dates = sorted(day for day, rates in quotes.items() if date_from <= day <= date_to and company_code in rates)
        if not eligible_dates:
            raise UserError(self.env._('No ECB quote for %(currency)s was found between %(start)s and %(end)s.',
                                       currency=company_code, start=date_from, end=date_to))

        rates = self.env['res.currency.rate']
        currencies = self.env['res.currency'].search([('id', '!=', company_currency.id)])
        available = {code for day in eligible_dates for code in quotes[day]}
        currencies = currencies.filtered(lambda currency: currency.name in available)
        existing = {
            (rate.name, rate.currency_id.id)
            for rate in rates.search([
                ('name', 'in', eligible_dates), ('currency_id', 'in', currencies.ids),
                ('company_id', 'in', [False, self.id]),
            ])
        }
        values_list = []
        for day in eligible_dates:
            values = quotes[day]
            # Native rates can use an existing technical base different from 1.
            # Store units per reference unit so native conversions get the ECB cross-rate.
            technical_base = company_currency._get_rates(self, day)[company_currency.id][0]
            for currency in currencies:
                if currency.name not in values or (day, currency.id) in existing:
                    continue
                factor = values[currency.name] / values[company_code]
                values_list.append({
                    'name': day, 'currency_id': currency.id, 'company_id': self.id,
                    'rate': float(factor) * technical_base, 'qing_rate_source': 'ecb',
                })
        if values_list:
            rates.with_context(**{SOURCE_CONTEXT: ECB_IMPORT_TOKEN}).create(values_list)
        latest = eligible_dates[-1]
        if not self.qing_fx_last_quote_date or latest > self.qing_fx_last_quote_date:
            self.write({'qing_fx_last_quote_date': latest})
        return len(values_list), latest

    @api.model
    def _cron_qing_update_ecb_rates(self):
        companies = self.sudo().search([('parent_id', '=', False), ('qing_fx_provider', '=', 'ecb')])
        if not companies:
            return
        try:
            quotes = self._qing_download_ecb_rates()
        except UserError as error:
            _logger.warning('ECB rate download failed: %s', error)
            return
        today = fields.Date.today()
        for company in companies:
            try:
                with self.env.cr.savepoint():
                    start = max(today - timedelta(days=89),
                                company.qing_fx_last_quote_date or today - timedelta(days=7))
                    company.with_company(company)._qing_apply_ecb_rates(quotes, start, today)
            except UserError as error:
                _logger.warning('ECB rates not updated for company %s: %s', company.id, error)
