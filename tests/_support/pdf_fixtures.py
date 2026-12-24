"""In-memory synthetic PDFs; positions use top-left points and text uses a baseline.

Only Latin fonts are supplied: the repository does not bundle a CJK font.
Crop boxes use native PDF coordinates. Rotation is applied through page /Rotate,
so it does not change the content stream or the media box.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

import pikepdf
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas


@dataclass
class FixturePage:
    width: float = 595
    height: float = 842
    rotation: int = 0
    crop_box: tuple[float, float, float, float] | None = None
    _operations: list = field(default_factory=list, repr=False)

    def text(self, position, text: str, *, fontname="Helvetica", fontsize=11):
        font = {"helv": "Helvetica"}.get(fontname, fontname)
        self._operations.append(("text", (position, text, font, fontsize)))

    def image(self, box, *, filename=None, stream=None):
        self._operations.append(("image", (box, stream if stream is not None else filename)))

    def rectangle(self, box, *, color=(0, 0, 0), fill=None):
        self._operations.append(("rectangle", (box, color, fill)))

    def circle(self, center, radius, *, color=(0, 0, 0), fill=None):
        self._operations.append(("circle", (center, radius, color, fill)))

    def line(self, start, end):
        self._operations.append(("line", (start, end)))

    def _draw(self, canvas):
        for kind, args in self._operations:
            canvas.saveState()
            if kind == "text":
                (x, y), text, font, size = args
                if font == "STSong-Light":
                    try:
                        pdfmetrics.getFont(font)
                    except KeyError:
                        pdfmetrics.registerFont(UnicodeCIDFont(font))
                canvas.setFont(font, size)
                for index, line in enumerate(text.split("\n")):
                    canvas.drawString(x, self.height - y - index * size * 1.2, line)
            elif kind == "image":
                (x0, y0, x1, y1), source = args
                reader = ImageReader(BytesIO(source) if isinstance(source, bytes) else str(source))
                canvas.drawImage(reader, x0, self.height - y1, x1 - x0, y1 - y0)
            elif kind in {"rectangle", "circle"}:
                *geometry, color, fill = args
                canvas.setStrokeColorRGB(*(color or (0, 0, 0)))
                if fill is not None:
                    canvas.setFillColorRGB(*fill)
                if kind == "rectangle":
                    x0, y0, x1, y1 = geometry[0]
                    canvas.rect(
                        x0,
                        self.height - y1,
                        x1 - x0,
                        y1 - y0,
                        stroke=int(color is not None),
                        fill=int(fill is not None),
                    )
                else:
                    (x, y), radius = geometry
                    canvas.circle(
                        x,
                        self.height - y,
                        radius,
                        stroke=int(color is not None),
                        fill=int(fill is not None),
                    )
            else:
                (x0, y0), (x1, y1) = args
                canvas.line(x0, self.height - y0, x1, self.height - y1)
            canvas.restoreState()


class PDFBuilder:
    def __init__(self):
        self.pages: list[FixturePage] = []
        self.outline: list[tuple[int, str, int]] = []
        self.labels: list[dict] = []
        self.metadata: dict[str, str] = {}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def __len__(self):
        return len(self.pages)

    def add_page(self, *, width=595, height=842, rotation=0, crop_box=None) -> FixturePage:
        page = FixturePage(width, height, rotation, crop_box)
        self.pages.append(page)
        return page

    def to_bytes(self, *, owner_password="", user_password="") -> bytes:
        buffer = BytesIO()
        canvas = Canvas(buffer, invariant=1)
        for page in self.pages:
            canvas.setPageSize((page.width, page.height))
            page._draw(canvas)
            canvas.showPage()
        canvas.save()
        output = BytesIO()
        with pikepdf.Pdf.open(BytesIO(buffer.getvalue())) as pdf:
            for source, target in zip(self.pages, pdf.pages, strict=True):
                target.Rotate = source.rotation
                if source.crop_box is not None:
                    target.CropBox = pikepdf.Array(source.crop_box)
            for key, value in self.metadata.items():
                pdf.docinfo["/" + key.capitalize()] = value
            if self.labels:
                nums = []
                for label in self.labels:
                    rule = pikepdf.Dictionary()
                    if label.get("style"):
                        rule.S = pikepdf.Name("/" + label["style"])
                    if label.get("prefix"):
                        rule.P = label["prefix"]
                    rule.St = label.get("firstpagenum", 1)
                    nums.extend([label["startpage"], rule])
                pdf.Root.PageLabels = pikepdf.Dictionary(Nums=pikepdf.Array(nums))
            with pdf.open_outline() as outline:
                parents = {0: outline.root}
                for level, title, page in self.outline:
                    item = pikepdf.OutlineItem(title, page - 1)
                    parents[level - 1].append(item)
                    parents[level] = item.children
            options = {}
            if owner_password or user_password:
                options["encryption"] = pikepdf.Encryption(
                    owner=owner_password, user=user_password, R=6
                )
            pdf.save(output, **options)
        return output.getvalue()

    def write(self, path: str | Path, **options) -> None:
        Path(path).write_bytes(self.to_bytes(**options))


def rotate_pdf(path: Path, page_index: int, rotation: int) -> None:
    with pikepdf.Pdf.open(BytesIO(path.read_bytes())) as pdf:
        pdf.pages[page_index].Rotate = rotation
        output = BytesIO()
        pdf.save(output)
    path.write_bytes(output.getvalue())


def overlay_text(path: Path, page_index: int, position, text: str) -> None:
    with pikepdf.Pdf.open(BytesIO(path.read_bytes())) as pdf:
        box = pdf.pages[page_index].MediaBox
        builder = PDFBuilder()
        builder.add_page(width=float(box[2] - box[0]), height=float(box[3] - box[1])).text(
            position, text
        )
        with pikepdf.Pdf.open(BytesIO(builder.to_bytes())) as overlay:
            pdf.pages[page_index].add_overlay(overlay.pages[0])
        output = BytesIO()
        pdf.save(output)
    path.write_bytes(output.getvalue())
