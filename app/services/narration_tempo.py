"""Shared playback pace for Shorts scripts and rendering."""
import os

DEFAULT_SHORTS_TEMPO = 1.1


def story_playback_tempo() -> float:
    """Return the pitch-preserving target rate from TTS_SPEED."""
    try:
        tempo = float(os.getenv("TTS_SPEED", str(DEFAULT_SHORTS_TEMPO)))
    except ValueError:
        return DEFAULT_SHORTS_TEMPO
    return tempo if 0.8 <= tempo <= 1.5 else DEFAULT_SHORTS_TEMPO
