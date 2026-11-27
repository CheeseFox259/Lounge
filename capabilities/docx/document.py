from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
import json
import os
from secrets import token_hex
from stat import S_ISREG
from zipfile import BadZipFile, ZipFile


@contextmanager
def document_path(name: str):
    parts = name.split("/")
    if (not name.lower().endswith(".docx") or not all(part and part not in (".", "..") for part in parts)
            or any(char in name for char in ("\\", "\x00", "\r", "\n"))):
        raise ValueError(f"Use a project-relative .docx path: {name!r}")

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as directories:
        directory = os.open(".", flags)
        directories.callback(os.close, directory)
        for part in parts[:-1]:
            directory = os.open(part, flags, dir_fd=directory)
            directories.callback(os.close, directory)
        yield directory, parts[-1]


def read_document(name, factory):
    with document_path(name) as (directory, filename):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(filename, flags, dir_fd=directory), "rb") as source:
            if not S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError(f"DOCX input must be a regular file: {name!r}")
            with ZipFile(source) as package:
                damaged = package.testzip()
                if damaged is not None:
                    raise BadZipFile(f"Invalid checksum for DOCX member {damaged!r}")
            source.seek(0)
            return factory(source)


def save_new_document(name, document):
    with document_path(name) as (directory, filename):
        temporary = f".lounge-docx-{token_hex(16)}.tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        try:
            with os.fdopen(descriptor, "wb") as output:
                document.save(output)
                output.flush()
                os.fsync(output.fileno())
            os.link(temporary, filename, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        except FileExistsError as error:
            raise ValueError(f"DOCX output already exists: {name!r}") from error
        finally:
            os.unlink(temporary, dir_fd=directory)


def main() -> int:
    parser = argparse.ArgumentParser(description="Read a local DOCX or write a new DOCX with added paragraphs.",
                                     allow_abbrev=False)
    parser.add_argument("--input", help="project-relative path to an existing DOCX")
    parser.add_argument("--output", help="project-relative path to a new DOCX in an existing directory")
    parser.add_argument("--text", action="append", default=[], help="one paragraph to add, repeatable")
    args = parser.parse_args()
    if not args.input and not args.output:
        parser.error("provide --input to read or --output to generate a document")
    if bool(args.output) != bool(args.text):
        parser.error("--output requires --text, and --text requires --output")

    try:
        from docx import Document
        from docx.document import Document as WordDocument
        from docx.opc.exceptions import PackageNotFoundError
        from docx.text.paragraph import Paragraph
        from lxml.etree import LxmlError
    except ImportError:
        parser.exit(3, "DOCX needs python-docx >= 1.1 in the selected Python environment. "
                    "Use a prepared environment or explicitly arrange installation with its owner.\n")
    if not hasattr(WordDocument, "iter_inner_content"):
        parser.exit(3, "DOCX needs python-docx >= 1.1 in the selected Python environment.\n")

    try:
        document = read_document(args.input, Document) if args.input else Document()
        if args.output:
            for text in args.text:
                document.add_paragraph(text)
            save_new_document(args.output, document)
            result = {"output": args.output}
        else:
            blocks = []
            for item in document.iter_inner_content():
                if isinstance(item, Paragraph):
                    blocks.append({"paragraph": item.text})
                else:
                    blocks.append({"table": [[cell.text for cell in row.cells] for row in item.rows]})
            result = {"blocks": blocks}
    except (OSError, ValueError, RuntimeError, BadZipFile, KeyError, PackageNotFoundError, LxmlError) as error:
        parser.exit(4, f"DOCX task failed: {error}\n")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
