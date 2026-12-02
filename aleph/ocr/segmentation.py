"""Conservative whitespace layout analysis in pure Pillow + Python (zero numpy).

Coordinates refer to the input image. Ambiguous elements are preserved.
No fixed centre split, no unconditional top/bottom cropping.
"""
from __future__ import annotations

from dataclasses import dataclass
from PIL import Image, ImageOps


@dataclass(frozen=True)
class Region:
    box: tuple[int, int, int, int]
    order: int
    kind: str = 'body'


@dataclass(frozen=True)
class SegmentationQuality:
    score: float
    issues: tuple[str, ...]
    number_of_columns: int


def _median(values: list[int | float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    mid = len(s) // 2
    return float(s[mid]) if len(s) % 2 else (s[mid - 1] + s[mid]) / 2.0


def _hist_percentile(hist: list[int], pct: float) -> float:
    total = sum(hist)
    if not total:
        return 255.0
    target = total * (pct / 100.0)
    acc = 0
    for level, count in enumerate(hist):
        acc += count
        if acc >= target:
            return float(level)
    return 255.0


def assess_segmentation(image, regions):
    issues, penalty = [], 0.0
    if not regions:
        return SegmentationQuality(0, ('no_text_blocks',), 0)
    area = max(1, image.width * image.height)
    body = [region for region in regions if region.kind not in {'header_candidate', 'footer_candidate', 'notes'}]
    for region in body:
        x0, y0, x1, y1 = region.box
        ratio = (x1 - x0) * (y1 - y0) / area
        if x1 - x0 < image.width * 0.08:
            issues.append('very_narrow_block')
            penalty += 0.12
        if y1 - y0 > image.height * 0.78 and ratio > 0.35:
            issues.append('very_tall_block')
            penalty += 0.16
    for index, left in enumerate(regions):
        for right in regions[index + 1 :]:
            x0, y0 = max(left.box[0], right.box[0]), max(left.box[1], right.box[1])
            x1, y1 = min(left.box[2], right.box[2]), min(left.box[3], right.box[3])
            if x1 > x0 and y1 > y0:
                overlap = (x1 - x0) * (y1 - y0) / max(
                    1,
                    min(
                        (left.box[2] - left.box[0]) * (left.box[3] - left.box[1]),
                        (right.box[2] - right.box[0]) * (right.box[3] - right.box[1]),
                    ),
                )
                if overlap > 0.12:
                    issues.append('overlapping_blocks')
                    penalty += 0.18
    centers = sorted((region.box[0] + region.box[2]) / 2 for region in body)
    columns = 0
    last = None
    for center in centers:
        if last is None or center - last > image.width * 0.18:
            columns += 1
            last = center
    if len(body) == 1 and image.height > image.width * 1.15 and body[0].box[2] - body[0].box[0] > image.width * 0.7:
        issues.append('possible_unsplit_page')
        penalty += 0.22
    return SegmentationQuality(max(0.0, 1.0 - penalty), tuple(dict.fromkeys(issues)), columns)


def runs(mask) -> list[tuple[int, int]]:
    result: list[tuple[int, int]] = []
    start = None
    for i, val in enumerate(mask):
        if val:
            if start is None:
                start = i
        elif start is not None:
            result.append((start, i))
            start = None
    if start is not None:
        result.append((start, len(mask)))
    return result


def segment(image: Image.Image, layout: str = 'auto') -> list[Region]:
    if layout == 'line':
        return [Region((0, 0, *image.size), 0)]
    gray = ImageOps.autocontrast(ImageOps.grayscale(image))
    gray.thumbnail((1200, 1600))
    w, h = gray.size
    if w == 0 or h == 0:
        return []
    threshold = min(185, int(_hist_percentile(gray.histogram(), 80) * 0.8))
    ink_img = gray.point(lambda p: 1 if p < threshold else 0)
    raw = ink_img.tobytes()
    if 1 not in raw:
        return []
    t_raw = ink_img.transpose(Image.Transpose.TRANSPOSE).tobytes()
    rows_b = [raw[y * w : (y + 1) * w] for y in range(h)]
    cols_b = [t_raw[x * h : (x + 1) * h] for x in range(w)]

    occupied = runs([rows_b[y].count(1) > max(1, w * 0.002) for y in range(h)])
    if not occupied:
        return []
    line_height = max(3.0, _median([b - a for a, b in occupied]))
    found: list[tuple[int, int, int, int]] = []

    def visit(x0: int, y0: int, x1: int, y1: int, depth: int = 0):
        row_counts = [rows_b[y].count(1, x0, x1) for y in range(y0, y1)]
        nz_y = [i for i, c in enumerate(row_counts) if c]
        if not nz_y:
            return
        y0, y1 = y0 + nz_y[0], y0 + nz_y[-1] + 1
        col_counts = [cols_b[x].count(1, y0, y1) for x in range(x0, x1)]
        nz_x = [i for i, c in enumerate(col_counts) if c]
        if not nz_x:
            return
        x0, x1 = x0 + nz_x[0], x0 + nz_x[-1] + 1
        if depth >= 12:
            found.append((x0, y0, x1, y1))
            return
        width, height = x1 - x0, y1 - y0
        col_counts = col_counts[nz_x[0] : nz_x[-1] + 1]
        row_counts = [rows_b[y].count(1, x0, x1) for y in range(y0, y1)]

        # Spanning title/header bridging an otherwise persistent gutter
        if height > line_height * 8:
            for a, b in runs([c <= line_height * 1.5 for c in col_counts]):
                if b - a < max(line_height, width * 0.03) or a < width * 0.16 or b > width * 0.84:
                    continue
                bridges = [ry for ry in range(height) if 1 in rows_b[y0 + ry][x0 + a : x0 + b]]
                if not bridges:
                    continue
                if bridges[-1] < height * 0.18:
                    after = [ry for ry in range(bridges[-1] + 1, height) if row_counts[ry] == 0]
                    if after:
                        cut = after[0]
                        visit(x0, y0, x1, y0 + cut, depth + 1)
                        visit(x0, y0 + cut, x1, y1, depth + 1)
                        return
                elif bridges[0] > height * 0.82:
                    before = [ry for ry in range(0, bridges[0]) if row_counts[ry] == 0]
                    if before:
                        cut = before[-1]
                        visit(x0, y0, x1, y0 + cut, depth + 1)
                        visit(x0, y0 + cut, x1, y1, depth + 1)
                        return

        # Persistent vertical gutters between RTL columns
        gutters = []
        if height >= 2 * line_height:
            col_limit = max(0.0, height * 0.001)
            for a, b in runs([c <= col_limit for c in col_counts]):
                if b - a < max(line_height * 0.9, width * 0.025) or a < width * 0.16 or b > width * 0.84:
                    continue
                left_sum = sum(col_counts[:a])
                right_sum = sum(col_counts[b:])
                if left_sum <= 30 or right_sum <= 30:
                    continue
                rows_l = [1 in rows_b[y0 + ry][x0 : x0 + a] for ry in range(height)]
                rows_r = [1 in rows_b[y0 + ry][x0 + b : x1] for ry in range(height)]
                nl = sum(rows_l)
                nr = sum(rows_r)
                both = sum(1 for l_val, r_val in zip(rows_l, rows_r) if l_val and r_val)
                overlap = both / max(1, min(nl, nr))
                if overlap >= 0.55:
                    gutters.append((b - a, a, b))
        if gutters:
            _, a, b = max(gutters)
            visit(x0 + b, y0, x1, y1, depth + 1)
            visit(x0, y0, x0 + a, y1, depth + 1)
            return

        lines = runs([c > max(1.0, width * 0.002) for c in row_counts])
        gaps = [(lines[i][1], lines[i + 1][0]) for i in range(len(lines) - 1)]
        typical_gap = _median([b - a for a, b in gaps]) if gaps else 0.0
        threshold_gap = max(line_height * 0.35, typical_gap * 1.8)
        if len(lines) <= 8:
            threshold_gap = max(threshold_gap, line_height * 1.5)
        divisions = [(a, b) for a, b in gaps if b - a > threshold_gap]
        if divisions:
            last = 0
            for a, b in divisions:
                visit(x0, y0 + last, x1, y0 + a, depth + 1)
                last = b
            visit(x0, y0 + last, x1, y1, depth + 1)
        else:
            found.append((x0, y0, x1, y1))

    visit(0, 0, w, h)
    if len(found) == 1:
        return [Region((0, 0, *image.size), 0)]
    sx, sy = image.width / w, image.height / h
    regions = []
    for order, (x0, y0, x1, y1) in enumerate(found):
        local_rows = runs([1 in rows_b[y][x0:x1] for y in range(y0, y1)])
        size = _median([b - a for a, b in local_rows]) if local_rows else line_height
        kind = 'notes' if y0 > h * 0.65 and size < line_height * 0.8 else 'body'
        if (y1 < h * 0.14 or y0 > h * 0.88) and y1 - y0 < h * 0.10:
            kind = 'header_candidate' if y1 < h * 0.14 else 'footer_candidate'
        elif len(local_rows) == 1 and size > line_height * 1.3:
            kind = 'heading'
        pad = max(3, int(line_height * 0.20))
        box = (
            max(0, int((x0 - pad) * sx)),
            max(0, int((y0 - pad) * sy)),
            min(image.width, int((x1 + pad) * sx)),
            min(image.height, int((y1 + pad) * sy)),
        )
        regions.append(Region(box, order, kind))

    def reading_group(region):
        if region.kind == 'notes':
            return 1
        if region.kind == 'footer_candidate':
            return 2
        return 0

    regions.sort(key=lambda r: (reading_group(r), r.order))
    return [Region(r.box, i, r.kind) for i, r in enumerate(regions)]
