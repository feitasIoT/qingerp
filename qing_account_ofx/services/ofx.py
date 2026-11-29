"""Read ordinary OFX 1 SGML and OFX 2 XML bank statements."""
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from lxml import etree


MAX_BYTES = 1024 * 1024
MAX_ROWS = 2000
ROOT = re.compile(rb'<OFX\s*>', re.I)
UNTERMINATED = re.compile(r'<([A-Z0-9.]+)>([^<]+)(?=<(?!/\1\s*>))', re.I)
BANK_TRANSACTIONS = './BANKMSGSRSV1/STMTTRNRS/STMTRS'


class BankFileError(ValueError):
    """An unsupported, invalid, or corrective statement."""


def _document(content):
    if not content or len(content) > MAX_BYTES:
        raise BankFileError('size')
    root = ROOT.search(content)
    if not root or re.search(rb'<!\s*(?:DOCTYPE|ENTITY)', content, re.I):
        raise BankFileError('format')
    header = content[:root.start()].strip().lstrip(b'\xef\xbb\xbf')
    source = content[root.start():]
    if re.match(rb'OFXHEADER\s*:', header, re.I):
        values = dict(re.findall(rb'^([A-Z]+):([^\r\n]+)', header.upper(), re.M))
        if values.get(b'CHARSET') in (b'1252', b'ISO-8859-1'):
            encoding = 'cp1252'
        elif values.get(b'CHARSET') in (b'UTF-8', b'UTF8', b'65001') or values.get(b'ENCODING') == b'UNICODE':
            encoding = 'utf-8'
        else:
            encoding = 'ascii'
        source = source.decode(encoding)
        source = UNTERMINATED.sub(r'<\1>\2</\1>', source)
        source = re.sub(r'&(?!amp;|lt;|gt;|apos;|quot;|#[0-9]+;|#x[0-9a-fA-F]+;)', '&amp;', source).encode()
    elif not header or header.startswith(b'<?'):
        source = content
    else:
        raise BankFileError('format')
    return etree.fromstring(source, etree.XMLParser(resolve_entities=False, no_network=True))


def is_ofx(content):
    """Cheap signature check used to route an uploaded bank file."""
    head = content[:4096]
    return bool(re.match(rb'[\s\xef\xbb\xbf]*OFXHEADER\s*:', head, re.I)
                or re.search(rb'<\?OFX\b', head, re.I) or ROOT.search(head))


def read_bank_file(content):
    try:
        root = _document(content)
        statements = root.findall(BANK_TRANSACTIONS)
        if root.tag != 'OFX' or len(statements) != 1 or root.find('CREDITCARDMSGSRSV1') is not None:
            raise BankFileError('account')
        statement = statements[0]
        account = statement.find('BANKACCTFROM')
        transactions = statement.findall('./BANKTRANLIST/STMTTRN')
        if not transactions or len(transactions) > MAX_ROWS:
            raise BankFileError('rows')
        fields = ('BANKID', 'BRANCHID', 'ACCTID', 'ACCTTYPE')
        identity = tuple((account.findtext(name) or '').strip() for name in fields) if account is not None else ()
        currency = (statement.findtext('CURDEF') or '').strip().upper()
        if not identity or not identity[0] or not identity[2] or identity[3] not in ('CHECKING', 'SAVINGS') or not currency:
            raise BankFileError('account')
        rows = []
        for entry in transactions:
            if entry.find('CORRECTFITID') is not None or entry.find('CORRECTACTION') is not None:
                raise BankFileError('correction')
            if (
                entry.find('CURRENCY') is not None or entry.find('ORIGCURRENCY') is not None
                or (entry.findtext('TRNTYPE') or '').strip() == 'XFER' and not entry.findtext('TRNAMT')
            ):
                raise BankFileError('format')
            date_text = (entry.findtext('DTPOSTED') or '').strip()
            if not re.fullmatch(r'[0-9]{8}(?:[0-9]{6}(?:\.[0-9]+)?)?(?:\[[^\[\]]+\])?', date_text):
                raise BankFileError('format')
            date = datetime.strptime(date_text[:8], '%Y%m%d').date().isoformat()
            amount = Decimal((entry.findtext('TRNAMT') or '').strip())
            ref = (entry.findtext('FITID') or '').strip()
            memo = ' · '.join(dict.fromkeys(value for name in ('NAME', 'MEMO')
                                          if (value := (entry.findtext(name) or '').strip())))
            if not ref or len(ref) > 255 or not amount.is_finite() or not amount or abs(amount) >= 10**12:
                raise BankFileError('format')
            rows.append((date, amount, ref, memo or ref))
        return identity, currency, rows
    except (etree.XMLSyntaxError, UnicodeError, InvalidOperation, OverflowError) as error:
        raise BankFileError('format') from error
    except ValueError as error:
        if isinstance(error, BankFileError):
            raise
        raise BankFileError('format') from error
