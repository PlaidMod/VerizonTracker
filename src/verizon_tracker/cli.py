"""Command line: verizon-tracker <login | fetch | parse>."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, ods, parser, portal

DEFAULT_OUTPUT = ods.DEFAULT_OUTPUT
DEFAULT_STATEMENTS_DIR = Path("~/Documents/verizon_statements")


def _parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="verizon-tracker",
        description="Open My Verizon, download the bill PDF, and update Verizon_PlanCost.ods.",
    )
    root.add_argument("--version", action="version", version=__version__)
    commands = root.add_subparsers(dest="command", required=True, metavar="command")

    commands.add_parser("login", help="sign in to My Verizon in a browser window; saves the session")

    parse = commands.add_parser("parse", help="parse a Verizon PDF bill and update the .ods file")
    parse.add_argument("pdf", type=Path, metavar="PDF", help="path to a Verizon bill PDF")
    parse.add_argument(
        "-o", "--output", type=Path, default=DEFAULT_OUTPUT,
        help=f"target .ods file (default: {DEFAULT_OUTPUT})",
    )
    parse.add_argument(
        "--map", type=Path, default=None,
        help=f"line mapping JSON file (default: {ods.default_map_path()})",
    )

    fetch = commands.add_parser(
        "fetch", help="open My Verizon, download the latest bill PDF, and update the .ods file"
    )
    fetch.add_argument(
        "-o", "--output", type=Path, default=DEFAULT_OUTPUT,
        help=f"target .ods file (default: {DEFAULT_OUTPUT})",
    )
    fetch.add_argument(
        "--statements-dir", type=Path, default=DEFAULT_STATEMENTS_DIR,
        help=f"folder where downloaded PDFs are saved (default: {DEFAULT_STATEMENTS_DIR})",
    )
    fetch.add_argument(
        "--map", type=Path, default=None,
        help=f"line mapping JSON file (default: {ods.default_map_path()})",
    )
    return root


def _import_pdf(pdf_path: Path, output: Path, map_path: Path | None) -> int:
    bill = parser.parse_pdf(pdf_path.expanduser())
    config_path = map_path.expanduser() if map_path else ods.default_map_path()
    line_map = ods.load_line_map(config_path)
    out_path = output.expanduser().resolve()
    count, new_phones = ods.update_ods(out_path, bill, line_map=line_map)
    if new_phones:
        ods.save_line_map(line_map, config_path)
    print(
        f"Updated {out_path} ({ods.ESTIMATE_SHEET}): "
        f"{bill.bill_date.isoformat()}  Invoice {bill.invoice_number}  "
        f"{count} line(s)  ${bill.total_due:,.2f}"
    )
    if new_phones:
        print(
            f"Added {len(new_phones)} unmapped phone line(s): {', '.join(new_phones)}. "
            f"Edit labels/people/colors in {config_path} and re-run if needed."
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "login":
            if portal.login():
                print("Signed in. Your session is saved for `verizon-tracker fetch`.")
                return 0
            print("Sign-in was not completed.", file=sys.stderr)
            return 2
        if args.command == "parse":
            return _import_pdf(args.pdf, args.output, args.map)
        if args.command == "fetch":
            pdfs = portal.download_bills(args.statements_dir, wait_for_more=False)
            if not pdfs:
                print("No PDF statement was downloaded.", file=sys.stderr)
                return 1
            return _import_pdf(pdfs[-1], args.output, args.map)
    except KeyboardInterrupt:
        return 130
    except (parser.ParseError, ods.WorkbookBusy, RuntimeError) as exc:
        print(f"verizon-tracker: {exc}", file=sys.stderr)
        return 1
    return 0
