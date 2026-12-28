"""Parse Verizon wireless PDF bill statements into structured records."""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from pypdf import PdfReader

_MONEY = r"-?\$[\d,]*\.\d{2}"
_MONTH_DAY_YEAR = r"[A-Za-z]+\.?\s+\d{1,2},?\s+\d{4}"
_MONTH_DAY = r"[A-Za-z]+\.?\s+\d{1,2}(?:,?\s+\d{4})?"

_CATEGORY_RE = re.compile(
    r"^(?P<cat>Plan|Devices|Products & plan perks|Surcharges|Taxes & gov fees|"
    r"One-time charges(?: & credits)?|Usage(?: & purchase charges)?|"
    r"International|Services|Other(?: charges)?)"
    rf"\s+(?P<amt>{_MONEY})$",
    re.I,
)
_CATEGORY_HEADINGS = frozenset({
    "plan",
    "devices",
    "products & plan perks",
    "surcharges",
    "taxes & gov fees",
    "one-time charges",
    "one-time charges & credits",
    "usage",
    "usage & purchase charges",
    "international",
    "services",
    "other",
    "other charges",
})
_AMOUNT_LINE_RE = re.compile(rf"^(?P<label>.+?)\s+(?P<amt>{_MONEY})$")
_ACCOUNT_WIDE_RE = re.compile(rf"^Account-wide charges & credits\s+(?P<amt>{_MONEY})$", re.I)
_PHONE_RE = re.compile(r"^\d{3}-\d{3}-\d{4}$")
_PAYMENT_RE = re.compile(r"Payment\s+(\d+\s+of\s+\d+)\s*\(\$([\d,]*\.\d{2})\s+remaining\)", re.I)
_SECTION_STOP_RE = re.compile(
    r"^(?:(?:Talk|Text|Message|Messaging|Data)\s+activity|Additional information)\b", re.I
)
_PAGE_HEADER_RE = re.compile(
    r"^(?:\d+|Charges by line details(?:\s*\(continued\))?|Account:\s*[\d-]+|"
    r"Invoice:\s*[A-Za-z0-9-]+|Billing period:.*)$",
    re.I,
)
_FOOTER_TAG_RE = re.compile(r"\s*\bFO[0O]TER\b\s*", re.I)


class ParseError(Exception):
    """The PDF did not look like a readable Verizon wireless bill."""


@dataclass
class LineCharge:
    phone: str
    name: str
    device: str = ""
    plan: str = ""
    plan_cost: float = 0.0
    plan_discount: float = 0.0
    device_net: float = 0.0
    device_payment: float = 0.0
    device_credit: float = 0.0
    payment_progress: str = ""
    device_remaining: float | None = None
    perks: float = 0.0
    surcharges: float = 0.0
    taxes: float = 0.0
    other: float = 0.0
    total: float = 0.0


@dataclass
class Bill:
    bill_date: date
    invoice_number: str
    account_number: str
    period_start: date | None = None
    period_end: date | None = None
    due_date: date | None = None
    autopay_date: date | None = None
    last_bill_balance: float | None = None
    last_payment: float | None = None
    this_month_charges: float | None = None
    total_due: float = 0.0
    bill_change: float | None = None
    account_charges: float | None = None
    surcharges_total: float | None = None
    taxes_total: float | None = None
    source_pdf: str = ""
    lines: list[LineCharge] = field(default_factory=list)


def _money(raw: str) -> float:
    text = raw.strip().replace(",", "")
    negative = text.startswith("-")
    amount = float(text.lstrip("-").lstrip("$"))
    return round(-amount if negative else amount, 2)


def _parse_date(raw: str, reference: date | None = None) -> date | None:
    cleaned = re.sub(r"[.,]", "", " ".join(raw.split()))
    parts = cleaned.split()
    if len(parts) == 3:
        for fmt in ("%B %d %Y", "%b %d %Y"):
            try:
                return datetime.strptime(cleaned, fmt).date()
            except ValueError:
                continue
        return None
    if len(parts) == 2 and reference is not None:
        month_name = parts[0].lower()
        months = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
        months.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
        month = months.get(month_name) or months.get(month_name[:3])
        if month is None:
            return None
        day = int(parts[1])
        candidates = []
        for year in (reference.year - 1, reference.year, reference.year + 1):
            try:
                candidates.append(date(year, month, day))
            except ValueError:
                continue
        if candidates:
            return min(candidates, key=lambda d: abs((d - reference).days))
    return None


def _find_money(pattern: str, text: str) -> float | None:
    match = re.search(pattern, text, re.I)
    return _money(match.group(1)) if match else None


