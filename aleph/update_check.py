"""Optional startup update checker against GitHub Releases (zero external dependencies)."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request

from PySide6.QtCore import QThread, Signal

REPO = '28-create/OCR-Hebrew'
LATEST_RELEASE_URL = f'https://api.github.com/repos/{REPO}/releases/latest'
ALLOWED_DOWNLOAD_HOSTS = {
    'github.com',
    'objects.githubusercontent.com',
    'release-assets.githubusercontent.com',
    'github-releases.githubusercontent.com',
}


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    tag: str
    title: str
    notes: str
    html_url: str
    setup_url: str = ''
    portable_url: str = ''


def parse_version(value: str) -> tuple[int, ...]:
    """Parse version strings like 'v0.6.0' or '0.6.1' into comparable integer tuples."""
    cleaned = (value or '').strip().lstrip('vV')
    parts = [int(m) for m in re.findall(r'\d+', cleaned)]
    return tuple(parts) if parts else (0,)


def is_newer_version(candidate: str, current: str) -> bool:
    left = parse_version(candidate)
    right = parse_version(current)
    width = max(len(left), len(right))
    return left + (0,) * (width - len(left)) > right + (0,) * (width - len(right))


def is_allowed_download_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return False
    return parsed.scheme == 'https' and (parsed.hostname or '').lower() in ALLOWED_DOWNLOAD_HOSTS


def _fetch_json(url: str, timeout: int = 6) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': 'AlephOCR-Updater',
        },
        method='GET',
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8'))


def check_latest_release(current_version: str, *, fetch_fn=_fetch_json, timeout: int = 6) -> ReleaseInfo | None:
    """Return ReleaseInfo if GitHub has a newer published release, else None."""
    data = fetch_fn(LATEST_RELEASE_URL, timeout)
    if not isinstance(data, dict) or data.get('draft') or data.get('prerelease'):
        return None
    tag = str(data.get('tag_name') or '').strip()
    version = tag.lstrip('vV')
    if not version or not is_newer_version(version, current_version):
        return None
    setup_url = ''
    portable_url = ''
    for asset in data.get('assets') or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get('name') or '').lower()
        dl = str(asset.get('browser_download_url') or '')
        if not is_allowed_download_url(dl):
            continue
        if name.endswith('setup.exe'):
            setup_url = dl
        elif name == 'alephocr.exe':
            portable_url = dl
    html_url = str(data.get('html_url') or f'https://github.com/{REPO}/releases/latest')
    if not html_url.startswith(f'https://github.com/{REPO}'):
        html_url = f'https://github.com/{REPO}/releases/latest'
    notes = str(data.get('body') or '').strip()
    title = str(data.get('name') or f'Aleph OCR {version}').strip()
    return ReleaseInfo(
        version=version,
        tag=tag or f'v{version}',
        title=title,
        notes=notes,
        html_url=html_url,
        setup_url=setup_url,
        portable_url=portable_url,
    )


class UpdateCheckWorker(QThread):
    updateAvailable = Signal(object)
    upToDate = Signal()
    failed = Signal(str)

    def __init__(self, current_version: str, *, manual: bool = False, fetch_fn=_fetch_json):
        super().__init__()
        self.current_version = current_version
        self.manual = manual
        self._fetch_fn = fetch_fn

    def run(self):
        try:
            release = check_latest_release(self.current_version, fetch_fn=self._fetch_fn)
            if release is not None:
                self.updateAvailable.emit(release)
            else:
                self.upToDate.emit()
        except Exception as error:
            if self.manual:
                self.failed.emit(str(error))


class UpdateDownloadWorker(QThread):
    progress = Signal(int)
    finishedFile = Signal(str)
    failed = Signal(str)

    def __init__(self, url: str, filename: str):
        super().__init__()
        self.url = url
        self.filename = filename
        self.cancel = threading.Event()

    def run(self):
        if not is_allowed_download_url(self.url):
            self.failed.emit('Invalid download URL.')
            return
        target = Path(tempfile.gettempdir()) / self.filename
        tmp = target.with_suffix(target.suffix + '.part')
        try:
            req = urllib.request.Request(self.url, headers={'User-Agent': 'AlephOCR-Updater'})
            with urllib.request.urlopen(req, timeout=30) as response:
                total = int(response.headers.get('Content-Length') or 0)
                downloaded = 0
                with tmp.open('wb') as out:
                    while True:
                        if self.cancel.is_set():
                            return
                        chunk = response.read(65536)
                        if not chunk:
                            break
                        out.write(chunk)
                        downloaded += len(chunk)
                        if total > 0:
                            self.progress.emit(min(100, int(downloaded * 100 / total)))
            tmp.replace(target)
            self.finishedFile.emit(str(target))
        except Exception as error:
            if not self.cancel.is_set():
                self.failed.emit(str(error))
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
