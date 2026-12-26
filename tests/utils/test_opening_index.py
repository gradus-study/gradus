# MIT-licensed project file (not derived from DeepTutor sources).
"""The bytes that make a PDF quick to open, on made-up files of the awkward kinds."""

from collections.abc import Callable
from pathlib import Path
import re

import pikepdf
import pypdfium2
import pytest

from deeptutor.utils.pdf_backend.opening_index import build

PAGES = 40
#: Object numbers: 1 the catalogue, 2 the page tree, 3 the font, then the pages and their contents.
PAGE, CONTENT = 10, 1000


def _stream(text: bytes) -> bytes:
    return b"<</Length %d>>\nstream\n%s\nendstream" % (len(text), text)


def _says(words: str) -> bytes:
    return _stream(b"BT /F1 20 Tf 60 700 Td (%s) Tj ET" % words.encode())


def book() -> bytes:
    """All pages under one node, with an uncompressed table."""
    out = bytearray(b"%PDF-1.4\n")
    places: dict[int, int] = {}

    def put(number: int, body: bytes) -> None:
        places[number] = len(out)
        out.extend(b"%d 0 obj\n%s\nendobj\n" % (number, body))

    for index in range(PAGES):
        put(CONTENT + index, _says(f"Page {index + 1}"))
        put(
            PAGE + index,
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<</Font<</F1 3 0 R>>>>"
            b"/Contents %d 0 R>>" % (CONTENT + index),
        )
    put(3, b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")
    put(2, b"<</Type/Pages/Count %d/Kids[%s]>>" % (PAGES, b" ".join(_kids())))
    put(1, b"<</Type/Catalog/Pages 2 0 R>>")
    start, size = len(out), max(places) + 1
    out.extend(b"xref\n0 %d\n" % size)
    for number in range(size):
        free = b"0000000000 65535 f \n"
        out.extend(b"%010d 00000 n \n" % places[number] if number in places else free)
    out.extend(b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (size, start))
    return bytes(out)


def _kids() -> list[bytes]:
    return [b"%d 0 R" % (PAGE + index) for index in range(PAGES)]


def _table_at(pdf: bytes) -> int:
    return int(re.findall(rb"startxref\s+(\d+)", pdf)[-1])


def update(pdf: bytes, number: int, body: bytes) -> bytes:
    """One more change at the end of the file, with a table of its own."""
    place, before = len(pdf), _table_at(pdf)
    size = max(number + 1, int(re.findall(rb"/Size (\d+)", pdf)[-1]))
    pdf += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    return pdf + (
        b"xref\n%d 1\n%010d 00000 n \ntrailer\n<</Size %d/Root 1 0 R/Prev %d>>\nstartxref\n%d\n%%%%EOF\n"
        % (number, place, size, before, len(pdf))
    )


def _misplace(pdf: bytes, number: int, by: int) -> bytes:
    place = pdf.index(b"\n%d 0 obj" % number) + 1
    return pdf.replace(b"%010d 00000 n" % place, b"%010d 00000 n" % (place + by))


def _hybrid(*, hides_page: bool) -> bytes:
    """A second table, compressed, moves page 3; an old table may call that page deleted."""
    pdf = book()
    before = _table_at(pdf)
    content = len(pdf)
    pdf += b"2000 0 obj\n%s\nendobj\n" % _says("Moved")
    page = (
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<</Font<</F1 3 0 R>>>>"
        b"/Contents 2000 0 R>>"
    )
    group = len(pdf)
    pdf += (
        b"2002 0 obj\n<</Type/ObjStm/N 1/First 5/Length %d>>\nstream\n12 0 %s\nendstream\nendobj\n"
        % (
            5 + len(page),
            page,
        )
    )
    table = len(pdf)
    rows = [(2, 2002), (1, content), (0, 0), (1, group), (1, table)]
    packed = b"".join(bytes([kind]) + at.to_bytes(4, "big") + b"\0" for kind, at in rows)
    pdf += (
        b"2003 0 obj\n<</Type/XRef/W[1 4 1]/Index[12 1 2000 4]/Size 2004/Root 1 0 R/Length %d>>\n"
        b"stream\n%s\nendstream\nendobj\n" % (len(packed), packed)
    )
    hidden = b"12 1\n0000000000 00000 f \n" if hides_page else b"0 1\n0000000000 65535 f \n"
    return pdf + (
        b"xref\n%strailer\n<</Size 2004/Root 1 0 R/Prev %d/XRefStm %d>>\nstartxref\n%d\n%%%%EOF\n"
        % (hidden, before, table, len(pdf))
    )


def _updated() -> bytes:
    pdf = update(book(), CONTENT + 4, _says("Changed once"))
    pdf = update(pdf, CONTENT + 9, _says("Another page"))
    return update(pdf, CONTENT + 4, _says("Changed twice"))


def _tree(kids: list[bytes], count: int = PAGES) -> bytes:
    return update(book(), 2, b"<</Type/Pages/Count %d/Kids[%s]>>" % (count, b" ".join(kids)))


def _wrong_inner_counts() -> bytes:
    pdf = _tree([b"2100 0 R", b"2101 0 R"])
    for number, kids, count in ((2100, _kids()[:20], 19), (2101, _kids()[20:], 21)):
        node = b"<</Type/Pages/Parent 2 0 R/Count %d/Kids[%s]>>" % (count, b" ".join(kids))
        pdf = update(pdf, number, node)
    return pdf


def _deep() -> bytes:
    pdf = _tree([b"3000 0 R"])
    for level in range(3000, 4500):
        pdf = update(pdf, level, b"<</Type/Pages/Count %d/Kids[%d 0 R]>>" % (PAGES, level + 1))
    return pdf


def _saved(change: Callable[[pikepdf.Pdf], None] = lambda pdf: None, **options: object) -> bytes:
    from io import BytesIO

    out = BytesIO()
    with pikepdf.open(BytesIO(book())) as pdf:
        change(pdf)
        pdf.save(out, **options)
    return out.getvalue()


def _locked(**options: object) -> pikepdf.Encryption:
    return pikepdf.Encryption(owner="owner", **{"user": "", "R": 6, **options})


def _name_language(pdf: pikepdf.Pdf) -> None:
    pdf.Root.Lang = pikepdf.String("zh (CN) 中")


def _inherit(pdf: pikepdf.Pdf) -> None:
    pdf.Root.Pages.MediaBox = pikepdf.Array([0, 0, 400, 600])
    for page in pdf.pages:
        del page.obj["/MediaBox"]


COMPRESSED = pikepdf.ObjectStreamMode.generate
FIT = {
    "plain": book,
    "compressed": lambda: _saved(object_stream_mode=COMPRESSED),
    "linearized": lambda: _saved(linearize=True, object_stream_mode=COMPRESSED),
    "text in the catalogue": lambda: _saved(_name_language),
    "updated three times": _updated,
    "hybrid table": lambda: _hybrid(hides_page=False),
    "RC4": lambda: _saved(encryption=_locked(R=3, aes=False, metadata=False)),
    "AES-128": lambda: _saved(encryption=_locked(R=4)),
    "AES-256": lambda: _saved(encryption=_locked()),
    "encrypted and compressed": lambda: _saved(encryption=_locked(), object_stream_mode=COMPRESSED),
    # Only that page is broken, with the index and without.
    "content of one page misplaced": lambda: _misplace(book(), CONTENT + 7, 30),
}
UNFIT = {
    "password": (lambda: _saved(encryption=_locked(user="user")), "password"),
    "encrypted text in the catalogue": (
        lambda: _saved(_name_language, encryption=_locked()),
        "strings in the catalogue",
    ),
    "page called deleted": (lambda: _hybrid(hides_page=True), ""),
    "table misplaced": (
        lambda: book().replace(b"startxref\n", b"startxref\n9"),
        "damaged",
    ),
    "cut off": (lambda: book()[:-900], "damaged"),
    "page misplaced": (lambda: _misplace(book(), PAGE + 5, 40), ""),
    "something before the header": (lambda: b"HTTP/1.1 200\r\n\r\n" + book(), "header"),
    "wrong count": (lambda: _tree(_kids(), PAGES - 2), "count"),
    "wrong counts further down": (_wrong_inner_counts, "count"),
    "page twice": (lambda: _tree([*_kids()[:5], *_kids()[4:]], PAGES + 1), "twice"),
    "page without a number": (lambda: _tree([b"<</Type/Page>>", *_kids()[1:]]), "no number"),
    "page missing": (lambda: _tree([*_kids()[:-1], b"9000 0 R"]), ""),
    "tree without end": (lambda: _tree([*_kids()[1:], b"2 0 R"]), "twice"),
    "very deep tree": (_deep, ""),
    "no PDF": (lambda: b"Just text", "header"),
    "empty": (lambda: b"", "header"),
}


def _texts(path: Path) -> list[tuple[str, tuple[float, float]]]:
    """Of every page, by a program that has nothing to do with the one that built the index."""
    with pypdfium2.PdfDocument(path) as pdf:
        return [(page.get_textpage().get_text_range(), page.get_size()) for page in pdf]


def _numbers(node: pikepdf.Object) -> list[tuple[int, int]]:
    if "/Kids" not in node:
        return [node.objgen]
    return [number for kid in node.Kids for number in _numbers(kid)]


@pytest.mark.parametrize("make", FIT.values(), ids=FIT)
def test_the_joined_file_has_the_same_pages(tmp_path, make):
    original, joined = tmp_path / "book.pdf", tmp_path / "joined.pdf"
    original.write_bytes(make())
    tail, reason = build(str(original))
    assert reason == ""
    joined.write_bytes(original.read_bytes() + tail)

    assert _texts(joined) == _texts(original)
    assert len(_texts(joined)) == PAGES
    with (
        pikepdf.open(original, inherit_page_attributes=False) as before,
        pikepdf.open(joined, inherit_page_attributes=False) as after,
    ):
        assert not after.get_warnings()
        assert _numbers(after.Root.Pages) == _numbers(before.Root.Pages)
        # No node lists many others, and the pages can be counted without reading one.
        groups = list(after.Root.Pages.Kids)
        assert max(len(groups), *(len(group.Kids) for group in groups)) < 10
        assert all(one.Count == 1 for group in groups for one in group.Kids)


@pytest.mark.parametrize(("make", "why"), UNFIT.values(), ids=UNFIT)
def test_a_doubtful_file_stays_as_it_is(tmp_path, make, why):
    original = tmp_path / "book.pdf"
    original.write_bytes(make())
    tail, reason = build(str(original))
    assert tail == b""
    assert reason and why in reason


def test_pages_still_find_the_size_they_inherit(tmp_path):
    """pdf.js looks for it through the parent that the page itself names."""
    original, joined = tmp_path / "book.pdf", tmp_path / "joined.pdf"
    original.write_bytes(_saved(_inherit))
    tail, _reason = build(str(original))
    joined.write_bytes(original.read_bytes() + tail)
    with pikepdf.open(joined, inherit_page_attributes=False) as pdf:
        page = pdf.get_object(_numbers(pdf.Root.Pages)[0])
        assert "/MediaBox" not in page
        assert list(page.Parent.MediaBox) == [0, 0, 400, 600]


def test_the_same_file_gives_the_same_bytes(tmp_path):
    original = tmp_path / "book.pdf"
    original.write_bytes(book())
    assert build(str(original)) == build(str(original))
