# Sparkasse loan statement plugin for ofxstatement

Converts **Sparkasse loan account** (*Darlehenskonto*) statements, the annual
*Jahreskontoauszug* PDF, to OFX for import into Autobook, GnuCash or other
accounting software.

[ofxstatement](https://github.com/kedder/ofxstatement) is a tool to convert
proprietary bank statements to OFX format.

## Supported statements

The plugin reads the text layer of the PDF. Three layouts are supported, all
verified against real statements of the Stadtsparkasse Augsburg:

| Years      | Booking rows                                         | Signs                            |
|------------|------------------------------------------------------|----------------------------------|
| 2014–2016  | booking date, value date, text, amount; IBAN printed next to the account number; balance rows `31.12.2015 Kontostand …` | trailing: `1.234,56-` / `90,00+` |
| 2017–2021  | booking date, value date, text, amount; `Kontostand am …` | trailing                         |
| from 2022  | booking date, text (`… / Wert: <date>` when the value date differs), amount | leading `-` for a debit, a credit unsigned |

Other Sparkassen print loan statements from the same system and may well
convert, but only the layouts above have been checked. Any statement the
plugin cannot read completely is rejected (see [Failures](#failures)), never
converted in part.

### Scanned statements

Statements received on paper must be OCR'd first, for example with
[OCRmyPDF](https://ocrmypdf.readthedocs.io/) or by Paperless-ngx (use its
*archived* PDF, which has the text layer). The parser tolerates the usual OCR
noise of such scans: table rules read as `|`, `[`, `!` or quotes (or as a `1`
touching the date), margin marks before a row (one- or two-digit numbers,
fragments of up to three letters), spaces inside an amount (`123 ,45`),
repeated or low commas (`1.234, ,56`, `123‚45`), a dropped dot in the value
date (`31.122019`), a row whose text and amount OCR put on two lines with the
same dates, and misspelt booking texts (`Darienensieistung`). It never adds,
drops or moves a digit, and every statement must still reconcile to the cent
(below).

A misread booking text is matched to a known text of the same direction
(credit or debit) only when it is clearly closest to that one, and closer to
it than to any text of the other direction or any known unsupported text
(`Überweisungsausgang`, `Storno`, …); a warning names each such correction.
A value-date column damaged beyond that (`131.12.2020`) is left out (no
`DTUSER`) with a warning. The booking date, the period, the balances and the
account are never repaired: anything in the table that looks like a row but
cannot be read completely rejects the statement.

## Account

| OFX        | Value                                                                  |
|------------|------------------------------------------------------------------------|
| `BANKID`   | the bank's BIC from the page footer, always in the 11-character form (`AUGSDE77` on older statements is `AUGSDE77XXX`, the same institution) |
| `ACCTID`   | the 10-digit loan account number (`Darlehen 1234567890`), printed in every layout; where the 2014–2016 layout also prints an IBAN, it must contain that number |
| `ACCTTYPE` | `CREDITLINE`                                                           |
| `CURDEF`   | `EUR`                                                                  |

OFX 1.x has no account type for a loan in a bank statement (`STMTRS`); a loan
is money owed to the bank, so it is written as a line of credit. The Autobook
OFX profile does not settle a loan type; `CREDITLINE` is what the plugin's
issue asked for.

The account number, not an IBAN, is the `ACCTID`, because it is the one
identity every layout prints: the IBAN appears only on the 2014–2016
statements, and computing one would need the bank code, which the later
statements do not show.

## Balances, period and signs

- **Period** (`DTSTART`/`DTEND`): from the header, *Jahreskontoauszug für den
  Zeitraum 01.01.2025 - 31.12.2025*, not from the first and last booking. A
  statement closing a repaid loan ends on the day the account was closed.
- **Balances**: the opening and closing *Kontostand*, which must be dated on
  the first and last day of the period. The closing balance is written as
  `LEDGERBAL`; the opening balance is kept as the statement's
  `start_balance` (ofxstatement does not write it to OFX).
- **Reconciliation**: opening balance + all bookings must equal the closing
  balance exactly, or the statement is rejected.
- **Sign convention**: amounts and balances are signed as on the statement,
  seen from the loan account. The balance owed is **negative**
  (`-97.749,00`); interest and fees charged are negative (they increase the
  debt); instalments and repayments are positive.
- **End of February**: the bank counts interest in 30-day months and books
  the February instalment on `30.02.` (or `29.02.` in a common year). Such a
  date is written as the last day of February; any other impossible date is
  an error.
- **Exact amounts**: an amount with more than two decimals is refused (a
  sub-cent value is never rounded). Set `exact_amounts = true` in the
  ofxstatement configuration (or pass `--exact-amounts`) so the writer keeps
  every amount unrounded too.
- **Reproducible output**: with `SOURCE_DATE_EPOCH` set (ofxstatement 0.9.4),
  converting the same PDF twice gives byte-identical files.

## Bookings, interest and principal

Each row of the statement is one OFX transaction:

| Booking text          | OFX `TRNTYPE` | Direction |
|-----------------------|---------------|-----------|
| `Darlehensleistung`   | `PAYMENT`     | credit (instalment received) |
| `Sondertilgung`       | `PAYMENT`     | credit (unscheduled repayment) |
| `Überweisungseingang` | `XFER`        | credit |
| `sonstige Gutschrift` | `CREDIT`      | credit |
| `Darlehenszins`       | `INT`         | debit (interest charged) |
| `Zinsen`              | `INT`         | debit (interest charged; earlier label) |
| `Bereith.Zinsen`      | `INT`         | debit (commitment interest before payout) |
| `Kontoauszugspreis`   | `SRVCHG`      | debit (statement fee) |
| `Darlehensauszahlung` | `DEBIT`       | debit (loan disbursement) |
| `Auszahlung`          | `DEBIT`       | debit (payout) |

A booking text not in this table, or an amount in the wrong direction for its
text, rejects the statement.

**Interest and principal.** The statement does not split an instalment into
principal and interest within one row. It books the month's interest to the
loan as its own row (`Darlehenszins`/`Zinsen`, a debit) and the instalment
received as another (`Darlehensleistung`, a credit, the whole amount paid).
The plugin keeps exactly that: two OFX lines with their own stable IDs, the
interest one typed `INT`. The principal repaid is the instalment plus the
(negative) interest of the same date, which is also how the loan balance
moves. Nothing is computed or split by the plugin.

## Payee, memo and transaction IDs (memo format 1)

The payee and memo are part of this plugin's output contract: a consumer that
recognises a re-converted line by its date, amount and memo relies on them
staying the same. The format is versioned as `MEMO_FORMAT_VERSION` (currently
**1**, logged with the plugin version on every conversion); any change to it
bumps the version and is noted in the CHANGELOG. A golden test pins it.

- `NAME` (payee): the booking text's label exactly as in the table above
  (`Darlehenszins`), whatever the OCR read.
- `MEMO`: the same label.
- `DTUSER`: the value date, only when the statement shows one that differs
  from the booking date.
- `FITID`: the first 16 hex digits of the SHA-256 of the UTF-8 string
  `<account>|<booking date>|<value date>|<amount>|<label>|<n>`, where the
  dates are ISO (`2025-02-28`), the value date is empty unless written as
  `DTUSER`, the amount is the signed decimal (`-248.00`, `1000.00`) and `n`
  counts the earlier rows of the statement with all of these the same, from
  0. The ID depends only on what the statement states, not on OCR noise, so
  a re-scan or re-OCR of the same statement gives the same IDs (unless a
  value date is readable in one scan and not in the other: see the
  warning).

## Failures

A statement is rejected (`ParseError`, with the reason) instead of converted
when:

- it is not a loan account statement (no *Kontoauszug … Zeitraum* header
  with a *Darlehen* account line), or the PDF cannot be read or has no text
  layer;
- a `Darlehen …` account number anywhere on the statement is unreadable, the
  number is printed only once (so a misread digit could not be noticed), or
  the file holds statements of more than one loan account (two statements
  scanned into one PDF: convert one statement per file);
- the IBAN beside the account number is unreadable or another account's;
- the BIC is missing, a `BIC` on the statement is unreadable, or two German
  BICs on it differ (labelled or not);
- a period header is unreadable, or two different periods are printed;
- the two amount columns (`Soll`, `Haben`) are not both labelled EUR;
- the opening or closing balance is missing, unreadable (anything on the
  line besides the label, a date and an amount), or not dated on the
  period's first and last day;
- a line in the table looks like a row but cannot be read completely (a
  damaged booking date, an amount OCR'd as `999,%-`, a lost digit, a row
  whose text and amount cannot be paired, a row without the value date
  column its layout has, or with one its layout does not have), or a row
  appears before the opening or after the closing balance;
- a page between the opening and the closing balance has no text (a page
  that was not OCR'd), or the statement numbers more pages (`Seite 1 von 3`)
  than the file has;
- the tax summary (`Nachweis`) states a different period than the header,
  or its interest (`Sollzinsen`) or fee (`Sonstige Kosten`) total does not
  match the rows (this catches rows lost together whose amounts cancel out).
  The summary leaves out the interest of the previous December's instalment
  when it was booked in January and the statement says so (`Dezemberrate`);
  that is allowed. An unreadable summary is not checked (a warning says so);
- a page of the statement is in the file twice;
- a balance is positive: a loan account is never in credit on these
  statements, and a positive balance is far more likely a minus sign the OCR
  lost;
- the rows are not in date order, or a row's booking and value date are
  more than 31 days apart (a misread date; real ones differ by days);
- the `bic` setting is set and the statement's BIC differs from it;
- a booking date is outside the period (a misread year);
- a booking text is unknown or unsupported (or contains an unsupported text
  such as `Storno`), or an amount's sign does not fit its text or the
  statement's sign convention (including two different signs);
- an amount has more than two decimals, or more digits than any loan;
- the bookings do not add up from the opening to the closing balance.

A rejected scan can often be converted after OCR'ing it again (for example
with a higher resolution or `--force-ocr`).

## Installation

```
pip install ofxstatement-sparkasse
```

Or from source:

```
git clone https://github.com/Ralphovi/ofxstatement-sparkasse
cd ofxstatement-sparkasse
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

## Usage

```
ofxstatement convert -t sparkasse --exact-amounts Jahreskontoauszug.pdf loan.ofx
```

Debug logging (`ofxstatement -d convert …`) shows the parser's decisions.

### Configuration

Optional, in the ofxstatement configuration (`ofxstatement edit-config`):

```ini
[sparkasse-loan]
plugin = sparkasse
exact_amounts = true
# The BIC the statements must show. Recommended: a single-page statement
# prints its BIC once, so a misread character could otherwise not be noticed.
bic = AUGSDE77XXX
```

Then convert with `-t sparkasse-loan`.

## Development

```
make            # tests, mypy, black, ruff
```

The tests use synthetic statements only (`tests/fixtures.py`): invented
customers, account number and amounts. Never add a real statement, account
number or amount to the repository.

## License

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.

Copyright (C) 2026  Eduard Ralph
