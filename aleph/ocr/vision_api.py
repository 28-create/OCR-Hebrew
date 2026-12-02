"""Optional opt-in AI Vision OCR backend (Gemini / OpenAI / local OpenAI-compatible).

Never makes any network request unless explicitly triggered by the user.
API keys on Windows are encrypted at rest with DPAPI (CryptProtectData).
"""
from __future__ import annotations

import base64
import ctypes
from dataclasses import dataclass
from io import BytesIO
import json
import sys
import threading
import urllib.error
import urllib.request
from typing import Any

from PIL import Image


DEFAULT_MODELS = {
    'gemini': 'gemini-2.5-flash',
    'openai': 'gpt-4o-mini',
    'custom': 'qwen2.5vl',
}

DEFAULT_CUSTOM_URL = 'http://localhost:11434/v1/chat/completions'


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ('cbData', ctypes.c_uint32),
        ('pbData', ctypes.POINTER(ctypes.c_char)),
    ]


def protect_secret(secret: str) -> str:
    """Encrypt an API key for local QSettings storage using Windows DPAPI."""
    if not secret:
        return ''
    raw = secret.encode('utf-8')
    if sys.platform == 'win32':
        try:
            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32
            buffer = ctypes.create_string_buffer(raw, len(raw))
            in_blob = _DataBlob(len(raw), buffer)
            out_blob = _DataBlob()
            if crypt32.CryptProtectData(
                ctypes.byref(in_blob),
                'AlephOCR',
                None,
                None,
                None,
                0x01,  # CRYPTPROTECT_UI_FORBIDDEN
                ctypes.byref(out_blob),
            ):
                try:
                    encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
                finally:
                    kernel32.LocalFree(out_blob.pbData)
                return 'dpapi:' + base64.b64encode(encrypted).decode('ascii')
        except Exception:
            pass
    return 'b64:' + base64.b64encode(raw).decode('ascii')


def unprotect_secret(stored: str) -> str:
    """Decrypt a stored API key back to plaintext in memory."""
    if not stored:
        return ''
    if stored.startswith('dpapi:') and sys.platform == 'win32':
        try:
            data = base64.b64decode(stored[6:].encode('ascii'))
            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32
            buffer = ctypes.create_string_buffer(data, len(data))
            in_blob = _DataBlob(len(data), buffer)
            out_blob = _DataBlob()
            if crypt32.CryptUnprotectData(
                ctypes.byref(in_blob),
                None,
                None,
                None,
                None,
                0x01,
                ctypes.byref(out_blob),
            ):
                try:
                    decrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
                finally:
                    kernel32.LocalFree(out_blob.pbData)
                return decrypted.decode('utf-8')
        except Exception:
            return ''
    if stored.startswith('b64:'):
        try:
            return base64.b64decode(stored[4:].encode('ascii')).decode('utf-8')
        except Exception:
            return ''
    return stored


@dataclass(frozen=True)
class AiConfig:
    provider: str = 'gemini'
    model: str = 'gemini-2.5-flash'
    api_key: str = ''
    base_url: str = ''
    timeout: int = 60

    @classmethod
    def from_settings(cls, settings) -> 'AiConfig':
        provider = settings.value('v05_ai_provider', 'gemini')
        if provider not in DEFAULT_MODELS:
            provider = 'gemini'
        default_model = DEFAULT_MODELS[provider]
        model = (settings.value('v05_ai_model', default_model) or default_model).strip()
        api_key = unprotect_secret(settings.value('v05_ai_key', '') or '').strip()
        base_url = (settings.value('v05_ai_url', '') or '').strip()
        return cls(provider=provider, model=model, api_key=api_key, base_url=base_url)

    def is_configured(self) -> bool:
        if self.provider == 'custom':
            return bool((self.base_url or DEFAULT_CUSTOM_URL).strip() and self.model.strip())
        return bool(self.api_key.strip() and self.model.strip())

    def label(self) -> str:
        return f'ai:{self.provider}:{self.model}'


