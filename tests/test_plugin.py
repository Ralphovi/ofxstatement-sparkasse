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
"""Tests for ofxstatement-sparkasse, on synthetic statements only."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fixtures import LAYOUT_2014, LAYOUT_2017, LAYOUT_2022, LAYOUTS
from ofxstatement import ofx
from ofxstatement.exceptions import ParseError
from ofxstatement.statement import Statement
from ofxstatement.ui import UI

from ofxstatement_sparkasse import MEMO_FORMAT_VERSION
from ofxstatement_sparkasse.plugin import (
    SparkasseLoanParser,
    SparkassePlugin,
    _classify,
    _parse_amount,
    _parse_booking_date,
    _parse_date,
)

LOGGER = "ofxstatement_sparkasse.plugin"


def parse(text: str) -> Statement:
    return SparkasseLoanParser("synthetic.pdf").parse_text(text)


def write_pdf(text: str, path: Path) -> Path:
    """A PDF with *text* as its text layer, one line per text line."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    c.setFont("Helvetica", 8)
    y = 800
    for line in text.splitlines():
        c.drawString(30, y, line)
        y -= 11
    c.save()
    return path


def to_ofx(stmt: Statement, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1767225600")
    stmt.assert_valid()
    return ofx.OfxWriter(stmt, exact_amounts=True).toxml()


# --- the three layouts --------------------------------------------------------


class TestLayout2022:
    def setup_method(self):
        self.stmt = parse(LAYOUT_2022)

    def test_identity(self):
        assert self.stmt.account_id == "1234567890"
        assert self.stmt.bank_id == "AUGSDE77XXX"
        assert self.stmt.account_type == "CREDITLINE"
        assert self.stmt.currency == "EUR"

    def test_period_is_the_statements_not_the_lines(self):
        assert self.stmt.start_date == datetime(2025, 1, 1)
        assert self.stmt.end_date == datetime(2025, 12, 31)
        assert max(sl.date for sl in self.stmt.lines) == datetime(2025, 3, 31)

    def test_balances(self):
        assert self.stmt.start_balance == Decimal("-100000.00")
        assert self.stmt.end_balance == Decimal("-97749.00")
        total = sum(sl.amount for sl in self.stmt.lines)
        assert self.stmt.start_balance + total == self.stmt.end_balance

    def test_lines(self):
        assert [
            (sl.date.date().isoformat(), sl.payee, sl.trntype, sl.amount)
            for sl in self.stmt.lines
        ] == [
            ("2025-01-31", "Darlehenszins", "INT", Decimal("-250.00")),
            ("2025-01-31", "Kontoauszugspreis", "SRVCHG", Decimal("-5.00")),
            ("2025-01-31", "Darlehensleistung", "PAYMENT", Decimal("1000.00")),
            ("2025-02-28", "Darlehenszins", "INT", Decimal("-248.00")),
            ("2025-02-28", "Darlehensleistung", "PAYMENT", Decimal("1000.00")),
            ("2025-03-31", "Darlehenszins", "INT", Decimal("-246.00")),
            ("2025-03-31", "Darlehensleistung", "PAYMENT", Decimal("1000.00")),
        ]

    def test_value_date_from_the_text(self):
        march = [sl for sl in self.stmt.lines if sl.date.month == 3]
        assert {sl.date_user for sl in march} == {datetime(2025, 3, 30)}
        assert all(sl.date_user is None for sl in self.stmt.lines if sl.date.month < 3)


class TestLayout2017:
    def setup_method(self):
        self.stmt = parse(LAYOUT_2017)

    def test_identity_and_period(self):
        assert (self.stmt.bank_id, self.stmt.account_id) == (
            "AUGSDE77XXX",
            "1234567890",
        )
        assert (self.stmt.start_date, self.stmt.end_date) == (
            datetime(2019, 1, 1),
            datetime(2019, 12, 31),
        )

    def test_trailing_signs(self):
        assert self.stmt.start_balance == Decimal("-50000.00")
        assert self.stmt.end_balance == Decimal("-44259.92")
        assert [sl.amount for sl in self.stmt.lines] == [
            Decimal("-131.17"),
            Decimal("-5.00"),
            Decimal("500.00"),
            Decimal("-123.75"),
            Decimal("500.00"),
            Decimal("5000.00"),
        ]

    def test_kinds(self):
        assert [(sl.payee, sl.trntype) for sl in self.stmt.lines][-1] == (
            "Sondertilgung",
            "PAYMENT",
        )
        assert {sl.payee for sl in self.stmt.lines if sl.trntype == "INT"} == {"Zinsen"}

    def test_equal_value_date_is_not_written(self):
        assert all(sl.date_user is None for sl in self.stmt.lines)


class TestLayout2014:
    def setup_method(self):
        self.stmt = parse(LAYOUT_2014)

    def test_identity(self):
        # The account number, not the IBAN, as in every later layout; the
        # 8-character BIC is the 11-character one ending in XXX.
        assert (self.stmt.bank_id, self.stmt.account_id) == (
            "AUGSDE77XXX",
            "1234567890",
        )

    def test_balances_and_lines(self):
        assert (self.stmt.start_balance, self.stmt.end_balance) == (
            Decimal("0.00"),
            Decimal("-20000.00"),
        )
        assert [(sl.payee, sl.trntype, sl.amount) for sl in self.stmt.lines] == [
            ("Darlehensauszahlung", "DEBIT", Decimal("-20000.00")),
            ("Bereith.Zinsen", "INT", Decimal("-50.00")),
            ("Zinsen", "INT", Decimal("-40.00")),
            ("Darlehensleistung", "PAYMENT", Decimal("90.00")),
        ]

    def test_iban_of_another_account_is_refused(self):
        text = LAYOUT_2014.replace(
            "DE00 7205 0000 1234 5678 90", "DE00 7205 0000 9876 5432 10"
        )
        with pytest.raises(ParseError, match="IBAN"):
            parse(text)


# --- interest and principal ---------------------------------------------------


def test_interest_and_instalment_are_separate_lines():
    # The statement books the interest to the loan as its own row and the
    # instalment as another; each becomes one OFX line, so the principal
    # repaid is the instalment minus the interest of the same date.
    lines = parse(LAYOUT_2022).lines
    jan = [sl for sl in lines if sl.date == datetime(2025, 1, 31)]
    interest = [sl for sl in jan if sl.trntype == "INT"]
    instalment = [sl for sl in jan if sl.trntype == "PAYMENT"]
    assert [sl.amount for sl in interest] == [Decimal("-250.00")]
    assert [sl.amount for sl in instalment] == [Decimal("1000.00")]
    assert instalment[0].amount + interest[0].amount == Decimal("750.00")
    assert len({sl.id for sl in lines}) == len(lines)


def test_identical_rows_get_distinct_stable_ids():
    text = (
        LAYOUT_2017.replace(
            "30.01.2019|30.01.2019|Kontoauszugspreis 5,00-\n",
            "30.01.2019|30.01.2019|Kontoauszugspreis 5,00-\n"
            "30.01.2019|30.01.2019|Kontoauszugspreis 5,00-\n",
        )
        .replace("44.259,92-", "44.264,92-")
        .replace("254,92- 5,00-", "254,92- 10,00-")
    )
    fees = [sl for sl in parse(text).lines if sl.payee == "Kontoauszugspreis"]
    assert len(fees) == 2 and fees[0].id != fees[1].id
    assert [sl.id for sl in parse(text).lines] == [sl.id for sl in parse(text).lines]


# --- amounts and dates --------------------------------------------------------


@pytest.mark.parametrize(
    "raw, value",
    [
        ("1.234,56", "1234.56"),
        ("1234,56", "1234.56"),
        ("123 ,45", "123.45"),
        ("1.234, ,56", "1234.56"),
        ("123‚45", "123.45"),
        ("12..345,67", "12345.67"),
        ("0,00", "0.00"),
    ],
)
def test_parse_amount(raw, value):
    assert _parse_amount(raw) == Decimal(value)


@pytest.mark.parametrize("raw", ["1.23,45", "1234,5", "12.34", "1,234.56"])
def test_unreadable_amount(raw):
    with pytest.raises(ValueError, match="unreadable"):
        _parse_amount(raw)


def test_sub_cent_amount_is_refused():
    with pytest.raises(ValueError, match="sub-cent"):
        _parse_amount("250,001")
    text = LAYOUT_2022.replace(
        "31.01.2025 Darlehenszins -250,00", "31.01.2025 Darlehenszins -250,005"
    )
    with pytest.raises(ParseError, match="sub-cent"):
        parse(text)


def test_amounts_are_exact_in_the_ofx(monkeypatch):
    out = to_ofx(parse(LAYOUT_2017), monkeypatch)
    assert "<TRNAMT>-123.75</TRNAMT>" in out
    assert "<BALAMT>-44259.92</BALAMT>" in out


@pytest.mark.parametrize(
    "raw, date",
    [
        ("30.02.2025", datetime(2025, 2, 28)),
        ("30.02.2024", datetime(2024, 2, 29)),
        ("29.02.2025", datetime(2025, 2, 28)),
    ],
)
def test_end_of_february_in_30_day_months(raw, date):
    assert _parse_booking_date(raw) == date
    with pytest.raises(ValueError):
        _parse_date(raw)


@pytest.mark.parametrize(
    "raw", ["31.02.2025", "31.04.2025", "00.01.2025", "15.13.2025"]
)
def test_impossible_date_is_refused(raw):
    with pytest.raises(ValueError, match="invalid date"):
        _parse_booking_date(raw)


# --- OFX output ----------------------------------------------------------------


@pytest.mark.parametrize("layout", sorted(LAYOUTS))
def test_ofx_meets_the_profile(layout, monkeypatch):
    stmt = parse(LAYOUTS[layout])
    out = to_ofx(stmt, monkeypatch)
    assert "<STMTRS>" in out and "<CCSTMTRS>" not in out
    assert "<BANKID>AUGSDE77XXX</BANKID>" in out
    assert "<ACCTID>1234567890</ACCTID>" in out
    assert "<ACCTTYPE>CREDITLINE</ACCTTYPE>" in out
    assert "UNKNOWN" not in out
    assert f"<DTSTART>{stmt.start_date:%Y%m%d}</DTSTART>" in out
    assert f"<DTEND>{stmt.end_date:%Y%m%d}</DTEND>" in out
    assert f"<DTASOF>{stmt.end_date:%Y%m%d}000000</DTASOF>" in out
    assert "<DTSERVER>20260101000000</DTSERVER>" in out
    fitids = re.findall(r"<FITID>([0-9a-f]{16})</FITID>", out)
    assert len(fitids) == len(stmt.lines) == len(set(fitids))


@pytest.mark.parametrize("layout", sorted(LAYOUTS))
def test_two_conversions_are_byte_identical(layout, monkeypatch):
    first = to_ofx(parse(LAYOUTS[layout]), monkeypatch)
    second = to_ofx(parse(LAYOUTS[layout]), monkeypatch)
    assert first.encode() == second.encode()


def test_pdf_end_to_end_is_byte_identical(tmp_path, monkeypatch):
    pdf = write_pdf(LAYOUT_2022, tmp_path / "statement.pdf")
    stmt = SparkassePlugin(UI(), {}).get_parser(str(pdf)).parse()
    assert stmt.end_balance == Decimal("-97749.00")
    assert len(stmt.lines) == 7
    first = to_ofx(stmt, monkeypatch)
    second = to_ofx(SparkasseLoanParser(str(pdf)).parse(), monkeypatch)
    assert first.encode() == second.encode()


def test_statement_without_bookings(monkeypatch):
    text = (
        re.sub(r"(?m)^3\d\.0\d\.2025 .*\n", "", LAYOUT_2022)
        .replace("-97.749,00", "-100.000,00")
        .replace("-744,00 -5,00", "0,00 0,00")
    )
    stmt = parse(text)
    assert stmt.lines == []
    out = to_ofx(stmt, monkeypatch)
    assert "<BALAMT>-100000.00</BALAMT>" in out
    assert "<DTSTART>20250101</DTSTART>" in out


# --- OCR tolerance --------------------------------------------------------------

NOISY_2017 = (
    LAYOUT_2017.replace(
        "30.01.2019|30.01.2019|Zinsen 131,17-",
        "X 30.01.2019|30.01.2019 [Zinsen 131 ,17-",
    )
    .replace(
        "30.01.2019|30.01.2019|Darlehensleistung 500,00+",
        "99 30.01.2019 |30.01.2019 \\Darienensieistung 500, ,00+ |",
    )
    .replace(
        "28.02.2019|28.02.2019|Zinsen 123,75-",
        "‚28.02.2019 28.02.2019 | Zinsen 123‚75- | |",
    )
)


def test_ocr_noise_is_tolerated(caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        noisy = parse(NOISY_2017)
    clean = parse(LAYOUT_2017)
    assert [(sl.id, sl.payee, sl.amount) for sl in noisy.lines] == [
        (sl.id, sl.payee, sl.amount) for sl in clean.lines
    ]
    assert any("read as 'Darlehensleistung'" in r.message for r in caplog.records)


def test_row_split_over_two_lines_is_joined():
    text = LAYOUT_2014.replace(
        "30.01.2015 | 30.01.2015 | Bereith.Zinsen | 50,00- |",
        "30.01.2015 | 30.01.2015 | Bereith.Zinsen\n30.01.2015 30.01.2015 | 50,00- |",
    )
    assert [sl.payee for sl in parse(text).lines] == [
        sl.payee for sl in parse(LAYOUT_2014).lines
    ]


def test_amount_without_text_is_not_joined_to_another_row():
    text = LAYOUT_2014.replace(
        "30.01.2015 | 30.01.2015 | Bereith.Zinsen | 50,00- |",
        "30.01.2015 | 30.01.2015 | Bereith.Zinsen\n31.01.2015 31.01.2015 | 50,00- |",
    )
    with pytest.raises(ParseError, match="unreadable row"):
        parse(text)


def test_value_date_without_its_second_dot():
    text = LAYOUT_2017.replace(
        "15.03.2019|15.03.2019|Sondertilgung", "15.03.2019|15.032019|Sondertilgung"
    )
    assert parse(text).lines[-1].payee == "Sondertilgung"


def test_unreadable_value_date_is_left_out(caplog):
    text = LAYOUT_2017.replace(
        "15.03.2019|15.03.2019|Sondertilgung", "15.03.2019|115.03.2019|Sondertilgung"
    )
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        stmt = parse(text)
    assert stmt.lines[-1].payee == "Sondertilgung"
    assert stmt.lines[-1].date_user is None
    assert any("unreadable value date" in r.message for r in caplog.records)


def test_impossible_value_date_is_an_error():
    text = LAYOUT_2017.replace("15.03.2019|15.03.2019|", "15.03.2019|35.13.2019|")
    with pytest.raises(ParseError, match="invalid date"):
        parse(text)


def test_classify_by_direction():
    assert _classify("Darlehensleis/t", Decimal(1))[0].label == "Darlehensleistung"
    assert _classify("Darlehen/s", Decimal(-1))[0].label == "Darlehenszins"
    with pytest.raises(ValueError, match="unknown booking text"):
        _classify("Gebühr", Decimal(-1))


# --- clear failures -------------------------------------------------------------


def test_not_a_loan_statement():
    with pytest.raises(ParseError, match="not a Sparkasse loan account statement"):
        parse("Kontoauszug\nGirokonto DE00 0000\n")


def test_missing_account_number():
    with pytest.raises(ParseError, match="no readable account number"):
        parse(LAYOUT_2022.replace("Darlehen 1234567890\n", "Darlehen\n"))


def test_two_accounts_in_one_file():
    with pytest.raises(ParseError, match="2 loan accounts"):
        parse(LAYOUT_2022 + LAYOUT_2017.replace("1234567890", "1234567891"))


def test_missing_bic():
    with pytest.raises(ParseError, match="BIC"):
        parse(LAYOUT_2022.replace("BIC: AUGSDE77XXX", ""))


def test_conflicting_bic():
    with pytest.raises(ParseError, match="more than one BIC"):
        parse(LAYOUT_2022 + "BIC: TESTDEFFXXX\n")


def test_missing_period():
    text = LAYOUT_2022.replace("für den Zeitraum 01.01.2025 - 31.12.2025 ", "")
    with pytest.raises(ParseError, match="Zeitraum"):
        parse(text)


def test_conflicting_periods():
    text = (
        LAYOUT_2022
        + "Jahreskontoauszug für den Zeitraum 01.01.2024 - 31.12.2024 Seite 2 von 2\n"
    )
    with pytest.raises(ParseError, match="2 different statement periods"):
        parse(text)


@pytest.mark.parametrize(
    "line",
    ["Kontostand am 01.01.2025 -100.000,00", "Kontostand am 31.12.2025 -97.749,00"],
)
def test_missing_balance(line):
    with pytest.raises(ParseError, match="opening and a closing balance"):
        parse(LAYOUT_2022.replace(line + "\n", ""))


def test_unreadable_balance():
    with pytest.raises(ParseError, match="balance on text line"):
        parse(
            LAYOUT_2022.replace(
                "-97.749,00\nBelastungskonto", "-97.749,0\nBelastungskonto"
            )
        )


def test_balance_not_on_the_period_boundary():
    text = LAYOUT_2022.replace("Kontostand am 31.12.2025", "Kontostand am 30.12.2025")
    with pytest.raises(ParseError, match="not on the first and last day"):
        parse(text)


def test_balances_do_not_reconcile():
    text = LAYOUT_2022.replace(
        "31.01.2025 Darlehenszins -250,00", "31.01.2025 Darlehenszins -260,00"
    )
    with pytest.raises(ParseError, match="closing balance is -97749.00"):
        parse(text)


def test_booking_outside_the_period():
    text = LAYOUT_2017.replace("15.03.2019|15.03.2019|", "15.03.2091|15.03.2019|")
    with pytest.raises(ParseError, match="outside the period"):
        parse(text)


def test_unreadable_row():
    text = LAYOUT_2017.replace("Zinsen 123,75-", "Zinsen 123,%-")
    with pytest.raises(ParseError, match="1 unreadable row"):
        parse(text)


def test_unknown_booking_text():
    text = LAYOUT_2017.replace("Sondertilgung 5.000,00+", "Abrechnung 5.000,00+")
    with pytest.raises(ParseError, match="unknown booking text"):
        parse(text)


def test_unsupported_booking_text():
    text = LAYOUT_2017.replace("Sondertilgung 5.000,00+", "Umbuchung 5.000,00+")
    with pytest.raises(ParseError, match="unsupported booking text"):
        parse(text)


def test_wrong_sign_for_the_kind():
    text = LAYOUT_2017.replace(
        "Sondertilgung 5.000,00+", "Sondertilgung 5.000,00-"
    ).replace("44.259,92-", "54.259,92-")
    with pytest.raises(ParseError, match="wrong sign"):
        parse(text)


def test_unsigned_amount_in_a_trailing_sign_statement():
    text = LAYOUT_2017.replace("Sondertilgung 5.000,00+", "Sondertilgung 5.000,00")
    with pytest.raises(ParseError, match="sign does not follow"):
        parse(text)


def test_not_a_pdf(tmp_path):
    path = tmp_path / "x.pdf"
    path.write_text("not a pdf")
    with pytest.raises(ParseError, match="could not be read as a PDF"):
        SparkasseLoanParser(str(path)).parse()


def test_pdf_without_text_layer(tmp_path):
    pdf = write_pdf("", tmp_path / "scan.pdf")
    with pytest.raises(ParseError, match="no text layer"):
        SparkasseLoanParser(str(pdf)).parse()


# --- memo format (pinned) ----------------------------------------------------------
#
# A change to how payee, memo or ID are built changes what a consumer sees for
# an already-imported line. If one of these tests fails, the change is
# deliberate only with MEMO_FORMAT_VERSION bumped, the README section updated
# and the expected values below replaced.


def test_memo_format_version():
    assert MEMO_FORMAT_VERSION == 1


def test_memo_format_is_pinned():
    lines = parse(LAYOUT_2022).lines
    assert [(sl.payee, sl.memo, sl.id) for sl in lines[:3]] == [
        ("Darlehenszins", "Darlehenszins", "405ee680da53af72"),
        ("Kontoauszugspreis", "Kontoauszugspreis", "5cc4504553b678d1"),
        ("Darlehensleistung", "Darlehensleistung", "a2bb013be3743e2c"),
    ]


def test_version_log_names_the_memo_format(caplog, tmp_path):
    pdf = write_pdf(LAYOUT_2017, tmp_path / "s.pdf")
    with caplog.at_level(logging.INFO, logger=LOGGER):
        SparkasseLoanParser(str(pdf)).parse()
    assert "(memo format 1)" in caplog.records[0].getMessage()


# --- misreads that must not convert (review findings) -----------------------------


def _with_rows(rows: str, closing: str = "-97.749,00") -> str:
    """LAYOUT_2022 with *rows* inserted before the closing balance."""
    return LAYOUT_2022.replace(
        "Kontostand am 31.12.2025 -97.749,00",
        rows + f"Kontostand am 31.12.2025 {closing}",
    )


def test_damaged_booking_date_is_not_replaced_by_the_value_date():
    text = LAYOUT_2017.replace("15.03.2019|15.03.2019|", "15.032019|14.03.2019|")
    with pytest.raises(ParseError, match="no readable booking date"):
        parse(text)


@pytest.mark.parametrize(
    "rows",
    [
        "31.012025 Darlehenszins -5,00\n31.012025 Darlehensleistung 5,00\n",
        "31.012025 Darlehenszins -5,001\n",
        "Wert: 30.03.2025 Darlehenszins -5,00\n",
    ],
)
def test_rows_without_a_readable_date_are_not_dropped(rows):
    with pytest.raises(ParseError, match="unreadable row"):
        parse(_with_rows(rows))


def test_row_after_the_closing_balance_is_not_dropped():
    text = LAYOUT_2022.replace(
        "Belastungskonto:", "31.03.2025 Darlehensleistung 1.000,00\nBelastungskonto:"
    )
    with pytest.raises(ParseError, match="after the closing balance"):
        parse(text)


@pytest.mark.parametrize("marker", ["Wert:130.03.2025", "Referenz: 30.03.2025"])
def test_value_date_needs_its_label_and_all_its_digits(marker):
    text = LAYOUT_2022.replace(
        "Darlehenszins / Wert: 30.03.2025", f"Darlehenszins / {marker}"
    )
    with pytest.raises(ParseError, match="unreadable row"):
        parse(text)


def test_damaged_value_date_column_is_left_out_not_shortened(caplog):
    text = LAYOUT_2017.replace("15.03.2019|15.03.2019|", "15.03.2019|114.03.2019|")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert parse(text).lines[-1].date_user is None


@pytest.mark.parametrize(
    "header",
    [
        "Hinweis zum letzten Kontoauszug für den Zeitraum 01.01.2025 - 31.12.2025",
        "Jahreskontoauszug für den Zeitraum 01.01.2025 - 31.12.20250 Seite 1 von 1",
        "Jahreskontoauszug für den Zeitraum 01.01.2025 - 30.02.2025 Seite 1 von 1",
    ],
)
def test_period_header_must_read_completely(header):
    text = LAYOUT_2022.replace(
        "Jahreskontoauszug für den Zeitraum 01.01.2025 - 31.12.2025 Seite 1 von 1",
        header,
    )
    with pytest.raises(ParseError, match="period|Zeitraum"):
        parse(text)


@pytest.mark.parametrize(
    "old, new",
    [
        ("Kontostand am 01.01.2025", "Kontostand am 101.01.2025"),
        (
            "Kontostand am 01.01.2025 -100.000,00",
            "Kontostand am 01.01.2025 nicht verfügbar; Vorjahr -100.000,00",
        ),
    ],
)
def test_balance_line_must_read_completely(old, new):
    with pytest.raises(ParseError, match="balance on text line"):
        parse(LAYOUT_2022.replace(old, new))


def test_unicode_minus_is_a_minus():
    text = LAYOUT_2022.replace("-100.000,00", "−100.000,00").replace(
        "-97.749,00\nBelastungskonto", "−97.749,00\nBelastungskonto"
    )
    stmt = parse(text)
    assert (stmt.start_balance, stmt.end_balance) == (
        Decimal("-100000.00"),
        Decimal("-97749.00"),
    )


def test_amount_with_two_signs_is_refused():
    text = LAYOUT_2017.replace("Sondertilgung 5.000,00+", "Sondertilgung -5.000,00+")
    with pytest.raises(ParseError, match="two different signs"):
        parse(text)


def test_rule_misread_as_minus_before_a_trailing_sign_is_ignored():
    text = LAYOUT_2017.replace("Zinsen 123,75-", "Zinsen - 123,75-")
    assert parse(text).lines[3].amount == Decimal("-123.75")


def test_unreadable_account_header_is_not_replaced_from_elsewhere():
    text = LAYOUT_2022.replace("Darlehen 1234567890\n", "Darlehen 123456789O\n", 1)
    with pytest.raises(ParseError, match="no readable account number"):
        parse(text)


def test_unreadable_iban_is_refused():
    text = LAYOUT_2014.replace(
        "DE00 7205 0000 1234 5678 90", "DE00 7205 0000 9876 5432 1O"
    )
    with pytest.raises(ParseError, match="IBAN"):
        parse(text)


@pytest.mark.parametrize(
    "damaged", ["DEOO 7205 0000", "DEOQ 7205 0000", "De00 72O5", "DEOO, 7205 0000"]
)
def test_damaged_iban_with_letters_for_digits_is_still_checked(damaged):
    text = LAYOUT_2014.replace("DE00 7205 0000 1234 5678 90", damaged)
    with pytest.raises(ParseError, match="IBAN"):
        parse(text)


def test_names_after_the_account_number_are_not_an_iban():
    text = LAYOUT_2022.replace(
        "Darlehen 1234567890\n",
        "Darlehen 1234567890\nDarlehen 1234567890, Max Mustermann\n",
    )
    assert parse(text).account_id == "1234567890"


@pytest.mark.parametrize(
    "name", ["Dennis Mustermann", "DETLEF MUSTERMANN", "DEBORAH MUSTERMANN"]
)
def test_names_starting_with_de_are_not_an_iban(name):
    text = LAYOUT_2022.replace(
        "Darlehen 1234567890\n",
        f"Darlehen 1234567890\nDarlehen 1234567890, {name}\n",
    )
    assert parse(text).account_id == "1234567890"


def test_unreadable_bic_is_not_replaced_by_another():
    text = LAYOUT_2022.replace("BIC: AUGSDE77XXX", "BIC: AUGSDE7?").replace(
        "Belastungskonto: DE00120300000000000001",
        "Belastungskonto: DE00120300000000000001 BIC: TESTDEFFXXX",
    )
    with pytest.raises(ParseError, match="unreadable BIC"):
        parse(text)


def test_amount_columns_in_another_currency():
    text = LAYOUT_2022.replace(
        "Betrag Soll EUR Betrag Haben EUR", "Betrag Soll USD Betrag Haben USD"
    )
    with pytest.raises(ParseError, match="must be labelled EUR"):
        parse(text)


def test_misread_text_of_opposite_meaning_is_refused():
    text = LAYOUT_2022.replace(
        "31.01.2025 Darlehensleistung 1.000,00",
        "31.01.2025 Überweisungsausgang 1.000,00",
    )
    with pytest.raises(ParseError, match="unsupported booking text"):
        parse(text)


def test_ids_do_not_depend_on_row_order():
    rows_a = (
        "30.06.2025 Darlehenszins / Wert: 28.06.2025 -5,00\n"
        "30.06.2025 Darlehenszins / Wert: 29.06.2025 -5,00\n"
    )
    rows_b = "".join(reversed(rows_a.splitlines(keepends=True)))
    ids = [
        {
            (sl.date_user, sl.id)
            for sl in parse(
                _with_rows(rows, "-97.759,00").replace("-744,00", "-754,00")
            ).lines
        }
        for rows in (rows_a, rows_b)
    ]
    assert ids[0] == ids[1]


def test_extraction_failure_is_a_parse_error(monkeypatch):
    class Page:
        def extract_text(self):
            raise RuntimeError("bad stream")

    class Pdf:
        def __init__(self):
            self.pages = [Page()]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(
        "ofxstatement_sparkasse.plugin.pdfplumber.open", lambda _: Pdf()
    )
    with pytest.raises(ParseError, match="could not be read as a PDF"):
        SparkasseLoanParser("damaged.pdf").parse()


def test_implausibly_long_amount_is_refused():
    with pytest.raises(ValueError, match="unreadable"):
        _parse_amount("1000000000000000000000000000,01")


# --- second review round -----------------------------------------------------------


def test_row_without_its_booking_date_cell():
    text = LAYOUT_2017.replace(
        "15.03.2019|15.03.2019|Sondertilgung", "|14.03.2019|Sondertilgung"
    )
    with pytest.raises(ParseError, match="date columns do not match"):
        parse(text)


def test_value_date_column_in_a_2022_statement():
    text = LAYOUT_2022.replace(
        "31.01.2025 Kontoauszugspreis", "31.01.2025 30.01.2025 Kontoauszugspreis"
    )
    with pytest.raises(ParseError, match="date columns do not match"):
        parse(text)


def test_rows_with_letters_for_digits_are_not_dropped():
    rows = "3l.Ol.2025 Darlehenszins -5,OO\n3l.Ol.2025 Darlehensleistung 5,OO\n"
    with pytest.raises(ParseError, match="unreadable row"):
        parse(_with_rows(rows))


def test_empty_page_inside_the_table():
    head, tail = LAYOUT_2014.split("30.01.2015 | 30.01.2015 | Bereith.Zinsen")
    text = head + "\n\f\n \n\f\n30.01.2015 | 30.01.2015 | Bereith.Zinsen" + tail
    with pytest.raises(ParseError, match="page 2 lies inside the statement table"):
        parse(text)


def test_empty_page_after_the_table_is_fine():
    assert len(parse(LAYOUT_2014 + "\n\f\n \n").lines) == 4


@pytest.mark.parametrize("dash", ["\u2012", "\u2013", "\u2212"])
def test_any_dash_before_a_balance_is_a_minus(dash):
    text = (
        re.sub(r"(?m)^3\d\.0\d\.2025 .*\n", "", LAYOUT_2022)
        .replace("-97.749,00", "-100.000,00")
        .replace("-744,00 -5,00", "0,00 0,00")
    )
    stmt = parse(text.replace("-100.000,00", dash + "100.000,00"))
    assert stmt.end_balance == Decimal("-100000.00")


def test_spaced_leading_minus_against_a_trailing_plus():
    text = LAYOUT_2017.replace("Sondertilgung 5.000,00+", "Sondertilgung - 5.000,00+")
    with pytest.raises(ParseError, match="two different signs"):
        parse(text)


def test_iban_without_comma_is_checked():
    text = LAYOUT_2014.replace(
        "Darlehen 1234567890, DE00 7205 0000 1234 5678 90",
        "Darlehen 1234567891 DE00 7205 0000 1234 5678 90",
    ).replace("Nachweis für Darlehen 1234567890", "Nachweis für Darlehen")
    with pytest.raises(ParseError, match="IBAN"):
        parse(text)


def test_bic_with_misread_label_still_counts():
    text = LAYOUT_2022.replace("BIC: AUGSDE77XXX", "BlC: AUGSDE77XXX").replace(
        "Belastungskonto: DE00120300000000000001",
        "Belastungskonto: DE00120300000000000001 BIC: TESTDEFFXXX",
    )
    with pytest.raises(ParseError, match="more than one BIC"):
        parse(text)


def test_one_column_in_another_currency():
    text = LAYOUT_2022.replace("Betrag Haben EUR", "Betrag Haben usd")
    with pytest.raises(ParseError, match="must be labelled EUR"):
        parse(text)


def test_period_with_a_stray_digit():
    text = LAYOUT_2022.replace("31.12.2025 Seite 1 von 1", "31.12.2025 0 Seite 1 von 1")
    with pytest.raises(ParseError, match="Zeitraum"):
        parse(text)


def test_supported_text_with_an_unsupported_word():
    text = LAYOUT_2022.replace(
        "31.01.2025 Darlehenszins -250,00", "31.01.2025 Darlehenszins Storno -250,00"
    )
    with pytest.raises(ParseError, match="unsupported booking text"):
        parse(text)


# --- third review round: cross-checks against single misreads ----------------------


def test_bic_misread_as_another_valid_bic():
    text = LAYOUT_2022.replace("BIC: AUGSDE77XXX", "BIC: AUGSDF77XXX").replace(
        "Belastungskonto: DE00120300000000000001",
        "Belastungskonto: DE00120300000000000001 BIC: TESTDEFFXXX",
    )
    with pytest.raises(ParseError, match="more than one BIC"):
        parse(text)


def test_account_number_must_be_read_twice_alike():
    text = LAYOUT_2022.replace(
        "Darlehen 1234567890\n", "Darlehen 1234567898\n"
    ).replace("Nachweis für Darlehen 1234567890", "Nachweis für Darlehen 123456789O")
    with pytest.raises(ParseError, match="account number .* not readable"):
        parse(text)
    once = LAYOUT_2022.replace(
        "Nachweis für Darlehen 1234567890", "Nachweis für Darlehen"
    )
    with pytest.raises(ParseError, match="printed only once"):
        parse(once)


def test_positive_loan_balance_is_refused():
    text = LAYOUT_2022.replace("-100.000,00", "100.000,00").replace(
        "-97.749,00\nBelastungskonto", "102.251,00\nBelastungskonto"
    )
    with pytest.raises(ParseError, match="positive"):
        parse(text)


def test_rows_out_of_date_order():
    text = LAYOUT_2022.replace(
        "31.01.2025 Darlehenszins -250,00", "31.07.2025 Darlehenszins -250,00"
    )
    with pytest.raises(ParseError, match="earlier than the row before"):
        parse(text)


def test_summary_period_disagrees_with_the_header():
    text = (
        LAYOUT_2022.replace("Seite 1 von 1", "Seite 1 von 1")
        .replace("31.12.2025 Seite", "21.12.2025 Seite")
        .replace("Kontostand am 31.12.2025", "Kontostand am 21.12.2025")
    )
    with pytest.raises(ParseError, match="Nachweis"):
        parse(text)


def test_missing_numbered_page():
    text = LAYOUT_2022.replace("Seite 1 von 1", "Seite 1 von 3")
    with pytest.raises(ParseError, match="3 pages, but only 1"):
        parse(text)


# --- fourth review round ---------------------------------------------------------


@pytest.mark.parametrize(
    "layout, old, new",
    [
        (
            "2017",
            "15.03.2019|15.03.2019|Sondertilgung",
            "15.08.2019|15.03.2019|Sondertilgung",
        ),
        (
            "2022",
            "Darlehenszins / Wert: 30.03.2025",
            "Darlehenszins / Wert: 30.08.2025",
        ),
    ],
)
def test_booking_and_value_date_months_apart(layout, old, new):
    with pytest.raises(ParseError, match="more than 31 days apart"):
        parse(LAYOUTS[layout].replace(old, new))


def test_configured_bic_is_checked():
    plugin = SparkassePlugin(UI(), {"bic": "AUGSDE77"})
    parser = plugin.get_parser("synthetic.pdf")
    assert parser.parse_text(LAYOUT_2022).bank_id == "AUGSDE77XXX"
    parser = plugin.get_parser("synthetic.pdf")
    with pytest.raises(ParseError, match="not the configured AUGSDE77XXX"):
        parser.parse_text(LAYOUT_2022.replace("AUGSDE77XXX", "AUGSDE71XXX"))
    with pytest.raises(ValueError, match="not a BIC"):
        SparkassePlugin(UI(), {"bic": "nonsense"}).get_parser("x.pdf")


# --- fifth review round ------------------------------------------------------------


def test_lost_rows_that_cancel_out_are_caught_by_the_summary():
    text = LAYOUT_2022.replace(
        "30.02.2025 Darlehenszins -248,00\n30.02.2025 Darlehensleistung 1.000,00\n",
        "30.02.2025 Darlehensleistung 752,00\n",
    )
    with pytest.raises(ParseError, match="tax summary"):
        parse(text)


def test_summary_without_the_previous_december_instalment():
    # The summary leaves out the interest of the previous December's
    # instalment booked in January, and says so.
    text = LAYOUT_2022.replace("-744,00 -5,00", "-494,00 -5,00")
    with pytest.raises(ParseError, match="tax summary"):
        parse(text)
    noted = text.replace(
        "Belastungskonto:",
        "Die Dezemberrate 2024 wurde erst im Januar 2025 gebucht.\nBelastungskonto:",
    )
    assert len(parse(noted).lines) == 7


def test_unreadable_summary_is_not_checked(caplog):
    text = LAYOUT_2022.replace("-97.749,00 -744,00 -5,00", "-97.749,00 -744,%0 -5,00")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert len(parse(text).lines) == 7
    assert any("not checked" in r.message for r in caplog.records)


def test_page_twice_in_the_file():
    text = (
        LAYOUT_2022
        + "\n\f\nJahreskontoauszug für den Zeitraum 01.01.2025 - 31.12.2025 Seite 1 von 1\n"
    )
    with pytest.raises(ParseError, match="in the file twice"):
        parse(text)
