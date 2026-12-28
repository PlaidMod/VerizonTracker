"""Update a Verizon_PlanCost.ods workbook directly from parsed PDF bill statements.

Updates the `Monthly bill estimate` sheet in place while leaving any other tabs
(such as `New phone cost`) untouched. Writes live OpenDocument formulas alongside
cached values so totals reconcile immediately in both LibreOffice and viewers.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import platformdirs
from odf.element import Element
from odf.namespaces import STYLENS, TABLENS
from odf.number import CurrencyStyle, CurrencySymbol, Number
from odf.number import Text as NumberText
from odf.opendocument import OpenDocumentSpreadsheet, load
from odf.style import (
    FontFace,
    Map,
    ParagraphProperties,
    Style,
    TableCellProperties,
    TableColumnProperties,
    TableRowProperties,
    TextProperties,
)
from odf.table import CoveredTableCell, Table, TableCell, TableColumn, TableRow
from odf.text import P

from .parser import Bill, LineCharge

ESTIMATE_SHEET = "Monthly bill estimate"
DEFAULT_OUTPUT = Path("~/Documents/Verizon_PlanCost.ods")
_FONT = "Helvetica Neue"
_NEUTRAL_COLORS = ("#e8eef5", "#f0e6ef", "#e6f2f0", "#f5ebe0")

# Harmonized (header_bg, body_bg) pairs keeping each person's original color identity.
_REFINED_PALETTE = {
    "#fff5ce": ("#fde68a", "#fef9e7"),  # Danny: warm cream / soft amber
    "#afd095": ("#bbf7d0", "#eefbf3"),  # Mayuran: soft sage green
    "#cccccc": ("#e2e8f0", "#f4f6f9"),  # Praveen: cool soft slate
    "#ffffa6": ("#fef08a", "#fefce8"),  # Sanjeevan: gentle butter yellow
    "#b4c7dc": ("#bfdbfe", "#eff6ff"),  # Siva: soft sky blue
}


def _mix_hex(hex_color: str, target: tuple[int, int, int], weight: float) -> str:
    raw = hex_color.lstrip("#")
    if len(raw) != 6:
        return hex_color
    try:
        r, g, b = int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError:
        return hex_color
    nr = round(r * (1 - weight) + target[0] * weight)
    ng = round(g * (1 - weight) + target[1] * weight)
    nb = round(b * (1 - weight) + target[2] * weight)
    return f"#{nr:02x}{ng:02x}{nb:02x}"


def _palette(hex_color: str) -> tuple[str, str]:
    key = hex_color.strip().lower()
    if key in _REFINED_PALETTE:
        return _REFINED_PALETTE[key]
    return (_mix_hex(key, (0, 0, 0), 0.10), _mix_hex(key, (255, 255, 255), 0.55))


class WorkbookBusy(Exception):
    """The target .ods file is currently open in LibreOffice."""


@dataclass
class LineEntry:
    label: str
    person: str
    color: str = "#e8eef5"
    shared: bool = True  # whether this line shares payback and military discount


@dataclass
class LineMap:
    payback_person: str = ""
    payback_lines: list[float] = field(default_factory=list)  # constant monthly payback amounts
    lines: dict[str, LineEntry] = field(default_factory=dict)


def default_map_path() -> Path:
    repo_map = Path(__file__).resolve().parents[2] / "line_map.json"
    if repo_map.exists():
        return repo_map
    return Path(platformdirs.user_config_dir("verizon-tracker", appauthor=False)) / "line_map.json"


def load_line_map(path: Path | None = None) -> LineMap:
    target = Path(path) if path else default_map_path()
    if not target.exists():
        return LineMap()
    raw = json.loads(target.read_text("utf-8"))
    entries = {}
    for phone, info in raw.get("lines", {}).items():
        if isinstance(info, dict):
            label = str(info.get("label") or phone)
            person = str(info.get("person") or label)
            color = str(info.get("color") or "#e8eef5")
            shared = bool(info.get("shared", True))
            entries[phone] = LineEntry(label=label, person=person, color=color, shared=shared)
    payback_lines = [round(float(x), 2) for x in raw.get("payback_lines", [])]
    return LineMap(
        payback_person=str(raw.get("payback_person") or ""),
        payback_lines=payback_lines,
        lines=entries,
    )


def save_line_map(line_map: LineMap, path: Path | None = None) -> Path:
    target = Path(path) if path else default_map_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "payback_person": line_map.payback_person,
        "payback_lines": line_map.payback_lines,
        "lines": {
            phone: {
                "label": entry.label,
                "person": entry.person,
                "color": entry.color,
                "shared": entry.shared,
            }
            for phone, entry in line_map.lines.items()
        },
    }
    target.write_text(json.dumps(payload, indent=2) + "\n", "utf-8")
    return target


def _col_letter(index: int) -> str:
    """1-indexed column number -> spreadsheet column letters (1='A', 27='AA')."""
    letters = ""
    n = index
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _fmt_usd(amount: float) -> str:
    rounded = Decimal(str(round(amount, 6))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if rounded == 0:
        return "$0.00"
    if rounded < 0:
        return f"-${abs(rounded):,.2f}"
    return f"${rounded:,.2f}"


def _resolve_columns(bill: Bill, line_map: LineMap) -> tuple[list[tuple[LineCharge, LineEntry]], list[str]]:
    """Return ordered `(line_charge, entry)` pairs for active phone lines, plus newly seen phones."""
    phone_lines = {row.phone: row for row in bill.lines if row.phone != "Account-wide"}
    ordered: list[tuple[LineCharge, LineEntry]] = []
    added_phones: list[str] = []

    for phone, entry in line_map.lines.items():
        if phone in phone_lines:
            ordered.append((phone_lines.pop(phone), entry))

    extra_index = 0
    for phone, row in phone_lines.items():
        first_name = (row.name.split()[0] if row.name else "Line").strip()
        label = f"{first_name} ({phone[-4:]})"
        color = _NEUTRAL_COLORS[extra_index % len(_NEUTRAL_COLORS)]
        extra_index += 1
        # Newly added lines stay out of the original shared payback/discount split until configured.
        entry = LineEntry(label=label, person=label, color=color, shared=False)
        line_map.lines[phone] = entry
        ordered.append((row, entry))
        added_phones.append(phone)

    return ordered, added_phones


class _StyleBook:
    """Creates clean, modern OpenDocument styles preserving each person's color theme."""

    def __init__(self, doc: OpenDocumentSpreadsheet):
        self.doc = doc
        self.auto = doc.automaticstyles
        self._existing = {
            node.attributes.get((STYLENS, "name"))
            for node in self.auto.childNodes
            if getattr(node, "qname", None)
        }
        self._currency_name = "vt-usd"
        self._ensure_font()
        self._ensure_currency()

    def _add(self, style: Element) -> str:
        name = style.attributes[(STYLENS, "name")]
        if name not in self._existing:
            self.auto.addElement(style)
            self._existing.add(name)
        return name

    def _ensure_font(self) -> None:
        names = {
            node.attributes.get((STYLENS, "name"))
            for node in self.doc.fontfacedecls.childNodes
            if getattr(node, "qname", None)
        }
        if _FONT not in names:
            self.doc.fontfacedecls.addElement(
                FontFace(
                    name=_FONT,
                    fontfamily=f"'{_FONT}', Arial, sans-serif",
                    fontfamilygeneric="swiss",
                    fontpitch="variable",
                )
            )

    def _ensure_currency(self) -> None:
        if self._currency_name in self._existing:
            return
        neg = CurrencyStyle(name=f"{self._currency_name}-neg")
        neg.addElement(NumberText(text="-"))
        neg.addElement(CurrencySymbol(text="$"))
        neg.addElement(Number(decimalplaces="2", minintegerdigits="1", grouping="true"))
        self.auto.addElement(neg)

        fmt = CurrencyStyle(name=self._currency_name)
        fmt.addElement(CurrencySymbol(text="$"))
        fmt.addElement(Number(decimalplaces="2", minintegerdigits="1", grouping="true"))
        fmt.addElement(Map(condition="value()<0", applystylename=f"{self._currency_name}-neg"))
        self.auto.addElement(fmt)
        self._existing.add(self._currency_name)

    def col(self, width_in: float) -> str:
        name = f"vt-col-{int(round(width_in * 100))}"
        if name in self._existing:
            return name
        style = Style(name=name, family="table-column")
        style.addElement(TableColumnProperties(columnwidth=f"{width_in:.2f}in"))
        return self._add(style)

    def row(self, height_in: float, *, optimal: bool = True) -> str:
        name = f"vt-row-{int(round(height_in * 100))}-{'o' if optimal else 'f'}"
        if name in self._existing:
            return name
        style = Style(name=name, family="table-row")
        style.addElement(
            TableRowProperties(
                rowheight=f"{height_in:.2f}in",
                useoptimalrowheight="true" if optimal else "false",
            )
        )
        return self._add(style)

    def cell(
        self,
        name: str,
        *,
        bg: str | None = None,
        bold: bool = False,
        italic: bool = False,
        align: str = "end",
        indent: bool = False,
        wrap: bool = False,
        currency: bool = False,
        borders: tuple[str | None, str | None, str | None, str | None] = (None, None, None, None),
        font_size: str = "9.5pt",
        text_color: str = "#1f2937",
        pad_x: str = "0.08in",
        pad_y: str = "0.03in",
    ) -> str:
        """`borders` is `(top, right, bottom, left)`."""
        full = f"vt-{name}"
        if full in self._existing:
            return full
        style = Style(name=full, family="table-cell")
        if currency:
            style.attributes[(STYLENS, "data-style-name")] = self._currency_name

        top, right, bottom, left = borders
        cell_props: dict = {
            "verticalalign": "middle",
            "paddingtop": pad_y,
            "paddingbottom": pad_y,
            "paddingleft": pad_x,
            "paddingright": pad_x,
            "bordertop": top or "none",
            "borderright": right or "none",
            "borderbottom": bottom or "none",
            "borderleft": left or "none",
        }
        if bg:
            cell_props["backgroundcolor"] = bg
        if wrap:
            cell_props["wrapoption"] = "wrap"
        style.addElement(TableCellProperties(**cell_props))

        para_props: dict = {"textalign": align}
        if indent:
            para_props["marginleft"] = "0.14in"
        style.addElement(ParagraphProperties(**para_props))

        text_props: dict = {
            "fontname": _FONT,
            "fontnameasian": _FONT,
            "fontnamecomplex": _FONT,
            "fontsize": font_size,
            "fontsizeasian": font_size,
            "fontsizecomplex": font_size,
            "color": text_color,
        }
        if bold:
            text_props["fontweight"] = "bold"
            text_props["fontweightasian"] = "bold"
            text_props["fontweightcomplex"] = "bold"
        if italic:
            text_props["fontstyle"] = "italic"
            text_props["fontstyleasian"] = "italic"
            text_props["fontstylecomplex"] = "italic"
        style.addElement(TextProperties(**text_props))

        return self._add(style)


