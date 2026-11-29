from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestEcbExchangeRate(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.usd = cls.env.ref('base.USD')
        cls.gbp = cls.env.ref('base.GBP')
        cls.eur = cls.env.ref('base.EUR')
        cls.cny = cls.env.ref('base.CNY')
        (cls.usd | cls.gbp | cls.eur | cls.cny).active = True
        cls.Company = cls.env['res.company']
        cls.Rate = cls.env['res.currency.rate']
        cls.uk = cls.Company.create({
            'name': 'ECB UK Test', 'currency_id': cls.gbp.id, 'qing_fx_provider': 'ecb',
        })
        cls.china = cls.Company.create({
            'name': 'ECB China Test', 'currency_id': cls.cny.id, 'qing_fx_provider': 'ecb',
        })
        cls.sample_date = date(2026, 10, 21)

    def _data(self, day=None):
        return {day or self.sample_date: {
            'EUR': Decimal('1'), 'GBP': Decimal('0.8'), 'USD': Decimal('1.12'), 'CNY': Decimal('7.19'),
        }}

    def _apply(self, company, quotes=None):
        return company._qing_apply_ecb_rates(quotes or self._data(), self.sample_date, self.sample_date)

    def _existing(self, company, currency):
        return self.Rate.search([
            ('company_id', '=', company.id), ('currency_id', '=', currency.id), ('name', '=', self.sample_date),
        ])

    def test_parse_quotes_and_reject_malformed_payloads(self):
        frame = (
            '<Envelope xmlns="http://www.gesmes.org/xml/2002-08-01" '
            'xmlns:e="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">'
            '<e:Cube><e:Cube time="2026-10-21"><e:Cube currency="USD" rate="%s"/>'
            '</e:Cube></e:Cube></Envelope>'
        )
        self.assertEqual(self.Company._qing_parse_ecb_rates((frame % '1.125').encode()), {
            self.sample_date: {'EUR': Decimal(1), 'USD': Decimal('1.125')},
        })
        for value in ('-2', '0', 'Infinity', 'NaN', '9e-15000'):
            with self.assertRaisesRegex(UserError, 'invalid exchange rate feed'):
                self.Company._qing_parse_ecb_rates((frame % value).encode())
        for payload in (b'<bad/>', b'<!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///nonexistent">]><x>&xxe;</x>'):
            with self.assertRaises(UserError):
                self.Company._qing_parse_ecb_rates(payload)

    def test_company_cross_rate_respects_native_base_and_is_idempotent(self):
        self.Rate.create({'name': self.sample_date, 'currency_id': self.gbp.id, 'company_id': self.uk.id, 'rate': 0.4})
        self.assertEqual(self._apply(self.uk), (3, self.sample_date))
        self.assertAlmostEqual(self._existing(self.uk, self.usd).rate, 0.56)
        self.assertAlmostEqual(self.gbp._convert(800, self.usd, self.uk, self.sample_date), 1120)
        self.assertEqual(self._existing(self.uk, self.usd).qing_rate_source, 'ecb')
        self.assertEqual(self._apply(self.uk), (0, self.sample_date))
        self.assertEqual(self._apply(self.china), (3, self.sample_date))
        self.assertAlmostEqual(self.cny._convert(719, self.usd, self.china, self.sample_date), 112)
        self.assertEqual(self.uk.qing_fx_last_quote_date, self.sample_date)

    def test_existing_rates_and_manual_corrections_are_preserved(self):
        manual = self.Rate.create({
            'name': self.sample_date, 'currency_id': self.usd.id, 'company_id': self.uk.id, 'rate': 1.52,
        })
        self.Rate.create({
            'name': self.sample_date, 'currency_id': self.eur.id, 'company_id': False, 'rate': 0.99,
        })
        self.assertEqual(self._apply(self.uk), (1, self.sample_date))
        self.assertFalse(self._existing(self.uk, self.eur))
        self.assertEqual(manual.rate, 1.52)
        imported = self._existing(self.uk, self.cny)
        imported.rate = 9.01
        self.assertFalse(imported.qing_rate_source)
        self.assertEqual(self._apply(self.uk), (0, self.sample_date))
        self.assertEqual(imported.rate, 9.01)
        with self.assertRaises(AccessError):
            imported.qing_rate_source = 'ecb'

    def test_cron_downloads_once_and_keeps_companies_separate(self):
        day = fields.Date.today() - timedelta(days=1)
        disabled = self.Company.create({'name': 'Manual rates only', 'currency_id': self.gbp.id})
        with patch.object(type(self.Company), '_qing_download_ecb_rates', return_value=self._data(day)) as download:
            self.Company._cron_qing_update_ecb_rates()
        download.assert_called_once()
        self.assertEqual(self.uk.qing_fx_last_quote_date, day)
        self.assertEqual(self.china.qing_fx_last_quote_date, day)
        self.assertFalse(disabled.qing_fx_last_quote_date)
        self.assertFalse(self.Rate.search_count([('company_id', '=', disabled.id)]))

    def test_missing_company_quote_and_branch_provider(self):
        quotes = self._data()
        del quotes[self.sample_date]['GBP']
        with self.assertRaisesRegex(UserError, 'No ECB quote'), self.cr.savepoint():
            self._apply(self.uk, quotes)
        self.assertFalse(self.uk.qing_fx_last_quote_date)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.Company.create({
                'name': 'ECB branch', 'parent_id': self.uk.id, 'qing_fx_provider': 'ecb',
            })
