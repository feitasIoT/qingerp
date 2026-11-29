import re
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from lxml import etree

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.bank_account_number import validate_iban
from odoo.tools.binary import BinaryBytes


SEPA_NAMESPACE = 'urn:iso:std:iso:20022:tech:xsd:pain.001.001.09'
# EPC409-09 v8.0. These jurisdictions require postal addresses and include
# SEPA members that the bundled Odoo country group may not yet list.
SEPA_NON_EEA = frozenset({
    'AD', 'AL', 'CH', 'GB', 'GG', 'GI', 'IM', 'JE', 'MC', 'MD', 'ME', 'MK', 'PM', 'RS', 'SM', 'VA',
})
SEPA_BIC = re.compile(r'[A-Z]{4}[A-Z]{2}[A-Z0-9]{2}(?:[A-Z0-9]{3})?')
SEPA_MAX_AMOUNT = Decimal('999999999.99')
EXPORT_FIELDS = frozenset({'exported_at', 'exported_by_id', 'file_data', 'file_name', 'name', 'state'})


def _element(parent, name, value=None, **attributes):
    child = etree.SubElement(parent, etree.QName(SEPA_NAMESPACE, name), **attributes)
    if value is not None:
        child.text = str(value)
    return child


class SepaBatch(models.Model):
    _name = 'qing.sepa.batch'
    _description = 'SEPA Credit Transfer Export'
    _order = 'id desc'
    _check_company_auto = True

    def _check_export_access(self):
        self.check_access('write')
        if not self.env.user.has_group('account.group_account_manager') or any(
            batch.company_id != self.env.company for batch in self
        ):
            raise AccessError(self.env._("An accounting manager in the current company must generate the SEPA file."))

    def _validate_bank_account(self, bank, sepa_codes):
        if not bank or not bank.active or bank.company_id and bank.company_id != self.company_id:
            raise UserError(self.env._("Select an active bank account available to the current company."))
        iban = validate_iban(self.env, bank.account_number).upper()
        bic = (bank.bank_bic or '').strip().upper()
        if iban[:2] not in sepa_codes or bic and (not SEPA_BIC.fullmatch(bic) or bic[4:6] not in sepa_codes):
            raise UserError(self.env._("Use an IBAN and any BIC from the SEPA area."))
        return iban, bic

    def _validate_text(self, value, limit, description):
        value = (value or '').strip()
        if not value or len(value) > limit or any(
            ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF or ord(char) in (0xFFFE, 0xFFFF) for char in value
        ):
            raise UserError(self.env._("%(field)s must contain between 1 and %(limit)s valid characters.",
                                      field=description, limit=limit))
        return value

    def _get_payment_rows(self, payer_iban, payer_bic, sepa_codes):
        payments = self.payment_ids.sorted('id')
        if not payments:
            raise UserError(self.env._("Select payments to include in the SEPA file."))
        payments.check_access('write')
        payer_country = payer_bic[4:6] or payer_iban[:2]
        rows = []
        for payment in payments:
            if (payment.company_id != self.company_id or payment.journal_id != self.journal_id
                    or payment.payment_type != 'outbound' or payment.currency_id != self.currency_id
                    or payment.move_id.state != 'posted' or payment.state != 'paid'
                    or payment.is_matched or payment.qing_sepa_batch_id):
                raise UserError(self.env._("Payment %s must be an unexported, open, posted EUR payment from this bank journal.",
                                          payment.display_name))
            bank = payment.partner_bank_id
            if (not bank.allow_out_payment or not payment.partner_id
                    or bank.partner_id.commercial_partner_id != payment.partner_id.commercial_partner_id):
                raise UserError(self.env._("Payment %s must use a trusted bank account belonging to the beneficiary.",
                                          payment.display_name))
            iban, bic = self._validate_bank_account(bank, sepa_codes)
            amount = Decimal(str(payment.amount))
            if not amount.is_finite() or not 0 < amount <= SEPA_MAX_AMOUNT or amount != amount.quantize(Decimal('.01')):
                raise UserError(self.env._("Payment %s has an invalid SEPA amount.", payment.display_name))
            rows.append({
                'amount': amount,
                'bank_iban': iban,
                'bank_bic': bic,
                'identifier': f'QING-{self.company_id.id}-{payment.id}',
                'partner': bank.partner_id,
                'holder': bank.holder_name or bank.partner_id.name,
                'reference': payment.memo or payment.name,
                'require_address': payer_country in SEPA_NON_EEA or (bic[4:6] or iban[:2]) in SEPA_NON_EEA,
            })
        return rows

    def _add_party(self, parent, tag, partner, name, *, required_address=False):
        party = _element(parent, tag)
        _element(party, 'Nm', self._validate_text(name, 70, self.env._("Account holder name")))
        if not required_address:
            return
        address = _element(party, 'PstlAdr')
        if not partner.city or not partner.country_id:
            raise UserError(self.env._("Enter a city and country for %s to use SEPA with a non-EEA bank.", partner.display_name))
        if partner.zip:
            _element(address, 'PstCd', self._validate_text(partner.zip, 16, self.env._("Postal code")))
        _element(address, 'TwnNm', self._validate_text(partner.city, 35, self.env._("City")))
        _element(address, 'Ctry', partner.country_id.code)
        for line in (partner.street, partner.street2):
            if line:
                _element(address, 'AdrLine', self._validate_text(line, 70, self.env._("Address line")))

    def _add_bank_account(self, parent, tag, iban):
        identifier = _element(_element(parent, tag), 'Id')
        _element(identifier, 'IBAN', iban)

    def _add_bank_agent(self, parent, tag, bic):
        institution = _element(_element(parent, tag), 'FinInstnId')
        if bic:
            _element(institution, 'BICFI', bic)
        else:
            _element(_element(institution, 'Othr'), 'Id', 'NOTPROVIDED')

    def _build_xml(self, message_id, created_at, payer_bank, payer_iban, payer_bic, rows):
        document = etree.Element(etree.QName(SEPA_NAMESPACE, 'Document'), nsmap={None: SEPA_NAMESPACE})
        initiation = _element(document, 'CstmrCdtTrfInitn')
        amount = sum(row['amount'] for row in rows)
        company_partner = self.company_id.partner_id
        header = _element(initiation, 'GrpHdr')
        _element(header, 'MsgId', message_id)
        _element(header, 'CreDtTm', created_at.isoformat(timespec='seconds'))
        _element(header, 'NbOfTxs', len(rows))
        _element(header, 'CtrlSum', f'{amount:.2f}')
        self._add_party(header, 'InitgPty', company_partner, company_partner.name)

        info = _element(initiation, 'PmtInf')
        _element(info, 'PmtInfId', f'{message_id}-1')
        _element(info, 'PmtMtd', 'TRF')
        _element(info, 'NbOfTxs', len(rows))
        _element(info, 'CtrlSum', f'{amount:.2f}')
        level = _element(_element(info, 'PmtTpInf'), 'SvcLvl')
        _element(level, 'Cd', 'SEPA')
        _element(_element(info, 'ReqdExctnDt'), 'Dt', self.execution_date.isoformat())
        self._add_party(info, 'Dbtr', company_partner, payer_bank.holder_name or company_partner.name,
                        required_address=any(row['require_address'] for row in rows))
        self._add_bank_account(info, 'DbtrAcct', payer_iban)
        self._add_bank_agent(info, 'DbtrAgt', payer_bic)
        _element(info, 'ChrgBr', 'SLEV')

        for row in rows:
            transfer = _element(info, 'CdtTrfTxInf')
            _element(_element(transfer, 'PmtId'), 'EndToEndId', row['identifier'])
            _element(_element(transfer, 'Amt'), 'InstdAmt', f"{row['amount']:.2f}", Ccy='EUR')
            if row['bank_bic']:
                self._add_bank_agent(transfer, 'CdtrAgt', row['bank_bic'])
            self._add_party(transfer, 'Cdtr', row['partner'], row['holder'], required_address=row['require_address'])
            self._add_bank_account(transfer, 'CdtrAcct', row['bank_iban'])
            if row['reference']:
                reference = self._validate_text(row['reference'], 140, self.env._("Remittance reference"))
                _element(_element(transfer, 'RmtInf'), 'Ustrd', reference)
        return etree.tostring(document, encoding='UTF-8', xml_declaration=True, pretty_print=True)

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, readonly=True)
    currency_id = fields.Many2one('res.currency', default=lambda self: self.env.ref('base.EUR'), required=True, readonly=True)
    execution_date = fields.Date(required=True, default=fields.Date.context_today, string='Requested Execution Date')
    exported_at = fields.Datetime(copy=False, readonly=True)
    exported_by_id = fields.Many2one('res.users', string='Generated By', copy=False, readonly=True)
    file_data = fields.Binary(string='SEPA File', attachment=False, copy=False, readonly=True)
    file_name = fields.Char(copy=False, readonly=True)
    journal_id = fields.Many2one('account.journal', required=True, check_company=True, string='Bank Journal')
    name = fields.Char(string='Message Identifier', copy=False, readonly=True)
    payment_ids = fields.Many2many('account.payment', string='Payments', check_company=True, copy=False)
    state = fields.Selection(
        [('draft', 'Draft'), ('exported', 'File Generated')], required=True, default='draft',
        copy=False, readonly=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if (EXPORT_FIELDS.intersection(vals) or vals.get('company_id', self.env.company.id) != self.env.company.id
                    or vals.get('currency_id', self.env.ref('base.EUR').id) != self.env.ref('base.EUR').id):
                raise UserError(self.env._("Create a draft SEPA export in EUR for the current company."))
        # Keep caller-supplied defaults from setting server-managed fields.
        context = {key: val for key, val in self.env.context.items()
                   if not key.startswith('default_') or key[8:] not in EXPORT_FIELDS | {'company_id', 'currency_id'}}
        return super(SepaBatch, self.with_context(context)).create(vals_list)

    def write(self, vals):
        self._check_export_access()
        if any(batch.state != 'draft' for batch in self) or (
            (EXPORT_FIELDS | {'company_id', 'currency_id'}).intersection(vals)
        ):
            raise UserError(self.env._("A generated SEPA file and its export details cannot be changed."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_exported_batch(self):
        self._check_export_access()
        if self.filtered(lambda batch: batch.state == 'exported'):
            raise UserError(self.env._("A generated SEPA export cannot be deleted."))

    def action_generate(self):
        self.ensure_one()
        self._check_export_access()
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset()
        if self.state == 'exported':
            return False
        if self.execution_date < fields.Date.context_today(self):
            raise UserError(self.env._("Select an execution date of today or later."))
        journal = self.journal_id
        journal.lock_for_update(allow_referencing=True)
        journal.invalidate_recordset()
        if journal.company_id != self.company_id or journal.type != 'bank' or (
            journal.currency_id or self.company_id.currency_id
        ) != self.currency_id:
            raise UserError(self.env._("Select a EUR bank journal in the current company."))

        payments = self.payment_ids
        payments.check_access('write')
        payments.lock_for_update(allow_referencing=True)
        payments.move_id.lock_for_update(allow_referencing=True)
        payments.move_id.line_ids.lock_for_update(allow_referencing=True)
        (journal.bank_account_id | payments.partner_bank_id).lock_for_update(allow_referencing=True)
        self.env.invalidate_all()
        payer_bank = self.journal_id.bank_account_id
        if payer_bank.partner_id.commercial_partner_id != self.company_id.partner_id.commercial_partner_id:
            raise UserError(self.env._("Set the bank journal's account to an account belonging to the company."))
        sepa_codes = set(self.env.ref('base.sepa_zone').country_ids.mapped('code')) | SEPA_NON_EEA
        iban, bic = self._validate_bank_account(payer_bank, sepa_codes)
        rows = self._get_payment_rows(iban, bic, sepa_codes)
        timestamp = datetime.now(timezone.utc)
        message_id = f'QING-SCT-{uuid4().hex[:24]}'
        xml = self._build_xml(message_id, timestamp, payer_bank, iban, bic, rows)
        with self.env.cr.savepoint():
            payments._qing_link_sepa_export(self)
            super().write({
                'name': message_id,
                'file_name': f'{message_id}.xml',
                'file_data': BinaryBytes(xml),
                'exported_at': timestamp.replace(tzinfo=None),
                'exported_by_id': self.env.uid,
                'state': 'exported',
            })
        return False

    def action_download(self):
        self.ensure_one()
        self._check_export_access()
        if self.state != 'exported' or not self.file_data:
            raise UserError(self.env._("Generate the SEPA file before downloading."))
        return {
            'type': 'ir.actions.act_url',
            'url': f'/web/content/qing.sepa.batch/{self.id}/file_data/{self.file_name}?download=true',
            'target': 'download',
        }
