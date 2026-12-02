"""Faithful offline OCR (v0.5): smart Square/Rashi arbitration, adaptive prep, and parallel RTL blocks."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
import re
import threading
import time
from typing import Any

import numpy as np
from PIL import Image, ImageOps
from PySide6.QtCore import QThread, Signal

_cache: OrderedDict[str, Any] = OrderedDict()
_lock = threading.Lock()
CACHE_LIMIT = 16

_FINAL_LETTERS = set('ךםןףץ')
_NON_FINAL_COUNTERPARTS = set('כמנפצ')
_HEB_WORD_RE = re.compile(r'[\u0590-\u05ff]+')
_HEB_LETTER_RE = re.compile(r'[\u05d0-\u05ea]')


def _has_ink(image: Image.Image) -> bool:
    gray = ImageOps.grayscale(image)
    gray.thumbnail((400, 400))
    arr = np.asarray(gray, dtype=np.uint8)
    if arr.size == 0:
        return False
    p80 = float(np.percentile(arr, 80))
    return int((arr < min(195, p80 * 0.85)).sum()) >= 20


def _needs_local_binarization(image: Image.Image) -> bool:
    """Detect yellowed, uneven, or noisy scan backgrounds where local normalization helps."""
    gray = ImageOps.grayscale(image)
    gray.thumbnail((400, 400))
    arr = np.asarray(gray, dtype=float)
    if arr.size == 0:
        return False
    bg = float(np.percentile(arr, 85))
    low = float(np.percentile(arr, 10))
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
            # A final Hebrew letter (ךםןףץ) inside a word (not at the end) is almost always an OCR error.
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
    gray = ImageOps.grayscale(image)
    thumb = gray.copy()
    thumb.thumbnail((400, 800))
    arr = np.asarray(thumb, dtype=np.uint8)
    ink = arr < min(195, int(np.percentile(arr, 80) * 0.85))
    row_density = ink.mean(axis=1)
    scale_y = image.height / max(1, arr.shape[0])
    win = max(1, int(round(max_height / scale_y)))
    if win >= len(row_density):
        return image
    cumsum = np.cumsum(np.insert(row_density, 0, 0.0))
    window_scores = cumsum[win:] - cumsum[:-win]
    # Prefer a dense band not at the very top header edge if possible
    margin = min(len(window_scores) // 6, max(0, len(window_scores) - 1))
    search = window_scores[margin : len(window_scores) - margin] if len(window_scores) > 2 * margin + 1 else window_scores
    best_idx = int(np.argmax(search)) + (margin if len(window_scores) > 2 * margin + 1 else 0)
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
    bases = {'rashi': ['heb_rashi'], 'mixed': ['heb', 'heb_rashi']}.get(script, ['heb'])
    langs = set(getattr(options, 'languages', ()) or ())
    if langs and not langs <= {'heb', 'heb_rashi', 'eng', 'fra'}:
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
    return (not langs) or {'heb', 'heb_rashi'} <= langs


def _probe_best_script(image, options, cancel, run_tesseract, preprocess) -> str:
    """Decide between square ('heb') and Rashi ('heb_rashi') on an ink-dense sample."""
    band = _sample_band(image, max_height=340)
    prepared_band = preprocess(band, deskew=False)
    square_model = model_string('square', options)
    rashi_model = model_string('rashi', options)
    cand_square = run_tesseract(
        prepared_band, square_model, 6, cancel, 'Probe square', preserve_text=True, dpi=options.dpi
    )
    cand_square.model = square_model
    if cand_square.confidence >= 88 and hebrew_plausibility_score(cand_square) >= 96:
        return 'square'
    cand_rashi = run_tesseract(
        prepared_band, rashi_model, 6, cancel, 'Probe rashi', preserve_text=True, dpi=options.dpi
    )
    cand_rashi.model = rashi_model
    return 'rashi' if hebrew_plausibility_score(cand_rashi) > hebrew_plausibility_score(cand_square) + 2.0 else 'square'


def recognize_faithful(image, options, cancel, *, use_cache=True, diagnostics=None):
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

    # Determine script: explicit user choice always runs exactly one model.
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
            # Fast band probe avoids two full-column passes on real tall scans.
            script = _probe_best_script(image, options, cancel, run_tesseract, preprocess)
        else:
            script = 'square'

    model = model_string(script, options)
    result = run_tesseract(
        prepared, model, 6, cancel, 'OCR brut', preserve_text=True, dpi=options.dpi
    )
    result.model = model

    # If auto-mode landed on a low-confidence / noisy reading on real ink, test the other Hebrew script.
    if (
        ink_present
        and _can_arbitrate_hebrew(options)
        and script in ('square', 'rashi')
        and (result.confidence < 78 or (visual_label == 'uncertain' and result.confidence < 86))
    ):
        alt_script = 'rashi' if script == 'square' else 'square'
        alt_model = model_string(alt_script, options)
        alt = run_tesseract(
            prepared, alt_model, 6, cancel, 'OCR brut', preserve_text=True, dpi=options.dpi
        )
        alt.model = alt_model
        if hebrew_plausibility_score(alt) > hebrew_plausibility_score(result) + 2.0:
            result = alt
            script = alt_script
            model = alt_model

    # Optional adaptive local binarization retry only on noisy/low-contrast scans with low confidence.
    if (
        ink_present
        and getattr(options, 'enhanced', False)
        and result.confidence < 82
        and _needs_local_binarization(image)
    ):
        bin_prepared = preprocess(image, deskew=deskew, binary=True)
        bin_cand = run_tesseract(
            bin_prepared, model, 6, cancel, 'OCR local contrast', preserve_text=True, dpi=options.dpi
        )
        bin_cand.model = model
        if hebrew_plausibility_score(bin_cand) > hebrew_plausibility_score(result) + 3.0:
            result = bin_cand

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


def recognize_regions_parallel(image, regions, options, cancel, *, max_workers: int = 3, diagnostics=None):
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

    def _run_one(idx, region):
        if cancel.is_set():
            raise Cancelled()
        x0, y0, x1, y1 = region.box
        crop = image.crop((max(0, x0), max(0, y0), min(image.width, x1), min(image.height, y1)))
        return idx, recognize_faithful(crop, options, cancel, use_cache=True)

    worker_count = max(1, min(max_workers, len(ordered)))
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
