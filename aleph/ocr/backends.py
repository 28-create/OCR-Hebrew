"""Pluggable OCR backend abstraction (offline Tesseract default + optional AI VLM)."""
from __future__ import annotations

from abc import ABC, abstractmethod
import threading
from typing import Any

from PIL import Image


class OcrBackend(ABC):
    """Common contract for local and optional remote OCR engines."""

    name: str = 'base'
    is_remote: bool = False

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if the backend is configured and ready to run."""

    @abstractmethod
    def recognize(
        self,
        image: Image.Image,
        options: Any,
        cancel: threading.Event,
        *,
        diagnostics: dict[str, Any] | None = None,
    ):
        """Recognize text from an image and return a core.Candidate."""


class TesseractBackend(OcrBackend):
    """Default 100% offline OCR backend powered by bundled Tesseract 5.5."""

    name = 'tesseract'
    is_remote = False

    def is_available(self) -> bool:
        try:
            from core import engine_path
        except ImportError:
            from aleph.core import engine_path
        try:
            return engine_path().is_file()
        except Exception:
            return False

    def recognize(
        self,
        image: Image.Image,
        options: Any,
        cancel: threading.Event,
        *,
        diagnostics: dict[str, Any] | None = None,
    ):
        try:
            from ocr.faithful import recognize_faithful
        except ImportError:
            from aleph.ocr.faithful import recognize_faithful
        return recognize_faithful(image, options, cancel, diagnostics=diagnostics)


class VisionApiBackend(OcrBackend):
    """Optional opt-in AI Vision OCR backend (Gemini / OpenAI / OpenAI-compatible)."""

    name = 'vision_api'
    is_remote = True

    def __init__(self, config, *, post_fn=None):
        self.config = config
        self._post_fn = post_fn

    def is_available(self) -> bool:
        return self.config.is_configured()

    def recognize(
        self,
        image: Image.Image,
        options: Any,
        cancel: threading.Event,
        *,
        diagnostics: dict[str, Any] | None = None,
    ):
        try:
            from core import Candidate
            from ocr.vision_api import call_vision_api
        except ImportError:
            from aleph.core import Candidate
            from aleph.ocr.vision_api import call_vision_api

        kwargs = {'post_fn': self._post_fn} if self._post_fn is not None else {}
        text = call_vision_api(image, self.config, options, cancel, **kwargs)
        words = len(text.split())
        if diagnostics is not None:
            diagnostics['backend'] = 'ai'
            diagnostics['model'] = self.config.label()
            diagnostics['cache_hit'] = False
        return Candidate(
            text=text,
            confidence=99.0 if text.strip() else 0.0,
            uncertain=[],
            label=f'IA ({self.config.model})',
            words=words,
            model=self.config.label(),
        )
