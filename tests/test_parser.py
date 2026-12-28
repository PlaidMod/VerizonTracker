from __future__ import annotations

from datetime import date

import pytest

from verizon_tracker.parser import ParseError, parse_pages

SAMPLE_PAGES = [
    """\
PO BOX 489
Total Amount Due
Deducted from bank account on 12/28/26
DO NOT MAIL PAYMENT
$182.35
Bill date December 08, 2026
Account number 123456789-00001
Invoice number 9876543210
Snapshot of your bill
Balance from last bill
$0.00
This month's charges
$182.35
Total due on Dec 31 $182.35
You have Auto Pay scheduled for Dec 28, 2026.
Account: 123456789-00001
Invoice: 9876543210
Billing period: Nov 9  - Dec 8, 2026
""",
    "Payment slip page",
    """\
3
Your December bill is $142.35
Due Dec 31
Since your last bill
You paid $130.40.
Your bill increased by $11.95.
The total amount due for this month
includes surcharges of $19.19 and
taxes and gov fees of $4.07.
Bill summary by line
Account-wide charges & credits -$10.00
Alex Rivera $62.47
Total: $142.35
""",
    """\
4
Account: 123456789-00001
Invoice: 9876543210
Billing period: Nov 9  - Dec 8, 2026
Charges by line details
Account-wide charges & credits -$10.00
Plan -$10.00
$10 LOYALTY DISCOUNT -$10.00
Dec 9 - Jan 8
FO0TER
Products & plan perks $0.00
Streaming Bundle Included $19.99
Included with your plan
FO0TER
Alex Rivera $62.47
Phone Model Alpha
555-010-0101
FO0TER
Plan $49.00
Unlimited Plus $54.00
Dec 9 - Jan 8
Auto Pay and paper-free billing discount -$5.00
Dec 9 - Jan 8
FO0TER
Devices $5.56
Phone Model Alpha $33.33
Payment 27 of 36 ($299.97 remaining)
Agreement 1111111111
Trade-In Device Promo Credit -$27.77
Credit 27 of 36 FO0TER
Surcharges $6.41
Fed Universal Service Charge $0.75
FO0TER
Taxes & gov fees $1.50
State Sales Tax $1.50
FO0TER
Plan
Plans are billed a month in advance.
Includes the $5.00/month discount.
""",
    """\
5
Charges by line details (continued)
Account: 123456789-00001
Invoice: 9876543210
Billing period: Nov 9  - Dec 8, 2026
Jordan Lee $40.00
Phone Model Gamma
555-010-0103
FO0TER
Plan $32.00
Starter Plan $32.00
FO0TER
Surcharges $6.50
Admin Charge $6.50
FO0TER
Taxes & gov fees $1.50
State Tax $1.50
FO0TER
Plan
Plans are billed a month in advance.
Includes the $5.00/month discount.
Sam Patel $89.88
Phone Model Beta
555-010-0102
FO0TER
Plan $30.00
Unlimited Welcome $40.00
Price lock guarantee
Dec 9 - Jan 8
Auto Pay and paper-free billing discount -$10.00
Dec 9 - Jan 8
FO0TER
Devices $52.53
Plan
Plans are billed a month in advance.
Reminder: Your price lock guarantee expires on Jun 01, 2029.
""",
    """\
6
Charges by line details (continued)
Account: 123456789-00001
Invoice: 9876543210
Billing period: Nov 9  - Dec 8, 2026
Phone Model Beta $80.30
Payment 35 of 36 ($.09 remaining)
Trade-In Device Promo Credit -$27.77
Credit 35 of 36 FO0TER
Surcharges $6.28
Admin Charge $6.28
FO0TER
Taxes & gov fees $1.07
State Tax $1.07
FO0TER
Products & plan perks
Taxes for Products & plan perks are billed separately.
""",
    """\
7
Account: 123456789-00001
Invoice: 9876543210
Billing period: Nov 9  - Dec 8, 2026
Talk activity
Alex Rivera
555-010-0101
Phone Model Alpha
Nov 9 12:26 PM 555-019-9999 City, ST Incoming, CL 1 -- -- --
""",
]


