"""Faithful offline OCR (v0.5): smart Square/Rashi arbitration, adaptive prep, and parallel RTL blocks.

Zero numpy dependency: uses pure Pillow C histograms and fast byte scans.
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
import os
import re
import threading
import time
from typing import Any

from PIL import Image, ImageOps
from PySide6.QtCore import QThread, Signal

_cache: OrderedDict[str, Any] = OrderedDict()
_lock = threading.Lock()
CACHE_LIMIT = 16
_last_auto_script = 'square'
RASHI_MODEL = 'DictaRashi'
SUPPORTED_LANGS = {'heb', 'DictaRashi', 'heb_rashi', 'eng', 'fra'}

_FINAL_LETTERS = set('ךםןףץ')
_HEB_LETTER_RE = re.compile(r'[\u05d0-\u05ea]')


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


def _has_ink(image: Image.Image) -> bool:
    gray = ImageOps.grayscale(image)
    gray.thumbnail((320, 320))
    hist = gray.histogram()
    p80 = _hist_percentile(hist, 80)
    limit = min(195, int(p80 * 0.85))
    return sum(hist[:limit]) >= 20


def _needs_local_binarization(image: Image.Image) -> bool:
    """Detect yellowed, uneven, or noisy scan backgrounds where local normalization helps."""
    gray = ImageOps.grayscale(image)
    gray.thumbnail((320, 320))
    hist = gray.histogram()
    bg = _hist_percentile(hist, 85)
    low = _hist_percentile(hist, 10)
    return bg < 238 or (bg - low) < 120


def hebrew_plausibility_score(candidate) -> float:
    """Score an OCR Candidate using engine confidence and structural Hebrew integrity.

    No dictionary or word replacement is used: only character-class validity,
    final-letter position rules (מנצפ״ך), and noise penalties.
    """
    text = (candidate.text or '').strip()
    if not text:
        return -100.0
    non_space = [ch for ch in text if not ch.isspace()]
    if not non_space:
        return -100.0

    hebrew_chars = sum(1 for ch in non_space if '\u0590' <= ch <= '\u05ff')
    valid_punct = sum(1 for ch in non_space if ch in '.,:;!?()[]{}"\'״׳-–—/\n')
    digits = sum(1 for ch in non_space if ch.isdigit())
    weird = sum(
        1
        for ch in non_space
        if not (ch.isalnum() or '\u0590' <= ch <= '\u05ff' or ch in '.,:;!?()[]{}"\'״׳-–—/')
    )

    tokens = text.split()
    mid_final_errors = 0
    mixed_digit_tokens = 0
    hebrew_words = 0
    for token in tokens:
        letters = ''.join(_HEB_LETTER_RE.findall(token))
        if len(letters) >= 2:
            hebrew_words += 1
            if any(ch in _FINAL_LETTERS for ch in letters[:-1]):
                mid_final_errors += 1
        if letters and any(ch.isdigit() for ch in token):
            mixed_digit_tokens += 1

    plausible_ratio = (hebrew_chars + valid_punct) / len(non_space)
    weird_ratio = weird / len(non_space)
    digit_noise = (mixed_digit_tokens / max(1, len(tokens))) + (
        0.5 * (digits / len(non_space)) if hebrew_words >= 3 else 0.0
    )
    final_penalty = mid_final_errors / max(1, hebrew_words)

    return (
        float(candidate.confidence)
        + 12.0 * plausible_ratio
        - 35.0 * weird_ratio
        - 30.0 * digit_noise
        - 25.0 * final_penalty
    )


def _sample_band(image: Image.Image, max_height: int = 340) -> Image.Image:
    """Extract a representative ink-dense horizontal band for fast script probing."""
    if image.height <= max_height:
        return image
    thumb = ImageOps.grayscale(image)
    thumb.thumbnail((320, 640))
    tw, th = thumb.size
    if tw == 0 or th == 0:
        return image
    limit = min(195, int(_hist_percentile(thumb.histogram(), 80) * 0.85))
    raw = thumb.point(lambda p: 1 if p < limit else 0).tobytes()
    row_density = [raw.count(1, y * tw, (y + 1) * tw) / float(tw) for y in range(th)]
    scale_y = image.height / float(th)
    win = max(1, int(round(max_height / scale_y)))
    if win >= th:
        return image
    # Sliding window sum
    prefix = [0.0]
    acc = 0.0
    for d in row_density:
        acc += d
        prefix.append(acc)
    window_scores = [prefix[i + win] - prefix[i] for i in range(th - win + 1)]
    margin = min(len(window_scores) // 6, max(0, len(window_scores) - 1))
    start_i = margin if len(window_scores) > 2 * margin + 1 else 0
    end_i = len(window_scores) - margin if len(window_scores) > 2 * margin + 1 else len(window_scores)
    best_idx = max(range(start_i, end_i), key=lambda i: window_scores[i])
    y0 = max(0, int(round(best_idx * scale_y)))
    y1 = min(image.height, y0 + max_height)
    return image.crop((0, y0, image.width, y1))


def resolved_script(options, image=None):
    """Explicit choice wins; 'auto' consults visual script classifier."""
    if options.script == 'rashi':
        return 'rashi'
    if options.script == 'square':
        return 'square'
    if image is not None:
        try:
            try:
                from .script_classifier import classify_script
            except ImportError:
                from aleph.ocr.script_classifier import classify_script
            label = classify_script(image.convert('RGB')).label
        except Exception:
            return 'square'
        if label == 'rashi':
            return 'rashi'
        if label == 'mixed':
            return 'mixed'
    return 'square'


def model_string(script, options):
    bases = {'rashi': [RASHI_MODEL], 'mixed': ['heb', RASHI_MODEL]}.get(script, ['heb'])
    langs = set(getattr(options, 'languages', ()) or ())
    if langs and not langs <= SUPPORTED_LANGS:
        raise ValueError('Select at least one supported OCR language.')
    latin = [code for code in ('eng', 'fra') if code in langs]
    return '+'.join(bases + latin)


def model_for(options, image=None):
    """Return the Tesseract `-l` model string for an image and options."""
    return model_string(resolved_script(options, image), options)


def cache_key(image, options):
    digest = hashlib.sha256(image.tobytes())
    digest.update(repr((image.mode, image.size)).encode())
    digest.update(json.dumps(asdict(options), sort_keys=True).encode())
    return digest.hexdigest()


def _can_arbitrate_hebrew(options) -> bool:
    if options.script != 'auto':
        return False
    langs = set(getattr(options, 'languages', ()) or ())
    return (not langs) or ('heb' in langs and bool(langs & {RASHI_MODEL, 'heb_rashi'}))


def _call_tesseract(run_tesseract, image, model, psm, cancel, label, dpi, omp_threads):
    """Invoke run_tesseract while remaining compatible with monkeypatched test doubles."""
    if omp_threads == 2:
        return run_tesseract(image, model, psm, cancel, label, preserve_text=True, dpi=dpi)
    try:
        return run_tesseract(
            image, model, psm, cancel, label, preserve_text=True, dpi=dpi, omp_threads=omp_threads
        )
    except TypeError:
        return run_tesseract(image, model, psm, cancel, label, preserve_text=True, dpi=dpi)


def _probe_best_script(image, options, cancel, run_tesseract, preprocess, omp_threads=2) -> str:
    """Decide between square ('heb') and Rashi ('heb_rashi') on an ink-dense sample."""
    band = _sample_band(image, max_height=340)
    prepared_band = preprocess(band, deskew=False)
    first_script = _last_auto_script if _last_auto_script in ('square', 'rashi') else 'square'
    second_script = 'rashi' if first_script == 'square' else 'square'

    first_model = model_string(first_script, options)
    cand_first = _call_tesseract(
        run_tesseract, prepared_band, first_model, 6, cancel, f'Probe {first_script}', options.dpi, omp_threads
    )
    cand_first.model = first_model
    if cand_first.confidence >= 88 and hebrew_plausibility_score(cand_first) >= 96:
        return first_script

    second_model = model_string(second_script, options)
    cand_second = _call_tesseract(
        run_tesseract, prepared_band, second_model, 6, cancel, f'Probe {second_script}', options.dpi, omp_threads
    )
    cand_second.model = second_model
    return (
        second_script
        if hebrew_plausibility_score(cand_second) > hebrew_plausibility_score(cand_first) + 2.0
        else first_script
    )


def recognize_faithful(image, options, cancel, *, use_cache=True, diagnostics=None, omp_threads: int = 2):
    global _last_auto_script
    try:
        from core import Cancelled, preprocess, run_tesseract
    except ImportError:
        from aleph.core import Cancelled, preprocess, run_tesseract

    if cancel.is_set():
        raise Cancelled()

    key = cache_key(image, options)
    if use_cache:
        with _lock:
            if key in _cache:
                _cache.move_to_end(key)
                if diagnostics is not None:
                    diagnostics['cache_hit'] = True
                return deepcopy(_cache[key])

    deskew = bool(getattr(options, 'deskew', False))
    prepared = preprocess(image, deskew=deskew)
    ink_present = _has_ink(image)

    visual_label = 'square'
    if options.script in ('square', 'rashi'):
        script = options.script
    else:
        try:
            try:
                from .script_classifier import classify_script
            except ImportError:
                from aleph.ocr.script_classifier import classify_script
            visual_label = classify_script(image.convert('RGB')).label
        except Exception:
            visual_label = 'uncertain'
        if visual_label in ('square', 'rashi', 'mixed'):
            script = visual_label
        elif ink_present and _can_arbitrate_hebrew(options) and image.height > 650:
            script = _probe_best_script(image, options, cancel, run_tesseract, preprocess, omp_threads)
        elif ink_present and _can_arbitrate_hebrew(options):
            # Reuse the last winning script on consecutive captures of the same book (2x faster).
            script = _last_auto_script if _last_auto_script in ('square', 'rashi') else 'square'
        else:
            script = 'square'

    model = model_string(script, options)
    result = _call_tesseract(
        run_tesseract, prepared, model, 6, cancel, 'OCR brut', options.dpi, omp_threads
    )
    result.model = model

    # In auto mode, verify the alternative Hebrew script if confidence is not decisively high.
    needs_alt_check = (
        (script == 'rashi' and result.confidence < 89)
        or (script == 'square' and (result.confidence < 84 or (visual_label == 'uncertain' and result.confidence < 88)))
    )
    if (
        ink_present
        and _can_arbitrate_hebrew(options)
        and script in ('square', 'rashi')
        and needs_alt_check
    ):
        alt_script = 'rashi' if script == 'square' else 'square'
        alt_model = model_string(alt_script, options)
        alt = _call_tesseract(
            run_tesseract, prepared, alt_model, 6, cancel, 'OCR brut', options.dpi, omp_threads
        )
        alt.model = alt_model
        if hebrew_plausibility_score(alt) > hebrew_plausibility_score(result) + 2.0:
            result = alt
            script = alt_script
            model = alt_model

    if options.script == 'auto' and ink_present and script in ('square', 'rashi') and result.confidence >= 84:
        _last_auto_script = script

    # Quality enhancement retry on difficult / low-contrast / slightly blurred scans.
    if ink_present and getattr(options, 'enhanced', False) and result.confidence < 91:
        use_binary = _needs_local_binarization(image)
        retry_prepared = preprocess(image, deskew=deskew, binary=use_binary, sharpen=not use_binary)
        retry_cand = _call_tesseract(
            run_tesseract,
            retry_prepared,
            model,
            6,
            cancel,
            'OCR local contrast' if use_binary else 'OCR sharp',
            options.dpi,
            omp_threads,
        )
        retry_cand.model = model
        if hebrew_plausibility_score(retry_cand) > hebrew_plausibility_score(result) + 2.0:
            result = retry_cand

    if diagnostics is not None:
        diagnostics['script'] = script
        diagnostics['model'] = result.model
        diagnostics['backend'] = 'tesseract'

    if cancel.is_set():
        raise Cancelled()

    if use_cache:
        with _lock:
            _cache[key] = deepcopy(result)
            _cache.move_to_end(key)
            while len(_cache) > CACHE_LIMIT:
                _cache.popitem(last=False)

    if diagnostics is not None:
        diagnostics['cache_hit'] = False
    return result


def recognize_regions_parallel(image, regions, options, cancel, *, max_workers: int | None = None, diagnostics=None):
    """Run faithful OCR in parallel across user-approved RTL regions and reassemble."""
    try:
        from core import Candidate, Cancelled
    except ImportError:
        from aleph.core import Candidate, Cancelled

    if cancel.is_set():
        raise Cancelled()
    if not regions:
        return recognize_faithful(image, options, cancel, diagnostics=diagnostics)

    ordered = sorted(regions, key=lambda r: r.order)
    results_by_idx: dict[int, Any] = {}
    cpu_limit = min(4, max(1, os.cpu_count() or 2))
    worker_count = max(1, min(max_workers or cpu_limit, len(ordered)))
    omp = 1 if worker_count > 1 else 2

    def _run_one(idx, region):
        if cancel.is_set():
            raise Cancelled()
        x0, y0, x1, y1 = region.box
        crop = image.crop((max(0, x0), max(0, y0), min(image.width, x1), min(image.height, y1)))
        return idx, recognize_faithful(crop, options, cancel, use_cache=True, omp_threads=omp)

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        futures = [pool.submit(_run_one, idx, region) for idx, region in enumerate(ordered)]
        for future in as_completed(futures):
            idx, cand = future.result()
            results_by_idx[idx] = cand

    if cancel.is_set():
        raise Cancelled()

    parts = []
    total_words = 0
    weighted_conf = 0.0
    uncertain = []
    models_used = []
    for idx in range(len(ordered)):
        cand = results_by_idx[idx]
        chunk = (cand.text or '').strip()
        if chunk:
            parts.append(chunk)
        total_words += cand.words
        weighted_conf += cand.confidence * cand.words
        uncertain.extend(cand.uncertain)
        if cand.model and cand.model not in models_used:
            models_used.append(cand.model)

    combined_text = '\n\n'.join(parts)
    avg_conf = weighted_conf / max(1, total_words)
    if diagnostics is not None:
        diagnostics['blocks'] = len(ordered)
        diagnostics['model'] = ','.join(models_used)
        diagnostics['backend'] = 'tesseract-blocks'

    return Candidate(
        text=combined_text,
        confidence=avg_conf,
        uncertain=list(dict.fromkeys(uncertain)),
        label=f'OCR blocs ({len(ordered)})',
        words=total_words,
        model=','.join(models_used),
    )


class FaithfulWorker(QThread):
    resultReady = Signal(object, object)
    failed = Signal(str)

    def __init__(self, image, options, *, regions=None, backend=None):
        super().__init__()
        self.image = image.copy()
        self.options = options
        self.regions = list(regions) if regions else None
        self.backend = backend
        self.cancel = threading.Event()

    def run(self):
        try:
            from core import Cancelled
        except ImportError:
            from aleph.core import Cancelled
        started = time.perf_counter()
        diagnostics: dict[str, Any] = {}
        try:
            if self.backend is not None:
                result = self.backend.recognize(self.image, self.options, self.cancel, diagnostics=diagnostics)
            elif self.regions:
                result = recognize_regions_parallel(
                    self.image, self.regions, self.options, self.cancel, diagnostics=diagnostics
                )
            else:
                result = recognize_faithful(self.image, self.options, self.cancel, diagnostics=diagnostics)
            diagnostics['ocr_ms'] = round((time.perf_counter() - started) * 1000, 1)
            self.resultReady.emit(result, diagnostics)
        except Cancelled:
            pass
        except Exception as error:
            self.failed.emit(str(error))
