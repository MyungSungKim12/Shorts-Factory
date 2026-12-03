"""Human-verified Shorts packages available without LLM or media-provider calls."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

from app.models import validate_script, validate_topic
from app.services.research_feedback import topic_duplicate_reason
from app.services.shorts_visual_quality import VisualDiversityRejected
from app.services.story_rejections import mark_rejected_story, rejected_story_keys, story_keys

CATALOG_PATH = Path(__file__).resolve().parents[2] / "config" / "shorts_reserve.json"
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
_IMAGE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\.(?:jpg|png)\Z")
_HOSTS = (
    "commons.wikimedia.org", "nps.gov", "usgs.gov", "nasa.gov",
    "fhwa.dot.gov", "vdot.virginia.gov", "dot.gov", "caltech.edu",
    "dir.ca.gov", "nyc.gov", "journals.aps.org",
)


class ReserveUnavailable(ValueError):
    """A locally curated package is incomplete or no longer valid."""


def _source_url(value: object) -> bool:
    url = urlsplit(str(value or ""))
    host = (url.hostname or "").lower()
    return url.scheme == "https" and not url.username and not url.password and bool(
        url.path.strip("/") and any(host == allow or host.endswith("." + allow) for allow in _HOSTS)
    )


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _entries() -> list:
    try:
        data = _json(CATALOG_PATH)
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _validated_card(entry: dict) -> dict:
    reserve_id = entry["id"]
    if not isinstance(reserve_id, str) or not _ID.fullmatch(reserve_id):
        raise ReserveUnavailable("invalid reserve id")
    if "narrations" in entry:
        subject = entry["subject"]
        queries = entry["queries"]
        facts = [dict(zip(("claim", "value", "source", "source_url"), fact, strict=True))
                 for fact in entry["facts"]]
        roles = ("hook", "context", "problem", "mechanism", "mechanism", "payoff", "payoff", "close")
        topic_payload = {
            "format": "story", "topic": entry["title"], "category": entry["category"],
            "hook_angle": entry["narrations"][0], "target_keyword": subject,
            "core_question": entry["question"], "interest_score": 26,
            "selection_reason": "첫 화면과 핵심 답을 실제 자료로 설명할 수 있는 편집 확인 소재",
            "facts": facts, "visual_plan": [{"beat": "hook", "keywords": queries}],
            "visual_identity": {"exact_queries": [f"exact:{subject}"], "safe_fallbacks": queries,
                                "required_exact": True},
            "verification_method": "verified_cache", "verified_at": entry["verified_at"],
        }
        links = "\n".join(f"{fact['source']}: {fact['source_url']}" for fact in facts)
        script_payload = {
            "format": "story", "title": entry["title"], "hook": entry["narrations"][0],
            "description": f"{entry['question']}\n\n사실 확인 자료\n{links}",
            "tags": entry["tags"], "total_duration_sec": 64,
            "cta": "이런 이야기가 더 궁금하면, 구독과 좋아요 눌러 주세요.",
            "scenes": [{"n": i, "role": role, "narration": text, "visuals": queries, "duration_sec": 8}
                       for i, (role, text) in enumerate(zip(roles, entry["narrations"], strict=True), 1)],
        }
    else:
        topic_payload, script_payload = entry["topic"], entry["script"]
    topic = validate_topic(topic_payload, "story")
    script = validate_script(script_payload, "story")
    if not topic.get("visual_identity", {}).get("required_exact"):
        raise ReserveUnavailable("reserve requires visual subject identity")
    urls = {fact["source_url"] for fact in topic["facts"]}
    if len(urls) < 2 or not all(_source_url(url) for url in urls):
        raise ReserveUnavailable("reserve requires two approved sources")
    scene_text = " ".join(scene["narration"] for scene in script["scenes"])
    if (
        script["hook"] != script["scenes"][0]["narration"]
        or not 320 <= sum(len(scene["narration"]) for scene in script["scenes"]) <= 440
        or len(script["scenes"]) < 8
        or not re.search(r"[가-힣]", scene_text)
        or re.search(r"[A-Za-z]+(?:\s+[A-Za-z]+){2,}", scene_text)
        or not all(word in script["cta"] for word in ("구독", "좋아요"))
    ):
        raise ReserveUnavailable("invalid curated Korean script")
    topic["curated_reserve_id"] = reserve_id
    topic["verification_method"] = "verified_cache"
    script["writer_mode"] = "curated_reserve"
    return {"id": reserve_id, "topic": topic, "script": script, "media": entry["media"]}


def _verified_media(data_dir: Path, card: dict) -> list[tuple[Path, dict]]:
    base = Path(data_dir) / "media" / "shorts_reserve" / card["id"]
    hashes, media = set(), []
    for shot in card["media"]:
        name = shot.get("filename") or ""
        if not _IMAGE.fullmatch(name) or not _source_url(shot.get("source_url")):
            raise ReserveUnavailable("invalid reserve visual provenance")
        if not shot.get("credit") or not shot.get("license"):
            raise ReserveUnavailable("missing reserve visual rights")
        path = base / name
        if not path.is_file() or path.is_symlink() or not 0 < path.stat().st_size <= 20_000_000:
            raise ReserveUnavailable(f"reserve visual missing: {name}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != shot.get("sha256") or digest in hashes:
            raise ReserveUnavailable(f"reserve visual hash mismatch or duplicate: {name}")
        hashes.add(digest)
        with Image.open(path) as image:
            if image.format not in {"JPEG", "PNG"} or min(image.size) < 300:
                raise ReserveUnavailable(f"unsupported reserve visual: {name}")
            width, height = image.size
            image.verify()
        subject = card["topic"]["target_keyword"]
        media.append((path, {
            "provider": "curated_reserve", "media_id": f"{card['id']}/{name}",
            "source_url": shot["source_url"], "license": shot["license"],
            "attribution": shot["credit"], "subject_evidence": subject,
            "asset_title": shot.get("title") or subject,
            "exact_match": True, "verified_subject": True, "keyword": subject,
            "width": width, "height": height, "fallback": False,
        }))
    if len(media) < 4:
        raise ReserveUnavailable("reserve requires four distinct proof visuals")
    return media


def load_reserve_media(data_dir: Path, topic: dict) -> list[tuple[Path, dict]]:
    reserve_id = topic.get("curated_reserve_id")
    if reserve_id is None:
        return []
    try:
        entry = next(item for item in _entries() if isinstance(item, dict) and item.get("id") == reserve_id)
        card = _validated_card(entry)
        if any(topic.get(k) != card["topic"][k] for k in ("topic", "target_keyword", "visual_identity")):
            raise ReserveUnavailable("reserve topic does not match its curated manifest")
        return _verified_media(data_dir, card)
    except (StopIteration, OSError, KeyError, TypeError, ValueError) as exc:
        raise ReserveUnavailable(f"reserve visual package unavailable: {reserve_id}") from exc


def _used(data_dir: Path, run_id: str | None) -> tuple[set[str], set[str]]:
    titles: set[str] = set()
    claimed: set[str] = set()
    db_path = data_dir / "videos.sqlite"
    if db_path.is_file():
        from contextlib import closing
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(videos)")}
            if {"title", "status"}.issubset(columns):
                topic_column = "topic" if "topic" in columns else "NULL"
                for values in db.execute(f"SELECT title, {topic_column} FROM videos WHERE status = 'uploaded'"):
                    titles.update(str(value) for value in values if value)
    for marker in (data_dir / "work").glob("*/topic.json"):
        if marker.parent.name == run_id:
            continue
        try:
            topic = _json(marker)
            if isinstance(topic, dict) and topic.get("curated_reserve_id"):
                claimed.add(str(topic["curated_reserve_id"]))
        except (OSError, ValueError):
            continue
    return titles, claimed


def ready_cards(data_dir: Path, *, run_id: str | None = None) -> list[dict]:
    candidates = _entries()
    if not candidates:
        return []
    titles, claimed = _used(Path(data_dir), run_id)
    delayed = rejected_story_keys(Path(data_dir))
    ready = []
    for item in candidates:
        try:
            card = _validated_card(item)
            if (
                card["id"] in claimed or card["script"]["title"] in titles
                or card["topic"]["topic"] in titles
                or topic_duplicate_reason(card["topic"], sorted(titles))
                or story_keys(card["topic"]) & delayed
            ):
                continue
            _verified_media(data_dir, card)
        except (OSError, KeyError, TypeError, ValueError):
            continue
        ready.append(card)
    return ready


def install_card(card: dict, work_dir: Path) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    for key in ("topic", "script"):
        target = work_dir / f"{key}.json"
        temporary = target.with_suffix(".json.reserve-tmp")
        temporary.write_text(json.dumps(card[key], ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(target)


def can_use_reserve(error: Exception) -> bool:
    if getattr(error, "prebuild_stage", None) == "researcher":
        return isinstance(error, (RuntimeError, ValueError))
    from app.services.media_library import OpeningSourceRejected
    from app.agents.writer import StoryScriptUnavailable
    return isinstance(error, (OpeningSourceRejected, StoryScriptUnavailable, ReserveUnavailable,
                              VisualDiversityRejected)) or (
        isinstance(error, RuntimeError) and "daily quota" in str(error).lower()
    )


def is_subject_rejection(error: Exception) -> bool:
    from app.services.media_library import OpeningSourceRejected
    from app.agents.writer import StoryScriptUnavailable
    return isinstance(error, (OpeningSourceRejected, StoryScriptUnavailable, VisualDiversityRejected))


def prepare_with_reserve(data_dir: Path, staging: Path, run_id: str, build) -> tuple[Path, dict]:
    """Skip failed topics; try at most two curated cards and one other normal candidate."""
    try:
        return staging, build(staging, None)
    except Exception as error:
        if not can_use_reserve(error):
            raise
        last = error
    retry_new_subject = is_subject_rejection(last) and mark_rejected_story(data_dir, staging)
    cards = ready_cards(data_dir, run_id=run_id)
    for n, card in enumerate(cards[:2], 1):
        target = staging.with_name(f"{staging.name}-reserve-{n}")
        install_card(card, target)
        try:
            return target, build(target, card)
        except Exception as error:
            if not can_use_reserve(error):
                raise
            last = error
            if is_subject_rejection(error):
                mark_rejected_story(data_dir, target)
    if retry_new_subject:
        target = staging.with_name(f"{staging.name}-reselect")
        try:
            return target, build(target, None)
        except Exception as error:
            if is_subject_rejection(error):
                mark_rejected_story(data_dir, target)
            raise
    raise last
