# MIT-licensed project file (not derived from DeepTutor sources).
"""Bytes that make a PDF quick to open when a viewer reads them after the file itself.

A viewer that fetches a PDF in parts has to learn which pages there are. Many programs put all pages
under one node, and then pdf.js reads every page dictionary, scattered over the whole file, before
it shows anything. The bytes built here are an update at the end of the file, as the PDF format
allows: a page tree in small groups, and one compressed table of where every object is.

Every page still names its old parent. pdf.js looks there for inherited sizes and finds the right
ones, but other readers may look in the new tree, so the joined bytes are for pdf.js alone.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import math
import os
import zlib

import pikepdf
from pikepdf import Dictionary

_ObjectId = tuple[int, int]
#: One line of the table of objects: its kind and two numbers that depend on the kind.
_Row = tuple[int, int, int]


class _Unfit(Exception):
    """The file would not surely show the same pages."""


def build(path: str) -> tuple[bytes, str]:
    """What to read after the PDF at ``path``, or no bytes and the reason why it has to stay as it is.

    Costs memory and time for a large file, so call it in a limited process. When the same file
    gives other bytes than before, raise ``FORMAT`` in ``deeptutor.services.rag.opening_index``.
    """
    size = os.path.getsize(path)
    with open(path, "rb") as file:
        # Places in such a file count from the header, not from the first byte.
        if file.read(5) != b"%PDF-":
            return b"", "something stands before the header"
    try:
        # Mending the page tree while opening would drop damaged pages without a word, and every
        # later page would get the number of another. `Pdf.pages` does the same; it is not used.
        with pikepdf.open(path, inherit_page_attributes=False) as pdf:
            return _build(pdf, size), ""
    except _Unfit as error:
        return b"", str(error)
    except RecursionError:
        return b"", "the page tree is too deep"
    except pikepdf.PasswordError:
        return b"", "a password is needed"
    except pikepdf.PdfError as error:
        return b"", f"damaged: {error}"


def _build(pdf: pikepdf.Pdf, size: int) -> bytes:
    root, trailer = pdf.Root, pdf.trailer
    table = pdf.get_xref_table()
    pages = _pages(root)
    if pdf.get_warnings():
        raise _Unfit("damaged")
    if not pages or not root.is_indirect:
        raise _Unfit("the catalogue or the pages are missing")
    if pdf.is_encrypted and _has_string(root):
        # Written again it would have to be encrypted, for its new place.
        raise _Unfit("encrypted, with strings in the catalogue")
    rows: dict[int, _Row] = {}
    for (number, generation), entry in table.items():
        if number in rows:
            raise _Unfit("an object number stands twice")
        rows[number] = (
            (1, entry.offset, generation)
            if entry.type == 1
            else (2, entry.obj_stream_number, entry.obj_stream_index)
        )
    if any(number not in rows for number, _generation in pages):
        raise _Unfit("a page is not in the table of objects")

    tree = max(rows) + 1
    nodes = _tree(pages, tree)
    out = bytearray(b"\n")

    def put(number: int, body: bytes, generation: int = 0) -> None:
        rows[number] = (1, size + len(out), generation)
        out.extend(b"%d %d obj\n%s\nendobj\n" % (number, generation, body))

    following = tree + len(nodes)
    if pdf.is_encrypted:
        # A compressed group of objects would have to be encrypted; objects without strings need not.
        for number, body in enumerate(nodes, tree):
            put(number, body)
    else:
        head = bytearray()
        at = 0
        for index, body in enumerate(nodes):
            head += b"%d %d " % (tree + index, at)
            at += len(body) + 1
            rows[tree + index] = (2, following, index)
        packed = zlib.compress(bytes(head) + b"\n".join(nodes), 9)
        kind = b"/Type/ObjStm/N %d/First %d" % (len(nodes), len(head))
        put(following, _stream(kind, packed))
        following += 1

    # The catalogue stays as it is but for the tree. References in it stay references.
    catalogue = Dictionary(root)
    del catalogue["/Pages"]
    root_number, root_generation = root.objgen
    put(root_number, catalogue.unparse()[:-2] + b"/Pages %d 0 R>>" % tree, root_generation)

    start = size + len(out)
    rows[following] = (1, start, 0)
    widths = (1, *(_bytes_for(max(row[field] for row in rows.values())) for field in (1, 2)))
    every = (rows.get(number, (0, 0, 0)) for number in range(following + 1))
    kept = Dictionary({key: trailer[key] for key in ("/ID", "/Info", "/Encrypt") if key in trailer})
    kind = (
        b"/Type/XRef/Size %d/W[%d %d %d]/Root %d %d R%s/DecodeParms<</Predictor 12/Columns %d>>"
        % (
            following + 1,
            *widths,
            root_number,
            root_generation,
            kept.unparse()[2:-2],
            sum(widths),
        )
    )
    out += b"%d 0 obj\n%s\nendobj\n" % (following, _stream(kind, _packed_table(every, widths)))
    out += b"startxref\n%d\n%%%%EOF\n" % start
    return bytes(out)


def _pages(root: pikepdf.Object) -> list[_ObjectId]:
    """The pages in the order in which pdf.js counts them."""
    pages: list[_ObjectId] = []
    seen: set[_ObjectId] = set()

    def visit(node: object, number: _ObjectId) -> None:
        if not isinstance(node, Dictionary):
            raise _Unfit("a page is missing")
        if number in seen or number == (0, 0):
            raise _Unfit("a page or a node stands twice or has no number")
        seen.add(number)
        if node.get("/Type") == "/Page" or "/Kids" not in node:
            pages.append(number)
            return
        before = len(pages)
        for kid in node.Kids:
            visit(kid, kid.objgen if isinstance(kid, pikepdf.Object) else (0, 0))
        if node.get("/Count") != len(pages) - before:
            raise _Unfit("a count of pages is wrong")

    visit(root.Pages, root.Pages.objgen)
    return pages


def _tree(pages: Sequence[_ObjectId], first: int) -> list[bytes]:
    """A page tree of three levels, as objects numbered from ``first``, its root.

    Each page gets a node of its own that says "one page", so that a reader can count the pages
    without fetching them.
    """
    step = max(1, round(math.sqrt(len(pages))))
    groups = [pages[at : at + step] for at in range(0, len(pages), step)]
    first_single = first + 1 + len(groups)

    def references(start: int, count: int) -> bytes:
        return b" ".join(b"%d 0 R" % number for number in range(start, start + count))

    middle, singles = [], []
    for index, group in enumerate(groups):
        parent = first + 1 + index
        kids = references(first_single + len(singles), len(group))
        middle.append(
            b"<</Type/Pages/Parent %d 0 R/Count %d/Kids[%s]>>" % (first, len(group), kids)
        )
        singles += [
            b"<</Type/Pages/Parent %d 0 R/Count 1/Kids[%d %d R]>>" % (parent, *page)
            for page in group
        ]
    top = b"<</Type/Pages/Count %d/Kids[%s]>>" % (len(pages), references(first + 1, len(groups)))
    return [top, *middle, *singles]


def _has_string(value: pikepdf.Object, *, inside: bool = False) -> bool:
    if inside and value.is_indirect:
        return False  # It stays where it is.
    kind = value._type_code
    if kind == pikepdf.ObjectType.string:
        return True
    if kind == pikepdf.ObjectType.array:
        members: Iterable[object] = value
    elif kind == pikepdf.ObjectType.dictionary:
        members = value.values()
    else:
        return False
    return any(_has_string(one, inside=True) for one in members if isinstance(one, pikepdf.Object))


def _stream(kind: bytes, packed: bytes) -> bytes:
    return b"<<%s/Filter/FlateDecode/Length %d>>\nstream\n%s\nendstream" % (
        kind,
        len(packed),
        packed,
    )


def _bytes_for(number: int) -> int:
    return max(1, (number.bit_length() + 7) // 8)


def _packed_table(rows: Iterable[_Row], widths: Sequence[int]) -> bytes:
    """The table compressed; each line holds the difference from the line before (PNG "up")."""
    before = bytes(sum(widths))
    out = bytearray()
    for row in rows:
        line = b"".join(value.to_bytes(width, "big") for value, width in zip(row, widths))
        out.append(2)
        out += bytes((new - old) & 255 for new, old in zip(line, before))
        before = line
    return zlib.compress(bytes(out), 9)
