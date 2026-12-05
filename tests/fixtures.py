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
"""Synthetic statements, one per layout, as the text layer of the PDF reads.

Everything here is invented: the customers, the address, the account number
(1234567890), the IBANs (check digits 00, so not valid IBANs) and every
amount. Only the bank's name, address and BIC are real (public).
"""

FOOTER = """\
Stadtsparkasse Augsburg Vorstand: Telefon 0000 0000-0 Registergericht: Augsburg HRA 0000
Halderstraße 1 Fax 0000 0000-0000
86150 Augsburg Internet: www.sska.de
Kreditanstalt des öffentlichen Rechts E-Mail: mail@sska.de BIC: {bic}
Sparkassen-Finanzgruppe
"""

LETTER_HEAD = """\
Stadtsparkasse
Augsburg
Stadtsparkasse Augsburg, Postfach 00 00 00, 86000 Augsburg
Herrn und Frau
Max und Erika Mustermann
Musterstraße 1
12345 Musterstadt
2. Januar {year}
"""

# Statements from 2022: one date column (value date in the text when it
# differs), a debit with a leading "-", a credit unsigned. The bank books the
# end of February as 30.02.
LAYOUT_2022 = LETTER_HEAD.format(year=2026) + """\
Jahreskontoauszug für den Zeitraum 01.01.2025 - 31.12.2025 Seite 1 von 1
Darlehen 1234567890
Datum Erläuterung Betrag Soll EUR Betrag Haben EUR
Kontostand am 01.01.2025 -100.000,00
31.01.2025 Darlehenszins -250,00
31.01.2025 Kontoauszugspreis -5,00
31.01.2025 Darlehensleistung 1.000,00
30.02.2025 Darlehenszins -248,00
30.02.2025 Darlehensleistung 1.000,00
31.03.2025 Darlehenszins / Wert: 30.03.2025 -246,00
31.03.2025 Darlehensleistung / Wert: 30.03.2025 1.000,00
Kontostand am 31.12.2025 -97.749,00
Belastungskonto: DE00120300000000000001
Nachweis für Darlehen 1234567890 Zeitraum 01.01.2025 - 31.12.2025
Max und Erika Mustermann, Musterstraße 1, 12345 Musterstadt
Kontostand EUR Sollzinsen EUR Sonstige Kosten EUR
-97.749,00 -744,00 -5,00
""" + FOOTER.format(bic="AUGSDE77XXX")

# Statements from 2017 to 2021: booking and value date columns, every amount
# with a trailing sign, "Kontostand am <date>".
LAYOUT_2017 = LETTER_HEAD.format(year=2020) + """\
Jahreskontoauszug für den Zeitraum 01.01.2019 - 31.12.2019 Seite 1 von 1
Darlehen 1234567890
Datum |Wert Erläuterung Betrag Soll EUR Betrag Haben EUR
Kontostand am 01.01.2019 50.000,00-
30.01.2019|30.01.2019|Zinsen 131,17-
30.01.2019|30.01.2019|Kontoauszugspreis 5,00-
30.01.2019|30.01.2019|Darlehensleistung 500,00+
28.02.2019|28.02.2019|Zinsen 123,75-
28.02.2019|28.02.2019|Darlehensleistung 500,00+
15.03.2019|15.03.2019|Sondertilgung 5.000,00+
Kontostand am 31.12.2019 44.259,92-
Bitte Hinweise zum Kontoauszug beachten.
Belastungskonto: DE00120300000000000001
Nachweis für Darlehen 1234567890 Zeitraum 01.01.2019 - 31.12.2019
Kontostand EUR Sollzinsen EUR Sonstige Kosten EUR
44.259,92- 254,92- 5,00-
""" + FOOTER.format(bic="AUGSDE77XXX")

# Statements from 2014 to 2016: the IBAN next to the account number, the
# balance rows "<date> Kontostand <amount>", table rules between columns.
LAYOUT_2014 = LETTER_HEAD.format(year=2016) + """\
Jahreskontoauszug für den Zeitraum 01.01.2015 - 31.12.2015 Seite 1 von 1
Darlehen 1234567890, DE00 7205 0000 1234 5678 90
Datum | Wert | Erläuterung | Betrag-Soll EUR | Betrag-Haben EUR
01.01.2015 | | Kontostand | 0,00+
15.01.2015 | 15.01.2015 | Darlehensauszahlung | 20.000,00- |
30.01.2015 | 30.01.2015 | Bereith.Zinsen | 50,00- |
30.01.2015 | 30.01.2015 | Zinsen | 40,00- |
30.01.2015 | 30.01.2015 | Darlehensleistung | | 90,00+
31.12.2015 | | Kontostand | 20.000,00-
Belastungskonto: 0000000001/12030000 Bitte Rückseite beachten.
Nachweis für Darlehen 1234567890 Zeitraum 01.01.2015 - 31.12.2015
Kontostand EUR | Sollzinsen EUR davon Bereithalt.-Zinsen | Sonstige Kosten EUR
""" + FOOTER.format(bic="AUGSDE77")

LAYOUTS = {"2022": LAYOUT_2022, "2017": LAYOUT_2017, "2014": LAYOUT_2014}
