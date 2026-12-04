"""Evaluate the body timeline, not the number of encoded segments."""
from collections import defaultdict
import math


class VisualDiversityRejected(RuntimeError):
    """There was not enough distinct visual material to tell the story."""

    code = "visual_diversity"


PREFERRED_SHORTS_SOURCE_MIN = 6
PREFERRED_SHORTS_SOURCE_GOAL = 8


def _timeline_sources(sources: list[dict]):
    sources = [source for source in sources if isinstance(source, dict)]
    aliases = {}
    for source in sources:
        digest = source.get("content_sha256")
        if isinstance(digest, str) and len(digest) == 64:
            aliases.setdefault((source.get("provider"), source.get("media_id")), digest)
    durations = defaultdict(float)
    kinds = {}
    sequence = []
    for source in sources:
        try:
            seconds = float(source.get("duration_sec", 0))
        except (ValueError, TypeError):
            continue
        provider, media_id = source.get("provider"), source.get("media_id")
        if not math.isfinite(seconds) or seconds <= 0 or not media_id or provider in ("", None, "black_bg"):
            continue
        key = aliases.get((provider, media_id)) or (provider, media_id)
        durations[key] += seconds
        if kinds.get(key) != "image":
            kinds[key] = source.get("kind", "video" if provider.endswith("_video") else "image")
        if not sequence or sequence[-1] != key:
            sequence.append(key)
    return durations, kinds, sequence


def source_diversity_summary(sources: list[dict], video_seconds: float) -> dict:
    durations, _, _ = _timeline_sources(sources)
    result = {"unique_sources": len(durations)}
    if 40 <= video_seconds <= 60:
        result.update(
            preferred_min=PREFERRED_SHORTS_SOURCE_MIN,
            preferred_max=PREFERRED_SHORTS_SOURCE_GOAL,
            preferred_met=len(durations) >= PREFERRED_SHORTS_SOURCE_MIN,
        )
    return result


def visual_quality_failures(sources: list[dict], body_seconds: float) -> list[str]:
    if body_seconds < 25:
        return []
    durations, kinds, sequence = _timeline_sources(sources)

    failures = []
    if len(durations) < 4:
        failures.append("visual_too_few_sources")
    if sum(durations.values()) < body_seconds - 0.75:
        failures.append("visual_missing_coverage")
    if any(sec > body_seconds * 0.25 + 0.001 and kinds[key] == "image" for key, sec in durations.items()):
        failures.append("visual_source_overexposed")
    if any(a == c and b == d and a != b for a, b, c, d in zip(sequence, sequence[1:], sequence[2:], sequence[3:])):
        failures.append("visual_repeated_pair")
    return failures


def require_visual_quality(sources: list[dict], body_seconds: float) -> None:
    failures = visual_quality_failures(sources, body_seconds)
    if failures:
        raise VisualDiversityRejected("화면 자료 부족: " + ", ".join(failures))
