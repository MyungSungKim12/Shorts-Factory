"""Opt-in Cloud TTS for Shorts, with an application-side rolling budget."""
from __future__ import annotations

import base64
import os
import re
import sqlite3
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

import google.auth
from google.auth.transport.requests import AuthorizedSession

from app.console import safe_print
from app.services.tts import TTSResult

_VOICES = frozenset({"ko-KR-Chirp3-HD-Aoede", "ko-KR-Chirp3-HD-Leda"})
_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]\Z")
_WINDOW = 31 * 24 * 60 * 60
_MAX_CHARS = 100_000  # Headroom below the provider's quota; other clients are not counted here.


class ChirpUnavailable(RuntimeError):
    """A trial narration cannot be completed by the chosen cloud voice."""


def _reserve(data_dir: Path, chars: int, limit: int) -> bool:
    """Count attempted requests without releasing quota on ambiguous failures."""
    now = int(time.time())
    try:
        with closing(sqlite3.connect(data_dir / "shorts_chirp_usage.sqlite", timeout=3)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS usage (at INTEGER NOT NULL, chars INTEGER NOT NULL)")
            db.execute("DELETE FROM usage WHERE at <= ?", (now - _WINDOW,))
            used = db.execute("SELECT COALESCE(SUM(chars),0) FROM usage").fetchone()[0]
            if used + chars > limit:
                return False
            db.execute("INSERT INTO usage(at, chars) VALUES (?, ?)", (now, chars))
            return True
    except sqlite3.Error:
        return False


def start_batch(data_dir: Path, texts: list[str]):
    """Return a renderer only if allowlisted voice, explicit project and budget agree."""
    voice = os.getenv("SHORTS_CHIRP_VOICE", "").strip()
    project = os.getenv("SHORTS_CHIRP_QUOTA_PROJECT", "").strip()
    if voice not in _VOICES or not _PROJECT.fullmatch(project):
        return None
    try:
        limit = int(os.getenv("SHORTS_CHIRP_CHAR_LIMIT", "60000"))
    except ValueError:
        return None
    chars = sum(map(len, texts))
    if not (0 < chars <= limit <= _MAX_CHARS) or any(
        not text.strip() or len(text.encode("utf-8")) > 5000 for text in texts
    ):
        return None
    if not _reserve(data_dir, chars, limit):
        safe_print("  ℹ️ 쇼츠 Chirp 예산 한도 또는 장부 오류 — 로컬 음성 사용")
        return None

    remaining = Counter(texts)

    def render(text: str, output: Path) -> TTSResult:
        if remaining[text] < 1:
            raise ChirpUnavailable("unreserved narration")
        remaining[text] -= 1
        try:
            credentials, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"],
                quota_project_id=project,
            )
            if getattr(credentials, "quota_project_id", None) != project:
                raise ChirpUnavailable("unverified quota project")
            with AuthorizedSession(credentials) as session:
                response = session.post(
                    "https://texttospeech.googleapis.com/v1/text:synthesize",
                    json={
                        "input": {"text": text},
                        "voice": {"languageCode": "ko-KR", "name": voice},
                        "audioConfig": {"audioEncoding": "MP3"},
                    },
                    timeout=12,
                )
                response.raise_for_status()
                audio = base64.b64decode(response.json().get("audioContent", ""), validate=True)
                if not audio:
                    raise ChirpUnavailable("empty audio")
                output.write_bytes(audio)
        except Exception as exc:
            # Do not log OAuth details, billing account identifiers or response bodies.
            raise ChirpUnavailable(type(exc).__name__) from None
        return TTSResult(output, "google-chirp", voice, 1.0)

    return render