def _parse_summary(pages: list[str], source_name: str) -> Bill:
    header_text = "\n".join(pages[:3])
    bill_date_match = re.search(rf"Bill date\s+({_MONTH_DAY_YEAR})", header_text, re.I)
    bill_date = _parse_date(bill_date_match.group(1)) if bill_date_match else None
    if bill_date is None:
        raise ParseError(f"{source_name}: could not find bill date")

    acct_match = re.search(r"Account(?:\s+number|:)\s*([\d-]+)", header_text, re.I)
    inv_match = re.search(r"Invoice(?:\s+number|:)\s*([A-Za-z0-9-]+)", header_text, re.I)
    if not inv_match:
        raise ParseError(f"{source_name}: could not find invoice number")

    due_date = None
    total_due = None
    due_match = re.search(rf"Total due on\s+({_MONTH_DAY})\s+({_MONEY})", header_text, re.I)
    if due_match:
        due_date = _parse_date(due_match.group(1), reference=bill_date)
        total_due = _money(due_match.group(2))
    else:
        total_due = _find_money(rf"This month's charges\s+({_MONEY})", header_text)
        if total_due is None:
            total_due = _find_money(rf"Total Amount Due[\s\S]{{0,120}}?({_MONEY})", header_text)
        short_due = re.search(rf"\bDue\s+({_MONTH_DAY})\b", header_text, re.I)
        if short_due:
            due_date = _parse_date(short_due.group(1), reference=bill_date)
    if total_due is None:
        raise ParseError(f"{source_name}: could not find total amount due")

    period_start = period_end = None
    period_match = re.search(
        rf"Billing period:\s*({_MONTH_DAY})\s*[-–—]\s*({_MONTH_DAY_YEAR})", header_text, re.I
    )
    if period_match:
        period_end = _parse_date(period_match.group(2))
        period_start = _parse_date(period_match.group(1), reference=period_end or bill_date)

    autopay_match = re.search(rf"Auto Pay scheduled for\s+({_MONTH_DAY_YEAR})", header_text, re.I)
    autopay_date = _parse_date(autopay_match.group(1)) if autopay_match else None

    bill_change = None
    change_match = re.search(rf"Your bill (increased|decreased) by\s+({_MONEY})", header_text, re.I)
    if change_match:
        amount = abs(_money(change_match.group(2)))
        bill_change = amount if change_match.group(1).lower() == "increased" else -amount

    surcharges_total = taxes_total = None
    tax_summary = re.search(
        rf"includes surcharges of\s+({_MONEY})\s+and\s+taxes and gov fees of\s+({_MONEY})",
        header_text,
        re.I,
    )
    if tax_summary:
        surcharges_total = _money(tax_summary.group(1))
        taxes_total = _money(tax_summary.group(2))

    return Bill(
        bill_date=bill_date,
        invoice_number=inv_match.group(1),
        account_number=acct_match.group(1) if acct_match else "",
        period_start=period_start,
        period_end=period_end,
        due_date=due_date,
        autopay_date=autopay_date,
        last_bill_balance=_find_money(rf"Balance from last bill\s+({_MONEY})", header_text),
        last_payment=_find_money(rf"You paid\s+({_MONEY})", header_text),
        this_month_charges=_find_money(rf"This month's charges\s+({_MONEY})", header_text),
        total_due=total_due,
        bill_change=bill_change,
        account_charges=_find_money(rf"Account-wide charges & credits\s+({_MONEY})", header_text),
        surcharges_total=surcharges_total,
        taxes_total=taxes_total,
        source_pdf=source_name,
    )


def _is_line_header(lines: list[str], index: int) -> bool:
    if _ACCOUNT_WIDE_RE.match(lines[index]):
        return True
    if not _AMOUNT_LINE_RE.match(lines[index]):
        return False
    return (
        (index + 1 < len(lines) and bool(_PHONE_RE.match(lines[index + 1])))
        or (index + 2 < len(lines) and bool(_PHONE_RE.match(lines[index + 2])))
    )


def _detail_lines(pages: list[str]) -> list[str]:
    """Flatten `Charges by line details` pages, stripping headers, tags, and sidebars."""
    tokens: list[str] = []
    started = False
    for page in pages:
        if not started:
            if "Charges by line details" not in page:
                continue
            started = True
        page_lines: list[str] = []
        done = False
        for raw in page.splitlines():
            line = _FOOTER_TAG_RE.sub(" ", raw).strip()
            line = " ".join(line.split())
            if not line:
                continue
            if _SECTION_STOP_RE.match(line):
                done = True
                break
            if _PAGE_HEADER_RE.match(line):
                continue
            page_lines.append(line)

        in_sidebar = False
        for i, line in enumerate(page_lines):
            if in_sidebar:
                if not (_is_line_header(page_lines, i) or _CATEGORY_RE.match(line)):
                    continue
                in_sidebar = False
            if line.lower() in _CATEGORY_HEADINGS:
                # Bare category headings (without a $ total) start right-hand explanatory notes.
                in_sidebar = True
                continue
            tokens.append(line)
        if done:
            break
    return tokens


