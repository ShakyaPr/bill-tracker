import base64
import binascii
import re
from calendar import monthrange
from collections.abc import Iterator
from datetime import datetime
from email.message import Message as MimeHeader
from html.parser import HTMLParser

from bill_inbox.config import Source
from bill_inbox.gmail import Google
from bill_inbox.parsers import NeedsReview, Statement, parse_money

BODY_LIMIT = 512 * 1024
WATER_SUBJECT = re.compile(
    r"(?:NWSDB|Water) e-Bill for the month of ([a-z]+ \d{4})\s*-\s*(\d+(?:/\d+)+)",
    re.IGNORECASE,
)


class VisibleEmailText(HTMLParser):
    blocks = frozenset({"p", "div", "br", "li", "td", "th", "tr", "table"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.hidden: str | None = None

    def handle_starttag(self, tag, attrs) -> None:
        if self.hidden is None:
            if tag in {"style", "script", "head"}:
                self.hidden = tag
            elif tag in self.blocks:
                self.lines.append("\n")

    def handle_endtag(self, tag) -> None:
        if self.hidden == tag:
            self.hidden = None
        elif self.hidden is None and tag in self.blocks:
            self.lines.append("\n")

    def handle_data(self, data) -> None:
        if self.hidden is None:
            self.lines.append(data)


def body_parts(payload: dict) -> Iterator[tuple[dict, MimeHeader]]:
    if payload.get("filename") or payload.get("mimeType") == "message/rfc822":
        return
    headers = MimeHeader()
    for header in payload.get("headers", ()):
        if header["name"].lower() in {"content-type", "content-disposition"}:
            headers[header["name"]] = header["value"]
    if headers.get_content_disposition() == "attachment":
        return
    if payload.get("mimeType") in {"text/plain", "text/html"}:
        yield payload, headers
    for child in payload.get("parts", ()):
        yield from body_parts(child)


def bill_from_email(
    google: Google,
    token: str,
    message_id: str,
    payload: dict,
    source: Source,
) -> Statement:
    parts = sorted(body_parts(payload), key=lambda item: item[0]["mimeType"] != "text/plain")
    subjects = [h["value"] for h in payload.get("headers", ()) if h["name"].lower() == "subject"]
    if len(subjects) != 1:
        raise NeedsReview("invalid_water_bill_subject")

    last_issue = "missing_water_email_body"
    for part, header in parts:
        body = part.get("body", {})
        if body.get("size", 0) > BODY_LIMIT:
            last_issue = "water_email_body_too_large"
            continue
        if attachment_id := body.get("attachmentId"):
            body = google.attachment(token, message_id, attachment_id)
        encoded = body.get("data", "")
        try:
            if not isinstance(encoded, str) or len(encoded) > 4 * ((BODY_LIMIT + 2) // 3):
                raise NeedsReview("water_email_body_too_large")
            data = base64.b64decode(
                encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
            )
            if len(data) > BODY_LIMIT:
                raise NeedsReview("water_email_body_too_large")
            text = data.decode(header.get_content_charset() or "utf-8")
            if part["mimeType"] == "text/html":
                parser = VisibleEmailText()
                parser.feed(text)
                parser.close()
                text = "".join(parser.lines)
            return parse_water_email(text, subjects[0], source)
        except (binascii.Error, UnicodeError, LookupError):
            last_issue = "unreadable_water_email_body"
        except NeedsReview as error:
            last_issue = error.code
    raise NeedsReview(last_issue)


def water_field(text: str, label: str, pattern: str, name: str) -> str:
    values = set(
        re.findall(
            rf"\b{re.escape(label)}[ \t]*:?[ \t]*\s*({pattern})[ \t]*$",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
    )
    if len(values) != 1:
        raise NeedsReview("missing_or_ambiguous_water_" + name)
    return values.pop()


def parse_water_email(text: str, subject: str, source: Source) -> Statement:
    match = WATER_SUBJECT.fullmatch(subject.strip())
    if not match:
        raise NeedsReview("invalid_water_bill_subject")
    # Treat the date on the email as its due date. The billing month comes from the subject.
    text = "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())
    account = water_field(text, "Account Number", r"\d+(?:/\d+)+", "account")
    digits = account.replace("/", "")
    if account != match[2] or digits[-4:] != source.account_last4:
        raise NeedsReview("unexpected_account")
    due = water_field(text, "Due Date", r"\d{1,2} [A-Za-z]+ \d{4}", "due_date")
    amount = water_field(
        text, "Amount Due", r"(?:Rs\.?|LKR)[ \t]+-?[\d,]+(?:\.\d{2})?(?:[ \t]+CR)?", "amount"
    )
    try:
        month = datetime.strptime(match[1], "%B %Y").date()
        due_date = datetime.strptime(due, "%d %B %Y").date()
    except ValueError:
        raise NeedsReview("invalid_water_bill_date") from None
    return Statement(
        account_ref="****" + digits[-4:],
        statement_date=None,
        period_start=month,
        period_end=month.replace(day=monthrange(month.year, month.month)[1]),
        due_date=due_date,
        currency=source.currency,
        amount_due=parse_money(amount, source.currency),
        minimum_payment=None,
    )
