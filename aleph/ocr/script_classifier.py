"""Lightweight offline visual script classifier (pure Pillow, zero numpy)."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from PIL import Image, ImageOps


@dataclass(frozen=True)
class ScriptClassification:
    label: str
    confidence: float
    features: tuple[float, ...]
    distances: dict[str, float]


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


def _quantile(sorted_vals: list[int], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _run_lengths_from_lines(lines: list[bytes]) -> list[int]:
    values: list[int] = []
    for line in lines:
        if 1 not in line:
            continue
        run = 0
        for px in line:
            if px:
                run += 1
            elif run:
                values.append(run)
                run = 0
        if run:
            values.append(run)
    return values or [0]


def visual_features(image: Image.Image) -> tuple[float, ...]:
    gray = ImageOps.autocontrast(ImageOps.grayscale(image), cutoff=0.3)
    gray.thumbnail((640, 400))
    w, h = gray.size
    if w < 2 or h < 2:
        return (0.0,) * 9
    threshold = min(190, int(_hist_percentile(gray.histogram(), 70) * 0.82))
    ink_img = gray.point(lambda p: 1 if p < threshold else 0)
    raw = ink_img.tobytes()
    total_ink = raw.count(1)
    if total_ink < 20:
        return (0.0,) * 9

    rows = [raw[y * w : (y + 1) * w] for y in range(h)]
    row_has = [y for y, r in enumerate(rows) if 1 in r]
    y0, y1 = row_has[0], row_has[-1] + 1
    cropped_rows = rows[y0:y1]

    # Tight horizontal bounds
    x0 = min(r.find(1) for r in cropped_rows if 1 in r)
    x1 = max(r.rfind(1) for r in cropped_rows if 1 in r) + 1
    cropped_rows = [r[x0:x1] for r in cropped_rows]
    cw, ch = x1 - x0, y1 - y0
    if cw < 2 or ch < 2:
        return (0.0,) * 9

    # Vertical lines via Pillow C transpose on the cropped binary image
    cropped_bin = ink_img.crop((x0, y0, x1, y1))
    t_raw = cropped_bin.transpose(Image.Transpose.TRANSPOSE).tobytes()
    cropped_cols = [t_raw[x * ch : (x + 1) * ch] for x in range(cw)]

    count = max(1, total_ink)
    # Adjacent horizontal / vertical ink pairs
    horiz_pairs = sum(sum(a & b for a, b in zip(r, r[1:])) for r in cropped_rows)
    vert_pairs = sum(sum(a & b for a, b in zip(c, c[1:])) for c in cropped_cols)
    horizontal = horiz_pairs / count
    vertical = vert_pairs / count

    h_runs = sorted(_run_lengths_from_lines(cropped_rows))
    v_runs = sorted(_run_lengths_from_lines(cropped_cols))

    # Approximate gx / gy gradients on grayscale thumbnail
    g_raw = gray.tobytes()
    gx_sum = 0
    for y in range(h):
        row_g = g_raw[y * w : (y + 1) * w]
        gx_sum += sum(abs(b - a) for a, b in zip(row_g, row_g[1:]))
    gy_sum = 0
    for y in range(h - 1):
        r1 = g_raw[y * w : (y + 1) * w]
        r2 = g_raw[(y + 1) * w : (y + 2) * w]
        gy_sum += sum(abs(b - a) for a, b in zip(r1, r2))
    gx = gx_sum / max(1, h * (w - 1))
    gy = gy_sum / max(1, (h - 1) * w)

    return (
        total_ink / float(cw * ch),
        horizontal,
        vertical,
        horizontal / max(vertical, 1e-6),
        _quantile(h_runs, 0.5),
        _quantile(h_runs, 0.8),
        _quantile(v_runs, 0.5),
        _quantile(v_runs, 0.8),
        gx / max(gy, 1e-6),
    )


def _distance(left: tuple[float, ...], right: tuple[float, ...]) -> float:
    return sum(abs(a - b) / max(abs(a), abs(b), 0.05) for a, b in zip(left, right)) / len(left)


@lru_cache(maxsize=1)
def _references() -> dict[str, tuple[float, ...]]:
    try:
        from core import ASSETS
    except ImportError:
        from aleph.core import ASSETS
    with Image.open(ASSETS / 'demo-square.png') as square:
        square_features = visual_features(square.convert('RGB'))
    with Image.open(ASSETS / 'demo-rashi.png') as rashi:
        rashi_features = visual_features(rashi.convert('RGB'))
    return {'square': square_features, 'rashi': rashi_features}


def classify_script(image: Image.Image) -> ScriptClassification:
    features = visual_features(image)
    references = _references()
    distances = {name: _distance(features, reference) for name, reference in references.items()}
    best, other = sorted(distances, key=distances.get)
    margin = (distances[other] - distances[best]) / max(distances[other], 0.001)
    label = best if margin >= 0.18 and distances[best] <= 0.12 else 'uncertain'
    if image.width >= 600:
        labels = []
        for index in range(3):
            part = image.crop((image.width * index // 3, 0, image.width * (index + 1) // 3, image.height))
            local = visual_features(part)
            values = {name: _distance(local, reference) for name, reference in references.items()}
            nearest, second = sorted(values, key=values.get)
            local_margin = (values[second] - values[nearest]) / max(values[second], 0.001)
            if local_margin >= 0.25 and values[nearest] <= 0.12:
                labels.append(nearest)
        if {'square', 'rashi'} <= set(labels):
            label = 'mixed'
    return ScriptClassification(label, max(0.0, min(1.0, margin)), features, distances)