def build_ocr_prompt(options: Any = None) -> str:
    script = getattr(options, 'script', 'auto')
    languages = set(getattr(options, 'languages', ()) or ())
    script_hint = {
        'square': 'The text is printed in square Hebrew script.',
        'rashi': 'The text is printed in Rashi Hebrew script (כתב רש״י).',
        'auto': 'The text may contain square Hebrew, Rashi script (כתב רש״י), or Hebrew handwriting.',
    }.get(script, 'The text is in Hebrew.')
    extras = []
    if 'eng' in languages:
        extras.append('English')
    if 'fra' in languages:
        extras.append('French')
    lang_hint = f" Preserve any {' / '.join(extras)} words accurately." if extras else ''
    return (
        'You are a faithful Hebrew OCR engine. '
        f'{script_hint}{lang_hint} '
        'Transcribe ALL visible text in the image verbatim, preserving exact Hebrew spelling, '
        'abbreviations (geresh/gershayim such as רש״י, ע״כ, ז״ל), punctuation, and niqqud if present. '
        'If there are multiple columns, read strictly right-to-left (right column first from top to bottom, '
        'then left column), separating columns/paragraphs with a blank line. '
        'Do NOT translate, summarize, modernize spelling, add commentary, or wrap output in Markdown code fences. '
        'Output ONLY the transcribed text.'
    )


def encode_image_for_vision(image: Image.Image, max_side: int = 2048) -> tuple[str, str]:
    rgb = image.convert('RGB')
    if max(rgb.size) > max_side:
        rgb = rgb.copy()
        rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = BytesIO()
    rgb.save(buf, format='PNG', optimize=True)
    raw = buf.getvalue()
    if len(raw) <= 1_600_000:
        return 'image/png', base64.b64encode(raw).decode('ascii')
    buf = BytesIO()
    rgb.save(buf, format='JPEG', quality=92)
    return 'image/jpeg', base64.b64encode(buf.getvalue()).decode('ascii')


def _strip_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith('```'):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == '```':
            return '\n'.join(lines[1:-1]).strip()
    return stripped


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int) -> dict[str, Any]:
    body = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        url,
        data=body,
        headers={'Content-Type': 'application/json', **headers},
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as error:
        detail = ''
        try:
            detail = error.read().decode('utf-8', errors='replace')[:300]
        except Exception:
            pass
        if error.code in (401, 403):
            raise RuntimeError('Clé API refusée (401/403). Vérifiez votre clé dans les réglages IA.') from error
        if error.code == 429:
            raise RuntimeError('Quota API atteint (429). Réessayez plus tard ou changez de modèle.') from error
        raise RuntimeError(f'Erreur HTTP {error.code} du service IA : {detail}') from error
    except urllib.error.URLError as error:
        raise RuntimeError(f'Service IA injoignable ({error.reason}). Vérifiez votre connexion ou URL.') from error


def call_vision_api(
    image: Image.Image,
    config: AiConfig,
    options: Any,
    cancel: threading.Event,
    *,
    post_fn=_post_json,
) -> str:
    try:
        from core import Cancelled
    except ImportError:
        from aleph.core import Cancelled

    if cancel.is_set():
        raise Cancelled()
    if not config.is_configured():
        raise RuntimeError('Le mode IA n’est pas configuré. Ajoutez une clé API ou URL dans Réglages → IA.')

    mime, encoded = encode_image_for_vision(image)
    prompt = build_ocr_prompt(options)

    if config.provider == 'gemini':
        url = (
            f'https://generativelanguage.googleapis.com/v1beta/models/'
            f'{config.model}:generateContent'
        )
        payload = {
            'contents': [
                {
                    'parts': [
                        {'text': prompt},
                        {'inline_data': {'mime_type': mime, 'data': encoded}},
                    ]
                }
            ],
            'generationConfig': {'temperature': 0.0},
        }
        data = post_fn(url, payload, {'x-goog-api-key': config.api_key}, config.timeout)
        if cancel.is_set():
            raise Cancelled()
        candidates = data.get('candidates') or []
        parts = (candidates[0].get('content') or {}).get('parts') if candidates else []
        text = ''.join(part.get('text', '') for part in parts if isinstance(part, dict))
        return _strip_fences(text)

    # OpenAI or OpenAI-compatible (Ollama, LM Studio, OpenRouter, etc.)
    endpoint = (
        config.base_url.strip()
        if config.provider == 'custom' and config.base_url.strip()
        else (DEFAULT_CUSTOM_URL if config.provider == 'custom' else 'https://api.openai.com/v1/chat/completions')
    )
    headers = {}
    if config.api_key:
        headers['Authorization'] = f'Bearer {config.api_key}'
    payload = {
        'model': config.model,
        'temperature': 0.0,
        'messages': [
            {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': prompt},
                    {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{encoded}'}},
                ],
            }
        ],
    }
    data = post_fn(endpoint, payload, headers, config.timeout)
    if cancel.is_set():
        raise Cancelled()
    choices = data.get('choices') or []
    message = choices[0].get('message') if choices else {}
    content = message.get('content', '') if isinstance(message, dict) else ''
    if isinstance(content, list):
        content = ''.join(item.get('text', '') for item in content if isinstance(item, dict))
    return _strip_fences(str(content))
