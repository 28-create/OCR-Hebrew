"""Comprehensive test suite for Aleph OCR v0.5 improvements."""
from __future__ import annotations

from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).parent / 'aleph'))

from PIL import Image, ImageDraw
from PySide6.QtCore import Qt, QRect, QPointF
from PySide6.QtGui import QPixmap, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pytest

import core
from core import ASSETS, Candidate, Options, hebrew_typography, probable_overlap, repair_mixed_rtl, without_nikud
from domain.text import edit_hidden
from ocr.backends import TesseractBackend, VisionApiBackend
from ocr.faithful import hebrew_plausibility_score, recognize_faithful, recognize_regions_parallel
from ocr.segmentation import segment, assess_segmentation
from ocr.vision_api import AiConfig, protect_secret, unprotect_secret
from ui.desktop import CaptureOverlay
from ui.i18n import TEXT
from ui.main_window import MainWindow
from widgets import init_fonts


@pytest.fixture
def window():
    app = QApplication.instance() or QApplication([])
    init_fonts()
    w = MainWindow()
    w.show()
    app.processEvents()
    yield w
    if w.worker:
        w.worker.cancel.set()
        while w.worker:
            app.processEvents()
            QTest.qWait(20)
    w.close()
    QApplication.clipboard().clear()


def wait_ocr(window):
    app = QApplication.instance()
    deadline = time.monotonic() + 40
    while window.worker and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(20)
    assert window.worker is None


def make_two_column_image():
    image = Image.new('RGB', (1000, 1200), 'white')
    draw = ImageDraw.Draw(image)
    for left, right in ((40, 330), (450, 940)):
        for top in (160, 430):
            for y in range(top, top + 110, 35):
                draw.rectangle((left, y, right, y + 19), fill='black')
    return image


def test_i18n_complete_for_all_three_languages():
    assert all(len(values) == 3 and all(values) for values in TEXT.values())


def test_hebrew_rules_hidden_nikud_and_overlap():
    assert hebrew_typography('רש"י כתב') == 'רש״י כתב'
    assert without_nikud('שָׁלוֹם') == 'שלום'
    assert repair_mixed_rtl('document.pdf בשנת 2026 נכתב') == 'בשנת 2026 נכתב document.pdf'
    canonical = 'שָׁלוֹם עוֹלָם'
    assert edit_hidden(canonical, 'שלום עולם חדש') == canonical + ' חדש'
    count, end = probable_overlap('אמר משה אל העם', 'מֹשֶׁה אֶל הָעָם ויאמר')
    assert count == 3 and 'מֹשֶׁה אֶל הָעָם' == 'מֹשֶׁה אֶל הָעָם ויאמר'[:end]


def test_preprocess_upscales_small_text_only():
    blank = Image.new('RGB', (120, 60), 'white')
    assert core.preprocess(blank, deskew=False).size == (120 + 48, 60 + 48)
    small_text = Image.new('RGB', (200, 80), 'white')
    draw = ImageDraw.Draw(small_text)
    for y in (15, 42):
        draw.rectangle((20, y, 180, y + 12), fill='black')
    upscaled = core.preprocess(small_text, deskew=False)
    assert upscaled.width > small_text.width + 48


def test_plausibility_score_and_auto_rashi_arbitration(monkeypatch):
    import ocr.faithful as faithful_mod
    faithful_mod._last_auto_script = 'square'
    bad_square = Candidate('עסלת י"ם 8 0 כפ 6', 61.0, [], 'OCR brut', 6, model='heb')
    good_rashi = Candidate('עשרת י״ת טוב ונכון מאד', 94.0, [], 'OCR brut', 5, model='DictaRashi')
    assert hebrew_plausibility_score(good_rashi) > hebrew_plausibility_score(bad_square)

    calls = []

    def fake_engine(image, lang, psm, cancel, label, preserve_text=False, dpi=360):
        calls.append(lang)
        if lang == 'heb':
            return Candidate('עסלת י"ם 8 0 כפ 6', 61.0, [], label, 6)
        return Candidate('עשרת י״ת טוב ונכון מאד', 94.5, [], label, 5)

    monkeypatch.setattr(core, 'run_tesseract', fake_engine)
    monkeypatch.setattr('ocr.script_classifier.classify_script', lambda img: type('R', (), {'label': 'uncertain'})())

    img = Image.new('RGB', (300, 120), 'white')
    ImageDraw.Draw(img).rectangle((20, 30, 280, 90), fill='black')
    result = recognize_faithful(img, Options(script='auto', enhanced=False), threading.Event(), use_cache=False)
    assert calls == ['heb', 'DictaRashi']
    assert result.model == 'DictaRashi'
    assert 'עשרת' in result.text


