import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from bill_inbox.config import Source


class NeedsReview(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class InformationalDocument(Exception):
    pass


@dataclass(frozen=True)
class Statement:
    account_ref: str
    statement_date: date | None
    period_start: date | None
    period_end: date
    due_date: date | None
    currency: str
    amount_due: Decimal
    minimum_payment: Decimal | None
    electricity_details: dict[str, str | None] | None = None


COMMON = {
    "period_start": "Period Start",
    "period_end": "Period End",
}
CREDIT_CARD = {
    **COMMON,
    "account": "Card Number",
    "statement_date": "Statement Date",
    "due_date": "Payment Due Date",
    "amount_due": "Total Amount Due",
    "minimum_payment": "Minimum Payment",
}
ELECTRICITY = {
    **COMMON,
    "account": "Account Number",
    "statement_date": "Bill Date",
    "due_date": "Due Date",
    "amount_due": "Amount Due",
}
LABELS = {"credit_card": CREDIT_CARD, "electricity": ELECTRICITY}
ITEMIZED_PARSERS = frozenset({"sampath", "commercial", "ndb"})
LAYOUT_PARSERS = ITEMIZED_PARSERS | {"ceb"}
CEB_NUMBER = r"-?(?:[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})(?:\.[0-9]{1,2})?"
CEB_BALANCE = rf"(?:{CEB_NUMBER}(?:\s+CR)?|\({CEB_NUMBER}\))"
CEB_SUMMARY = re.compile(
    rf"\s*{CEB_BALANCE}\s+-\s+({CEB_NUMBER})\s+-\s+{CEB_NUMBER}"
    rf"\s+\+\s+{CEB_NUMBER}\s+\+\s+({CEB_NUMBER})\s+=\s+{CEB_BALANCE}\s*"
)


def extract_text(pdf: bytes, passwords: Sequence[str] | str | None, *, layout: bool = False) -> str:
    if not pdf.startswith(b"%PDF-"):
        raise NeedsReview("invalid_pdf")
    # The library's diagnostics can include PDF-supplied text.
    logging.getLogger("pypdf").setLevel(logging.CRITICAL + 1)
    try:
        reader = PdfReader(BytesIO(pdf))
        if reader.is_encrypted:
            candidates = (passwords,) if isinstance(passwords, str) else passwords
            if not candidates:
                raise NeedsReview("password_required")
            if not any(reader.decrypt(candidate) for candidate in candidates):
                raise NeedsReview("password_incorrect")
        if len(reader.pages) > 100:
            raise NeedsReview("pdf_page_limit")
        mode = "layout" if layout else "plain"
        text = "\n".join(page.extract_text(extraction_mode=mode) or "" for page in reader.pages)
    except (
        PdfReadError,
        ValueError,
        IndexError,
        KeyError,
        TypeError,
        OverflowError,
        RecursionError,
    ):
        raise NeedsReview("unreadable_pdf") from None
    if not text.strip():
        raise NeedsReview("scanned_or_no_text")
    return text


def field(text: str, label: str, key: str) -> str:
    pattern = r"^[ \t]*" + re.escape(label) + r"[ \t]*(?::[ \t]*|[ \t]+|[ \t]*\n[ \t]*)([^\n]+)"
    matches = {match.strip() for match in re.findall(pattern, text, re.IGNORECASE | re.MULTILINE)}
    matches.discard("")
    if len(matches) != 1:
        raise NeedsReview(("ambiguous_" if matches else "missing_") + key)
    return matches.pop()


def parse_money(raw: str, currency: str) -> Decimal:
    raw = raw.strip()
    credit = raw.upper().endswith(" CR") or (raw.startswith("(") and raw.endswith(")"))
    if raw.upper().endswith(" CR"):
        raw = raw[:-3].strip()
    elif credit:
        raw = raw[1:-1].strip()
    markers = [currency]
    if currency == "LKR":
        markers.extend(["Rs.", "Rs"])
    for marker in markers:
        raw = re.sub(r"^(?i:" + re.escape(marker) + r")(?:\s+|(?=[\d-]))", "", raw)
        raw = re.sub(r"\s+(?i:" + re.escape(marker) + r")$", "", raw)
    if not re.fullmatch(r"-?(?:\d{1,12}|\d{1,3}(?:,\d{3}){1,3})(?:\.\d{1,2})?", raw):
        raise NeedsReview("invalid_amount")
    amount = Decimal(raw.replace(",", "")).quantize(Decimal("0.01"))
    if credit and amount < 0:
        raise NeedsReview("invalid_amount")
    return -amount if credit else amount


def parse_statement(text: str, source: Source) -> Statement:
    if source.parser == "ceb":
        return parse_ceb(text, source)
    if source.parser == "sampath":
        return parse_sampath(text, source)
    if source.parser == "commercial":
        return parse_commercial(text, source)
    if source.parser == "ndb":
        return parse_ndb(text, source)
    labels = LABELS[source.parser] | source.fields
    values = {key: field(text, labels[key], key) for key in LABELS[source.parser]}
    account = re.sub(r"[ \t-]", "", values["account"])
    if not re.fullmatch(r"[0-9xX*•]{4,32}", account) or account[-4:] != source.account_last4:
        raise NeedsReview("unexpected_account")
    dates = {}
    for key in ("statement_date", "period_start", "period_end", "due_date"):
        try:
            dates[key] = datetime.strptime(values[key], source.date_format).date()
        except ValueError:
            raise NeedsReview("invalid_" + key) from None
    if dates["period_start"] > dates["period_end"] or dates["due_date"] < dates["statement_date"]:
        raise NeedsReview("invalid_billing_dates")
    amount = parse_money(values["amount_due"], source.currency)
    minimum = (
        parse_money(values["minimum_payment"], source.currency)
        if "minimum_payment" in values
        else None
    )
    if minimum is not None and (minimum < 0 or minimum > max(amount, Decimal(0))):
        raise NeedsReview("invalid_minimum_payment")
    return Statement(
        **dates,
        account_ref="****" + account[-4:],
        currency=source.currency,
        amount_due=amount,
        minimum_payment=minimum,
    )


def ceb_quantity(text: str, label: str, currency: str) -> str | None:
    values = set(
        re.findall(
            rf"\b{re.escape(label)}[ \t]+({CEB_NUMBER})[ \t]*$", text, re.MULTILINE | re.IGNORECASE
        )
    )
    if len(values) != 1:
        return None
    try:
        return f"{parse_money(values.pop(), currency):.2f}"
    except NeedsReview:
        return None


def parse_ceb(text: str, source: Source) -> Statement:
    """Read the summary and meter reading columns of a CEB monthly eBill."""
    lines = text.splitlines()
    accounts = set(re.findall(r"Electricity A/C No\.[ \t]*:[ \t]*(\d{10})\b", text))
    if len(accounts) != 1 or accounts.pop()[-4:] != source.account_last4:
        raise NeedsReview("unexpected_account")
    summary_rows = [
        index
        for index, line in enumerate(lines)
        if re.search(r"Previous Due.*Payments.*Credits.*Debits.*This Month Charge.*Total Due", line)
    ]
    if len(summary_rows) != 1:
        raise NeedsReview("missing_or_ambiguous_summary")
    summary = summary_rows[0]
    amount_rows = [line for line in lines[summary + 1 : summary + 5] if line.count("=") == 1]
    if len(amount_rows) != 1:
        raise NeedsReview("missing_or_ambiguous_amount_due")
    summary_line = amount_rows[0]
    summary_values = CEB_SUMMARY.fullmatch(summary_line)
    details = {
        "units_consumed": ceb_quantity(text, "No. of Units Consumed (kWh)", source.currency),
        "units_charge": ceb_quantity(text, "Charge for Units Consumed (Rs.)", source.currency),
        "payments_received": f"{parse_money(summary_values[1], source.currency):.2f}"
        if summary_values
        else None,
        "current_month_charge": f"{parse_money(summary_values[2], source.currency):.2f}"
        if summary_values
        else None,
    }
    # The two dated readings begin their own rows. Dates in the outstanding-payment
    # section are in other columns and have no meter reading alongside them.
    readings = []
    for line in lines[summary + 1 :]:
        match = re.match(r"^ {0,8}(\d{4}-\d{2}-\d{2}) {4,}\d+\b", line)
        if match:
            try:
                readings.append(date.fromisoformat(match[1]))
            except ValueError:
                raise NeedsReview("invalid_meter_reading_date") from None
    if len(readings) != 2 or readings[0] <= readings[1]:
        raise NeedsReview("missing_or_ambiguous_meter_readings")
    return Statement(
        account_ref="****" + source.account_last4,
        statement_date=None,
        period_start=readings[1],
        period_end=readings[0],
        due_date=None,
        currency=source.currency,
        amount_due=parse_money(summary_line.rsplit("=", 1)[-1], source.currency),
        minimum_payment=None,
        electricity_details=details,
    )


def parse_sampath(text: str, source: Source) -> Statement:
    """Read the five columns of the Sampath credit card eStatement summary."""
    header = re.compile(
        r"Account Number\s+Statement Date\s+Total Outstanding\s+Payment Due Date\s+Minimum Payment"
    )
    lines = text.splitlines()
    headers = [index for index, line in enumerate(lines) if header.search(line)]
    if not headers:
        if re.search(
            r"^\s*SAMPATH CARD eStatement[ \t]+INSTRUCTIONS\s*$", text, re.IGNORECASE | re.MULTILINE
        ):
            raise InformationalDocument
        raise NeedsReview("missing_or_ambiguous_summary")
    account = r"(?:[\dXx*•]{2,4} ){3}[\d]{4}"
    day = r"\d{2}/\d{2}/\d{4}"
    money = r"(?:[A-Z]{3}\s+)?[()\d,.-]+(?: CR)?"
    row = re.compile(
        rf"^\s*({account}) {{2,}}({day}) {{2,}}({money}) {{2,}}({day}) {{2,}}({money})\s*$"
    )
    # The summary repeats on each page. Accept identical rows and flag conflicting values.
    matches = set()
    for summary, next_summary in zip(headers, [*headers[1:], len(lines)], strict=True):
        matches.update(
            match.groups()
            for line in lines[summary + 1 : min(summary + 33, next_summary)]
            if (match := row.fullmatch(line))
        )
    if len(matches) != 1:
        raise NeedsReview("missing_or_ambiguous_summary_values")
    account_value, issued, outstanding, due, minimum_payment = matches.pop()
    if account_value[-4:] != source.account_last4:
        raise NeedsReview("unexpected_account")
    try:
        statement_date = datetime.strptime(issued, "%d/%m/%Y").date()
        due_date = datetime.strptime(due, "%d/%m/%Y").date()
    except ValueError:
        raise NeedsReview("invalid_billing_dates") from None
    if due_date < statement_date:
        raise NeedsReview("invalid_billing_dates")
    amount = parse_money(outstanding, source.currency)
    minimum = parse_money(minimum_payment, source.currency)
    if minimum < 0 or minimum > max(amount, Decimal(0)):
        raise NeedsReview("invalid_minimum_payment")
    return Statement(
        account_ref="****" + source.account_last4,
        statement_date=statement_date,
        period_start=None,
        period_end=statement_date,
        due_date=due_date,
        currency=source.currency,
        amount_due=amount,
        minimum_payment=minimum,
    )


@dataclass(frozen=True)
class StatementTransaction:
    posted_date: date
    transaction_date: date
    description: str
    amount: Decimal
    original_amount: Decimal | None
    original_currency: str | None


# The foreign amount is appended to the posted amount, for example 125.00(USD - 0.40).
TRANSACTION_DATE = r"\d{2}/\d{2}/(?:\d{4}|\d{2})"
TRANSACTION_MONEY = r"[+-]?[\d,]+\.\d{2}(?:[ \t]*(?:CR|DR))?"
TRANSACTION_ROW = re.compile(
    rf"^[ \t]*({TRANSACTION_DATE})[ \t]+(.+?)({TRANSACTION_DATE})[ \t]{{2,}}"
    rf"({TRANSACTION_MONEY})(?:[ \t]*\(([A-Z]{{3}})[ \t]*[-:][ \t]*"
    rf"({TRANSACTION_MONEY})\)(?:[ \t]*(CR|DR))?)?[ \t]*$"
)
TRANSACTION_START = re.compile(rf"^[ \t]*{TRANSACTION_DATE}[ \t]+")
TRANSACTION_TOTAL = re.compile(rf"^\s*TOTAL (DEBITS|CREDITS)[ \t]+({TRANSACTION_MONEY})\s*$")


def parse_sampath_transactions(text: str, currency: str) -> list[StatementTransaction]:
    lines = text.splitlines()
    headers = [
        index
        for index, line in enumerate(lines)
        if all(
            label in line for label in ("Post Date", "Transaction Date", "Description", "Amount")
        )
    ]
    if not headers:
        raise NeedsReview("transaction_table_missing")
    transactions = []
    for line in lines[headers[0] + 1 :]:
        if not TRANSACTION_START.match(line):
            continue
        row = TRANSACTION_ROW.fullmatch(line)
        if row is None:
            raise NeedsReview("unreadable_transaction_row")
        posted, description, transaction_date, amount, foreign_currency, foreign_amount, suffix = (
            row.groups()
        )
        if suffix and not amount.endswith(suffix):
            if amount.endswith(("CR", "DR")):
                raise NeedsReview("ambiguous_transaction_direction")
            amount += " " + suffix
        try:
            posted_on = datetime.strptime(
                posted, "%d/%m/%y" if len(posted) == 8 else "%d/%m/%Y"
            ).date()
            transacted_on = datetime.strptime(
                transaction_date, "%d/%m/%y" if len(transaction_date) == 8 else "%d/%m/%Y"
            ).date()
        except ValueError:
            raise NeedsReview("invalid_transaction_date") from None
        merchant = " ".join(description.replace("\x00", "").split())
        if not merchant:
            raise NeedsReview("transaction_description_missing")
        value = parse_transaction_amount(amount, currency)
        original = (
            parse_transaction_amount(foreign_amount, foreign_currency) if foreign_amount else None
        )
        if original is not None and value < 0:
            original = -abs(original)
        transactions.append(
            StatementTransaction(
                posted_date=posted_on,
                transaction_date=transacted_on,
                description=merchant,
                amount=value,
                original_amount=original,
                original_currency=foreign_currency,
            )
        )

    totals = {}
    for line in lines:
        if match := TRANSACTION_TOTAL.fullmatch(line):
            side, amount = match.groups()
            totals.setdefault(side, set()).add(abs(parse_transaction_amount(amount, currency)))
    if not transactions and "DEBITS" not in totals:
        raise NeedsReview("transaction_totals_missing")
    debits = sum((item.amount for item in transactions if item.amount > 0), Decimal(0))
    credits = -sum((item.amount for item in transactions if item.amount < 0), Decimal(0))
    for side, total in (("DEBITS", debits), ("CREDITS", credits)):
        if side in totals and totals[side] != {total}:
            raise NeedsReview("transaction_totals_mismatch")
    return transactions


def parse_transaction_amount(raw: str, currency: str) -> Decimal:
    amount = re.sub(r"\s*(CR|DR)$", r" \1", raw)
    return parse_money(amount.removesuffix(" DR").removeprefix("+"), currency)


COMMERCIAL_CARD = re.compile(
    rf"^\s*(?:\d{{4}}[ \t]+){{2}}(?:[*Xx]{{4}})[ \t]+(\d{{4}})[ \t]{{2,}}({TRANSACTION_DATE})\s*$"
)
COMMERCIAL_TRANSACTION_START = re.compile(r"^\s*(\d{2}/\d{2})[ \t]+(\d{2}/\d{2})[ \t]+")
MONEY_AT_END = re.compile(rf"(?:^|[ \t]{{2,}})({TRANSACTION_MONEY})[ \t]*$")
COMMERCIAL_OPENING = re.compile(
    rf"^\s*OPENING BALANCE[ \t]{{2,}}({TRANSACTION_MONEY})", re.IGNORECASE
)


def commercial_header(text: str, currency: str) -> tuple[str, date, date, Decimal, Decimal, int]:
    """Read the values in the right summary column above the card number."""
    lines = text.splitlines()
    found = {}
    for index, line in enumerate(lines):
        card = COMMERCIAL_CARD.fullmatch(line)
        if card is None:
            continue
        # The template prints its headings as graphics. The four values share an aligned right column.
        right_edge = card.start(2)
        column = max(0, right_edge - 18)
        date_pattern = re.compile(rf"(?:^|[ \t]{{2,}})({TRANSACTION_DATE})[ \t]*$")
        values = []
        for row in lines[max(0, index - 22) : index]:
            if value := date_pattern.search(row):
                if value.start(1) >= column:
                    values.append(("date", value[1]))
            elif (value := MONEY_AT_END.search(row)) and value.start(1) >= column:
                values.append(("money", value[1]))
        if [kind for kind, _ in values] != ["date", "money", "money"]:
            continue
        billing, total, minimum = (value for _, value in values)
        issued, due = (commercial_date(value) for value in (billing, card[2]))
        key = (
            card[1],
            issued,
            due,
            parse_transaction_amount(total, currency),
            parse_transaction_amount(minimum, currency),
        )
        found[key] = column
    if len(found) != 1:
        raise NeedsReview("missing_or_ambiguous_commercial_summary")
    key, boundary = found.popitem()
    return (*key, boundary)


def commercial_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%d/%m/%y" if len(value) == 8 else "%d/%m/%Y").date()
    except ValueError:
        raise NeedsReview("invalid_billing_dates") from None


def parse_commercial(text: str, source: Source) -> Statement:
    account, issued, due, amount, minimum, _ = commercial_header(text, source.currency)
    if account != source.account_last4:
        raise NeedsReview("unexpected_account")
    if due < issued:
        raise NeedsReview("invalid_billing_dates")
    if minimum < 0 or minimum > max(amount, Decimal(0)):
        raise NeedsReview("invalid_minimum_payment")
    return Statement(
        account_ref="****" + account,
        statement_date=issued,
        period_start=None,
        period_end=issued,
        due_date=due,
        currency=source.currency,
        amount_due=amount,
        minimum_payment=minimum,
    )


def commercial_transaction_date(day_month: str, issued: date) -> date:
    day, month = map(int, day_month.split("/"))
    year = issued.year - ((month, day) > (issued.month, issued.day))
    try:
        return date(year, month, day)
    except ValueError:
        raise NeedsReview("invalid_transaction_date") from None


def parse_commercial_transactions(
    text: str,
    currency: str,
    issued: date,
    outstanding: Decimal,
) -> list[StatementTransaction]:
    *_, boundary = commercial_header(text, currency)
    openings = set()
    transactions = []
    for line in text.splitlines():
        if opening := COMMERCIAL_OPENING.match(line):
            openings.add(parse_transaction_amount(opening[1], currency))
            # Widen the cutoff when the ledger prints closer to the right summary column.
            boundary = max(boundary, opening.end(1) + 5)
        # Exclude the running statement summary on the right side of the printed ledger.
        ledger = line[:boundary]
        if dates := COMMERCIAL_TRANSACTION_START.match(ledger):
            amount = MONEY_AT_END.search(ledger, dates.end())
            if amount is None:
                raise NeedsReview("unreadable_transaction_row")
            description = " ".join(ledger[dates.end() : amount.start()].replace("\x00", "").split())
            if not description:
                raise NeedsReview("transaction_description_missing")
            transactions.append(
                StatementTransaction(
                    posted_date=commercial_transaction_date(dates[1], issued),
                    transaction_date=commercial_transaction_date(dates[2], issued),
                    description=description,
                    amount=parse_transaction_amount(amount[1], currency),
                    original_amount=None,
                    original_currency=None,
                )
            )
    if len(openings) != 1:
        raise NeedsReview("unreadable_opening_balance")
    if openings.pop() + sum((item.amount for item in transactions), Decimal(0)) != outstanding:
        raise NeedsReview("transaction_totals_mismatch")
    return transactions


NDB_DATE = r"\d{2}-[A-Za-z]{3}-\d{4}"
NDB_CARD = re.compile(r"^[ \t]*\d{6}[xX*]{6}(\d{4})\b", re.MULTILINE)
NDB_PERIOD = re.compile(rf"({NDB_DATE})[ \t]*/[ \t]*({NDB_DATE})[ \t]+({NDB_DATE})")
NDB_TRANSACTION = re.compile(rf"^[ \t]*({NDB_DATE})[ \t]+({NDB_DATE})[ \t]+")
NDB_SUMMARY = re.compile(r"Closing Balance[ \t]+Past Due[ \t]+Minimum Due", re.IGNORECASE)
NDB_TOTALS = re.compile(
    r"Opening Balance.*Total Credits.*Total Debits.*Closing Balance", re.IGNORECASE
)


def ndb_date(raw: str, reason: str) -> date:
    try:
        return datetime.strptime(raw, "%d-%b-%Y").date()
    except ValueError:
        raise NeedsReview(reason) from None


def ndb_money_row(
    text: str,
    header: re.Pattern[str],
    columns: int,
    currency: str,
) -> list[Decimal]:
    pattern = re.compile(
        rf"^[ \t]*({TRANSACTION_MONEY})"
        + (rf"[ \t]{{2,}}({TRANSACTION_MONEY})" * (columns - 1))
        + r"(?=[ \t]{2,}|[ \t]*$)"
    )
    lines = text.splitlines()
    observed = set()
    for index, line in enumerate(lines):
        if not header.search(line):
            continue
        for row in lines[index + 1 : index + 9]:
            if match := pattern.match(row):
                observed.add(match.groups())
                break
    if len(observed) != 1:
        raise NeedsReview("missing_or_ambiguous_ndb_summary")
    return [parse_transaction_amount(value, currency) for value in observed.pop()]


def parse_ndb(text: str, source: Source) -> Statement:
    accounts = set(NDB_CARD.findall(text))
    if accounts != {source.account_last4}:
        raise NeedsReview("unexpected_account")
    periods = set(NDB_PERIOD.findall(text))
    if len(periods) != 1:
        raise NeedsReview("missing_or_ambiguous_ndb_period")
    start, end, due = (ndb_date(value, "invalid_billing_dates") for value in periods.pop())
    if not start <= end <= due:
        raise NeedsReview("invalid_billing_dates")
    amount, _, minimum = ndb_money_row(text, NDB_SUMMARY, 3, source.currency)
    if minimum < 0 or minimum > max(amount, Decimal(0)):
        raise NeedsReview("invalid_minimum_payment")
    return Statement(
        account_ref="****" + source.account_last4,
        statement_date=end,
        period_start=start,
        period_end=end,
        due_date=due,
        currency=source.currency,
        amount_due=amount,
        minimum_payment=minimum,
    )


def parse_ndb_transactions(
    text: str,
    currency: str,
    outstanding: Decimal,
) -> list[StatementTransaction]:
    opening, credits, debits, closing = ndb_money_row(text, NDB_TOTALS, 4, currency)
    if opening - abs(credits) + debits != closing or closing != outstanding:
        raise NeedsReview("transaction_totals_mismatch")
    lines = text.splitlines()
    table_headers = [
        index
        for index, line in enumerate(lines)
        if all(name in line for name in ("Posting Date", "Transaction Date", "Billing Amount"))
    ]
    if not table_headers:
        raise NeedsReview("transaction_table_missing")
    transactions = []
    for line in lines[table_headers[0] + 1 :]:
        if re.match(r"^[ \t]*Closing Balance[ \t]{2,}", line, re.IGNORECASE):
            break
        if not (dates := NDB_TRANSACTION.match(line)):
            continue
        amount = MONEY_AT_END.search(line, dates.end())
        if amount is None:
            raise NeedsReview("unreadable_transaction_row")
        description = " ".join(line[dates.end() : amount.start()].replace("\x00", "").split())
        if not description:
            raise NeedsReview("transaction_description_missing")
        transactions.append(
            StatementTransaction(
                posted_date=ndb_date(dates[1], "invalid_transaction_date"),
                transaction_date=ndb_date(dates[2], "invalid_transaction_date"),
                description=description,
                amount=parse_transaction_amount(amount[1], currency),
                original_amount=None,
                original_currency=None,
            )
        )
    # NDB can include balancing entries in both summary columns. Reconcile the itemized
    # ledger against the signed opening and closing balance.
    if opening + sum((item.amount for item in transactions), Decimal(0)) != closing:
        raise NeedsReview("transaction_totals_mismatch")
    return transactions
