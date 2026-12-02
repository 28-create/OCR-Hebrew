"""Application entry point for Aleph OCR v0.5."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import threading

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from core import ASSETS, Document, Options, recognize
from ui.desktop import QUICK_STYLE
from ui.main_window import MainWindow
from version import VERSION
from widgets import STYLE, app_icon, init_fonts


def run_self_test(document_path: str | None, report_path: str) -> int:
    from PIL import Image

    report = {'version': VERSION, 'checks': []}
    try:
        for script in ('square', 'rashi'):
            candidates = recognize(
                Image.open(ASSETS / f'demo-{script}.png'),
                Options(script=script, layout='block'),
                threading.Event(),
            )
            if not candidates[0].text:
                raise RuntimeError(f'No OCR output for {script}')
            report['checks'].append(
                {
                    'script': script,
                    'text': candidates[0].text,
                    'confidence': candidates[0].confidence,
                    'model': candidates[0].model,
                }
            )
        if document_path:
            doc = Document(document_path)
            rendered = doc.render(0)
            report['pdf'] = {
                'pages': doc.pages,
                'size': list(rendered.size),
                'text': doc.extract(0),
            }
        report['ok'] = True
    except Exception as error:
        report['ok'] = False
        report['error'] = str(error)
    Path(report_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if report['ok'] else 1


def main() -> int:
    parser = argparse.ArgumentParser(prog='AlephOCR')
    parser.add_argument('document', nargs='?', help='Optional image or PDF file to open on startup')
    parser.add_argument('--quick-smoke-test', action='store_true')
    parser.add_argument('--screenshot')
    parser.add_argument('--self-test-report')
    args = parser.parse_args()

    if os.name == 'nt':
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('AlephOCR.AlephOCR')

    application = QApplication(sys.argv[:1])
    init_fonts()
    application.setApplicationName('Aleph OCR')
    application.setApplicationVersion(VERSION)
    application.setWindowIcon(app_icon())
    application.setStyle('Fusion')
    application.setStyleSheet(STYLE + QUICK_STYLE)

    if args.self_test_report:
        return run_self_test(args.document, args.self_test_report)

    window = MainWindow()
    if window.settings.value('start_maximized', False, type=bool):
        window.showMaximized()
    else:
        window.show()

    if args.document:
        window.open_document(args.document)

    if args.quick_smoke_test:
        from PIL import Image
        from domain.session import RawReading

        sample = Image.open(ASSETS / 'demo-square.png')
        record = window._add_record(sample, 'document.pdf')
        record.reading = RawReading('ברוכים הבאים לאוצר הספרים', 'heb', 94)
        record.edited_text = record.raw_text
        window._show_record_text()
        window.update_actions()

        def finish_smoke():
            if args.screenshot:
                window.grab().save(args.screenshot)
            window.close()
            application.quit()

        QTimer.singleShot(800, finish_smoke)

    return application.exec()


if __name__ == '__main__':
    raise SystemExit(main())