def _str_cell(text: str, style_name: str, span: int = 1) -> TableCell:
    kwargs = {"stylename": style_name, "valuetype": "string"}
    if span > 1:
        kwargs["numbercolumnsspanned"] = str(span)
    cell = TableCell(**kwargs)
    cell.addElement(P(text=text))
    return cell


def _empty_cell(style_name: str | None = None) -> TableCell:
    return TableCell(stylename=style_name) if style_name else TableCell()


def _num_cell(
    value: float,
    style_name: str,
    *,
    formula: str | None = None,
    span: int = 1,
) -> TableCell:
    kwargs = {
        "stylename": style_name,
        "valuetype": "currency",
        "currency": "USD",
        "value": repr(round(float(value), 6)),
    }
    if formula:
        kwargs["formula"] = formula
    if span > 1:
        kwargs["numbercolumnsspanned"] = str(span)
    cell = TableCell(**kwargs)
    cell.addElement(P(text=_fmt_usd(value)))
    return cell


def _date_cell(value: date, style_name: str) -> TableCell:
    cell = TableCell(stylename=style_name, valuetype="date", datevalue=value.isoformat())
    cell.addElement(P(text=value.isoformat()))
    return cell


def _add_row(table: Table, cells: list[Element], row_style: str | None = None) -> None:
    row = TableRow(stylename=row_style) if row_style else TableRow()
    for cell in cells:
        row.addElement(cell)
    table.addElement(row)


