from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
import re

from lxml import etree


MAX_BYTES = 8 * 1024 * 1024
MAX_ENTRIES = 2000
NAMESPACES = {
    f'urn:iso:std:iso:20022:tech:xsd:camt.053.001.{version}' for version in ('02', '08')
}
AMOUNT = re.compile(r'[0-9]{1,18}(?:\.[0-9]{1,8})?')
CURRENCY = re.compile(r'[A-Z]{3}')


class CamtFileError(ValueError):
    pass


@dataclass(frozen=True)
class CamtEntry:
    account: str
    currency: str
    booking_date: str
    amount: Decimal
    reference: str
    scope: str
    identity: str
    memo: str
    counterparty: str
    counterparty_account: str
    foreign_currency: str
    foreign_amount: Decimal | None
    reversal: bool


def _text(node, path):
    return (node.findtext(path) or '').strip()


def normalize_account_number(number):
    return ''.join(number.split()).upper()


def _account_number(node):
    return normalize_account_number(_text(node, 'Id/IBAN') or _text(node, 'Id/Othr/Id'))


def _read_amount(node):
    if node is None:
        raise CamtFileError('amount')
    number = (node.text or '').strip()
    currency = node.get('Ccy', '')
    if not AMOUNT.fullmatch(number) or not CURRENCY.fullmatch(currency):
        raise CamtFileError('amount')
    amount = Decimal(number)
    if not amount:
        raise CamtFileError('amount')
    return currency, amount


def _booking_date(node):
    day = _text(node, 'BookgDt/Dt')
    stamp = _text(node, 'BookgDt/DtTm')
    try:
        if day:
            return date.fromisoformat(day).isoformat()
        if stamp:
            return datetime.fromisoformat(stamp).date().isoformat()
    except ValueError as error:
        raise CamtFileError('booking_date') from error
    raise CamtFileError('booking_date')


def _entry_info(node, number, account, statement_id, account_currency):
    status = _text(node, 'Sts/Cd') or _text(node, 'Sts')
    if status in ('PDNG', 'INFO', 'FUTR'):
        return None
    if status != 'BOOK':
        raise CamtFileError('status')
    currency, value = _read_amount(node.find('Amt'))
    if account_currency and currency != account_currency:
        raise CamtFileError('currency')
    direction = _text(node, 'CdtDbtInd')
    if direction not in ('CRDT', 'DBIT'):
        raise CamtFileError('direction')
    sign = 1 if direction == 'CRDT' else -1
    reversal = _text(node, 'RvslInd') in ('true', '1')

    servicer_reference = _text(node, 'AcctSvcrRef')
    details = node.findall('NtryDtls/TxDtls')
    if len(details) == 1 and not servicer_reference:
        servicer_reference = _text(details[0], 'Refs/AcctSvcrRef')
    if servicer_reference in ('NOTPROVIDED', 'NONREF'):
        servicer_reference = ''
    reference = servicer_reference or _text(node, 'NtryRef') or f'{statement_id}/{number}'
    # An entry reference is only unique in its own statement unless the bank
    # supplies an account servicer reference.
    reference_scope = [account, 'reversal' if reversal else 'ordinary']
    if not servicer_reference:
        reference_scope.append(statement_id)
    scope = hashlib.sha256('\n'.join(reference_scope).encode()).hexdigest()[:32]

    remittance = []
    for detail in details:
        remittance.extend(
            text for part in detail.findall('RmtInf/Ustrd') if (text := (part.text or '').strip())
        )
        memo = _text(detail, 'AddtlTxInf')
        if memo:
            remittance.append(memo)
    descriptions = [_text(node, 'AddtlNtryInf'), *remittance]
    memo = ' / '.join(dict.fromkeys(text for text in descriptions if text)) or reference

    partner_name = partner_account = foreign_currency = ''
    foreign_amount = None
    if len(details) == 1:
        detail = details[0]
        party = 'Dbtr' if sign > 0 else 'Cdtr'
        related_party = detail.find(f'RltdPties/{party}')
        if related_party is not None:
            partner_name = _text(related_party, 'Pty/Nm') or _text(related_party, 'Nm')
        related_account = detail.find(f'RltdPties/{party}Acct')
        if related_account is not None:
            partner_account = _account_number(related_account)
        transaction_amount = detail.find('AmtDtls/TxAmt/Amt')
        if transaction_amount is not None:
            underlying_currency, underlying_amount = _read_amount(transaction_amount)
            if underlying_currency != currency:
                foreign_currency, foreign_amount = underlying_currency, sign * underlying_amount

    booking_date = _booking_date(node)
    transaction_references = sorted(
        (etree.QName(child).localname, child.text.strip())
        for detail in details
        for child in detail.findall('Refs/*')
        if isinstance(child.tag, str) and child.text and child.text.strip()
    )
    identity_data = [
        _text(node, 'NtryRef'), booking_date, format(value.normalize(), 'f'), direction, currency,
        partner_account, partner_name, memo, foreign_currency,
        format(foreign_amount.normalize(), 'f') if foreign_amount else '', transaction_references,
    ]
    identity = hashlib.sha256(json.dumps(identity_data, ensure_ascii=False).encode()).hexdigest()[:32]

    return CamtEntry(
        account=account, currency=currency, booking_date=booking_date, amount=sign * value,
        reference=reference, scope=scope, identity=identity, memo=memo, counterparty=partner_name,
        counterparty_account=partner_account, foreign_currency=foreign_currency, foreign_amount=foreign_amount, reversal=reversal,
    )


def is_camt(content):
    """Cheap signature check used to route an uploaded bank file."""
    return b'urn:iso:std:iso:20022:tech:xsd:camt.053.' in content[:4096]


def read_camt_statement(content):
    if not content or len(content) > MAX_BYTES:
        raise CamtFileError('size')
    try:
        document = etree.fromstring(content, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError as error:
        raise CamtFileError('format') from error
    if document.getroottree().docinfo.doctype:
        raise CamtFileError('format')
    root = etree.QName(document)
    if root.localname != 'Document' or root.namespace not in NAMESPACES:
        raise CamtFileError('format')
    for node in document.iter():
        if isinstance(node.tag, str) and node.tag.startswith('{' + root.namespace + '}'):
            node.tag = etree.QName(node).localname

    statements = document.findall('BkToCstmrStmt/Stmt')
    if not statements:
        raise CamtFileError('format')
    entries = []
    accounts = set()
    total = 0
    for statement in statements:
        statement_id = _text(statement, 'Id')
        cash_account = statement.find('Acct')
        if not statement_id or cash_account is None or not (account := _account_number(cash_account)):
            raise CamtFileError('account')
        accounts.add(account)
        if len(accounts) > 1:
            raise CamtFileError('multiple_accounts')
        account_currency = _text(cash_account, 'Ccy')
        for number, node in enumerate(statement.findall('Ntry'), 1):
            total += 1
            if total > MAX_ENTRIES:
                raise CamtFileError('size')
            entry = _entry_info(node, number, account, statement_id, account_currency)
            if entry is not None:
                entries.append(entry)
    if not entries:
        raise CamtFileError('no_booked_entries')
    return entries