def _apply_category_total(record: LineCharge, category: str, amount: float) -> str:
    key = category.lower()
    if key == "plan":
        record.plan_cost = round(record.plan_cost + amount, 2)
        return "plan"
    if key == "devices":
        record.device_net = round(record.device_net + amount, 2)
        return "devices"
    if key == "products & plan perks":
        record.perks = round(record.perks + amount, 2)
        return "perks"
    if key == "surcharges":
        record.surcharges = round(record.surcharges + amount, 2)
        return "surcharges"
    if key == "taxes & gov fees":
        record.taxes = round(record.taxes + amount, 2)
        return "taxes"
    record.other = round(record.other + amount, 2)
    return "other"


def _parse_lines(pages: list[str]) -> list[LineCharge]:
    tokens = _detail_lines(pages)
    records: list[LineCharge] = []
    current: LineCharge | None = None
    category = ""
    i = 0
    while i < len(tokens):
        line = tokens[i]

        acct_match = _ACCOUNT_WIDE_RE.match(line)
        if acct_match:
            current = LineCharge(
                phone="Account-wide",
                name="Account-wide",
                total=_money(acct_match.group("amt")),
            )
            records.append(current)
            category = ""
            i += 1
            continue

        header_match = _AMOUNT_LINE_RE.match(line)
        if header_match:
            # A phone line block has "<Name> $<total>", optional "<Device>", then "<NNN-NNN-NNNN>".
            next_is_phone = i + 1 < len(tokens) and _PHONE_RE.match(tokens[i + 1])
            after_is_phone = i + 2 < len(tokens) and _PHONE_RE.match(tokens[i + 2])
            if next_is_phone or after_is_phone:
                device = "" if next_is_phone else tokens[i + 1]
                phone = tokens[i + 1] if next_is_phone else tokens[i + 2]
                current = LineCharge(
                    phone=phone,
                    name=header_match.group("label"),
                    device=device,
                    total=_money(header_match.group("amt")),
                )
                records.append(current)
                category = ""
                i += 2 if next_is_phone else 3
                continue

        if current is None:
            i += 1
            continue

        cat_match = _CATEGORY_RE.match(line)
        if cat_match:
            category = _apply_category_total(
                current, cat_match.group("cat"), _money(cat_match.group("amt"))
            )
            i += 1
            continue

        if category == "plan":
            item_match = _AMOUNT_LINE_RE.match(line)
            if item_match:
                amount = _money(item_match.group("amt"))
                if amount < 0:
                    current.plan_discount = round(current.plan_discount + amount, 2)
                elif not current.plan:
                    current.plan = item_match.group("label")
        elif category == "devices":
            item_match = _AMOUNT_LINE_RE.match(line)
            if item_match:
                amount = _money(item_match.group("amt"))
                if amount < 0:
                    current.device_credit = round(current.device_credit + amount, 2)
                else:
                    current.device_payment = round(current.device_payment + amount, 2)
            else:
                pay_match = _PAYMENT_RE.search(line)
                if pay_match:
                    current.payment_progress = pay_match.group(1)
                    current.device_remaining = _money("$" + pay_match.group(2))
        i += 1
    return records


def parse_pages(pages: list[str], source_name: str = "") -> Bill:
    """Parse extracted text from each page of a Verizon PDF bill."""
    if not pages:
        raise ParseError(f"{source_name or 'PDF'}: no pages found")
    bill = _parse_summary(pages, source_name or "PDF")
    bill.lines = _parse_lines(pages)
    if bill.account_charges is None:
        acct_row = next((row for row in bill.lines if row.phone == "Account-wide"), None)
        if acct_row is not None:
            bill.account_charges = acct_row.total
    return bill


def parse_pdf(path: Path) -> Bill:
    """Read a Verizon PDF bill from disk and return the parsed Bill."""
    path = Path(path)
    if not path.is_file():
        raise ParseError(f"File not found: {path}")
    reader = PdfReader(str(path))
    pages = [(page.extract_text() or "") for page in reader.pages]
    return parse_pages(pages, source_name=path.name)