def _build_estimate_table(
    doc: OpenDocumentSpreadsheet,
    bill: Bill,
    columns: list[tuple[LineCharge, LineEntry]],
    line_map: LineMap,
) -> Table:
    styles = _StyleBook(doc)
    table = Table(name=ESTIMATE_SHEET)
    n = len(columns)
    shared_flags = [entry.shared for _, entry in columns]
    shared_count = sum(shared_flags)

    # Column widths: A (labels), B (shared/base amounts), C.. (one column per phone line)
    table.addElement(TableColumn(stylename=styles.col(2.85)))
    table.addElement(TableColumn(stylename=styles.col(1.12)))
    for _ in columns:
        table.addElement(TableColumn(stylename=styles.col(1.18)))

    row_hdr = styles.row(0.42)
    row_sub = styles.row(0.22)
    row_data = styles.row(0.25)
    row_wrap = styles.row(0.32)
    row_gap = styles.row(0.11, optimal=False)
    row_tot = styles.row(0.28)
    row_person = styles.row(0.35)

    # Borders
    rule_hair = "0.5pt solid #e5e7eb"
    rule_group = "0.75pt solid #cbd5e1"
    rule_hdr = "1.25pt solid #374151"
    rule_sub = "0.5pt solid #cbd5e1"
    rule_total = "0.75pt solid #475569"
    rule_box = "0.9pt solid #334155"
    rule_card = "0.5pt solid #cbd5e1"

    # Determine group edge positions for clean vertical dividers between people.
    group_starts = {0}
    group_ends = {n - 1} if n else set()
    for idx in range(1, n):
        if columns[idx][1].person != columns[idx - 1][1].person:
            group_starts.add(idx)
            group_ends.add(idx - 1)

    palettes = [_palette(entry.color) for _, entry in columns]

    def color_tag(hex_color: str) -> str:
        return hex_color.lstrip("#").lower()

    label_hdr = styles.cell(
        "lbl-hdr", bg="#ffffff", align="start", bold=True, font_size="10.5pt",
        text_color="#111827", borders=(None, None, rule_hdr, None),
    )
    sub_empty = styles.cell("sub-empty", bg="#ffffff", borders=(None, None, rule_sub, None))
    label_section = styles.cell(
        "lbl-sec", align="start", bold=True, font_size="9.5pt", text_color="#111827",
        borders=(None, None, rule_hair, None),
    )
    label_indent = styles.cell(
        "lbl-ind", align="start", indent=True, font_size="9.5pt", text_color="#374151",
        borders=(None, None, rule_hair, None),
    )
    label_indent_wrap = styles.cell(
        "lbl-ind-w", align="start", indent=True, wrap=True, font_size="9pt", text_color="#374151",
        borders=(None, None, rule_hair, None),
    )
    label_wrap = styles.cell(
        "lbl-w", align="start", wrap=True, font_size="9pt", text_color="#111827",
        borders=(None, None, rule_hair, None),
    )
    label_tot = styles.cell(
        "lbl-tot", align="start", bold=True, font_size="9.5pt", text_color="#111827",
        borders=(rule_total, None, rule_total, None),
    )
    label_person = styles.cell(
        "lbl-person", align="start", bold=True, font_size="10.5pt", text_color="#111827",
    )
    label_raw = styles.cell(
        "lbl-raw", align="start", italic=True, font_size="9pt", text_color="#4b5563",
        borders=(rule_hair, None, rule_hair, None),
    )
    base_val = styles.cell(
        "base-val", align="end", currency=True, font_size="9.5pt", text_color="#4b5563",
        borders=(None, None, rule_hair, None),
    )
    base_empty = styles.cell("base-emp", borders=(None, None, rule_hair, None))
    base_box = styles.cell(
        "base-box", bg="#f8fafc", align="end", bold=True, currency=True, font_size="9.5pt",
        text_color="#111827", borders=(rule_card, rule_card, rule_card, rule_card),
    )
    raw_cell_style = styles.cell(
        "raw-val", bg="#f9fafb", align="end", italic=True, currency=True, font_size="9pt",
        text_color="#4b5563", borders=(rule_hair, None, rule_hair, None),
    )
    gap_cell = styles.cell("gap", pad_x="0in", pad_y="0in")
    blank_plain = styles.cell("blank")
    meta_lbl = styles.cell(
        "meta-lbl", bg="#f8fafc", align="start", bold=True, font_size="9pt", text_color="#334155",
        borders=(rule_card, None, rule_card, rule_card),
    )
    meta_val = styles.cell(
        "meta-val", bg="#f8fafc", align="start", font_size="9pt", text_color="#475569",
        borders=(rule_card, rule_card, rule_card, None),
    )
    meta_money = styles.cell(
        "meta-mon", bg="#f8fafc", align="end", bold=True, currency=True, font_size="9.5pt",
        text_color="#111827", borders=(rule_card, rule_card, rule_card, None),
    )
    diff_ok = styles.cell(
        "diff-ok", bg="#dcfce7", align="end", bold=True, currency=True, font_size="9.5pt",
        text_color="#166534", borders=(rule_card, rule_card, rule_card, None),
    )
    diff_bad = styles.cell(
        "diff-bad", bg="#fee2e2", align="end", bold=True, currency=True, font_size="9.5pt",
        text_color="#991b1b", borders=(rule_card, rule_card, rule_card, None),
    )

    def hdr_style(idx: int) -> str:
        hdr_bg, _ = palettes[idx]
        left = rule_group if idx in group_starts else None
        right = rule_group if idx in group_ends else None
        return styles.cell(
            f"hdr-{color_tag(hdr_bg)}-{'l' if left else ''}{'r' if right else ''}",
            bg=hdr_bg, align="center", bold=True, wrap=True, font_size="9.5pt",
            text_color="#111827", borders=(rule_card, right, rule_hdr, left),
        )

    def sub_style(idx: int) -> str:
        hdr_bg, _ = palettes[idx]
        left = rule_group if idx in group_starts else None
        right = rule_group if idx in group_ends else None
        return styles.cell(
            f"sub-{color_tag(hdr_bg)}-{'l' if left else ''}{'r' if right else ''}",
            bg=hdr_bg, align="center", font_size="8.5pt", text_color="#475569",
            borders=(None, right, rule_sub, left), pad_y="0.02in",
        )

    def body_style(idx: int) -> str:
        _, body_bg = palettes[idx]
        left = rule_group if idx in group_starts else None
        right = rule_group if idx in group_ends else None
        return styles.cell(
            f"body-{color_tag(body_bg)}-{'l' if left else ''}{'r' if right else ''}",
            bg=body_bg, align="end", currency=True, font_size="9.5pt", text_color="#1f2937",
            borders=(None, right, rule_hair, left),
        )

    def line_total_style(idx: int) -> str:
        hdr_bg, _ = palettes[idx]
        left = rule_group if idx in group_starts else None
        right = rule_group if idx in group_ends else None
        return styles.cell(
            f"ltot-{color_tag(hdr_bg)}-{'l' if left else ''}{'r' if right else ''}",
            bg=hdr_bg, align="end", bold=True, currency=True, font_size="9.5pt",
            text_color="#111827", borders=(rule_total, right, rule_total, left),
        )

    def person_total_style(hex_color: str) -> str:
        hdr_bg, _ = _palette(hex_color)
        return styles.cell(
            f"ptot-{color_tag(hdr_bg)}",
            bg=hdr_bg, align="center", bold=True, currency=True, font_size="10.5pt",
            text_color="#0f172a", borders=(rule_box, rule_box, rule_box, rule_box),
        )

    def blank_row() -> None:
        _add_row(table, [_empty_cell(gap_cell)] * (n + 2), row_style=row_gap)

    # Row 1: person/line headers
    _add_row(
        table,
        [_str_cell(f"Verizon Bill — {bill.bill_date.strftime('%b %d, %Y')}", label_hdr), _empty_cell(label_hdr)]
        + [_str_cell(entry.label, hdr_style(idx)) for idx, (_, entry) in enumerate(columns)],
        row_style=row_hdr,
    )
    # Row 2: last 4 digits (matching Verizon_PlanCost0.ods)
    _add_row(
        table,
        [_empty_cell(sub_empty), _empty_cell(sub_empty)]
        + [_str_cell(row.phone[-4:], sub_style(idx)) for idx, (row, _) in enumerate(columns)],
        row_style=row_sub,
    )
    r = 2

    # Plan section (one row per distinct plan present on the bill)
    _add_row(
        table,
        [_str_cell("Plan", label_section), _empty_cell(base_empty)]
        + [_empty_cell(body_style(idx)) for idx in range(n)],
        row_style=row_data,
    )
    r += 1

    plan_order: list[str] = []
    for preferred in ("5G Play More", "Unlimited Ultimate 1.0"):
        if any(row.plan == preferred for row, _ in columns):
            plan_order.append(preferred)
    for row, _ in columns:
        if row.plan and row.plan not in plan_order:
            plan_order.append(row.plan)

    for plan_name in plan_order:
        cells = [_str_cell(plan_name, label_indent), _empty_cell(base_empty)]
        for idx, (row, _) in enumerate(columns):
            pre_discount = round(row.plan_cost - row.plan_discount, 2) if row.plan == plan_name else None
            cells.append(
                _num_cell(pre_discount, body_style(idx))
                if pre_discount is not None else _empty_cell(body_style(idx))
            )
        _add_row(table, cells, row_style=row_data)
        r += 1

    # Auto pay / plan discounts row
    _add_row(
        table,
        [_str_cell("Discounts (auto pay, paperless billing)", label_indent_wrap), _num_cell(-5.0, base_val)]
        + [
            _num_cell(row.plan_discount, body_style(idx))
            if row.plan_discount else _empty_cell(body_style(idx))
            for idx, (row, _) in enumerate(columns)
        ],
        row_style=row_wrap,
    )
    r += 1

    blank_row()
    r += 1

    # Devices section
    _add_row(
        table,
        [_str_cell("Phone cost", label_section), _empty_cell(base_empty)]
        + [
            _num_cell(row.device_payment, body_style(idx))
            if row.device_payment else _empty_cell(body_style(idx))
            for idx, (row, _) in enumerate(columns)
        ],
        row_style=row_data,
    )
    r += 1

    _add_row(
        table,
        [_str_cell("Trade-in promo (36 months)", label_section), _num_cell(-27.77, base_val)]
        + [
            _num_cell(row.device_credit, body_style(idx))
            if row.device_credit else _empty_cell(body_style(idx))
            for idx, (row, _) in enumerate(columns)
        ],
        row_style=row_data,
    )
    r += 1

    blank_row()
    r += 1

    # Constant payback section (e.g. Danny repaying the original group who funded his phones)
    payback_indices = [
        idx for idx, (_, entry) in enumerate(columns)
        if line_map.payback_person and entry.person.lower() == line_map.payback_person.lower()
    ]
    payback_amounts = [round(x, 2) for x in line_map.payback_lines if x]
    r_pb_charge: int | None = None
    r_pb_div: int | None = None
    pb_adjustment = [0.0] * n
    pb_charges = [0.0] * n
    pb_shares = [0.0] * n

    if payback_indices and payback_amounts and shared_count > 0:
        _add_row(
            table,
            [_str_cell(f"Pay back by {line_map.payback_person}", label_section), _empty_cell(base_empty)]
            + [_empty_cell(body_style(idx)) for idx in range(n)],
            row_style=row_data,
        )
        r += 1

        pb_start = r + 1
        pb_end = pb_start + len(payback_amounts) - 1
        r_pb_charge = pb_start
        pb_by_col: dict[int, list[tuple[int, float]]] = {}
        for offset, amount in enumerate(payback_amounts):
            target_col = payback_indices[offset] if offset < len(payback_indices) else payback_indices[0]
            pb_by_col.setdefault(target_col, []).append((pb_start + offset, amount))
            pb_charges[target_col] = round(pb_charges[target_col] + amount, 6)

        for offset, amount in enumerate(payback_amounts):
            row_cells = [_str_cell(f"Line {offset + 1}", label_indent), _num_cell(amount, base_val)]
            for col_idx in range(n):
                if offset == 0 and col_idx in pb_by_col:
                    refs = pb_by_col[col_idx]
                    total_amt = round(sum(a for _, a in refs), 2)
                    formula = "of:=" + "+".join(f"[.B{ref_row}]" for ref_row, _ in refs)
                    row_cells.append(_num_cell(total_amt, body_style(col_idx), formula=formula))
                else:
                    row_cells.append(_empty_cell(body_style(col_idx)))
            _add_row(table, row_cells, row_style=row_data)
            r += 1

        pb_total = round(sum(payback_amounts), 2)
        share = -pb_total / shared_count
        r_pb_div = r + 1
        share_cells = [
            _str_cell("Payback divided among all", label_section),
            _num_cell(pb_total, base_box, formula=f"of:=SUM([.B{pb_start}:.B{pb_end}])"),
        ]
        for idx in range(n):
            if shared_flags[idx]:
                pb_shares[idx] = share
                share_cells.append(
                    _num_cell(share, body_style(idx), formula=f"of:=-([.B{r_pb_div}]/{shared_count})")
                )
            else:
                share_cells.append(_empty_cell(body_style(idx)))
        _add_row(table, share_cells, row_style=row_data)
        r += 1

        for idx in range(n):
            pb_adjustment[idx] = pb_charges[idx] + pb_shares[idx]

        blank_row()
        r += 1

    # Surcharges & Taxes (exact per-line values from PDF)
    _add_row(
        table,
        [_str_cell("Surcharges", label_section), _empty_cell(base_empty)]
        + [_num_cell(row.surcharges, body_style(idx)) for idx, (row, _) in enumerate(columns)],
        row_style=row_data,
    )
    r += 1

    _add_row(
        table,
        [_str_cell("Govt fees and taxes", label_section), _empty_cell(base_empty)]
        + [_num_cell(row.taxes, body_style(idx)) for idx, (row, _) in enumerate(columns)],
        row_style=row_data,
    )
    r += 1

    blank_row()
    r += 1

    # Account-wide / Military discount divided only among the shared lines
    acct_total = bill.account_charges if bill.account_charges is not None else 0.0
    r_mil = r + 1
    mil_shares = [0.0] * n
    mil_cells = [_str_cell("Military discount", label_section), _num_cell(acct_total, base_val)]
    for idx in range(n):
        if shared_flags[idx] and shared_count > 0:
            mil_shares[idx] = acct_total / shared_count
            mil_cells.append(
                _num_cell(mil_shares[idx], body_style(idx), formula=f"of:=[.B{r_mil}]/{shared_count}")
            )
        else:
            mil_cells.append(_empty_cell(body_style(idx)))
    _add_row(table, mil_cells, row_style=row_data)
    r += 1

    blank_row()
    r += 1

    # One-time / perks / other charges
    _add_row(
        table,
        [_str_cell("One time (International and other charges)", label_wrap), _empty_cell(base_empty)]
        + [
            _num_cell(round(row.perks + row.other, 2), body_style(idx))
            if (row.perks + row.other) else _empty_cell(body_style(idx))
            for idx, (row, _) in enumerate(columns)
        ],
        row_style=row_wrap,
    )
    r += 1

    last_data_row = r

    blank_row()
    r += 1

    # Per-line totals (live SUM formulas)
    r_line_total = r + 1
    line_totals: list[float] = []
    total_cells = [_str_cell("Per-line total", label_tot), _empty_cell(label_tot)]
    for i, (row, _) in enumerate(columns):
        cached = (
            row.plan_cost
            + row.device_net
            + row.surcharges
            + row.taxes
            + row.perks
            + row.other
            + mil_shares[i]
            + pb_adjustment[i]
        )
        line_totals.append(cached)
        col_let = _col_letter(i + 3)
        total_cells.append(
            _num_cell(cached, line_total_style(i), formula=f"of:=SUM([.{col_let}3:.{col_let}{last_data_row}])")
        )
    _add_row(table, total_cells, row_style=row_tot)
    r += 1

    blank_row()
    r += 1

    # Per-person totals (merged across consecutive columns belonging to the same person)
    person_cells: list[Element] = [_str_cell("Total per person", label_person), _empty_cell(blank_plain)]
    i = 0
    while i < n:
        person = columns[i][1].person
        color = columns[i][1].color
        end = i + 1
        while end < n and columns[end][1].person == person:
            end += 1
        span = end - i
        group_sum = sum(line_totals[i:end])
        start_let = _col_letter(i + 3)
        end_let = _col_letter(end + 2)
        formula = f"of:=SUM([.{start_let}{r_line_total}:.{end_let}{r_line_total}])" if span > 1 else f"of:=[.{start_let}{r_line_total}]"
        person_cells.append(_num_cell(group_sum, person_total_style(color), formula=formula, span=span))
        for _ in range(span - 1):
            person_cells.append(CoveredTableCell())
        i = end
    _add_row(table, person_cells, row_style=row_person)
    r += 1

    blank_row()
    r += 1

    # Raw Verizon bill per line before payback and military discount (matches Verizon_PlanCost0.ods row 30)
    raw_cells: list[Element] = [_str_cell("Bill without the deduction", label_raw), _empty_cell(raw_cell_style)]
    for i, (row, _) in enumerate(columns):
        col_let = _col_letter(i + 3)
        parts = [f"[.{col_let}{r_line_total}]"]
        if shared_flags[i] and r_pb_div is not None:
            parts.append(f"[.{col_let}{r_pb_div}]*(-1)")
        if shared_flags[i]:
            parts.append(f"[.{col_let}{r_mil}]*(-1)")
        if pb_charges[i] and r_pb_charge is not None:
            parts.append(f"-[.{col_let}{r_pb_charge}]")
        raw_val_amt = round(row.total, 2)
        raw_cells.append(_num_cell(raw_val_amt, raw_cell_style, formula="of:=" + "+".join(parts).replace("+-", "-")))
    _add_row(table, raw_cells, row_style=row_data)
    r += 1

    # Slim blank row + clean reconciliation & bill metadata card
    blank_row()
    r += 1

    calc_total = round(sum(line_totals), 2)
    diff = round(calc_total - bill.total_due, 2)
    last_col_let = _col_letter(n + 2)
    r_calc = r + 1
    _add_row(
        table,
        [
            _str_cell("Calculated bill total", meta_lbl),
            _num_cell(calc_total, meta_money, formula=f"of:=SUM([.C{r_line_total}:.{last_col_let}{r_line_total}])"),
        ],
        row_style=row_data,
    )
    r += 1
    r_verizon = r + 1
    _add_row(
        table,
        [_str_cell("Verizon bill total due", meta_lbl), _num_cell(bill.total_due, meta_money)],
        row_style=row_data,
    )
    r += 1
    _add_row(
        table,
        [
            _str_cell("Difference (check = $0.00)", meta_lbl),
            _num_cell(diff, diff_ok if abs(diff) < 0.005 else diff_bad, formula=f"of:=[.B{r_calc}]-[.B{r_verizon}]"),
        ],
        row_style=row_data,
    )
    r += 1
    _add_row(table, [_str_cell("Bill date", meta_lbl), _date_cell(bill.bill_date, meta_val)], row_style=row_data)
    if bill.period_start and bill.period_end:
        _add_row(
            table,
            [
                _str_cell("Billing period", meta_lbl),
                _str_cell(f"{bill.period_start.isoformat()} to {bill.period_end.isoformat()}", meta_val),
            ],
            row_style=row_data,
        )
    if bill.due_date:
        _add_row(table, [_str_cell("Due date", meta_lbl), _date_cell(bill.due_date, meta_val)], row_style=row_data)
    if bill.autopay_date:
        _add_row(table, [_str_cell("Auto Pay date", meta_lbl), _date_cell(bill.autopay_date, meta_val)], row_style=row_data)
    _add_row(table, [_str_cell("Invoice #", meta_lbl), _str_cell(bill.invoice_number, meta_val)], row_style=row_data)
    if bill.last_payment is not None:
        _add_row(table, [_str_cell("Last payment", meta_lbl), _num_cell(bill.last_payment, meta_money)], row_style=row_data)
    _add_row(table, [_str_cell("Source PDF", meta_lbl), _str_cell(bill.source_pdf, meta_val)], row_style=row_data)

    return table


