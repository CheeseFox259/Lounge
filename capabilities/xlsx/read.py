"""Read a local XLSX workbook and emit typed cells and calculations as JSON."""

import argparse
from contextlib import ExitStack
from datetime import date, datetime, time, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import stat
import sys
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


MAX_WORKBOOK_BYTES = 32 * 1024 * 1024
MAX_EXPANDED_BYTES = 64 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 2048
MAX_CELLS = 1000
MAX_OUTPUT_BYTES = 256 * 1024


def project_file(name, context):
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts) or Path(name).suffix.lower() != ".xlsx":
        raise ValueError("Specify a project-relative .xlsx path without . or .. components.")
    with ExitStack() as handles:
        directory = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
        handles.callback(os.close, directory)
        if "root" in context:
            info = os.fstat(directory)
            if context["root"] != {"device": info.st_dev, "inode": info.st_ino}:
                raise ValueError("Approved XLSX directory changed.")
        for part in parts[:-1]:
            directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            handles.callback(os.close, directory)
        descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("The workbook must be a regular file.")
            if info.st_size > MAX_WORKBOOK_BYTES:
                raise ValueError("The workbook exceeds the 32 MiB input limit.")
            content = source.read(MAX_WORKBOOK_BYTES + 1)
            if len(content) > MAX_WORKBOOK_BYTES:
                raise ValueError("The workbook exceeds the 32 MiB input limit.")
            if "input" in context and context["input"] != {"sha256": sha256(content).hexdigest(), "mode": stat.S_IMODE(info.st_mode)}:
                raise ValueError("Approved XLSX input changed.")
    return content


def check_package(content):
    with ZipFile(BytesIO(content)) as archive:
        entries = archive.infolist()
        names = {entry.filename for entry in entries}
        if len(entries) != len(names):
            raise ValueError("The workbook contains duplicate archive entries.")
        if len(entries) > MAX_ARCHIVE_ENTRIES or sum(entry.file_size for entry in entries) > MAX_EXPANDED_BYTES:
            raise ValueError("The workbook exceeds the archive limits of 2,048 entries or 64 MiB expanded.")
        for entry in entries:
            if entry.compress_type not in (ZIP_DEFLATED, ZIP_STORED):
                raise ValueError("The workbook contains an unsupported compression method.")
            data = archive.read(entry)
            if b"<!DOCTYPE" in data.replace(b"\0", b"") or data.startswith(b"\x4c\x6f\xa7\x94"):
                raise ValueError("The workbook contains an unsupported XML document type or encoding.")


def sheet_details(sheet):
    try:
        dimensions = sheet.calculate_dimension()
    except ValueError:
        dimensions = None
    return {"name": sheet.title, "state": sheet.sheet_state, "declaredRange": dimensions}


def cell_value(cell):
    value = cell.value
    if value is None:
        return "blank", None
    if cell.data_type == "e":
        return "error", value
    if isinstance(value, bool):
        return "boolean", value
    if isinstance(value, (datetime, date, time)):
        return type(value).__name__, value.isoformat()
    if isinstance(value, timedelta):
        return "duration", str(value)
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("The workbook contains a non-finite numeric cell.")
        return "number", value
    return "text", value


