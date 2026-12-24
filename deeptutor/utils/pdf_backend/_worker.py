"""PDFium operations. Import and use the native library only inside the worker."""

from __future__ import annotations

from contextlib import closing
from io import BytesIO
import math
from pathlib import Path

Source = str | Path | bytes
Box = tuple[float, float, float, float]


class EncryptedPDFError(ValueError):
    pass


def execute(operation, src: Source, *args):
    if operation is copy_pages:
        return operation(src, *args)

    import pypdfium2 as pdfium

    try:
        with closing(pdfium.PdfDocument(src)) as document:
            if operation in (page_geometry, normalization_facts):
                from ._edit import inspection

                return operation(document, *args, inspection(src))
            return operation(document, *args)
    except pdfium.PdfiumError as exc:
        if exc.err_code == pdfium.raw.FPDF_ERR_PASSWORD:
            raise EncryptedPDFError("PDF is encrypted and cannot be read") from None
        raise ValueError(str(exc)) from None


def copy_pages(src: Source, ranges: list[tuple[int, int]], dest: str | Path) -> None:
    from ._edit import split_pages

    split_pages(src, ranges, dest)


def page_count(document) -> int:
    return len(document)


def metadata(document) -> dict[str, str]:
    return {key[0].lower() + key[1:]: value for key, value in document.get_metadata_dict().items()}


def page_labels(document) -> list[str]:
    labels = []
    for index in range(len(document)):
        try:
            labels.append(document.get_page_label(index) or "")
        except Exception:
            labels.append("")
    return labels


def outline(document) -> list[tuple[int, str, int]]:
    rows = []
    for bookmark in document.get_toc():
        destination = bookmark.get_dest()
        index = destination.get_index() if destination else None
        rows.append(
            (bookmark.level + 1, bookmark.get_title(), index + 1 if index is not None else -1)
        )
    return rows


def page_sizes(document) -> list[tuple[float, float]]:
    sizes = []
    for index in range(len(document)):
        with _page(document, index) as page:
            sizes.append(page.get_size())
    return sizes


def page_geometry(document, inspected) -> list[dict[str, object]]:
    """Return the visible page geometry in the PyMuPDF coordinate convention."""
    result = []
    for index in range(len(document)):
        with _page(document, index) as page:
            width, height = page.get_size()
            result.append(
                {
                    "rotation": page.get_rotation(),
                    "mediabox": inspected[1][index]["mediabox"],
                    "cropbox": inspected[1][index]["cropbox"],
                    "rect": (0.0, 0.0, width, height),
                }
            )
    return result


def page_layout_facts(document, text_mode: str | None = None, indices: list[int] | None = None):
    """Return labels, visual sizes and whether a page has image/drawing objects."""
    from pypdfium2.raw import FPDF_PAGEOBJ_IMAGE, FPDF_PAGEOBJ_PATH

    result = []
    labels = page_labels(document)
    for index in range(len(document)):
        with _page(document, index) as page:
            result.append(
                (
                    labels[index],
                    page.get_size(),
                    any(page.get_objects(filter=[FPDF_PAGEOBJ_IMAGE, FPDF_PAGEOBJ_PATH])),
                )
            )
    if text_mode == "texts":
        selected = range(len(document)) if indices is None else indices
        blocks = page_text_blocks(document, list(selected))
        return result, ["\n".join(block[4] for block in page) for page in blocks]
    if text_mode == "blocks":
        return result, page_text_blocks(document, None)
    return result


def normalization_facts(document, inspected) -> list[dict]:
    """Batch visible image placement, geometry and exclusions for tiny scans."""
    from pypdfium2.raw import FPDF_PAGEOBJ_IMAGE, FPDF_PAGEOBJ_PATH

    encrypted, details = inspected
    if encrypted:
        return []
    geometry = page_geometry(document, inspected)
    for index, info in enumerate(geometry):
        info.update(details[index])
        info["text"] = page_text(document, index)
        with _page(document, index) as page:
            info["drawings"] = any(page.get_objects(filter=[FPDF_PAGEOBJ_PATH]))
            images = []
            for image in page.get_objects(filter=[FPDF_PAGEOBJ_IMAGE]):
                bounds = _object_bounds(image)
                images.append((bounds, image.get_px_size()))
            info["images"] = images
    return geometry


