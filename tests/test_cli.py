from __future__ import annotations

from datetime import date

from odf.namespaces import TABLENS
from odf.opendocument import load

from verizon_tracker import cli
from verizon_tracker.ods import ESTIMATE_SHEET, load_line_map
from verizon_tracker.parser import Bill, LineCharge


def _fake_bill(pdf_name: str, invoice: str) -> Bill:
    return Bill(
        bill_date=date(2026, 12, 8),
        invoice_number=invoice,
        account_number="123-001",
        total_due=45.0,
        account_charges=0.0,
        source_pdf=pdf_name,
        lines=[LineCharge(phone="555-010-0101", name="Alex Rivera", plan="Unlimited", plan_cost=45.0, total=45.0)],
    )


def test_parse_command_updates_ods_and_records_new_line(tmp_path, monkeypatch, capsys):
    pdf = tmp_path / "MyBill.pdf"
    pdf.write_bytes(b"%PDF-1.4 stub")
    out = tmp_path / "Verizon_PlanCost.ods"
    map_path = tmp_path / "line_map.json"

    monkeypatch.setattr(cli.parser, "parse_pdf", lambda path: _fake_bill(pdf.name, "999"))

    assert cli.main(["parse", str(pdf), "-o", str(out), "--map", str(map_path)]) == 0
    stdout = capsys.readouterr().out
    assert "Invoice 999" in stdout
    assert "unmapped phone line" in stdout

    doc = load(str(out))
    names = [t.attributes[(TABLENS, "name")] for t in doc.spreadsheet.childNodes if getattr(t, "qname", None) == (TABLENS, "table")]
    assert names == [ESTIMATE_SHEET]
    assert "555-010-0101" in load_line_map(map_path).lines


def test_fetch_command_downloads_and_updates_ods(tmp_path, monkeypatch):
    pdf = tmp_path / "statements" / "MyBill_12.08.2026.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.4 stub")
    out = tmp_path / "Verizon_PlanCost.ods"
    map_path = tmp_path / "line_map.json"

    monkeypatch.setattr(cli.portal, "download_bills", lambda d, wait_for_more=False: [pdf])
    monkeypatch.setattr(cli.parser, "parse_pdf", lambda path: _fake_bill(pdf.name, "1000"))

    assert cli.main([
        "fetch", "-o", str(out), "--statements-dir", str(pdf.parent), "--map", str(map_path)
    ]) == 0
    assert out.exists()


def test_fetch_with_no_downloads_returns_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.portal, "download_bills", lambda d, wait_for_more=False: [])
    assert cli.main(["fetch", "-o", str(tmp_path / "out.ods")]) == 1
    assert "No PDF statement was downloaded" in capsys.readouterr().err


def test_pdf_url_detection_and_filename():
    url = "https://www.verizon.com/digital/nsa/secure/gw/bill/nextgen/viewbill/bill_pdfdoc?startMonthDate=12/08/2026&channelId=VZW-DOTCOM"
    assert cli.portal._looks_like_pdf_url(url)
    assert cli.portal._filename_from_response(url, {}, 1) == "MyBill_12.08.2026.pdf"
    assert cli.portal._looks_like_pdf_url("https://www.verizon.com/digital/nsa/secure/ui/bill/viewbill/") is False