def select_cells(book, content, sheet_name, requested_range):
    from openpyxl import load_workbook
    from openpyxl.utils.cell import get_column_letter, range_boundaries

    if sheet_name not in [sheet.title for sheet in book.worksheets]:
        raise ValueError(f"Worksheet not found: {sheet_name!r}.")
    left, top, right, bottom = range_boundaries(requested_range.upper())
    if None in (left, top, right, bottom) or not (1 <= left <= right <= 16384 and 1 <= top <= bottom <= 1048576):
        raise ValueError("Specify a cell or ordered rectangular range within Excel's worksheet bounds.")
    if (right - left + 1) * (bottom - top + 1) > MAX_CELLS:
        raise ValueError(f"Select at most {MAX_CELLS} cells at a time.")
    first = f"{get_column_letter(left)}{top}"
    last = f"{get_column_letter(right)}{bottom}"
    bounds = {"min_row": top, "max_row": bottom, "min_col": left, "max_col": right}
    worksheet = book[sheet_name]
    rows = list(worksheet.iter_rows(**bounds))
    cached_rows = []
    if any(cell.data_type == "f" for row in rows for cell in row):
        cached = load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)
        try:
            cached_rows = list(cached[sheet_name].iter_rows(**bounds))
        finally:
            cached.close()

    cells = []
    for row in range(top, bottom + 1):
        for column in range(left, right + 1):
            cell = f"{get_column_letter(column)}{row}"
            row_index, offset = row - top, column - left
            source = rows[row_index][offset] if row_index < len(rows) else None
            if source is None or source.data_type != "f":
                kind, value = cell_value(source) if source is not None else ("blank", None)
                cells.append({"cell": cell, "type": kind, "value": value})
            else:
                kind, value = cell_value(cached_rows[row_index][offset])
                formula = source.value
                result = {"cell": cell, "type": "formula",
                          "formula": formula if isinstance(formula, str) else getattr(formula, "text", None),
                          "cachedType": kind, "cachedValue": value}
                if getattr(formula, "ref", None):
                    result["formulaRange"] = formula.ref
                cells.append(result)
    return {"sheet": sheet_name, "range": first if first == last else f"{first}:{last}", "cells": cells}


def sum_literals(cells):
    operands = []
    excluded = []
    for cell in cells:
        if cell["type"] == "number":
            operands.append({"cell": cell["cell"], "value": str(cell["value"])})
        else:
            excluded.append({"cell": cell["cell"], "type": cell["type"]})
    values = [Decimal(operand["value"]) for operand in operands]
    total = Decimal(0)
    if values:
        with localcontext() as context:
            highest = max(value.adjusted() for value in values)
            lowest = min(value.as_tuple().exponent for value in values)
            context.prec = highest - lowest + 1 + len(str(len(values)))
            total = sum(values, total)
    return {"operation": "sum-numeric-literals", "sum": str(total), "operands": operands, "excluded": excluded}


def inspect_workbook(content, args):
    import openpyxl

    check_package(content)
    workbook = openpyxl.load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
    try:
        result = {"workbook": args.workbook, "engine": {"name": "openpyxl", "version": openpyxl.__version__},
                  "dateSystem": "1904" if workbook.epoch.year == 1904 else "1900",
                  "worksheets": [sheet_details(sheet) for sheet in workbook.worksheets]}
        if args.sheet is not None:
            result["selection"] = select_cells(workbook, content, args.sheet, args.range)
        if args.sum:
            result["analysis"] = sum_literals(result["selection"]["cells"])
        return result
    finally:
        workbook.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", help="Project-relative .xlsx file")
    parser.add_argument("--sheet", help="Exact worksheet name")
    parser.add_argument("--range", help="A1 cell or rectangular range")
    parser.add_argument("--sum", action="store_true", help="Sum the range's numeric literals and report operands")
    parser.add_argument("--managed-context", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if (args.sheet is None) != (args.range is None):
        parser.error("Specify --sheet and --range together.")
    if args.sum and args.sheet is None:
        parser.error("--sum requires --sheet and --range.")
    try:
        context = json.loads(args.managed_context) if args.managed_context else {}
        result = inspect_workbook(project_file(args.workbook, context), args)
        output = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8") + b"\n"
        if len(output) > MAX_OUTPUT_BYTES:
            raise ValueError("The result exceeds the 256 KiB output limit. Select a smaller range.")
    except ModuleNotFoundError as error:
        print(f"Required XLSX runtime dependency is missing: {error.name}.", file=sys.stderr)
        return 1
    except Exception as error:
        print(f"Cannot read XLSX: {error}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
