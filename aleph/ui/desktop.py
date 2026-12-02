"""Desktop capture overlay, Windows global hotkeys, and Qt image helpers."""
from __future__ import annotations

import ctypes
import sys

import numpy as np
from PIL import Image
from PySide6.QtCore import Qt, QRect, QRectF, Signal, QAbstractNativeEventFilter
from PySide6.QtGui import QColor, QPainter, QPen, QFont, QKeySequence, QGuiApplication
from PySide6.QtWidgets import QWidget

try:
    from ctypes import wintypes
except ImportError:  # non-Windows platforms
    wintypes = None


def qimage_to_pil(image) -> Image.Image:
    converted = image.convertToFormat(image.Format.Format_RGBA8888)
    array = np.frombuffer(converted.bits(), dtype=np.uint8).reshape(
        converted.height(), converted.bytesPerLine()
    )
    rgba = array[:, :converted.width() * 4].reshape(converted.height(), converted.width(), 4).copy()
    return Image.fromarray(rgba, 'RGBA').convert('RGB')


class CaptureOverlay(QWidget):
    selected = Signal(object, object)
    cancelled = Signal()

    def __init__(self, screen, screenshot):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.screen = screen
        self.screenshot = screenshot
        self.setGeometry(screen.geometry())
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.origin = None
        self.selection = QRect()
        self.hint = 'גרור מסגרת סביב הטקסט · Esc'

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(self.rect(), self.screenshot)
        painter.fillRect(self.rect(), QColor(8, 25, 21, 105))
        if not self.selection.isNull():
            ratio = self.screenshot.devicePixelRatio()
            source = QRect(
                round(self.selection.x() * ratio),
                round(self.selection.y() * ratio),
                round(self.selection.width() * ratio),
                round(self.selection.height() * ratio),
            )
            painter.drawPixmap(QRectF(self.selection), self.screenshot, QRectF(source))
            painter.setPen(QPen(QColor('#d6b875'), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(self.selection)
        painter.setPen(Qt.GlobalColor.white)
        painter.setFont(QFont('Segoe UI', 12, QFont.Weight.DemiBold))
        painter.drawText(24, 34, self.hint)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.origin = event.position().toPoint()
            self.selection = QRect(self.origin, self.origin)
            self.update()

    def mouseMoveEvent(self, event):
        if self.origin is not None:
            self.selection = QRect(self.origin, event.position().toPoint()).normalized().intersected(self.rect())
            self.update()

    def mouseReleaseEvent(self, event):
        if self.origin is not None:
            self.origin = None
            if self.selection.width() >= 12 and self.selection.height() >= 12:
                ratio = self.screenshot.devicePixelRatio()
                source = QRect(
                    round(self.selection.x() * ratio),
                    round(self.selection.y() * ratio),
                    round(self.selection.width() * ratio),
                    round(self.selection.height() * ratio),
                )
                captured = self.screenshot.toImage().copy(source)
                captured.setDevicePixelRatio(1)
                global_rect = self.selection.translated(self.screen.geometry().topLeft())
                self.selected.emit(qimage_to_pil(captured), global_rect)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()


class GlobalHotkeys(QAbstractNativeEventFilter):
    WM_HOTKEY = 0x0312
    MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 1, 2, 4, 0x4000

    def __init__(self, callbacks, sequences=None):
        super().__init__()
        self.callbacks = callbacks
        self.registered = []
        self.sequences = sequences or {0xA401: 'Ctrl+Shift+O'}
        if sys.platform == 'win32' and wintypes is not None and QGuiApplication.platformName() != 'offscreen':
            for hotkey_id, sequence in self.sequences.items():
                parsed = QKeySequence(sequence)
                if parsed.isEmpty():
                    continue
                combo = parsed[0]
                modifiers = self.MOD_NOREPEAT
                qt_modifiers = combo.keyboardModifiers()
                if qt_modifiers & Qt.KeyboardModifier.ControlModifier:
                    modifiers |= self.MOD_CONTROL
                if qt_modifiers & Qt.KeyboardModifier.ShiftModifier:
                    modifiers |= self.MOD_SHIFT
                if qt_modifiers & Qt.KeyboardModifier.AltModifier:
                    modifiers |= self.MOD_ALT
                key = combo.key().value
                if ctypes.windll.user32.RegisterHotKey(None, hotkey_id, modifiers, key):
                    self.registered.append(hotkey_id)

    def nativeEventFilter(self, event_type, message):
        if sys.platform == 'win32' and wintypes is not None and event_type in (
            b'windows_generic_MSG',
            b'windows_dispatcher_MSG',
        ):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == self.WM_HOTKEY and msg.wParam in self.callbacks:
                self.callbacks[msg.wParam]()
                return True, 0
        return False, 0

    def close(self):
        if sys.platform == 'win32' and self.registered:
            for hotkey_id in self.registered:
                ctypes.windll.user32.UnregisterHotKey(None, hotkey_id)
        self.registered = []


QUICK_STYLE = '''
QWidget#v04Root { background: #f6f6f0; }
QLabel#quickTitle { font-size: 19px; font-weight: 650; color: #123e34; }
QLabel#duplicateWarning { background: #fff0ea; color: #9b3e2e; border: 1px solid #ecc4b9; border-radius: 7px; padding: 8px; }
QLabel#privacyBadge { background: #e7f2ea; color: #185b49; border-radius: 8px; padding: 11px; }
QPushButton#aiAction { color: #123e34; background: #eef6f1; border: 1px solid #8db5a1; font-weight: 600; }
QPushButton#aiAction:hover { background: #dceee3; border-color: #146b5b; }
QPushButton#aiAction:disabled { color: #a8b4ab; background: #f3f5f1; border-color: #e6ebe4; }
QGroupBox { border: 1px solid #dbe3da; border-radius: 8px; margin-top: 12px; padding: 12px; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; right: 10px; padding: 0 6px; }
'''
