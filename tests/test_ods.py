from __future__ import annotations

from datetime import date

import pytest
from odf.namespaces import OFFICENS, TABLENS, TEXTNS
from odf.opendocument import OpenDocumentSpreadsheet, load
from odf.table import Table, TableCell, TableRow
from odf.text import P

from verizon_tracker.ods import (
    ESTIMATE_SHEET,
    LineEntry,
    LineMap,
    WorkbookBusy,
    load_line_map,
    save_line_map,
    update_ods,
)
from verizon_tracker.parser import Bill, LineCharge


def _sample_bill() -> Bill:
    return Bill(
        bill_date=date(2026, 12, 8),
        invoice_number="INV-100",
        account_number="111-222",
        period_start=date(2026, 11, 9),
        period_end=date(2026, 12, 8),
        due_date=date(2026, 12, 31),
        autopay_date=date(2026, 12, 28),
        last_payment=120.0,
        total_due=149.26,
        account_charges=-20.0,
        source_pdf="sample.pdf",
        lines=[
            LineCharge(phone="Account-wide", name="Account-wide", plan_cost=-20.0, plan_discount=-20.0, total=-20.0),
            LineCharge(
                phone="555-010-0001", name="Alex", plan="Unlimited Ultimate 1.0",
                plan_cost=55.0, plan_discount=-10.0, device_net=-4.85,
                device_payment=22.92, device_credit=-27.77, surcharges=7.81, taxes=1.64, total=59.60,
            ),
            LineCharge(
                phone="555-010-0002", name="Alex", plan="5G Play More",
                plan_cost=49.0, plan_discount=-5.0, device_net=-27.76,
                device_payment=0.01, device_credit=-27.77, surcharges=6.41, taxes=1.50, total=29.15,
            ),
            LineCharge(
                phone="555-010-0003", name="Jordan", plan="5G Play More",
                plan_cost=49.0, plan_discount=-5.0, device_net=2.78,
                device_payment=30.55, device_credit=-27.77, surcharges=6.41, taxes=1.50, total=59.69,
            ),
            LineCharge(
                phone="555-010-0004", name="New Person", plan="Unlimited Welcome",
                plan_cost=30.0, plan_discount=-10.0, device_net=-16.53,
                device_payment=11.24, device_credit=-27.77, surcharges=6.28, taxes=1.07, total=20.82,
            ),
        ],
    )


def _sheet_values(path, sheet_name: str) -> list[list[tuple[str, float | None, str | None]]]:
    doc = load(str(path))
    table = next(t for t in doc.spreadsheet.childNodes if t.attributes.get((TABLENS, "name")) == sheet_name)
    rows = []
    for row in table.childNodes:
        if getattr(row, "qname", None) != (TABLENS, "table-row"):
            continue
        cells = []
        for cell in row.childNodes:
            if getattr(cell, "qname", None) not in ((TABLENS, "table-cell"), (TABLENS, "covered-table-cell")):
                continue
            text = " ".join(
                "".join(n.data for n in p.childNodes if hasattr(n, "data"))
                for p in cell.childNodes
                if getattr(p, "qname", None) == (TEXTNS, "p")
            )
            val = cell.attributes.get((OFFICENS, "value"))
            formula = cell.attributes.get((TABLENS, "formula"))
            cells.append((text, float(val) if val is not None else None, formula))
        rows.append(cells)
    return rows


def test_update_ods_keeps_constant_payback_and_excludes_non_shared_lines(tmp_path):
    ods_path = tmp_path / "Verizon_PlanCost.ods"
    doc = OpenDocumentSpreadsheet()
    keep = Table(name="New phone cost")
    r = TableRow()
    c = TableCell(valuetype="string")
    c.addElement(P(text="Keep me intact"))
    r.addElement(c)
    keep.addElement(r)
    doc.spreadsheet.addElement(keep)
    doc.spreadsheet.addElement(Table(name=ESTIMATE_SHEET))
    doc.save(str(ods_path))

    # Only the 3 configured lines share payback & military discount; the new 4th line does not.
    bill = _sample_bill()
    line_map = LineMap(
        payback_person="Alex",
        payback_lines=[7.63, 30.55],
        lines={
            "555-010-0001": LineEntry("Alex (1st line)", "Alex", "#fff5ce", shared=True),
            "555-010-0002": LineEntry("Alex (2nd line)", "Alex", "#fff5ce", shared=True),
            "555-010-0003": LineEntry("Jordan", "Jordan", "#afd095", shared=True),
        },
    )

    count, new_phones = update_ods(ods_path, bill, line_map=line_map)
    assert count == 4
    assert new_phones == ["555-010-0004"]

    loaded = load(str(ods_path))
    names = [
        t.attributes[(TABLENS, "name")]
        for t in loaded.spreadsheet.childNodes
        if getattr(t, "qname", None) == (TABLENS, "table")
    ]
    assert names == ["New phone cost", ESTIMATE_SHEET]
    assert _sheet_values(ods_path, "New phone cost")[0][0][0] == "Keep me intact"

    rows = _sheet_values(ods_path, ESTIMATE_SHEET)
    by_label = {row[0][0]: row for row in rows if row and row[0][0]}

    # Payback values are constant (not formulas on device_payment) and divide across the 3 shared lines.
    assert by_label["Line 1"][1][1] == pytest.approx(7.63)
    assert by_label["Line 1"][1][2] is None
    assert by_label["Line 2"][1][1] == pytest.approx(30.55)
    assert by_label["Line 2"][1][2] is None
    assert by_label["Payback divided among all"][1][1] == pytest.approx(38.18)
    assert "/3)" in by_label["Payback divided among all"][2][2]
    assert by_label["Payback divided among all"][5][0] == ""  # 4th (new) line excluded

    # Military discount divides across the 3 shared lines only.
    assert by_label["Military discount"][1][1] == pytest.approx(-20.0)
    assert by_label["Military discount"][2][1] == pytest.approx(-20.0 / 3)
    assert by_label["Military discount"][5][0] == ""  # 4th (new) line excluded

    # Bill without the deduction matches raw PDF line totals.
    raw = by_label["Bill without the deduction"]
    assert raw[2][1] == pytest.approx(59.60)
    assert raw[3][1] == pytest.approx(29.15)
    assert raw[4][1] == pytest.approx(59.69)
    assert raw[5][1] == pytest.approx(20.82)

    # Calculated total matches Verizon total exactly with Difference == 0.00.
    assert by_label["Calculated bill total"][1][1] == pytest.approx(149.26)
    assert by_label["Verizon bill total due"][1][1] == pytest.approx(149.26)
    assert by_label["Difference (check = $0.00)"][1][1] == pytest.approx(0.0)

    # Person total merges Alex's two consecutive lines into one cell.
    assert "SUM(" in by_label["Total per person"][2][2]


def test_line_map_round_trip(tmp_path):
    path = tmp_path / "line_map.json"
    original = LineMap(
        payback_person="Alex",
        payback_lines=[7.63, 30.55],
        lines={
            "555-010-0001": LineEntry("Alex (1st)", "Alex", "#fff5ce", shared=True),
            "555-010-0002": LineEntry("Alex (2nd)", "Alex", "#fff5ce", shared=False),
        },
    )
    save_line_map(original, path)
    assert load_line_map(path) == original


def test_update_ods_refuses_when_locked(tmp_path):
    ods_path = tmp_path / "Verizon_PlanCost.ods"
    (tmp_path / ".~lock.Verizon_PlanCost.ods#").touch()
    with pytest.raises(WorkbookBusy, match="open in LibreOffice"):
        update_ods(ods_path, _sample_bill(), line_map=LineMap())
