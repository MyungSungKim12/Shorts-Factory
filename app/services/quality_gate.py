"""YouTube 호출 전에 완성 영상과 제작 계약을 함께 검사한다."""
from __future__ import annotations

import hashlib
import json
import re
import os
from pathlib import Path

from app.services.media_probe import ffprobe_path_for, probe_video, validate_sample
from app.services.media_library import OpeningSourceRejected, exact_source_matches, opening_source_evidence
from app.services.shorts_visual_quality import VisualDiversityRejected, visual_quality_failures
from app.services.visual_relevance import ensure_visual_identity


def _spoken_title(title: str) -> str:
    return re.sub(r"[?!。]+$", "", (title or "").strip()).strip()


def _atomic_json(path: Path, value: dict) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    temporary.replace(path)


_ANIMAL_VISUAL_TERMS = (
    "animal", "animals", "wildlife", "turtle", "turtles", "sea turtle",
    "fish", "shark", "whale", "dolphin", "bird", "birds", "dog", "cat",
    "horse", "elephant", "lion", "bear", "reptile", "lizard", "snake",
)

_ANIMAL_STORY_TERMS = (
    "동물", "거북", "상어", "고래", "돌고래", "물고기", "새", "조류",
    "개", "고양이", "말", "코끼리", "사자", "곰", "파충류", "도마뱀", "뱀",
    "animal", "wildlife", "turtle", "shark", "whale", "dolphin",
)


def _normalized_text(*values: object) -> str:
    return " ".join(str(value or "").lower() for value in values)


def _contains_english_term(text: str, terms: tuple[str, ...]) -> bool:
    words = " ".join(re.findall(r"[a-z]+", text))
    return any(f" {term} " in f" {words} " for term in terms)


def _intro_visual_mismatch(script: dict, produce: dict) -> bool:
    """Reject obvious stock-footage subject drift before upload.

    Stock fallback is allowed, but the opening must not visually introduce a
    different subject family. The recurring failure this catches is a geology
    or fossil story opening on live animal footage such as sea turtles.
    """
    intro = produce.get("intro") if isinstance(produce.get("intro"), dict) else {}
    visual_source = (
        intro.get("visual_source")
        if isinstance(intro.get("visual_source"), dict)
        else {}
    )
    source_text = _normalized_text(
        visual_source.get("source_url"),
        visual_source.get("subject_evidence"),
        visual_source.get("title"),
        visual_source.get("description"),
    )
    if not source_text:
        return False

    story_text = _normalized_text(
        script.get("title"),
        script.get("hook"),
        script.get("description"),
        " ".join(str(tag) for tag in script.get("tags") or []),
    )
    source_is_animal = _contains_english_term(source_text, _ANIMAL_VISUAL_TERMS)
    story_is_animal = any(term in story_text for term in _ANIMAL_STORY_TERMS)
    fossil_context = any(term in story_text for term in ("화석", "fossil", "고대 생물"))
    live_animal_context = any(
        term in source_text
        for term in ("swimming", "running", "flying", "live animal", "wildlife")
    )
    if fossil_context and source_is_animal and live_animal_context:
        return True
    return source_is_animal and not story_is_animal and not fossil_context


def _verified_intro_source(work_dir: Path, visual_source: dict) -> str | None:
    try:
        topic = json.loads((work_dir / "topic.json").read_text(encoding="utf-8"))
        identity = ensure_visual_identity(topic)["visual_identity"]
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    return opening_source_evidence(identity, visual_source)


def _same_hook_source(intro: dict, sources: list) -> bool:
    first = next((shot for shot in sources if isinstance(shot, dict) and shot.get("shot") == 1), {})
    visual = intro.get("visual_source") or {}
    return first.get("scene") == intro.get("scene_n") and all(
        first.get(key) and first[key] == visual.get(key)
        for key in ("provider", "media_id", "source_url")
    )