def test_parse_summary_and_lines_across_page_breaks():
    bill = parse_pages(SAMPLE_PAGES, source_name="sample.pdf")

    assert bill.bill_date == date(2026, 12, 8)
    assert bill.invoice_number == "9876543210"
    assert bill.account_number == "123456789-00001"
    assert bill.period_start == date(2026, 11, 9)
    assert bill.period_end == date(2026, 12, 8)
    assert bill.due_date == date(2026, 12, 31)
    assert bill.autopay_date == date(2026, 12, 28)
    assert bill.last_bill_balance == 0.0
    assert bill.last_payment == 130.40
    assert bill.this_month_charges == 182.35
    assert bill.total_due == 182.35
    assert bill.bill_change == 11.95
    assert bill.account_charges == -10.0
    assert bill.surcharges_total == 19.19
    assert bill.taxes_total == 4.07
    assert bill.source_pdf == "sample.pdf"

    assert len(bill.lines) == 4

    acct, alex, jordan, sam = bill.lines
    assert jordan.phone == "555-010-0103"
    assert jordan.total == 40.0
    assert acct.phone == "Account-wide"
    assert acct.total == -10.0
    assert acct.plan_cost == -10.0
    assert acct.plan_discount == -10.0
    assert acct.perks == 0.0

    assert alex.phone == "555-010-0101"
    assert alex.name == "Alex Rivera"
    assert alex.device == "Phone Model Alpha"
    assert alex.plan == "Unlimited Plus"
    assert alex.plan_cost == 49.0
    assert alex.plan_discount == -5.0
    assert alex.device_net == 5.56
    assert alex.device_payment == 33.33
    assert alex.device_credit == -27.77
    assert alex.payment_progress == "27 of 36"
    assert alex.device_remaining == 299.97
    assert alex.surcharges == 6.41
    assert alex.taxes == 1.50
    assert alex.total == 62.47

    assert sam.phone == "555-010-0102"
    assert sam.name == "Sam Patel"
    assert sam.device == "Phone Model Beta"
    assert sam.plan == "Unlimited Welcome"
    assert sam.plan_cost == 30.0
    assert sam.plan_discount == -10.0
    assert sam.device_net == 52.53
    assert sam.device_payment == 80.30
    assert sam.device_credit == -27.77
    assert sam.payment_progress == "35 of 36"
    assert sam.device_remaining == 0.09
    assert sam.surcharges == 6.28
    assert sam.taxes == 1.07
    assert sam.total == 89.88

    assert round(sum(row.total for row in bill.lines), 2) == bill.total_due
    assert round(sum(row.surcharges for row in bill.lines), 2) == bill.surcharges_total
    assert round(sum(row.taxes for row in bill.lines), 2) == bill.taxes_total


def test_parse_handles_year_rollover_and_bill_decrease():
    pages = [
        """\
Bill date December 20, 2026
Account number 123456789-00001
Invoice number INV-2027-01
Total due on Jan 12 $95.00
Billing period: Dec 9 - Jan 8, 2027
""",
        "",
        "Your bill decreased by $5.25.",
    ]
    bill = parse_pages(pages, source_name="dec.pdf")
    assert bill.due_date == date(2027, 1, 12)
    assert bill.period_start == date(2026, 12, 9)
    assert bill.period_end == date(2027, 1, 8)
    assert bill.bill_change == -5.25


def test_parse_rejects_unrecognized_pdf():
    with pytest.raises(ParseError, match="could not find bill date"):
        parse_pages(["Not a Verizon statement"], source_name="other.pdf")
    with pytest.raises(ParseError, match="no pages found"):
        parse_pages([], source_name="empty.pdf")
