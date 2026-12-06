# Changelog

## [Unreleased]

## [0.1.0] - 2026-12-06

### Added
- Initial plugin `sparkasse`: Sparkasse loan account (Darlehenskonto)
  annual statements, PDF with a text layer (OCR'd scans included), to OFX
  `STMTRS` with `BANKID` (BIC) + `ACCTID` (loan account number) +
  `ACCTTYPE` `CREDITLINE`.
- Three layouts verified: 2014–2016, 2017–2021 and from 2022.
- Period and opening/closing balance from the statement; the bookings must
  reconcile exactly.
- Interest and instalment as separate lines, as the statement books them.
- Sub-cent amounts refused; `30.02.` (30-day months) read as the last day of
  February.
- `MEMO_FORMAT_VERSION` 1: payee/memo/ID format documented in the README,
  logged with the plugin version, pinned by a golden test.