def _table_name(node: Element) -> str | None:
    return node.attributes.get((TABLENS, "name")) if getattr(node, "qname", None) == (TABLENS, "table") else None


def update_ods(
    path: Path,
    bill: Bill,
    *,
    line_map: LineMap | None = None,
) -> tuple[int, list[str]]:
    """Update `Monthly bill estimate` inside `path`, keeping all other tabs intact.

    Returns `(active_line_count, newly_seen_phones)`.
    """
    path = Path(path).expanduser().resolve()
    if (path.parent / f".~lock.{path.name}#").exists():
        raise WorkbookBusy(f"{path.name} is open in LibreOffice; close it and run again.")

    if line_map is None:
        line_map = load_line_map()

    columns, new_phones = _resolve_columns(bill, line_map)

    if path.exists():
        doc = load(str(path))
    else:
        doc = OpenDocumentSpreadsheet()

    new_table = _build_estimate_table(doc, bill, columns, line_map)

    tables = [node for node in doc.spreadsheet.childNodes if _table_name(node) is not None]
    existing = next((t for t in tables if _table_name(t) == ESTIMATE_SHEET), None)
    if existing is not None:
        doc.spreadsheet.insertBefore(new_table, existing)
        doc.spreadsheet.childNodes.remove(existing)
        existing.parentNode = None
    elif tables:
        doc.spreadsheet.insertBefore(new_table, tables[0])
    else:
        doc.spreadsheet.addElement(new_table)

    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.stem}.saving{path.suffix}")
    doc.save(str(temp))
    os.replace(temp, path)
    return len(columns), new_phones