def test_dictarashi_eliminates_classic_dalet_resh_pe_ayin_confusions():
    rashi_img = Image.open(ASSETS / 'demo-rashi.png').convert('RGB')
    square_img = Image.open(ASSETS / 'demo-square.png').convert('RGB')
    res_rashi = recognize_faithful(rashi_img, Options(script='auto', enhanced=True), threading.Event(), use_cache=False)
    normalized = hebrew_typography(res_rashi.text)
    assert res_rashi.model == 'DictaRashi'
    for expected_word in ('פירוש', 'הדברים', 'אדם', 'ללמוד', 'בדברים', 'רש״י'):
        assert expected_word in normalized, f'Missing {expected_word} in: {normalized}'
    # Consecutive square Hebrew capture after Rashi must still switch cleanly back to 'heb'.
    res_square = recognize_faithful(square_img, Options(script='auto', enhanced=True), threading.Event(), use_cache=False)
    assert res_square.model == 'heb'
    assert 'ברוכים הבאים' in res_square.text


def test_dpapi_secret_roundtrip():
    secret = 'AIzaSy-test-key-123456789'
    protected = protect_secret(secret)
    assert protected and protected != secret
    assert secret not in protected
    assert unprotect_secret(protected) == secret
    assert protect_secret('') == ''
    assert unprotect_secret('') == ''


def test_vision_api_backend_gemini_and_openai_mocked():
    img = Image.new('RGB', (120, 60), 'white')
    seen_calls = []

    def fake_gemini(url, payload, headers, timeout):
        seen_calls.append((url, headers))
        return {'candidates': [{'content': {'parts': [{'text': '```\nשלום עולם רש״י\n```'}]}}]}

    cfg = AiConfig(provider='gemini', model='gemini-2.5-flash', api_key='test-key')
    backend = VisionApiBackend(cfg, post_fn=fake_gemini)
    assert backend.is_available()
    diag = {}
    cand = backend.recognize(img, Options(script='rashi'), threading.Event(), diagnostics=diag)
    assert cand.text == 'שלום עולם רש״י'
    assert cand.model == 'ai:gemini:gemini-2.5-flash'
    assert diag['backend'] == 'ai'
    assert seen_calls[0][1]['x-goog-api-key'] == 'test-key'

    def fake_openai(url, payload, headers, timeout):
        return {'choices': [{'message': {'content': 'בראשית ברא'}}]}

    local_cfg = AiConfig(provider='custom', model='qwen2.5vl', base_url='http://localhost:11434/v1/chat/completions')
    local_backend = VisionApiBackend(local_cfg, post_fn=fake_openai)
    assert local_backend.is_available()
    cand2 = local_backend.recognize(img, Options(), threading.Event())
    assert cand2.text == 'בראשית ברא'


def test_tesseract_backend_available():
    assert TesseractBackend().is_available()


