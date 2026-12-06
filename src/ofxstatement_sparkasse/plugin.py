# ofxstatement-sparkasse - Sparkasse loan statement plugin for ofxstatement
# Copyright (C) 2026  Eduard Ralph
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""
Sparkasse loan account (Darlehenskonto) statement parser for ofxstatement.

Reads the text layer of a ``Jahreskontoauszug`` for a ``Darlehen`` account.
Statements received on paper and scanned need an OCR text layer (e.g. from
OCRmyPDF or Paperless-ngx); the parser tolerates the usual OCR noise around
table rules and amounts, and rejects a statement instead of guessing when a
row, a balance, the period or the account cannot be read.
"""

from __future__ import annotations

import difflib
import hashlib
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

import pdfplumber
from ofxstatement.exceptions import ParseError
from ofxstatement.parser import StatementParser
from ofxstatement.plugin import Plugin
from ofxstatement.statement import Statement, StatementLine

from ofxstatement_sparkasse import MEMO_FORMAT_VERSION, plugin_version

logger = logging.getLogger(__name__)

#: How the pages' texts are joined for parse_text().
PAGE_BREAK = "\n\f\n"

DATE_FMT = "%d.%m.%Y"
CURRENCY = "EUR"
# OFX has no loan account type for a bank statement; a loan is a line of
# credit owed to the bank (see README, "Account").
ACCOUNT_TYPE = "CREDITLINE"

_LETTER = "A-Za-zÄÖÜäöüß"
# A date; OCR sometimes adds a space after a dot or reads a dot as a space.
# Never part of a longer number.
_DATE = r"(?<![\d.])\d\d\.\s?\d\d(?:\.\s?|\s)\d{4}(?!\d)"
_DATE_RE = re.compile(_DATE)
# The same date inside a row: OCR reads the table rule before it as "1"
# ("131.01.2025"), so a digit may touch its start; _row_prefix_ok() decides.
# The value date may follow without a space, or after a rule read as "1".
_ROW_DATE_RE = re.compile(r"\d\d\.\s?\d\d(?:\.\s?|\s)\d{4}(?:(?!\d)|(?=1?\d\d\.))")

# "Jahreskontoauszug für den Zeitraum 01.01.2025 - 31.12.2025": the header of
# every page. Any line that looks like it must read completely.
_PERIOD_LOOSE_RE = re.compile(r"kontoauszug\b.{0,30}Zeitraum", re.IGNORECASE)
_PERIOD_RE = re.compile(
    r"^\W{0,4}(?:Jahres)?kontoauszug\s+f.r\s+den\s+Zeitraum\s+(" + _DATE + r")\s*-+\s*("
    r"" + _DATE + r")\s*(?:$|(?=[^\d\s]))",
    re.IGNORECASE,
)
# The tax summary's period: "Nachweis für Darlehen … Zeitraum 01.01.2025 - …".
_SUMMARY_PERIOD_RE = re.compile(
    r"Nachweis\b.*Zeitraum\s+(" + _DATE + r")\s*-+\s*(" + _DATE + r")"
)
# An amount in the tax summary's line of totals.
_SUMMARY_AMOUNT_RE = re.compile(r"-?\s?\d[\d.]*\s?[,‚]\s?\d\d[+-]?")
# "Seite 1 von 2" in the page header.
_PAGE_OF_RE = re.compile(r"\bSeite\s*(\d)\s*von\s*(\d)\b")
# The account header: "Darlehen 1234567890" (from 2017) or
# "Darlehen 1234567890, DE.. .... .." (earlier), at the start of a line.
_ACCOUNT_LINE_RE = re.compile(r"^\W{0,4}Darlehen\b")
_ACCOUNT_RE = re.compile(r"^\W{0,4}Darlehen\s+(\d{10})(?![\w])(?P<rest>.*)$")
# A number after "Darlehen" anywhere, including OCR misreads (O for 0, l for 1).
_ACCOUNT_TOKEN_RE = re.compile(r"\bDarlehen\s+([0-9OoIl]{8,12})(?![0-9A-Za-z])")
# The bank's BIC, printed in the page footer ("BIC: AUGSDE77XXX" or, on older
# statements, "BIC: AUGSDE77"). Every BIC on the statement must be readable.
_BIC_TOKEN_RE = re.compile(r"\bBIC\b\W{0,3}(\S*)")
_BIC_RE = re.compile(r"[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?")
_GERMAN_BIC_RE = re.compile(r"\b[A-Z]{4}DE[A-Z0-9]{2}(?:[A-Z0-9]{3})?\b")
# The amount columns' currency: "Betrag Soll EUR", "Betrag-Haben EUR".
_COLUMN_CURRENCY_RE = re.compile(r"\b(Soll|Haben)\b\W{0,3}([A-Za-z]{3})\b")

# An amount, possibly with OCR noise between its groups: "1.234,56",
# "123 ,45", "1.234, ,56", "123‚45". Reduced by _parse_amount().
_NUM = r"\d+(?:(?:\s*[.,‚])+\s*\d+)*"
# Amount at the end of a line, with its sign: leading "-" (statements from
# 2022) or trailing "+"/"-" (earlier statements).
_AMOUNT_END_RE = re.compile(
    r"(?P<lead>-\s*)?(?P<num>" + _NUM + r")\s*(?P<trail>[+-])?$"
)
# A line that ends like a booking row, whether or not it can be read.
_ENDS_LIKE_AMOUNT_RE = re.compile(r"\d\s*[,‚]\s*\d\d\d*\s*[+-]?$")
# A line that starts like a booking row (a date, maybe damaged).
_STARTS_LIKE_ROW_RE = re.compile(
    r"^[^"
    + _LETTER
    + r"\d]{0,6}\d{1,3}(?:[.\s]{1,2}\d\d[.\s]{0,2}|[.\s]{0,2}\d\d[.\s]{1,2})\d{4}"
)
# Table rules and OCR debris that follow the amount column.
_TRAILING_JUNK_RE = re.compile(r"(?<=\d)[.,](?=[\s|\[\]{}()J!]*$)|[\s|\[\]{}()J!]+$")
# Letters OCR reads for digits.
_OCR_DIGITS = str.maketrans("lIOo", "1100")
# Every dash and minus character; OCR and fonts use them for "-".
_DASHES_RE = re.compile(r"[\u2010-\u2015\u2212\ufe58\ufe63\uff0d]")
# Table rules and quotes that OCR reads around and between the columns.
_RULES_RE = re.compile(r"[|\[\]{}!'‘’\"\\]")
_STRICT_AMOUNT_RE = re.compile(r"(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}")
_SUBCENT_RE = re.compile(r"(?:\d{1,3}(?:\.\d{3})+|\d+),\d{3,}")
# Booking and value date of a loan booking are days apart, never months; a
# larger gap is a misread month in one of them.
MAX_VALUE_DATE_GAP = 31
# More than any loan statement shows, and less than Decimal's precision, so
# the reconciliation is always exact.
MAX_AMOUNT_DIGITS = 15

# The value date column after the booking date (statements up to 2021). A
# token that looks like a damaged date is recognised as the value date but
# read only if it has exactly the shape of one.
_VALUE_DATE_RE = re.compile(
    r"[\s/]*[^\s\d"
    + _LETTER
    + r"]?\s*(\d{1,3}[.\s]{0,2}\d{1,3}[.\s]{0,2}\d{4,5})(?!\d)"
)
_VALUE_DATE_SHAPE_RE = re.compile(r"\d\d\.?\s?\d\d\.?\s?\d{4}")
# The value date in the text (statements from 2022): "… / Wert: 30.03.2025".
_TEXT_VALUE_DATE_RE = re.compile(r"\s*/?\s*([^\s\d:/]*):\s*(" + _DATE + r")\s*$")


@dataclass(frozen=True)
class BookingKind:
    """A booking text a loan statement uses, and how it is written to OFX."""

    label: str
    trntype: str
    # +1: always a credit to the loan (reduces the debt); -1: always a debit.
    sign: int


#: Booking texts confirmed on Sparkasse loan statements (2014-2026). The label
#: is written as NAME and MEMO (memo format 1).
BOOKING_KINDS: tuple[BookingKind, ...] = (
    BookingKind("Darlehensleistung", "PAYMENT", +1),  # instalment received
    BookingKind("Sondertilgung", "PAYMENT", +1),  # unscheduled repayment
    BookingKind("Überweisungseingang", "XFER", +1),  # incoming transfer
    BookingKind("sonstige Gutschrift", "CREDIT", +1),
    BookingKind("Darlehenszins", "INT", -1),  # interest charged
    BookingKind("Zinsen", "INT", -1),  # interest charged (earlier label)
    BookingKind("Bereith.Zinsen", "INT", -1),  # commitment interest
    BookingKind("Kontoauszugspreis", "SRVCHG", -1),  # statement fee
    BookingKind("Darlehensauszahlung", "DEBIT", -1),  # disbursement
    BookingKind("Auszahlung", "DEBIT", -1),  # payout
)

#: Booking texts a bank account statement may show that are not supported
#: here. A misread text closer to one of these than to a supported one is
#: rejected rather than matched to a supported text of opposite meaning.
UNSUPPORTED_TEXTS: tuple[str, ...] = (
    "Überweisungsausgang",
    "Lastschrift",
    "Rücklastschrift",
    "Storno",
    "Zinskorrektur",
    "Zinsgutschrift",
    "Gebühren",
    "Umbuchung",
)

# OCR rarely reads a long word perfectly ("Darienensieistung"); a booking text
# is matched to the closest known label of the same direction (credit or
# debit) only if it is this similar to it, clearly closer than to any other
# label of that direction, and closer than to any label of the other
# direction or unsupported text.
FUZZY_CUTOFF = 0.8
FUZZY_MARGIN = 0.1


def _key(text: str) -> str:
    return re.sub(r"[^a-zäöüß]", "", text.lower())


_KINDS_BY_KEY = {_key(k.label): k for k in BOOKING_KINDS}
_UNSUPPORTED_KEYS = {_key(t) for t in UNSUPPORTED_TEXTS}


def _classify(text: str, amount: Decimal) -> tuple[BookingKind, bool]:
    """The booking kind for a row's text and amount, and whether the text
    was OCR-corrected.

    Raises ValueError when the text matches no label of the amount's
    direction closely and unambiguously enough, or when the amount's
    direction is not the one the label always has.
    """
    key = _key(text)
    if key in _UNSUPPORTED_KEYS:
        raise ValueError(f"unsupported booking text {text!r}")
    if amount == 0:
        raise ValueError(f"booking {text!r} of 0")
    sign = 1 if amount > 0 else -1
    if key in _KINDS_BY_KEY:
        kind = _KINDS_BY_KEY[key]
        if kind.sign != sign:
            raise ValueError(
                f"{kind.label} of {amount} has the wrong sign for its kind (misread amount?)"
            )
        return kind, False

    if any(u in key for u in _UNSUPPORTED_KEYS):
        raise ValueError(f"unsupported booking text {text!r}")

    def score(k: str) -> float:
        return difflib.SequenceMatcher(None, key, k).ratio()

    same = sorted(
        ((score(k), k) for k, kd in _KINDS_BY_KEY.items() if kd.sign == sign),
        reverse=True,
    )
    other = max(
        [score(k) for k, kd in _KINDS_BY_KEY.items() if kd.sign != sign]
        + [score(k) for k in _UNSUPPORTED_KEYS]
    )
    (best, best_key), (second, _) = same[0], same[1]
    if best >= FUZZY_CUTOFF and best - second >= FUZZY_MARGIN and best > other:
        return _KINDS_BY_KEY[best_key], True
    raise ValueError(f"unknown booking text {text!r}")


def _parse_amount(num: str) -> Decimal:
    """A German-locale amount with exactly two decimals, OCR noise removed.

    Spaces around separators, repeated separators and a low comma (``‚``)
    are OCR artefacts and are dropped; no digit is ever added, removed or
    moved. Raises ValueError for anything that is not then ``1.234,56`` /
    ``1234,56``, in particular for more than two decimals (sub-cent).
    """
    s = num.replace("‚", ",").replace(" ", "")
    s = re.sub(r"\.{2,}", ".", s)
    s = re.sub(r",{2,}", ",", s)
    if _SUBCENT_RE.fullmatch(s):
        raise ValueError(f"amount {num!r} has more than two decimals (sub-cent)")
    if (
        not _STRICT_AMOUNT_RE.fullmatch(s)
        or len(re.sub(r"\D", "", s)) > MAX_AMOUNT_DIGITS
    ):
        raise ValueError(f"unreadable amount {num!r}")
    return Decimal(s.replace(".", "").replace(",", "."))


def _parse_date(s: str) -> datetime:
    """A ``DD.MM.YYYY`` date (OCR spaces removed); ValueError if impossible."""
    norm = re.sub(r"(\d\d)\.?\s?(\d\d)\.?\s?(\d{4})", r"\1.\2.\3", s)
    try:
        return datetime.strptime(norm, DATE_FMT)
    except ValueError:
        raise ValueError(f"invalid date {s!r}") from None


def _parse_booking_date(s: str) -> datetime:
    """A booking or value date.

    Loan accounts count interest in 30-day months (30/360), and the bank
    books the end of February as ``30.02.`` (or ``29.02.`` in a common year).
    Such a date is the last day of February; any other impossible date is
    an error. Period and balance dates are always real dates.
    """
    try:
        return _parse_date(s)
    except ValueError:
        pass
    norm = re.sub(r"\D", "", s)
    day, month, year = norm[:2], norm[2:4], norm[4:]
    if month == "02" and day in ("29", "30"):
        for last in (29, 28):
            try:
                return datetime(int(year), 2, last)
            except ValueError:
                continue
    raise ValueError(f"invalid date {s!r}")


def _make_id(
    account: str,
    date: datetime,
    value_date: datetime | None,
    amount: Decimal,
    label: str,
    seq: int,
) -> str:
    """Stable 16-hex-digit transaction ID (memo format 1, see README).

    Built from what the statement states, not from OCR'd text: the account,
    the booking date, the value date (when written as DTUSER), the amount,
    the booking label and the number of earlier rows of the statement with
    all of these the same.
    """
    vd = value_date.date().isoformat() if value_date else ""
    raw = f"{account}|{date.date().isoformat()}|{vd}|{amount}|{label}|{seq}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


@dataclass
class _Amount:
    value: Decimal
    # "lead": the amount had a leading "-" or no sign; "trail": a trailing
    # sign.
    style: str
    signed: bool


class _NoAmount(ValueError):
    pass


class _NoText(ValueError):
    pass


def _split_amount(line: str) -> tuple[str, _Amount]:
    """Split a line into its text and the amount at its end."""
    body = _TRAILING_JUNK_RE.sub("", line)
    m = _AMOUNT_END_RE.search(body)
    if not m:
        raise _NoAmount("no amount at the end of the line")
    value = _parse_amount(m.group("num"))
    lead, trail = m.group("lead"), m.group("trail")
    if trail:
        # Statements with trailing signs print no leading one; a leading "-"
        # that agrees with the trailing sign is tolerated (a doubled sign),
        # one that contradicts it is not.
        if lead and trail != "-":
            raise ValueError(f"amount {m.group(0).strip()!r} has two different signs")
        amount = _Amount(value if trail == "+" else -value, "trail", True)
    else:
        amount = _Amount(-value if lead else value, "lead", bool(lead))
    return body[: m.start()].rstrip(), amount


def _normalise(raw: str) -> str:
    """A text line with table rules blanked and minus signs made ASCII."""
    return _RULES_RE.sub(" ", _DASHES_RE.sub("-", raw)).strip()


def _row_prefix_ok(prefix: str) -> bool:
    """Whether the text before a row's booking date is only OCR debris.

    Debris is punctuation, fragments of up to three letters and one- or
    two-digit numbers standing alone (margin marks), and a "1" touching the
    date (the table rule before it). A label (``Wert:``) is not debris. Anything else, in particular a longer
    number or digits joined to the date, may be a damaged date: the row is
    then unreadable, never dated by a later date on the line.
    """
    if prefix.endswith("1") and not prefix[-2:-1].isdigit():
        prefix = prefix[:-1]
        if prefix.endswith("."):
            return False
    elif prefix[-1:].isdigit() or prefix.endswith("."):
        return False
    if ":" in prefix:
        return False
    for token in prefix.split():
        if re.search(r"[" + _LETTER + r"]{4}", token):
            return False
        digits = re.findall(r"\d", token)
        if len(digits) > 2 or (digits and re.search(r"[.,]", token)):
            return False
    return True


class SparkassePlugin(Plugin):
    """Sparkasse loan account (Darlehenskonto) statements (PDF)"""

    def get_parser(self, filename: str) -> SparkasseLoanParser:
        bic = self.settings.get("bic")
        return SparkasseLoanParser(filename, expected_bic=bic.strip() if bic else None)


class SparkasseLoanParser(StatementParser[str]):
    def __init__(self, filename: str, expected_bic: str | None = None) -> None:
        super().__init__()
        self.filename = filename
        # Optional setting "bic": the BIC the statement must show. A single
        # footer BIC cannot be checked against a second reading, so a
        # misread one would otherwise go unnoticed.
        if expected_bic is not None:
            if not _BIC_RE.fullmatch(expected_bic):
                raise ValueError(f"bic setting {expected_bic!r} is not a BIC")
            if len(expected_bic) == 8:
                expected_bic += "XXX"
        self.expected_bic = expected_bic

    # --- entry point -------------------------------------------------------

    def parse(self) -> Statement:
        logger.info(
            "ofxstatement-sparkasse version %s (memo format %d)",
            plugin_version(),
            MEMO_FORMAT_VERSION,
        )
        logger.info("Parsing %s", self.filename)
        text = self._read_text()
        return self.parse_text(text)

    def parse_text(self, text: str) -> Statement:
        """Parse the text layer of a statement: its pages joined by PAGE_BREAK
        (or by newlines, then taken as one page)."""
        self._page_of_line: list[int] = []
        self._empty_pages: set[int] = set()
        lines: list[str] = []
        for page_no, page in enumerate(text.split("\f"), 1):
            if not page.strip():
                self._empty_pages.add(page_no)
            for raw in page.splitlines():
                lines.append(_normalise(raw))
                self._page_of_line.append(page_no)
        if not any(_PERIOD_LOOSE_RE.search(x) for x in lines) or not any(
            _ACCOUNT_LINE_RE.match(x) for x in lines
        ):
            raise self._error(
                "not a Sparkasse loan account statement (no 'Kontoauszug … "
                "Zeitraum' header with a 'Darlehen' account line found)"
            )
        stmt = Statement(currency=CURRENCY, account_type=ACCOUNT_TYPE)
        self.statement = stmt
        stmt.account_id = self._account_id(lines)
        stmt.bank_id = self._bic(lines)
        if self.expected_bic is not None and stmt.bank_id != self.expected_bic:
            raise self._error(
                f"the statement's BIC {stmt.bank_id} is not the configured "
                f"{self.expected_bic} (a misread BIC, or another bank's statement)"
            )
        stmt.start_date, stmt.end_date = self._period(lines)
        self._pages_complete(lines)
        self._currency(lines)
        self._parse_rows(lines)
        logger.info("Done: %d transaction(s)", len(stmt.lines))
        return stmt

    def _error(self, message: str) -> ParseError:
        return ParseError(0, f"{self.filename}: {message}")

    def _read_text(self) -> str:
        try:
            with pdfplumber.open(self.filename) as pdf:
                pages = [page.extract_text() or "" for page in pdf.pages]
        except Exception as exc:
            raise self._error(
                f"could not be read as a PDF ({type(exc).__name__})"
            ) from exc
        logger.info("PDF: %d page(s)", len(pages))
        text = PAGE_BREAK.join(pages)
        if not text.strip():
            raise self._error(
                "the PDF has no text layer (a scan without OCR?); add one first, "
                "for example with OCRmyPDF"
            )
        return text

    # --- header ------------------------------------------------------------

    def _account_id(self, lines: list[str]) -> str:
        header: set[str] = set()
        for line in lines:
            if not _ACCOUNT_LINE_RE.match(line):
                continue
            m = _ACCOUNT_RE.match(line)
            if not m:
                raise self._error(
                    "an account line ('Darlehen …') has no readable account number"
                )
            header.add(m.group(1))
            rest = m.group("rest").strip()
            field = rest.lstrip(",; ").split(",")[0].replace(" ", "")
            # 2014-2016: "Darlehen 1234567890, DE00 7205 0000 1234 5678 90".
            # Later page headers have the customers' names there instead.
            # IBAN-shaped means "DE" and any digit in the field: an IBAN keeps
            # some digits however OCR damages it ("DEOO 7205 0000"), while a
            # customer's name ("Dennis", "DEBORAH") has none. A field that is only
            # "DE" and two digit-like characters ("DEOO", cut off by OCR) is one too.
            iban_shaped = (
                field[:2].upper() == "DE" and re.search(r"\d", field)
            ) or re.fullmatch(r"(?i)de[0-9oqilsbz]{2}", field)
            if iban_shaped or len(re.findall(r"\d", field)) >= 10:
                iban = field
                if not re.fullmatch(r"DE\d{20}", iban):
                    raise self._error(
                        "the IBAN beside the account number is not readable"
                    )
                if not iban.endswith(m.group(1)):
                    raise self._error(
                        "the IBAN printed beside the account number is not that "
                        "account's; refusing to guess the account"
                    )
        # Every "Darlehen <number>" on the statement (page headers, the tax
        # summary) must be readable; they must agree, and the number must be
        # printed at least twice, so one misread digit cannot go unnoticed.
        found: list[str] = []
        for x in lines:
            for token in _ACCOUNT_TOKEN_RE.findall(x):
                if not re.fullmatch(r"\d{10}", token):
                    raise self._error(
                        "an account number ('Darlehen …') is not readable"
                    )
                found.append(token)
        everywhere = header | set(found)
        if len(everywhere) > 1:
            raise self._error(
                f"the file holds statements of {len(everywhere)} loan accounts "
                "(Darlehen numbers differ); convert one statement per file"
            )
        account = header.pop()
        if len(found) < 2:
            raise self._error(
                "the account number is printed only once; it cannot be checked "
                "against a second reading"
            )
        logger.debug("Account: …%s", account[-4:])
        return account

    def _bic(self, lines: list[str]) -> str:
        # An 8-character BIC is the same as the 11-character one ending in
        # XXX (the institution's primary office); older statements print the
        # short form. Normalised, so the account identity does not change.
        bics = set()
        labelled = False
        for line in lines:
            for token in _BIC_TOKEN_RE.findall(line):
                token = token.rstrip(".,;")
                if not _BIC_RE.fullmatch(token):
                    raise self._error(f"unreadable BIC {token!r}")
                labelled = True
                bics.add(token if len(token) == 11 else token + "XXX")
            # Every German BIC on the statement, labelled or not (an OCR'd
            # "BlC" label), must be the same one.
            for token in _GERMAN_BIC_RE.findall(line):
                bics.add(token if len(token) == 11 else token + "XXX")
        if not labelled or not bics:
            raise self._error("the bank's BIC was not found")
        if len(bics) > 1:
            raise self._error(f"more than one BIC found: {', '.join(sorted(bics))}")
        return bics.pop()

    def _period(self, lines: list[str]) -> tuple[datetime, datetime]:
        periods = set()
        for line in lines:
            if not _PERIOD_LOOSE_RE.search(line):
                continue
            m = _PERIOD_RE.match(line)
            if not m:
                raise self._error(
                    "a statement period header ('… Zeitraum …') is not readable"
                )
            try:
                periods.add((_parse_date(m.group(1)), _parse_date(m.group(2))))
            except ValueError as exc:
                raise self._error(f"statement period: {exc}") from None
        if len(periods) > 1:
            raise self._error(f"{len(periods)} different statement periods found")
        start, end = periods.pop()
        if start > end:
            raise self._error(
                f"statement period {start:%d.%m.%Y} - {end:%d.%m.%Y} ends before it starts"
            )
        return start, end

    def _pages_complete(self, lines: list[str]) -> None:
        """The tax summary's period agrees with the header's, and no page the
        statement numbers ("Seite 2 von 3") is missing from the file."""
        stmt = self.statement
        for x in lines:
            m = _SUMMARY_PERIOD_RE.search(x)
            if m:
                try:
                    period = (_parse_date(m.group(1)), _parse_date(m.group(2)))
                except ValueError:
                    continue  # unreadable: a cross-check only
                if period != (stmt.start_date, stmt.end_date):
                    raise self._error(
                        "the tax summary ('Nachweis') states a different period "
                        "than the statement header (a misread date?)"
                    )
        numbers = [int(n) for x in lines for n, _ in _PAGE_OF_RE.findall(x)]
        if len(numbers) != len(set(numbers)):
            raise self._error("a page of the statement is in the file twice")
        numbered = [int(n) for x in lines for _, n in _PAGE_OF_RE.findall(x)]
        with_header = {
            self._page_of_line[i]
            for i, x in enumerate(lines)
            if _PERIOD_LOOSE_RE.search(x)
        }
        if numbered and max(numbered) > len(with_header):
            raise self._error(
                f"the statement has {max(numbered)} pages, but only "
                f"{len(with_header)} are in the file"
            )

    def _currency(self, lines: list[str]) -> None:
        found = {
            (col, cur) for x in lines for col, cur in _COLUMN_CURRENCY_RE.findall(x)
        }
        if found != {("Haben", CURRENCY), ("Soll", CURRENCY)}:
            shown = ", ".join(f"{col} {cur}" for col, cur in sorted(found))
            raise self._error(
                f"both amount columns (Soll, Haben) must be labelled {CURRENCY}, "
                f"found {shown or 'none'}"
            )

    # --- table -------------------------------------------------------------

    def _parse_rows(self, lines: list[str]) -> None:
        stmt = self.statement
        assert stmt.start_date is not None and stmt.end_date is not None
        balances: list[tuple[datetime, _Amount]] = []
        rows: list[tuple[int, datetime, datetime | None, bool, str, _Amount]] = []
        balance_pages: list[int] = []
        unreadable: list[tuple[int, str]] = []
        # A row whose text and amount OCR put on two lines: the first has the
        # dates and the text, the next the same dates and the amount.
        text_only: tuple[int, str, str] | None = None  # line number, dates, text

        for lineno, line in enumerate(lines, 1):
            if "Kontostand" in line:
                balance = self._balance_line(lineno, line)
                if balance is not None:
                    balances.append(balance)
                    balance_pages.append(self._page_of_line[lineno - 1])
                text_only = None
                continue
            if _PERIOD_LOOSE_RE.search(line):
                continue
            m = _ROW_DATE_RE.search(line)
            is_row = bool(m and _row_prefix_ok(line[: m.start()]))
            # Also with the letters OCR reads for digits ("3l.Ol.2025 … 5,OO").
            looks_like_row = any(
                _ENDS_LIKE_AMOUNT_RE.search(_TRAILING_JUNK_RE.sub("", x))
                or _STARTS_LIKE_ROW_RE.match(x)
                for x in (line, line.translate(_OCR_DIGITS))
            )
            if len(balances) != 1:
                # Outside the table (letter head, the tax summary, notices),
                # where no booking row may be.
                if is_row and _ENDS_LIKE_AMOUNT_RE.search(
                    _TRAILING_JUNK_RE.sub("", line)
                ):
                    where = (
                        "before the opening" if not balances else "after the closing"
                    )
                    unreadable.append((lineno, f"a booking row {where} balance"))
                continue
            if not is_row:
                if looks_like_row:
                    unreadable.append((lineno, "no readable booking date"))
                text_only = None
                continue
            assert m is not None
            try:
                rows.append((lineno, *self._row(line, m)))
                text_only = None
                continue
            except _NoText as exc:
                dates, end = self._dates_prefix(line, m)
                if text_only is not None and text_only[1] == dates:
                    first_lineno, _, first_line = text_only
                    merged = first_line + " " + line[end:]
                    m_merged = _ROW_DATE_RE.search(merged)
                    assert m_merged is not None
                    try:
                        rows.append((first_lineno, *self._row(merged, m_merged)))
                        unreadable.remove(
                            (first_lineno, "no amount at the end of the line")
                        )
                        text_only = None
                        continue
                    except ValueError:
                        pass
                unreadable.append((lineno, str(exc)))
            except _NoAmount as exc:
                unreadable.append((lineno, str(exc)))
                text_only = (lineno, self._dates_prefix(line, m)[0], line[m.start() :])
                continue
            except ValueError as exc:
                unreadable.append((lineno, str(exc)))
            text_only = None

        if len(balances) != 2:
            raise self._error(
                f"expected an opening and a closing balance ('Kontostand'), "
                f"found {len(balances)} readable"
            )
        if unreadable:
            lineno, why = unreadable[0]
            raise self._error(
                f"{len(unreadable)} unreadable row(s) in the statement table, "
                f"first on text line {lineno}: {why}; the statement would be "
                "incomplete"
            )
        empty = sorted(
            p for p in self._empty_pages if balance_pages[0] < p < balance_pages[1]
        )
        if empty:
            raise self._error(
                f"page {empty[0]} lies inside the statement table but has no "
                "text (not OCR'd?); its rows would be missing"
            )
        (open_date, opening), (close_date, closing) = balances
        if open_date != stmt.start_date or close_date != stmt.end_date:
            raise self._error(
                f"the balances are dated {open_date:%d.%m.%Y} and "
                f"{close_date:%d.%m.%Y}, not on the first and last day of the "
                f"period {stmt.start_date:%d.%m.%Y} - {stmt.end_date:%d.%m.%Y}"
            )
        # Statements from 2022 print a debit with a leading "-" and a credit
        # unsigned; earlier ones sign every amount with a trailing "+"/"-".
        # The balances say which convention the statement uses.
        styles = {opening.style, closing.style}
        if len(styles) != 1:
            raise self._error("the opening and closing balances are signed differently")
        style = styles.pop()
        # A loan account owes the bank: its balance is negative or zero. A
        # positive one is far more likely a sign OCR lost than an overpaid
        # loan, and reconciliation cannot tell (it holds either way when the
        # bookings net to zero).
        if opening.value > 0 or closing.value > 0:
            raise self._error(
                "a balance of the loan account is positive (in credit); "
                "refusing to guess whether a minus sign was lost"
            )
        stmt.start_balance = opening.value
        stmt.end_balance = closing.value

        seen: dict[tuple[datetime, datetime | None, Decimal, str], int] = {}
        previous: datetime | None = None
        for lineno, date, value_date, value_col, text, amount in rows:
            where = f"text line {lineno}"
            # Statements with trailing signs have a value date column, the
            # later ones none: a row without it there lost its booking date.
            if value_col != (style == "trail"):
                raise self._error(
                    f"{where}: the row's date columns do not match the statement's layout"
                )
            if amount.style != style or (style == "trail" and not amount.signed):
                raise self._error(
                    f"{where}: the amount's sign does not follow the statement's"
                )
            if previous is not None and date < previous:
                raise self._error(
                    f"{where}: booking date {date:%d.%m.%Y} is earlier than the row "
                    "before (rows are in date order; a misread date?)"
                )
            previous = date
            if not stmt.start_date <= date <= stmt.end_date:
                raise self._error(
                    f"{where}: booking date {date:%d.%m.%Y} is outside the period"
                )
            try:
                kind, corrected = _classify(text, amount.value)
            except ValueError as exc:
                raise self._error(f"{where}: {exc}") from None
            if corrected:
                logger.warning(
                    "%s: booking text %r read as %r (OCR)", where, text, kind.label
                )
            if (
                value_date is not None
                and abs((value_date - date).days) > MAX_VALUE_DATE_GAP
            ):
                raise self._error(
                    f"{where}: booking date {date:%d.%m.%Y} and value date "
                    f"{value_date:%d.%m.%Y} are more than {MAX_VALUE_DATE_GAP} days "
                    "apart (a misread date?)"
                )
            if value_date == date:
                value_date = None
            key = (date, value_date, amount.value, kind.label)
            n = seen.get(key, 0)
            seen[key] = n + 1

            sl = StatementLine(
                id=_make_id(
                    stmt.account_id or "", date, value_date, amount.value, kind.label, n
                ),
                date=date,
                memo=kind.label,
                amount=amount.value,
            )
            sl.payee = kind.label
            sl.trntype = kind.trntype
            sl.date_user = value_date
            stmt.lines.append(sl)

        total = sum(
            (sl.amount for sl in stmt.lines if sl.amount is not None), Decimal(0)
        )
        if opening.value + total != closing.value:
            raise self._error(
                f"opening balance {opening.value} + {len(stmt.lines)} booking(s) "
                f"{total} = {opening.value + total}, but the closing balance is "
                f"{closing.value} (a row misread or missing)"
            )
        self._check_summary(lines)

    def _check_summary(self, lines: list[str]) -> None:
        """The tax summary's interest and fee totals agree with the rows.

        Catches rows lost together whose amounts cancel out (an interest
        charge and the instalment paying it), which reconciliation cannot.
        The summary leaves out the interest of the previous December's
        instalment when it was booked in January, and then says so
        ("Dezemberrate"). An unreadable summary is not checked.
        """
        stmt = self.statement
        for i, x in enumerate(lines):
            if not (x.startswith("Kontostand") and "Sollzinsen" in x and "Kosten" in x):
                continue
            values_line = next((y for y in lines[i + 1 : i + 3] if y), "")
            tokens = _SUMMARY_AMOUNT_RE.findall(values_line)
            columns = 4 if "davon" in x else 3
            if len(tokens) != columns:
                logger.warning("tax summary not readable; its totals are not checked")
                return
            try:
                interest, fees = (
                    abs(_split_amount(t)[1].value) for t in (tokens[1], tokens[-1])
                )
            except ValueError:
                logger.warning("tax summary not readable; its totals are not checked")
                return
            ints = [sl.amount for sl in stmt.lines if sl.trntype == "INT" and sl.amount]
            fee_rows = [
                sl.amount for sl in stmt.lines if sl.trntype == "SRVCHG" and sl.amount
            ]
            total_int = abs(sum(ints, Decimal(0)))
            allowed = {total_int}
            if ints and any("Dezemberrate" in y for y in lines):
                allowed.add(total_int - abs(ints[0]))
            if interest not in allowed or fees != abs(sum(fee_rows, Decimal(0))):
                raise self._error(
                    "the interest or fee total of the tax summary ('Nachweis') does "
                    "not match the rows (a row lost or misread?)"
                )
            return

    def _balance_line(self, lineno: int, line: str) -> tuple[datetime, _Amount] | None:
        """``Kontostand am 31.12.2025 -1.234,56`` or ``31.12.2015 Kontostand 1.234,56-``.

        None for the tax summary's column header (no digits). A balance line
        that cannot be read completely is an error.
        """
        if not re.search(r"\d", line):
            return None
        where = f"balance on text line {lineno}"
        m = _DATE_RE.search(line)
        if not m:
            raise self._error(f"{where}: no readable date")
        try:
            date = _parse_date(m.group(0))
            rest, amount = _split_amount(line[m.end() :])
        except ValueError as exc:
            raise self._error(f"{where}: {exc}") from None
        # Margin marks before the label ("9 Kontostand am …") are debris.
        before = re.sub(r"^(?:\W*\b\d{1,2}\b)*", "", line[: m.start()])
        words = re.sub(r"\b(?:Kontostand|am)\b", "", before + " " + rest)
        if re.search(r"\d|[" + _LETTER + r"]{3}", words):
            raise self._error(f"{where}: not readable (more than a date and an amount)")
        return date, amount

    @staticmethod
    def _dates_prefix(line: str, m: re.Match[str]) -> tuple[str, int]:
        """The digits of the booking and value date a row starts with, and
        where they end in the line."""
        m2 = _VALUE_DATE_RE.match(line[m.end() :])
        digits = re.sub(r"\D", "", m.group(0) + (m2.group(1) if m2 else ""))
        return digits, m.end() + (m2.end() if m2 else 0)

    def _row(
        self, line: str, m: re.Match[str]
    ) -> tuple[datetime, datetime | None, bool, str, _Amount]:
        """A booking row: date, optional value date, text, amount."""
        date = _parse_booking_date(m.group(0))
        rest = line[m.end() :]
        value_date = None
        # Statements up to 2021: the value date is its own column.
        m2 = _VALUE_DATE_RE.match(rest)
        if m2:
            token = m2.group(1)
            if _VALUE_DATE_SHAPE_RE.fullmatch(token):
                value_date = _parse_booking_date(token)
            else:
                # Damaged ("131.12.2020"): left out (no DTUSER) rather than
                # read; the booking date is what counts.
                logger.warning("unreadable value date left out")
            rest = rest[m2.end() :]
        text, amount = _split_amount(rest)
        # Statements from 2022: "Darlehenszins / Wert: 31.12.2025". OCR
        # garbles the marker ("zWienrst"), but it keeps the letters of "Wert".
        m3 = _TEXT_VALUE_DATE_RE.search(text)
        if m3 and re.search(r"w.*e.*r.*t", m3.group(1), re.IGNORECASE):
            if value_date is not None:
                raise ValueError("two value dates")
            value_date = _parse_booking_date(m3.group(2))
            text = text[: m3.start()]
        text = text.strip(" /-_.,:;").strip()
        if not re.search(r"[" + _LETTER + r"]", text):
            raise _NoText("no booking text")
        if re.search(r"\d", text):
            raise ValueError("digits in the booking text (row misread?)")
        return date, value_date, m2 is not None, text, amount

    def split_records(
        self,
    ) -> Iterator[str]:  # pragma: no cover - parse() is overridden
        return iter([])

    def parse_record(self, line: str) -> StatementLine | None:  # pragma: no cover
        return None