def validate_upload_package(
    work_dir: Path, ffmpeg_path: str, *, require_verified_opening: bool = False,
) -> dict:
    work_dir = Path(work_dir)
    script_path = work_dir / "script.json"
    produce_path = work_dir / "produce_log.json"
    output_path = work_dir / "output.mp4"
    for required in (script_path, produce_path, output_path):
        if not required.is_file():
            raise RuntimeError(f"업로드 품질검사 필수 파일 없음: {required.name}")

    script_bytes = script_path.read_bytes()
    script = json.loads(script_bytes.decode("utf-8"))
    produce = json.loads(produce_path.read_text(encoding="utf-8"))
    report = probe_video(output_path, ffprobe_path_for(ffmpeg_path))
    failures = validate_sample(report)

    expected_hash = hashlib.sha256(script_bytes).hexdigest()
    if produce.get("script_sha256") != expected_hash:
        failures.append("script_hash")

    intro = produce.get("intro") or {}
    intro_mode = intro.get("mode")
    if intro_mode == "hook_narration":
        first_scene = (script.get("scenes") or [{}])[0]
        narration = first_scene.get("narration")
        if not narration or intro.get("text") != narration or intro.get("scene_n") != first_scene.get("n"):
            failures.append("intro_text")
        if intro.get("start_sec") != 0 or intro.get("body_start") != 0:
            failures.append("intro_timing")
    elif intro_mode is not None:
        failures.append("intro_mode")
    elif intro.get("text") != _spoken_title(script.get("title", "")):
        failures.append("intro_text")

    cta_log = produce.get("cta") or {}
    cta_text = (script.get("cta") or "").strip()
    close_text = ""
    if script.get("scenes"):
        close_text = (script["scenes"][-1].get("narration") or "").strip()
    close_has_cta = "구독" in close_text and "좋아요" in close_text
    embedded = bool(cta_log.get("embedded_in_body"))
    separate_audio = float(cta_log.get("audio_duration") or 0) > 0
    if (embedded or close_has_cta) and separate_audio:
        failures.append("cta_duplicate")
    if separate_audio and cta_log.get("text") != cta_text:
        failures.append("cta_text")
    if separate_audio and not ("구독" in cta_text and "좋아요" in cta_text):
        failures.append("cta_actions")

    visual_relevance = produce.get("visual_relevance") or {}
    sources = produce.get("sources") if isinstance(produce.get("sources"), list) else []
    exact_sources = {
        f"{source.get('provider', '')}:{source.get('media_id', '')}"
        for source in sources
        if isinstance(source, dict) and exact_source_matches(source)
    }
    invalid_exact_sources = [
        source
        for source in sources
        if isinstance(source, dict)
        and source.get("exact_match")
        and not exact_source_matches(source)
    ]
    opening_strategy = visual_relevance.get("opening_strategy")
    ai_generation = intro.get("ai_generation") or {}
    strict_opening = require_verified_opening or visual_relevance.get("opening_policy") == "verified_subject"
    intro_source = intro.get("visual_source") or {}
    opening_evidence = None
    if strict_opening:
        opening_evidence = _verified_intro_source(work_dir, intro_source)
        if intro_mode == "hook_narration" and not _same_hook_source(intro, sources):
            opening_evidence = None
        if not opening_evidence:
            failures.append(OpeningSourceRejected.code)
    if opening_strategy in {"ai_library", "vertex_veo_image"}:
        required_ai_fields = (
            ai_generation.get("provider") == "vertex_veo",
            ai_generation.get("status") == "ready",
            bool(ai_generation.get("asset_id")),
            bool(ai_generation.get("subject_key")),
            bool(ai_generation.get("reference_source_url")),
        )
        if not all(required_ai_fields):
            failures.append("ai_opening_provenance")
        if strict_opening:
            # A verified reference proves the identity of an original photo,
            # not what appears in a generated video derived from it.
            failures.append(OpeningSourceRejected.code)
    controlled_stock_fallback = (
        opening_strategy == "stock_after_veo_failure"
        and ai_generation.get("provider") == "vertex_veo"
        and ai_generation.get("status") == "failed"
        and bool(ai_generation.get("error"))
    )
    controlled_exact_fallback = (
        opening_strategy == "stock_after_exact_failure"
        and ai_generation.get("status") == "skipped_unverified_real_subject"
        and bool(ai_generation.get("exact_media_error"))
    )
    if (
        not strict_opening
        and visual_relevance.get("required_exact")
        and not exact_sources
        and not controlled_stock_fallback
        and not controlled_exact_fallback
    ):
        failures.append("visual_exact_source")
    if (
        int(visual_relevance.get("unrelated_fallback_count") or 0) != 0
        or invalid_exact_sources
    ):
        failures.append("visual_unrelated_fallback")
    if _intro_visual_mismatch(script, produce):
        failures.append("visual_intro_mismatch")
    visual_failures = []
    if visual_relevance.get("source_manifest_version") == 1 or (
        strict_opening and intro_mode == "hook_narration"
    ):
        body_duration = max(0.0, float(report.get("duration") or 0) - float(cta_log.get("audio_duration") or 0))
        visual_failures = visual_quality_failures(
            [source for source in sources if isinstance(source, dict)], body_duration
        )
        failures.extend(visual_failures)

    result = {
        "passed": not failures,
        "failures": list(dict.fromkeys(failures)),
        "report": report,
    }
    if strict_opening:
        result["opening_evidence"] = opening_evidence
    produce["quality_gate"] = result
    _atomic_json(produce_path, produce)
    if result["failures"]:
        if OpeningSourceRejected.code in result["failures"]:
            raise OpeningSourceRejected(
                "업로드 품질검사 실패: " + ", ".join(result["failures"])
            )
        if visual_failures:
            raise VisualDiversityRejected("업로드 품질검사 실패: " + ", ".join(result["failures"]))
        raise RuntimeError(
            "업로드 품질검사 실패: " + ", ".join(result["failures"])
        )
    return result

