"""Temporarily exclude auto-selected subjects whose artifacts failed."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path

from app.services.ai_opening_library import normalize_subject_key


def story_keys(topic: dict) -> set[str]:
    identity = topic.get("visual_identity") or {}
    queries = identity.get("exact_queries") if isinstance(identity, dict) else []
    fields = [*(queries if isinstance(queries, list) else []), topic.get("target_keyword")]
    keys = {
        normalize_subject_key(value.strip().removeprefix("exact:"))
        for value in fields if isinstance(value, str) and value.strip()
    } - {""}
    if not keys and isinstance(topic.get("topic"), str):
        keys = {normalize_subject_key(topic["topic"])} - {""}
    return keys


def mark_rejected_story(data_dir: Path, work_dir: Path, *, now=None) -> bool:
    try:
        topic = json.loads((work_dir / "topic.json").read_text(encoding="utf-8"))
        keys = story_keys(topic) if isinstance(topic, dict) else set()
        if not keys:
            return False
        directory = data_dir / "recovery" / "story_rejections"
        directory.mkdir(parents=True, exist_ok=True)
        timestamp = (now or datetime.now(timezone.utc)).timestamp()
        name = hashlib.sha256("\n".join(sorted(keys)).encode("utf-8")).hexdigest()
        target = directory / f"{name}.json"
        temporary = directory / f".{name}.{os.getpid()}.tmp"
        temporary.write_text(json.dumps({"keys": sorted(keys), "at": timestamp}), encoding="utf-8")
        temporary.replace(target)
        return True
    except (OSError, ValueError):
        return False


def rejected_story_keys(data_dir: Path, *, now=None) -> set[str]:
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(hours=36)
    result = set()
    for path in (data_dir / "recovery" / "story_rejections").glob("*.json"):
        try:
            marker = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(marker, dict) and float(marker["at"]) > cutoff.timestamp():
                result.update(key for key in marker["keys"] if isinstance(key, str))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return result