def test_rtl_segmentation_and_parallel_block_reading(window, monkeypatch):
    image = make_two_column_image()
    regions = segment(image)
    assert len(regions) == 4
    assert regions[0].box[0] > 400 and regions[2].box[2] < 400
    assert assess_segmentation(image, regions).number_of_columns == 2

    window._add_record(image, 'two-cols.png')
    window.detect_blocks()
    assert window.image_panel.has_blocks()
    assert len(window.image_panel.active_blocks()) == 4
    assert not window.read_blocks_button.isHidden()

    # Clicking on the first block toggles it off.
    first_box = window.image_panel.active_blocks()[0].box
    center = QPointF((first_box[0] + first_box[2]) / 2, (first_box[1] + first_box[3]) / 2)
    pos = window.image_panel.mapFromScene(center)
    QTest.mousePress(window.image_panel.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    assert len(window.image_panel.active_blocks()) == 3

    def fake_engine(img, lang, psm, cancel, label, preserve_text=False, dpi=360):
        return Candidate('בלוק', 95.0, [], label, 1)

    monkeypatch.setattr(core, 'run_tesseract', fake_engine)
    window.recognize_blocks()
    wait_ocr(window)
    assert window.current_record.raw_text == 'בלוק\n\nבלוק\n\nבלוק'
    assert not window.image_panel.has_blocks()


def test_quick_script_selector_and_auto_copy(window, monkeypatch):
    window.script_combo.setCurrentIndex(window.script_combo.findData('rashi'))
    assert window.settings.value('v04_script') == 'rashi'

    window.settings.setValue('v05_auto_copy', True)

    def fake_engine(img, lang, psm, cancel, label, preserve_text=False, dpi=360):
        assert lang == 'DictaRashi'
        return Candidate('פירוש רש״י', 95.0, [], label, 2)

    monkeypatch.setattr(core, 'run_tesseract', fake_engine)
    window._add_record(Image.new('RGB', (40, 30), 'white'), 'rashi.png')
    window.recognize()
    wait_ocr(window)
    assert QApplication.clipboard().text() == 'פירוש רש״י'


def test_ai_button_preserves_local_raw_reading(window, monkeypatch):
    def fake_local(img, lang, psm, cancel, label, preserve_text=False, dpi=360):
        return Candidate('טקסט מקומי', 80.0, [], label, 2)

    monkeypatch.setattr(core, 'run_tesseract', fake_local)
    first = window._add_record(Image.new('RGB', (60, 40), 'white'), 'scan.png')
    window.recognize()
    wait_ocr(window)
    assert first.raw_text == 'טקסט מקומי'

    def fake_post(url, payload, headers, timeout):
        return {'candidates': [{'content': {'parts': [{'text': 'טקסט מדויק מ-IA'}]}}]}

    ai_backend = VisionApiBackend(AiConfig('gemini', 'gemini-2.5-flash', 'key'), post_fn=fake_post)
    window.recognize_with_ai(backend=ai_backend)
    wait_ocr(window)
    assert len(window.records) == 2
    assert first.raw_text == 'טקסט מקומי'
    assert window.current_record.raw_text == 'טקסט מדויק מ-IA'
    assert window.current_record.reading.model == 'ai:gemini:gemini-2.5-flash'


@pytest.mark.parametrize('ratio', [1, 1.5, 2])
def test_capture_overlay_hidpi(window, ratio):
    class Screen:
        def geometry(self):
            return QRect(-200, 0, 200, 160)

    screenshot = QPixmap(int(200 * ratio), int(160 * ratio))
    screenshot.fill(QColor('white'))
    screenshot.setDevicePixelRatio(ratio)
    overlay = CaptureOverlay(Screen(), screenshot)
    overlay.selection = QRect(50, 60, 100, 70)
    rendered = overlay.grab().toImage()
    assert rendered.pixelColor(90, 90).red() > 245
    assert rendered.pixelColor(10, 90).red() < 200
    overlay.close()


def test_update_version_comparison_and_github_check():
    from update_check import (
        check_latest_release,
        is_allowed_download_url,
        is_newer_version,
        parse_version,
    )

    assert parse_version('v0.6.1') == (0, 6, 1)
    assert is_newer_version('0.6.1', '0.6.0')
    assert is_newer_version('v1.0', '0.9.9')
    assert not is_newer_version('0.6.0', '0.6.0')
    assert not is_newer_version('0.5.1', '0.6.0')
    assert is_allowed_download_url('https://github.com/28-create/OCR-Hebrew/releases/download/v0.7.0/AlephOCR-Setup.exe')
    assert not is_allowed_download_url('http://evil.example/AlephOCR-Setup.exe')

    def fake_fetch(url, timeout):
        return {
            'tag_name': 'v0.7.0',
            'name': 'AlephOCR v0.7.0',
            'body': 'Améliorations OCR.',
            'html_url': 'https://github.com/28-create/OCR-Hebrew/releases/tag/v0.7.0',
            'assets': [
                {
                    'name': 'AlephOCR-Setup.exe',
                    'browser_download_url': 'https://github.com/28-create/OCR-Hebrew/releases/download/v0.7.0/AlephOCR-Setup.exe',
                },
                {
                    'name': 'AlephOCR.exe',
                    'browser_download_url': 'https://github.com/28-create/OCR-Hebrew/releases/download/v0.7.0/AlephOCR.exe',
                },
            ],
        }

    rel = check_latest_release('0.6.0', fetch_fn=fake_fetch)
    assert rel is not None and rel.version == '0.7.0'
    assert rel.setup_url.endswith('AlephOCR-Setup.exe')
    assert rel.portable_url.endswith('AlephOCR.exe')
    assert check_latest_release('0.7.0', fetch_fn=fake_fetch) is None


def test_update_prompt_and_skip_version(window, monkeypatch):
    from update_check import ReleaseInfo

    shown = []
    monkeypatch.setattr(window, '_show_update_dialog', lambda rel: shown.append(rel.version))
    rel = ReleaseInfo('0.9.0', 'v0.9.0', 'AlephOCR v0.9.0', 'Notes', 'https://github.com/28-create/OCR-Hebrew/releases/tag/v0.9.0')

    # First startup check shows dialog
    window._on_update_available(rel, manual=False)
    assert shown == ['0.9.0']

    # Skipped version is suppressed on automatic check, but still shown on manual check
    window.settings.setValue('v06_skipped_version', '0.9.0')
    window._on_update_available(rel, manual=False)
    assert shown == ['0.9.0']
    window._on_update_available(rel, manual=True)
    assert shown == ['0.9.0', '0.9.0']