def _object_bounds(obj) -> Box:
    x0, y0, x1, y1 = obj.get_bounds()
    corners = [(x0, y0), (x1, y0), (x0, y1), (x1, y1)]
    container = obj.container
    while container is not None:
        matrix = container.get_matrix()
        corners = [matrix.on_point(*point) for point in corners]
        container = container.container
    xs, ys = zip(*corners, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def _union(boxes) -> Box:
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def _visual_box(page, box: Box) -> Box:
    left, bottom, right, top = page.get_bbox()
    rotation = page.get_rotation()

    def point(x, y):
        if rotation == 90:
            return y - bottom, x - left
        if rotation == 180:
            return right - x, y - bottom
        if rotation == 270:
            return top - y, right - x
        return x - left, top - y

    corners = [point(x, y) for x in (box[0], box[2]) for y in (box[1], box[3])]
    xs, ys = zip(*corners, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def page_text_blocks(document, indices: list[int] | None, tolerant: bool = False):
    blocks = []
    for index in range(len(document)) if indices is None else indices:
        try:
            blocks.extend(_page_text_blocks(document, [index]))
        except Exception:
            if not tolerant:
                raise
            blocks.append([])
    return blocks


TEXT_BLOCKS_ALGORITHM = "pdfium-lines-v2"


def _page_text_blocks(document, indices: list[int] | None):
    """Keep PDFium text order and join adjacent, horizontally overlapping lines.

    Only real, non-space characters contribute loose boxes. Adjacency is tested
    in visible-page coordinates, including crop offsets and page rotation.
    """
    from pypdfium2.raw import FPDFText_GetCharIndexFromTextIndex, FPDFText_IsGenerated

    pages = []
    for index in range(len(document)) if indices is None else indices:
        with _page(document, index) as page, closing(page.get_textpage()) as textpage:
            paragraphs = []
            previous = None
            text_index = 0
            crop_left, crop_bottom, crop_right, crop_top = page.get_bbox()
            for line in textpage.get_text_range().split("\r\n"):
                boxes = []
                for value in line:
                    char_index = FPDFText_GetCharIndexFromTextIndex(textpage, text_index)
                    # PDFium text indices count UTF-16 code units, including
                    # generated characters; they need not equal char indices.
                    text_index += len(value.encode("utf-16-le")) // 2
                    if (
                        char_index >= 0
                        and not value.isspace()
                        and not FPDFText_IsGenerated(textpage, char_index)
                    ):
                        left, bottom, right, top = textpage.get_charbox(char_index, loose=True)
                        # Text outside the crop box is not on the visible page (PyMuPDF clips it too).
                        if (
                            right > crop_left
                            and left < crop_right
                            and top > crop_bottom
                            and bottom < crop_top
                        ):
                            boxes.append((left, bottom, right, top))
                text_index += 2  # The generated CRLF also occupies text indices.
                # PDFium marks a line-end hyphen it joined across lines with U+FFFE; keep the hyphen.
                value = line.replace("\ufffe", "-").strip()
                if not value or not boxes:
                    continue
                box = _visual_box(page, _union(boxes))
                if (
                    previous is not None
                    and box[1] > previous[1]
                    and box[1] - previous[3]
                    < 1.2 * ((previous[3] - previous[1] + box[3] - box[1]) / 2)
                    and max(previous[0], box[0]) < min(previous[2], box[2])
                ):
                    old = paragraphs[-1]
                    paragraphs[-1] = (*_union([old[:4], box]), old[4] + "\n" + value)
                else:
                    paragraphs.append((*box, value))
                previous = box
            pages.append(paragraphs)
    return pages


def page_text_lines(document, index: int) -> list[dict[str, object]]:
    import ctypes

    from pypdfium2.raw import (
        FS_MATRIX,
        FPDFText_GetCharIndexFromTextIndex,
        FPDFText_GetFontSize,
        FPDFText_GetMatrix,
        FPDFText_IsGenerated,
    )

    def effective_size(textpage, char_index: int) -> float:
        # FPDFText_GetFontSize is the raw Tf operand; the drawn size also carries the text and
        # graphics matrices (e.g. "1 Tf" with "20 0 0 20 x y Tm"), as PyMuPDF's span size does.
        size = float(FPDFText_GetFontSize(textpage, char_index))
        matrix = FS_MATRIX()
        if FPDFText_GetMatrix(textpage, char_index, ctypes.byref(matrix)):
            scale = abs(matrix.a * matrix.d - matrix.b * matrix.c) ** 0.5
            if scale > 0:
                size *= scale
        return round(size, 2)

    result = []
    with _page(document, index) as page, closing(page.get_textpage()) as textpage:
        text_index = 0
        crop_left, crop_bottom, crop_right, crop_top = page.get_bbox()
        for line in textpage.get_text_range().split("\r\n"):
            spans = []
            boxes = []
            for char in line:
                char_index = FPDFText_GetCharIndexFromTextIndex(textpage, text_index)
                text_index += len(char.encode("utf-16-le")) // 2
                if char_index < 0:
                    continue
                if FPDFText_IsGenerated(textpage, char_index):
                    # PDFium synthesizes word breaks for glyphs positioned apart with no space
                    # character (common in TeX output); without them "Linear Algebra" reads
                    # as one token. Other generated characters (hyphens) are not content.
                    # The break is its own span, marked so callers can tell it from a space
                    # the PDF actually draws.
                    if char == " " and spans:
                        spans.append({"text": " ", "size": spans[-1]["size"], "generated": True})
                    continue
                box = textpage.get_charbox(char_index, loose=True)
                left, bottom, right, top = box
                if (
                    right <= crop_left
                    or left >= crop_right
                    or top <= crop_bottom
                    or bottom >= crop_top
                ):
                    continue
                size = effective_size(textpage, char_index)
                if spans and spans[-1]["size"] == size and not spans[-1].get("generated"):
                    spans[-1]["text"] += char
                else:
                    spans.append({"text": char, "size": size})
                if not char.isspace():
                    boxes.append(box)
            text_index += 2
            if not boxes:
                continue
            visible_text = "".join(span["text"] for span in spans).replace("\ufffe", "-").strip()
            if not visible_text:
                continue
            result.append(
                {
                    "text": visible_text,
                    "bbox": _visual_box(page, _union(boxes)),
                    "spans": spans,
                }
            )
    return result


def page_info(document, index: int) -> tuple[int, tuple[float, float] | None]:
    count = len(document)
    if not 0 <= index < count:
        return count, None
    with _page(document, index) as page:
        return count, page.get_size()


def page_image_coverage(document, index: int) -> float:
    from pypdfium2.raw import FPDF_PAGEOBJ_IMAGE

    with _page(document, index) as page:
        left, bottom, right, top = page.get_bbox()
        area = (right - left) * (top - bottom)
        if area <= 0:
            return 0.0
        best = 0.0
        for image in page.get_objects(filter=[FPDF_PAGEOBJ_IMAGE]):
            x0, y0, x1, y1 = image.get_bounds()
            corners = [(x0, y0), (x1, y0), (x0, y1), (x1, y1)]
            container = image.container
            while container is not None:
                matrix = container.get_matrix()
                corners = [matrix.on_point(*point) for point in corners]
                container = container.container
            horizontal, vertical = zip(*corners, strict=True)
            x0, x1 = min(horizontal), max(horizontal)
            y0, y1 = min(vertical), max(vertical)
            width = max(0.0, min(x1, right) - max(x0, left))
            height = max(0.0, min(y1, top) - max(y0, bottom))
            best = max(best, width * height / area)
        return best


def _page(document, index: int):
    if not 0 <= index < len(document):
        raise IndexError(f"PDF page index {index} out of range")
    return closing(document.get_page(index))


def page_text(document, index: int, clip: Box | None = None) -> str:
    with _page(document, index) as page, closing(page.get_textpage()) as text:
        bounds = {}
        if clip is not None:
            # Rendering uses rotated, top-left visual points; PDFium text bounds
            # use the unrotated PDF canvas, including the crop-box offset.
            # At 180/270 degrees this follows the rendered frame, unlike PyMuPDF.
            width, height, clip = _visual_crop(page, clip)
            left, bottom, right, top = page.get_bbox()
            rotation = page.get_rotation()
            crop_width, crop_height = right - left, top - bottom

            def point(x, y):
                x, y = x / width, y / height
                if rotation == 90:
                    return left + y * crop_width, top - x * crop_height
                if rotation == 180:
                    return right - x * crop_width, bottom + y * crop_height
                if rotation == 270:
                    return right - y * crop_width, bottom + x * crop_height
                return left + x * crop_width, top - y * crop_height

            x0, y0, x1, y1 = clip
            corners = [point(x, y) for x in (x0, x1) for y in (y0, y1)]
            xs, ys = zip(*corners, strict=True)
            bounds = dict(left=min(xs), bottom=min(ys), right=max(xs), top=max(ys))
        return text.get_text_bounded(**bounds).replace("\r\n", "\n").replace("\r", "\n")


def page_text_context(document, index: int, clip: Box | None) -> tuple[str, str]:
    context = page_text(document, index)
    return context, page_text(document, index, clip) if clip is not None else context


def page_texts(document, indices: list[int] | None) -> list[str]:
    return [
        page_text(document, index)
        for index in (range(len(document)) if indices is None else indices)
    ]


def tolerant_page_texts(document, indices: list[int]) -> list[str]:
    """Read selected pages while isolating failures to their individual pages."""
    texts = []
    for index in indices:
        try:
            texts.append(page_text(document, index))
        except Exception:
            texts.append("")
    return texts


def pdf_facts(
    document, sample_pages: list[int]
) -> tuple[int, list[tuple[str | None, float | None]]]:
    """Read count, sampled text and image coverage from one open document."""
    count = page_count(document)
    samples = []
    for index in sample_pages:
        try:
            text = page_text(document, index)
        except Exception:
            samples.append((None, None))
            continue
        if text.strip():
            samples.append((text, None))
            continue
        try:
            coverage = page_image_coverage(document, index)
        except Exception:
            coverage = 0.0
        samples.append((text, coverage))
    return count, samples


def drawing_count(document, index: int) -> int:
    from pypdfium2.raw import FPDF_PAGEOBJ_PATH

    with _page(document, index) as page:
        return sum(1 for _ in page.get_objects(filter=[FPDF_PAGEOBJ_PATH]))


def _crop(width: float, height: float, scale: float, clip: Box) -> Box:
    """Convert a top-left point rectangle into outward-rounded L/B/R/T margins."""
    left, top, right, bottom = clip
    left, top = max(0, left), max(0, top)
    right, bottom = min(width, right), min(height, bottom)
    if left >= right or top >= bottom:
        raise ValueError("Empty PDF clip")
    pixels = (
        math.floor(left * scale),
        math.ceil(height * scale) - math.ceil(bottom * scale),
        math.ceil(width * scale) - math.ceil(right * scale),
        math.floor(top * scale),
    )
    # PDFium ceils these margins again; absorb float error below one pixel.
    return tuple(max(0, margin - 1e-3) / scale for margin in pixels)


def _visual_crop(page, clip: Box | None) -> tuple[float, float, Box]:
    """Return renderer dimensions and a clamped clip in visual page points."""
    # PDFium's page width/height and renderer are already cropped to the
    # visible page. The bbox is still used by text extraction because its
    # native coordinates retain the crop-box offset.
    visual_width, visual_height = page.get_size()
    if clip is None:
        visual_clip = (0, 0, visual_width, visual_height)
    else:
        x0, y0, x1, y1 = clip
        tolerance = 1e-3
        if not (
            -tolerance <= x0 < x1 <= visual_width + tolerance
            and -tolerance <= y0 < y1 <= visual_height + tolerance
        ):
            raise ValueError("PDF clip is outside the visible page")
        visual_clip = (max(0, x0), max(0, y0), min(visual_width, x1), min(visual_height, y1))
        if visual_clip[0] >= visual_clip[2] or visual_clip[1] >= visual_clip[3]:
            raise ValueError("Empty PDF clip")
    return visual_width, visual_height, visual_clip


def render_page(
    document, index: int, dpi: float | None, scale: float | None, clip: Box | None
) -> bytes:
    if dpi is not None and scale is not None:
        raise ValueError("Specify either dpi or scale")
    if scale is None:
        scale = 1.0 if dpi is None else dpi / 72
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError("PDF render scale must be finite and positive")
    with _page(document, index) as page:
        visual_width, visual_height, visual_clip = _visual_crop(page, clip)
        crop = _crop(visual_width, visual_height, scale, visual_clip)
        with (
            closing(page.render(scale=scale, crop=crop)) as bitmap,
            closing(bitmap.to_pil()) as image,
        ):
            output = BytesIO()
            image.save(output, format="PNG", dpi=(scale * 72, scale * 72))
            return output.getvalue()


def render_regions(document, regions: list[tuple[int, Box, float]]) -> list[bytes]:
    return [render_page(document, page, None, scale, clip) for page, clip, scale in regions]
