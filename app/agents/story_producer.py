"""단일 소재 스토리형 Shorts 렌더러."""
import hashlib
import html
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from app.console import safe_print
from app.services.ai_opening_library import (
    AiOpeningLibrary,
    build_opening_derivative,
    normalize_subject_key,
    validate_ai_opening,
)
from app.services.media_library import (
    OpeningSourceRejected,
    exact_source_matches,
    fetch_required_exact_media,
    fetch_story_media,
    opening_source_evidence,
)
from app.services.media_probe import shorts_max_duration
from app.services.narration_tempo import story_playback_tempo
from app.services.process_runner import run_checked
from app.services.shorts_reserve import load_reserve_media
from app.services.shorts_visual_quality import (
    PREFERRED_SHORTS_SOURCE_GOAL, require_visual_quality, source_diversity_summary,
)
from app.services.temp_cleanup import mark_temp_owner
from app.services.tts import TTSResult, synthesize
from app.services import shorts_chirp
from app.services.visual_relevance import ensure_visual_identity, story_scene_queries
from app.services.vertex_video import generate_opening_video


DEFAULT_STORY_CTA = "이런 이야기가 더 궁금하다면, 구독과 좋아요 부탁드립니다."
PRESERVE_FULL_IMAGE_PROVIDERS = {"wikimedia_image", "nasa_image", "curated_reserve"}


STORY_LAYOUT = {
    "canvas_width": 1080,
    "canvas_height": 1920,
    "top_band": 260,
    "video_height": 1330,
    "bottom_band": 330,
}


def _select_opening_source(
    identity: dict,
    topic: dict,
    data_dir: Path,
    temp_dir: Path,
    used_ids: set[str],
    *,
    ffmpeg_path: str,
    run_id: str,
    library: AiOpeningLibrary | None = None,
    generator=None,
    validator=None,
    derivative_builder=None,
    strict_opening: bool = False,
) -> dict:
    """자동 제작은 원본 화면으로 시작하고, 수동은 검증된 AI 재현도 허용한다."""
    result = {
        "required_media": None,
        "required_metadata": {},
        "ai_media": None,
        "ai_generation": None,
        "strategy": "stock_only",
    }
    if not identity.get("required_exact"):
        return result
    queries = identity.get("exact_queries") or []
    subject = str(queries[0] if queries else topic.get("topic") or "").removeprefix(
        "exact:"
    ).strip()
    subject_key = normalize_subject_key(subject)
    library = library or AiOpeningLibrary(Path(data_dir))
    generator = generator or generate_opening_video
    validator = validator or validate_ai_opening
    derivative_builder = derivative_builder or build_opening_derivative

    reusable = library.find_reusable_asset(subject_key)
    metadata = dict(reusable.source_metadata) if reusable is not None else {}
    if reusable is not None and (
        not strict_opening or (
            opening_source_evidence(identity, metadata) == "wikimedia_exact"
            and reusable.source_url == metadata.get("source_url")
        )
    ):
        if strict_opening:
            return {
                **result, "required_media": reusable.reference_path,
                "required_metadata": metadata, "strategy": "verified_reference_only",
            }
        library.mark_asset_used(reusable.asset_id, run_id)
        metadata.update(
            ai_asset_id=reusable.asset_id,
            ai_reference=True,
            exact_match=True,
        )
        result.update(
            required_media=reusable.reference_path,
            required_metadata=metadata,
            ai_media=reusable.opening_path,
            strategy="ai_library",
            ai_generation={
                "provider": "vertex_veo",
                "status": "ready",
                "asset_id": reusable.asset_id,
                "subject_key": subject_key,
                "model": reusable.model,
                "reused": True,
                "reference_source_url": reusable.source_url,
            },
        )
        return result

    try:
        media, metadata = fetch_required_exact_media(
            identity, temp_dir / "required-exact", used_ids,
            **({"verify_opening": True} if strict_opening else {}),
        )
    except RuntimeError as exc:
        exact_error = " ".join(str(exc).split())[:300]
        result.update(
            strategy="stock_after_exact_failure",
            ai_generation={
                "provider": "vertex_veo",
                "status": "skipped_unverified_real_subject",
                "subject_key": subject_key,
                "exact_media_error": exact_error,
            },
        )
        return result

    if strict_opening:
        return {
            **result, "required_media": media, "required_metadata": metadata,
            "strategy": "verified_reference_only",
        }

    try:
        candidate_count = min(2, max(1, int(os.getenv("VEO_CANDIDATES", "1"))))
    except ValueError:
        candidate_count = 1
    prompt = "verified image with identity-preserving minimal motion"
    ready_candidates = []
    errors = []
    first_reference = None
    for candidate_index in range(candidate_count):
        asset_id, asset_dir = library.create_asset_workspace(subject_key)
        suffix = Path(media).suffix.lower() or ".jpg"
        reference = asset_dir / f"reference{suffix}"
        master = asset_dir / "master.mp4"
        opening = asset_dir / "opening.mp4"
        shutil.copy2(media, reference)
        first_reference = first_reference or reference
        model = ""
        validation = {}
        try:
            generated = generator(reference, master, subject)
            model = generated.model
            validation = validator(reference, master, ffmpeg_path=ffmpeg_path)
            if not validation.get("passed"):
                raise RuntimeError(
                    "AI opening validation failed: "
                    + ", ".join(validation.get("failures") or ["unknown"])
                )
            derivative_builder(master, opening, ffmpeg_path=ffmpeg_path)
            asset = library.register_asset(metadata={
                "asset_id": asset_id,
                "subject_key": subject_key,
                "reuse_scope": "exact_subject",
                "status": "ready",
                "reference_path": str(reference),
                "master_path": str(master),
                "opening_path": str(opening),
                "source_url": metadata.get("source_url", ""),
                "license": metadata.get("license", ""),
                "source_metadata": metadata,
                "model": model,
                "prompt": prompt,
                "validation": validation,
            })
            report = validation.get("report") or {}
            distance = report.get("reference_frame_distance")
            distance = float(distance) if isinstance(distance, (int, float)) else 9999.0
            dark_ratio = float(report.get("dark_content_ratio") or 0.0)
            ready_candidates.append(
                (distance, dark_ratio, candidate_index, asset, generated, validation)
            )
        except Exception as exc:
            error = " ".join(str(exc).split())[:500]
            errors.append(error)
            library.register_asset(metadata={
                "asset_id": asset_id,
                "subject_key": subject_key,
                "reuse_scope": "exact_subject",
                "status": "rejected",
                "reference_path": str(reference),
                "master_path": str(master),
                "opening_path": str(opening),
                "source_url": metadata.get("source_url", ""),
                "license": metadata.get("license", ""),
                "source_metadata": metadata,
                "model": model,
                "prompt": prompt,
                "validation": validation,
                "error": error,
            })

    persistent_metadata = dict(metadata)
    result.update(
        required_media=first_reference,
        required_metadata=persistent_metadata,
        strategy="exact_stock",
    )
    if ready_candidates:
        _, _, _, asset, generated, validation = min(
            ready_candidates, key=lambda item: (item[0], item[1], item[2])
        )
        persistent_metadata["ai_asset_id"] = asset.asset_id
        result["required_media"] = asset.reference_path
        result["required_metadata"] = persistent_metadata
        library.mark_asset_used(asset.asset_id, run_id)
        result.update(
            ai_media=asset.opening_path,
            strategy="vertex_veo_image",
            ai_generation={
                "provider": "vertex_veo",
                "status": "ready",
                "asset_id": asset.asset_id,
                "subject_key": subject_key,
                "model": generated.model,
                "duration_sec": generated.duration_sec,
                "estimated_cost_usd": sum(
                    item[4].estimated_cost_usd for item in ready_candidates
                ),
                "candidate_count": candidate_count,
                "ready_candidate_count": len(ready_candidates),
                "reused": False,
                "validation": validation,
                "reference_source_url": metadata.get("source_url", ""),
            },
        )
    else:
        error = " | ".join(errors)[:500] or "Veo candidate generation failed"
        result.update(
            strategy="stock_after_veo_failure",
            ai_generation={
                "provider": "vertex_veo",
                "status": "failed",
                "subject_key": subject_key,
                "candidate_count": candidate_count,
                "error": error,
                "reference_source_url": metadata.get("source_url", ""),
            },
        )
    return result


def _opening_segment_durations(
    intro_duration: float,
    has_ai: bool,
    max_ai_duration: float,
) -> tuple[float, float]:
    total = max(0.0, float(intro_duration))
    if not has_ai:
        return 0.0, round(total, 3)
    ai_duration = min(total, max(0.0, float(max_ai_duration)))
    return round(ai_duration, 3), round(total - ai_duration, 3)


def normalize_story_cta(value: str | None) -> tuple[str, bool]:
    """주제 맞춤 CTA가 두 행동을 모두 포함하지 않으면 안전한 기본 문구를 쓴다."""
    text = (value or "").strip()
    if "구독" not in text or "좋아요" not in text:
        return DEFAULT_STORY_CTA, True
    return text, False


def build_story_cta_plan(script: dict) -> dict:
    """Keep exactly one CTA, even when the model already put it in the close scene."""
    text, fallback_used = normalize_story_cta(script.get("cta"))
    scenes = script.get("scenes") or []
    close_narration = (scenes[-1].get("narration") or "") if scenes else ""
    embedded = text in close_narration or (
        "구독" in close_narration and "좋아요" in close_narration
    )
    return {
        "text": text,
        "fallback_used": fallback_used,
        "embedded_in_body": embedded,
        "append": not embedded,
    }


def build_cta_timing(body_duration: float, audio_duration: float) -> dict[str, float]:
    """본문 직후 CTA를 배치하고 최종 Shorts 길이 범위를 검증한다."""
    start = round(float(body_duration), 3)
    end = round(start + float(audio_duration), 3)
    max_duration = shorts_max_duration()
    if end > max_duration:
        raise RuntimeError(
            f"CTA 포함 최종 길이 {end:.1f}초로 {max_duration}초 초과"
        )
    return {"start": start, "end": end, "total_duration": end}


def build_story_timing(
    intro_audio_duration: float,
    body_duration: float,
    cta_audio_duration: float,
    padding: float = 0.15,
) -> dict[str, float]:
    """Place the spoken title before the body and validate the final Shorts length."""
    intro_duration = round(float(intro_audio_duration) + float(padding), 3)
    body_start = intro_duration
    cta_start = round(body_start + float(body_duration), 3)
    cta_end = round(cta_start + float(cta_audio_duration), 3)
    max_duration = shorts_max_duration()
    if cta_end > max_duration:
        raise RuntimeError(
            f"인트로·CTA 포함 최종 길이 {cta_end:.1f}초로 {max_duration}초 초과"
        )
    return {
        "intro_duration": intro_duration,
        "body_start": body_start,
        "cta_start": cta_start,
        "cta_end": cta_end,
        "total_duration": cta_end,
    }


def _retime_audio(source: Path, tempo: float, ffmpeg_path: str) -> None:
    """Retime narration without changing pitch, then atomically replace the WAV."""
    output = source.with_name(f".{source.stem}.retimed{source.suffix}")
    try:
        run_checked(
            [
                ffmpeg_path,
                "-y",
                "-i",
                str(source),
                "-filter:a",
                f"atempo={tempo:.6f},alimiter=limit=0.841395",
                "-c:a",
                "pcm_s16le",
                str(output),
            ],
            timeout=180,
        )
        output.replace(source)
    finally:
        output.unlink(missing_ok=True)


def _retime_story_narrations(
    intro: Path | None,
    intro_result: TTSResult | None,
    scenes: dict[int, Path],
    scene_results: dict[int, TTSResult],
    cta: Path | None,
    cta_result: TTSResult | None,
    target_rate: float,
    ffmpeg_path: str,
) -> dict[str, float]:
    """Reach one target rate without accelerating native-speed audio twice."""
    adjustments = {}
    if intro is not None and intro_result is not None:
        adjustments["intro"] = _post_tempo(target_rate, intro_result)
    for scene_number, result in scene_results.items():
        adjustments[f"scene_{scene_number}"] = _post_tempo(target_rate, result)
    if cta is not None and cta_result is not None:
        adjustments["cta"] = _post_tempo(target_rate, cta_result)

    if intro is not None and not math.isclose(adjustments.get("intro", 1.0), 1.0, abs_tol=0.01):
        _retime_audio(intro, adjustments["intro"], ffmpeg_path)
    for scene_number, narration in scenes.items():
        tempo = adjustments[f"scene_{scene_number}"]
        if not math.isclose(tempo, 1.0, abs_tol=0.01):
            _retime_audio(narration, tempo, ffmpeg_path)
    if cta is not None and "cta" in adjustments:
        if not math.isclose(adjustments["cta"], 1.0, abs_tol=0.01):
            _retime_audio(cta, adjustments["cta"], ffmpeg_path)
    return adjustments


def _post_tempo(target_rate: float, result: TTSResult) -> float:
    """Return the pitch-preserving adjustment still needed after synthesis."""
    try:
        native_rate = float(result.speaking_rate)
    except (TypeError, ValueError):
        native_rate = 1.0
    if native_rate <= 0:
        native_rate = 1.0
    tempo = float(target_rate) / native_rate
    if not 0.8 <= tempo <= 1.5:
        raise RuntimeError(
            f"TTS 후처리 속도 {tempo:.3f}이 안전 범위(0.8~1.5)를 벗어났습니다"
        )
    return round(tempo, 6)


def _narration_target_lufs() -> float:
    try:
        target = float(os.getenv("NARRATION_TARGET_LUFS", "-16"))
    except ValueError:
        return -16.0
    return target if -24.0 <= target <= -12.0 else -16.0


def _normalize_narration(source: Path, ffmpeg_path: str) -> None:
    """각 TTS 조각을 같은 체감 음량으로 맞춘 뒤 원본 WAV를 교체한다."""
    output = source.with_name(f".{source.stem}.normalized{source.suffix}")
    target = _narration_target_lufs()
    try:
        run_checked(
            [
                ffmpeg_path,
                "-y",
                "-i",
                str(source),
                "-filter:a",
                f"loudnorm=I={target:.1f}:LRA=7:TP=-1.5",
                "-c:a",
                "pcm_s16le",
                str(output),
            ],
            timeout=180,
        )
        output.replace(source)
    finally:
        output.unlink(missing_ok=True)


def _narration_duration_is_plausible(text: str, duration: float) -> bool:
    """Reject likely Gemini repetitions before they can distort scene/subtitle timing."""
    spoken_units = len(re.sub(r"[\s.,!?;:'\"…·()\[\]{}]", "", str(text)))
    maximum = max(2.5, spoken_units * 0.25 + 1.0)
    return 0 < float(duration) <= maximum


def _prepare_narration(
    text: str,
    raw_output: Path,
    wav_output: Path,
    ffmpeg_path: str,
    *,
    ssml: str | None = None,
    local_only: bool = False,
    cloud=None,
    local_rate: float | None = None,
):
    """Create one exact narration; retry with local Supertonic if audio repeats."""
    for provider in ((None,) if cloud else (("supertonic",) if local_only else (None, "supertonic"))):
        opts = {"local_rate": local_rate} if local_rate is not None else {}
        if cloud:
            result = cloud(text, raw_output)
        else:
            result = synthesize(text, raw_output, provider=provider, ssml=ssml, **opts)
        _trim_narration(raw_output, wav_output, ffmpeg_path)
        duration = _duration(wav_output, ffmpeg_path)
        if _narration_duration_is_plausible(text, duration):
            return result, duration
        retry = " → Supertonic 재생성" if provider is None and not cloud else ""
        safe_print(f"  ⚠️ 반복 발화 의심 음성 폐기: {duration:.2f}초, {result.provider}{retry}")
    raise RuntimeError("반복 발화로 의심되는 비정상 길이의 음성이 재생성 후에도 남았습니다")


def _prepare_story_track(data_dir, directory, jobs, ffmpeg_path, *, local_only):
    """Never splice two different voices into a single video's narration."""
    tempo = story_playback_tempo()
    try:
        local_rate = float(os.getenv("SHORTS_LOCAL_NATIVE_RATE", ""))
    except ValueError:
        local_rate = None

    def build(cloud=None, force_local=False):
        track = {}
        for key, text in jobs.items():
            suffix = str(key).zfill(2) if isinstance(key, int) else key
            raw = directory / f"narration-{suffix}-raw.mp3"
            wav = directory / f"narration-{suffix}.wav"
            options = {"cloud": cloud} if cloud else {}
            if local_rate is not None and not cloud:
                options["local_rate"] = local_rate
            result, duration = _prepare_narration(
                text, raw, wav, ffmpeg_path, ssml=_tts_ssml(text),
                local_only=local_only or force_local, **options,
            )
            track[key] = wav, result, duration
        return track

    cloud = None if local_only else shorts_chirp.start_batch(data_dir, list(jobs.values()))
    if cloud is not None:
        try:
            return build(cloud=cloud), tempo
        except (OSError, RuntimeError, ValueError) as exc:
            safe_print(f"  ⚠️ 쇼츠 Chirp 음성 중단 ({type(exc).__name__}) — 전체 로컬 음성 재생성")
            return build(force_local=True), tempo
    # If cloud was explicitly configured yet unavailable, do not fall into a
    # different hosted provider chosen by a legacy, shared setting.
    force_local = bool(os.getenv("SHORTS_CHIRP_VOICE", "").strip())
    return build(force_local=force_local), tempo


def _scene_duration(
    planned_duration: float,
    audio_duration: float,
    padding: float = 0.06,
) -> float:
    """Keep scene cuts aligned to cleaned narration, not model estimates."""
    _ = planned_duration
    return round(float(audio_duration) + float(padding), 3)


ROLE_SHOT_RANGES = {
    "hook": (1.8, 2.2),
    "context": (2.4, 3.2),
    "problem": (2.4, 3.2),
    "mechanism": (2.2, 3.0),
    "payoff": (2.0, 2.8),
    "close": (2.5, 3.5),
}


def _shot_duration_range(role: str) -> tuple[float, float]:
    return ROLE_SHOT_RANGES.get(role, (2.2, 3.0))


def _spoken_intro(title: str) -> str:
    return re.sub(r"[?!。]+$", "", str(title)).strip()


def _intro_pause_ssml(title: str) -> str | None:
    """본문 억양은 건드리지 않고 제목의 쉼표에만 명확한 휴지를 넣는다."""
    parts = [part.strip() for part in str(title).split(",")]
    if len(parts) < 2 or any(not part for part in parts):
        return None
    pause = '<break time="250ms"/>'
    return "<speak>" + pause.join(html.escape(part) for part in parts) + "</speak>"


def _scene_shots(scene: dict, duration: float | None = None) -> list[dict]:
    visuals = [value.strip() for value in scene.get("visuals", []) if value.strip()]
    if not visuals:
        visuals = ["natural landscape"]
    total = float(duration if duration is not None else scene.get("duration_sec", 4))
    minimum, maximum = _shot_duration_range(scene.get("role", "context"))
    count = max(len(visuals), math.ceil(total / maximum))
    while count > 1 and total / count < minimum:
        count -= 1
    seconds = total / count
    shots = []
    remaining = total
    for index in range(count):
        shot_duration = seconds if index < count - 1 else remaining
        shots.append({
            "scene_n": scene["n"],
            "role": scene.get("role", "context"),
            "keyword": visuals[index % len(visuals)],
            "duration_sec": round(shot_duration, 3),
        })
        remaining -= shot_duration
    return shots


def build_shot_plan(script: dict) -> list[dict]:
    """각 비트를 2~4초 시각 샷으로 나눈다."""
    shots = []
    for scene in script.get("scenes", []):
        shots.extend(_scene_shots(scene))
    for shot_n, shot in enumerate(shots, start=1):
        shot["shot_n"] = shot_n
    return shots


def build_visual_relevance(identity: dict, sources: list[dict], queries: dict) -> dict:
    """Summarize whether the rendered shots retained the verified subject."""
    exact_sources = {
        f"{source.get('provider', '')}:{source.get('media_id', '')}"
        for source in sources
        if exact_source_matches(source)
    }
    invalid_exact_sources = {
        f"{source.get('provider', '')}:{source.get('media_id', '')}"
        for source in sources
        if source.get("exact_match") and not exact_source_matches(source)
    }
    generic_fallback_count = sum(
        1
        for source in sources
        if not source.get("exact_match") and source.get("provider") != "black_bg"
    )
    return {
        "required_exact": bool(identity.get("required_exact")),
        "exact_source_count": len(exact_sources),
        "generic_fallback_count": generic_fallback_count,
        "unrelated_fallback_count": len(invalid_exact_sources),
        "queries": {str(number): values for number, values in queries.items()},
    }


def visual_filter(
    media_file: str,
    duration: float,
    preserve_full: bool = False,
    darken: bool = False,
    motion_index: int = 0,
    brighten: bool = False,
) -> str:
    """고정 구도만 적용한다. 원본 영상의 움직임은 유지한다."""
    overlay = ",drawbox=color=black@0.35:t=fill" if darken else ""
    tone = ",eq=brightness=0.06:gamma=1.15" if brighten else ""
    pad = ",pad=1080:1920:0:260:black"
    still = str(media_file).lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
    # Keep one prepared frame; the short source window gives overlay its timestamps.
    hold = f",trim=end_frame=1,tpad=stop_mode=clone:stop_duration={duration:.3f}" if still else ""
    if preserve_full and not still:
        return (
            "scale=1080:1330:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad=1080:1330:(ow-iw)/2:(oh-ih)/2:black,fps=30{overlay}{tone}{pad},"
            "setsar=1,format=yuv420p"
        )
    if preserve_full and still:
        return (
            "[0:v]split=2[bgsrc][fgsrc];"
            "[bgsrc]scale=1080:1330:force_original_aspect_ratio=increase,"
            "crop=1080:1330,boxblur=luma_radius=28:luma_power=2[bg];"
            "[fgsrc]scale=1080:1330:force_original_aspect_ratio=decrease[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,"
            f"fps=30{overlay}{tone}{pad},setsar=1,format=yuv420p{hold}[vout]"
        )
    return (
        "scale=1080:1330:force_original_aspect_ratio=increase,"
        f"crop=1080:1330,fps=30{overlay}{tone}{pad},"
        f"setsar=1,format=yuv420p{hold}"
    )


def summarize_tts(results: list[TTSResult]) -> dict:
    providers = {result.provider for result in results}
    if len(providers) == 1:
        first = results[0]
        return {
            "provider": first.provider,
            "voice": first.voice,
            "speaking_rate": first.speaking_rate,
        }
    return {
        "provider": "mixed",
        "voice": ",".join(sorted({result.voice for result in results})),
        "speaking_rate": None,
    }


def _timeout(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
        return value if value > 0 else default
    except ValueError:
        return default


def _run_ffmpeg(
    cmd: list[str], cwd: Path | None = None, timeout: int | None = None
) -> None:
    run_checked(
        cmd,
        cwd=cwd,
        timeout=timeout or _timeout("SHOT_FFMPEG_TIMEOUT_SEC", 180),
    )


def _ffprobe_path(ffmpeg_path: str) -> str:
    lower = ffmpeg_path.lower()
    if lower.endswith("ffmpeg.exe"):
        return ffmpeg_path[:-10] + "ffprobe.exe"
    if lower.endswith("ffmpeg"):
        return ffmpeg_path[:-6] + "ffprobe"
    return "ffprobe"


def _duration(path: Path, ffmpeg_path: str) -> float:
    result = run_checked(
        [_ffprobe_path(ffmpeg_path), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        timeout=_timeout("MEDIA_PROBE_TIMEOUT_SEC", 180),
        text=True,
    )
    try:
        return float(result.stdout.strip())
    except (ValueError, AttributeError):
        return 0.0


_UNIT_RULES = [
    (re.compile(r"km²|㎢|km2"), "제곱킬로미터"),
    (re.compile(r"m²|㎡|m2"), "제곱미터"),
    (re.compile(r"(?<=\d)\s*km/h"), "킬로미터퍼아워"),
    (re.compile(r"(?<=\d)\s*km(?![a-zA-Z])"), "킬로미터"),
    (re.compile(r"(?<=\d)\s*m(?![a-zA-Z²³])"), "미터"),
    (re.compile(r"(?<=\d)\s*%"), "퍼센트"),
    (re.compile(r"(?<=\d)\s*℃"), "도"),
]
_GROUPED_NUMBER = re.compile(r"(?<!\d)\d{1,3}(?:,\d{3})+(?!\d)")


def _tts_text(text: str) -> str:
    text = _GROUPED_NUMBER.sub(lambda match: match.group(0).replace(",", ""), text)
    for pattern, replacement in _UNIT_RULES:
        text = pattern.sub(replacement, text)
    text = re.sub(r"\s*[:：]\s*", ", ", text)
    text = re.sub(r"\s+[—–-]\s+", ", ", text)
    text = re.sub(r",\s*,+", ",", text)
    return text


def _tts_ssml(text: str) -> str:
    """읽기용 텍스트에 짧은 숨표를 넣되 실제 발화 단어는 추가하지 않는다."""
    escaped = html.escape(_tts_text(text))
    escaped = re.sub(r"([,，;；])\s*", r'\1<break time="120ms"/> ', escaped)
    escaped = re.sub(r"([.?!。])\s*", r'\1<break time="220ms"/> ', escaped)
    return f"<speak>{escaped.strip()}</speak>"


def _create_fallback_image(path: Path, scene_n: int) -> None:
    """검은 화면 대신 차분한 청색 그라디언트 폴백을 만든다."""
    image = Image.new("RGB", (1080, 1920))
    draw = ImageDraw.Draw(image)
    for y in range(1920):
        ratio = y / 1919
        color = (18 + int(12 * ratio), 34 + int(24 * ratio), 54 + int(30 * ratio))
        draw.line((0, y, 1080, y), fill=color)
    radius = 170 + scene_n * 8
    draw.ellipse((540 - radius, 960 - radius, 540 + radius, 960 + radius), fill=(35, 76, 105))
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, quality=92)


def _resolve_story_media(
    media: Path | None,
    metadata: dict,
    last_media: Path | None,
    last_metadata: dict,
) -> tuple[Path | None, dict, bool]:
    """Reuse the last real source when a free provider temporarily fails."""
    if media is not None:
        return media, metadata, True
    if last_media is None:
        return None, metadata, False
    reused_metadata = dict(last_metadata)
    reused_metadata.update({"fallback": True, "reused_previous": True})
    return last_media, reused_metadata, False


def _source_metadata(media: Path, metadata: dict) -> dict:
    with media.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    kind = "image" if media.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"} else "video"
    return {**metadata, "kind": kind, "content_sha256": digest}


async def _collect_story_visuals(scenes, scene_queries, tmp_path, first_media, first_metadata, used_ids, *, data_dir=None):
    """Find evidence for each beat before spending searches on more angles."""
    by_scene = {scene["n"]: [] for scene in scenes}
    seen_digests = set()
    if first_media is not None and first_metadata.get("media_id"):
        used_ids.add(f"{first_metadata['provider']}:{first_metadata['media_id']}")
    if first_media is not None:
        source = _source_metadata(first_media, first_metadata)
        by_scene[scenes[0]["n"]].append((first_media, source))
        seen_digests.add(source["content_sha256"])

    async def add_source(scene_index, number, queries, attempt):
        if not queries:
            return
        options = {"data_dir": data_dir} if data_dir is not None else {}
        media, metadata = await fetch_story_media(
            queries[:3], tmp_path / f"media-{scene_index:02d}-{attempt}", used_ids, **options,
        )
        if media is not None:
            source = _source_metadata(media, metadata)
            digest = source["content_sha256"]
            if digest not in seen_digests:
                by_scene[number].append((media, source))
                seen_digests.add(digest)

    for scene_index, scene in enumerate(scenes):
        number = scene["n"]
        if not by_scene[number]:
            await add_source(scene_index, number, scene_queries.get(number, scene.get("visuals", [])), 0)

    # A second pass is bounded at one request per beat. Fill missing beats
    # before gathering additional angles for already-covered narration.
    priority = sorted(enumerate(scenes), key=lambda item: bool(by_scene[item[1]["n"]]))
    for scene_index, scene in priority:
        if len(seen_digests) >= PREFERRED_SHORTS_SOURCE_GOAL:
            break
        number = scene["n"]
        if by_scene[number] and len(_scene_shots(scene)) < 2:
            continue
        queries = scene_queries.get(number, scene.get("visuals", []))
        if len(queries) > 1:
            await add_source(scene_index, number, queries[1:] + queries[:1], 1)
    return by_scene


def _plan_visuals(scenes, durations, first_choices, reserve):
    timeline = []
    previous = None
    for scene in scenes:
        choices = first_choices.get(scene["n"], [])
        shots = _scene_shots(scene, durations[scene["n"]])
        for idx, shot in enumerate(shots):
            if reserve:
                selected = reserve[len(timeline) % len(reserve)]
            elif choices:
                selected = choices[idx * len(choices) // len(shots)]
            elif previous is not None:
                selected = (previous[0], {**previous[1], "fallback": True, "reused_previous": True})
            else:
                selected = (None, {"provider": "black_bg", "fallback": True})
            media, metadata = selected
            if media is not None:
                previous = selected
            timeline.append((shot, media, metadata))
    return timeline


def _visual_rows(timeline, ai_metadata=None, ai_limit=0.0):
    rows = []
    for n, (shot, _, metadata) in enumerate(timeline, 1):
        ai, rest = _opening_segment_durations(
            shot["duration_sec"], n == 1 and ai_metadata is not None, ai_limit
        )
        if ai > 0:
            rows.append({"scene": shot["scene_n"], "shot": 0, "duration_sec": ai, **ai_metadata})
        if rest > 0 or n == 1:
            rows.append({"scene": shot["scene_n"], "shot": n, "duration_sec": rest, **metadata})
    return rows


def _encode_visual(
    media: Path,
    output: Path,
    duration: float,
    ffmpeg_path: str,
    preserve_full: bool = False,
    darken: bool = False,
    motion_index: int = 0,
) -> None:
    is_image = media.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}

    def build_command(*, brighten: bool) -> list[str]:
        cmd = [ffmpeg_path]
        if is_image:
            cmd += ["-loop", "1", "-framerate", "30", "-t", "0.1", "-i", str(media)]
        else:
            cmd += ["-stream_loop", "-1", "-i", str(media)]
        cmd += ["-an"]
        vf = visual_filter(
            str(media),
            duration,
            preserve_full,
            darken,
            motion_index,
            brighten,
        )
        if preserve_full and is_image:
            cmd += ["-filter_complex", vf, "-map", "[vout]"]
        else:
            cmd += ["-vf", vf]
        cmd += [
            "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "25",
            "-pix_fmt", "yuv420p", "-r", "30", "-y", str(output),
        ]
        return cmd

    _run_ffmpeg(build_command(brighten=False))
    if darken:
        return
    average_luma = _average_content_luma(output, ffmpeg_path)
    if average_luma is not None and average_luma < 40.0:
        _run_ffmpeg(build_command(brighten=True))
        _average_content_luma(output, ffmpeg_path)


def _preserve_composition(metadata: dict) -> bool:
    try:
        return (
            metadata.get("provider") in PRESERVE_FULL_IMAGE_PROVIDERS
            or int(metadata.get("width") or 0) > int(metadata.get("height") or 0) > 0
        )
    except (ValueError, TypeError):
        return metadata.get("provider") in PRESERVE_FULL_IMAGE_PROVIDERS


def _average_content_luma(path: Path, ffmpeg_path: str) -> float | None:
    """고정 검은 띠를 제외한 짧은 샷의 평균 휘도를 측정한다."""
    result = run_checked(
        [
            ffmpeg_path,
            "-hide_banner",
            "-i",
            str(path),
            "-vf",
            (
                "crop=1080:1330:0:260,fps=1,signalstats,"
                "metadata=print:key=lavfi.signalstats.YAVG"
            ),
            "-an",
            "-f",
            "null",
            os.devnull,
        ],
        timeout=_timeout("MEDIA_PROBE_TIMEOUT_SEC", 180),
        text=True,
    )
    values = [
        float(value)
        for value in re.findall(
            r"lavfi\.signalstats\.YAVG=([0-9.]+)",
            result.stderr or "",
        )
    ]
    return round(sum(values) / len(values), 3) if values else None


def _concat_files(files: list[Path], output: Path, ffmpeg_path: str, tmp_path: Path) -> None:
    manifest = tmp_path / f"{output.stem}-concat.txt"
    lines = [f"file '{path.resolve().as_posix().replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for path in files]
    manifest.write_text("\n".join(lines), encoding="utf-8")
    _run_ffmpeg([
        ffmpeg_path, "-f", "concat", "-safe", "0", "-i", str(manifest),
        "-c", "copy", "-y", str(output),
    ])


def _trim_narration(source: Path, output: Path, ffmpeg_path: str) -> None:
    """Trim only edge silence while preserving pauses inside narration."""
    edge_trim = (
        "silenceremove=start_periods=1:start_duration=0.02:"
        "start_threshold=-45dB:start_silence=0.06,"
        "areverse,"
        "silenceremove=start_periods=1:start_duration=0.05:"
        "start_threshold=-45dB:start_silence=0.12,"
        "areverse"
    )
    _run_ffmpeg([
        ffmpeg_path, "-i", str(source), "-af", edge_trim,
        "-c:a", "pcm_s16le", "-ar", "44100", "-y", str(output),
    ])


def _attach_narration(
    visual: Path,
    narration: Path,
    output: Path,
    duration: float,
    ffmpeg_path: str,
) -> None:
    _run_ffmpeg([
        ffmpeg_path, "-i", str(visual), "-i", str(narration),
        "-filter_complex", "[1:a]apad[aout]",
        "-map", "0:v:0", "-map", "[aout]", "-t", f"{duration:.3f}",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
        "-y", str(output),
    ])


def _split_caption(text: str, max_len: int = 22) -> list[str]:
    sentences = re.split(r"(?<=[.!?…])\s+", text.strip())
    chunks: list[str] = []
    for sentence in sentences:
        words = sentence.split()
        current: list[str] = []
        for word in words:
            candidate = " ".join([*current, word])
            if current and len(candidate) > max_len:
                chunks.append(" ".join(current))
                current = [word]
            else:
                current.append(word)
        if current:
            chunks.append(" ".join(current))
    return chunks or [text]


def _wrap_caption(text: str, width: int = 13) -> str:
    """자막 한 조각을 어절 경계에서 여러 줄로 나눈다.

    렌더러의 자동 줄바꿈을 끈 상태에서도 화면 폭을 넘지 않게 하되,
    한국어 단어 중간은 자르지 않는다.
    """
    words = text.split()
    if not words:
        return text

    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and len(candidate) > width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return "\n".join(lines)


HIGHLIGHT_PATTERN = re.compile(
    r"\d[\d,.]*(?:년|개월|일|시간|분|초|명|개|km|m|%|배)?|비밀|하지만|놀랍게도"
)


def _highlight_caption(text: str) -> str:
    match = HIGHLIGHT_PATTERN.search(text)
    if not match:
        return text
    return (
        text[:match.start()]
        + '<font color="#FFD700">'
        + match.group(0)
        + "</font>"
        + text[match.end():]
    )


def _wrap_title(text: str, max_chars: int = 18, max_lines: int = 2) -> list[str]:
    """Wrap a title without ever splitting a word; overflow stays on the last line."""
    words = text.split()
    if not words:
        return [text]

    lines: list[str] = []
    current: list[str] = []
    for index, word in enumerate(words):
        if len(lines) == max_lines - 1:
            current.extend(words[index:])
            break

        candidate = " ".join([*current, word])
        if current and len(candidate) > max_chars:
            lines.append(" ".join(current))
            current = [word]
        else:
            current.append(word)

    if current:
        lines.append(" ".join(current))
    return lines[:max_lines]


def _title_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    configured = os.getenv("SUBTITLE_FONT_FILE")
    candidates = [
        configured,
        "C:/Windows/Fonts/malgunbd.ttf",
        "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return ImageFont.truetype(candidate, size=size)
    return ImageFont.load_default()


def _create_title_overlay(title: str, output: Path) -> dict[str, int]:
    """Create a transparent full-canvas PNG with a fixed title in the top band."""
    lines = _wrap_title(title, max_chars=18, max_lines=2)
    text = "\n".join(lines)
    image = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    selected_size = 34
    selected_font = _title_font(selected_size)
    for size in range(58, 33, -2):
        font = _title_font(size)
        bbox = draw.multiline_textbbox((0, 0), text, font=font, spacing=10, align="center")
        if bbox[2] - bbox[0] <= 980 and bbox[3] - bbox[1] <= 220:
            selected_size = size
            selected_font = font
            break

    draw.multiline_text(
        (540, STORY_LAYOUT["top_band"] / 2),
        text,
        font=selected_font,
        fill=(255, 255, 255, 255),
        anchor="mm",
        align="center",
        spacing=10,
        stroke_width=2,
        stroke_fill=(0, 0, 0, 255),
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output)
    return {"line_count": len(lines), "font_size": selected_size}


def _srt_time(seconds: float) -> str:
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int(round((seconds % 1) * 1000))
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _write_srt(
    script: dict,
    scene_durations: dict[int, float],
    audio_durations: dict[int, float],
    output: Path,
    cta: dict | None = None,
    intro: dict | None = None,
) -> None:
    lines = []
    cue = 0
    current = 0.0
    if intro:
        cue += 1
        lines.extend([
            str(cue),
            f"{_srt_time(0)} --> {_srt_time(intro['audio_end'])}",
            _highlight_caption(_wrap_caption(intro["text"])),
            "",
        ])
        current = float(intro["body_start"])
    for scene in script.get("scenes", []):
        scene_duration = scene_durations[scene["n"]]
        caption_duration = min(scene_duration, audio_durations[scene["n"]])
        chunks = _split_caption(scene["narration"])
        weights = [max(1, len(chunk)) for chunk in chunks]
        total_weight = sum(weights)
        cursor = current
        for chunk, weight in zip(chunks, weights):
            chunk_duration = caption_duration * weight / total_weight
            cue += 1
            lines.extend([
                str(cue),
                f"{_srt_time(cursor)} --> {_srt_time(cursor + chunk_duration)}",
                _highlight_caption(_wrap_caption(chunk)),
                "",
            ])
            cursor += chunk_duration
        current += scene_duration
    if cta:
        chunks = _split_caption(cta["text"])
        weights = [max(1, len(chunk)) for chunk in chunks]
        total_weight = sum(weights)
        cursor = float(cta["start"])
        duration = float(cta["end"]) - cursor
        for chunk, weight in zip(chunks, weights):
            chunk_duration = duration * weight / total_weight
            cue += 1
            lines.extend([
                str(cue),
                f"{_srt_time(cursor)} --> {_srt_time(cursor + chunk_duration)}",
                _highlight_caption(_wrap_caption(chunk)),
                "",
            ])
            cursor += chunk_duration
    output.write_text("\n".join(lines), encoding="utf-8")


def _subtitle_style(font: str) -> str:
    return (
        f"FontName={font},FontSize=16,Bold=1,PrimaryColour=&H00FFFFFF,"
        "OutlineColour=&H00000000,Outline=3,Shadow=1,Alignment=2,MarginV=90,"
        "WrapStyle=2"
    )


def _pick_bgm() -> Path | None:
    directory = Path("assets/bgm")
    if not directory.exists():
        return None
    tracks = sorted(directory.glob("*.mp3")) + sorted(directory.glob("*.m4a"))
    if not tracks:
        return None
    return tracks[datetime.now().timetuple().tm_yday % len(tracks)].resolve()


def _transition_scene_numbers(script: dict) -> list[int]:
    selected = []
    for scene in script.get("scenes", []):
        if scene.get("role") in {"hook", "payoff"}:
            selected.append(int(scene["n"]))
        if len(selected) == 2:
            break
    return selected


def _transition_times(
    script: dict,
    scene_durations: dict[int, float],
    body_start: float,
) -> list[float]:
    selected = set(_transition_scene_numbers(script))
    times = []
    cursor = float(body_start)
    for scene in script.get("scenes", []):
        scene_n = int(scene["n"])
        if scene_n in selected:
            times.append(0.0 if scene.get("role") == "hook" else round(cursor, 3))
        cursor += float(scene_durations[scene_n])
    return times[:2]


def _create_transition_tone(path: Path, ffmpeg_path: str) -> bool:
    try:
        _run_ffmpeg([
            ffmpeg_path,
            "-f", "lavfi",
            "-i", "sine=frequency=520:duration=0.12",
            "-af", "afade=t=out:st=0.07:d=0.05,volume=0.035",
            "-c:a", "pcm_s16le",
            "-y", str(path),
        ])
    except RuntimeError:
        return False
    return path.is_file()


def _transition_audio_filter(tone_index: int, times: list[float]) -> str:
    count = min(2, len(times))
    if count == 0:
        return ""
    split = (
        f"[{tone_index}:a]asplit={count}"
        + "".join(f"[tone{index}]" for index in range(count))
        + ";"
    )
    delays = "".join(
        f"[tone{index}]adelay={round(times[index] * 1000)}:all=1[cue{index}];"
        for index in range(count)
    )
    inputs = "[aout]" + "".join(f"[cue{index}]" for index in range(count))
    return (
        split
        + delays
        + f"{inputs}amix=inputs={count + 1}:duration=first:"
        "dropout_transition=0[finala]"
    )


def _finish_video(
    concat_video: Path,
    output: Path,
    srt_path: Path,
    title_overlay: Path,
    ffmpeg_path: str,
    tmp_path: Path,
    transition_tone: Path | None = None,
    transition_times: list[float] | None = None,
) -> None:
    font = os.getenv("SUBTITLE_FONT", "Malgun Gothic")
    style = _subtitle_style(font)
    video_filter = f"setsar=1,subtitles=subs.srt:force_style='{style}'"
    bgm = _pick_bgm()
    cue_times = (transition_times or [])[:2]
    use_tone = transition_tone is not None and bool(cue_times)
    narration_target = _narration_target_lufs()
    narration_filter = (
        f"[0:a]loudnorm=I={narration_target:.1f}:LRA=7:TP=-1.5[voice]"
    )
    cmd = [ffmpeg_path, "-i", str(concat_video)]
    if bgm:
        volume = os.getenv("BGM_VOLUME", "0.08")
        cmd += ["-stream_loop", "-1", "-i", str(bgm)]
        title_index = 2
        base_audio_filter = (
            f"[1:a]volume={volume}[bg];"
            "[bg][voice]sidechaincompress=threshold=0.02:ratio=8[ducked];"
            "[voice][ducked]amix=inputs=2:duration=first:dropout_transition=2[aout]"
        )
    else:
        title_index = 1
        base_audio_filter = "[voice]anull[aout]" if use_tone else ""

    cmd += ["-loop", "1", "-i", str(title_overlay)]
    tone_index = title_index + 1
    if use_tone:
        cmd += ["-i", str(transition_tone)]

    filters = (
        f"[0:v]{video_filter}[subbed];"
        f"[{title_index}:v]setsar=1[title];"
        "[subbed][title]overlay=0:0:shortest=1[vout];"
        + narration_filter
    )
    if base_audio_filter:
        filters += ";" + base_audio_filter
    if use_tone:
        filters += ";" + _transition_audio_filter(tone_index, cue_times)

    audio_map = "[finala]" if use_tone else ("[aout]" if bgm else "[voice]")
    cmd += [
            "-filter_complex", filters,
            "-map", "[vout]", "-map", audio_map,
        ]
    cmd += [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "25",
        "-c:a", "aac", "-b:a", "128k", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", "-y", str(output.resolve()),
    ]
    _run_ffmpeg(
        cmd,
        cwd=tmp_path,
        timeout=_timeout("FINAL_FFMPEG_TIMEOUT_SEC", 900),
    )


async def run_story_producer(
    data_dir: Path,
    run_id: str,
    ffmpeg_path: str,
    work_root: str = "work",
    *,
    strict_opening: bool = False,
) -> dict:
    """스토리 대본을 1080x1920 MP4로 제작하고 전체 출처를 기록한다."""
    work_dir = Path(data_dir) / work_root / run_id
    script_file = work_dir / "script.json"
    if not script_file.exists():
        raise FileNotFoundError(f"script.json이 없습니다: {script_file}")
    script = json.loads(script_file.read_text(encoding="utf-8"))
    topic_file = work_dir / "topic.json"
    if not topic_file.exists():
        raise FileNotFoundError(f"topic.json is missing: {topic_file}")
    topic = json.loads(topic_file.read_text(encoding="utf-8"))
    identity = ensure_visual_identity(topic)["visual_identity"]
    scene_queries = story_scene_queries(script, topic)
    scenes = script["scenes"]
    hook = scenes[0]
    reserve_media = load_reserve_media(Path(data_dir), topic)
    strict_opening = strict_opening or bool(reserve_media)

    with tempfile.TemporaryDirectory(prefix="shorts-factory-") as tmpdir:
        tmp_path = Path(tmpdir)
        mark_temp_owner(tmp_path)
        used_ids: set[str] = set()
        if reserve_media:
            opening_source = {
                "required_media": reserve_media[0][0],
                "required_metadata": reserve_media[0][1],
                "ai_media": None,
                "ai_generation": None,
                "strategy": "curated_reserve",
            }
        else:
            opening_source = _select_opening_source(
                identity,
                topic,
                Path(data_dir),
                tmp_path,
                used_ids,
                ffmpeg_path=ffmpeg_path,
                run_id=run_id,
                strict_opening=strict_opening,
            )
        required_media = opening_source["required_media"]
        required_metadata = opening_source["required_metadata"]
        first_media = required_media
        first_metadata = required_metadata
        opening_evidence = opening_source_evidence(identity, first_metadata)
        if strict_opening and (first_media is None or not opening_evidence):
            if reserve_media:
                raise OpeningSourceRejected("검증된 예비 자료가 소재를 직접 보여주지 않습니다")
            first_media, first_metadata = await fetch_story_media(
                scene_queries.get(hook["n"], hook.get("visuals", [])),
                tmp_path / "verified-opening",
                used_ids,
                opening_identity=identity,
                data_dir=Path(data_dir),
            )
            opening_evidence = opening_source_evidence(identity, first_metadata)
            if first_media is None or not opening_evidence:
                raise OpeningSourceRejected()
        prepared_reserve = [(media, _source_metadata(media, metadata)) for media, metadata in reserve_media]
        visual_choices = {} if prepared_reserve else await _collect_story_visuals(
            scenes, scene_queries, tmp_path, first_media, first_metadata, used_ids, data_dir=Path(data_dir),
        )
        try:
            max_ai_duration = float(os.getenv("VEO_OPENING_MAX_SEC", "3.0"))
        except ValueError:
            max_ai_duration = 3.0
        ai_media = opening_source["ai_media"]
        ai_metadata = None
        if ai_media is not None:
            generation = opening_source["ai_generation"] or {}
            ai_metadata = _source_metadata(ai_media, {
                "provider": "vertex_veo", "media_id": generation.get("asset_id"),
            })
        planned_durations = {scene["n"]: float(scene["duration_sec"]) for scene in scenes}
        planned_visuals = _plan_visuals(scenes, planned_durations, visual_choices, prepared_reserve)
        require_visual_quality(_visual_rows(planned_visuals, ai_metadata, max_ai_duration),
                               sum(planned_durations.values()))
        cta_plan = build_story_cta_plan(script)
        cta_text = cta_plan["text"]
        jobs = {scene["n"]: _tts_text(scene["narration"]) for scene in scenes}
        if cta_plan["append"]:
            jobs["cta"] = _tts_text(cta_text)
        safe_print("  → 설정된 여성 스토리 나레이션 생성 중...")
        track, audio_tempo = _prepare_story_track(
            Path(data_dir), tmp_path, jobs, ffmpeg_path, local_only=bool(reserve_media),
        )
        tts_results = [result for _, result, _ in track.values()]
        narration_files = {key: track[key][0] for key in jobs if isinstance(key, int)}
        scene_tts_results = {key: track[key][1] for key in narration_files}
        audio_durations = {}
        scene_durations = {}
        cta_result = None
        cta_narration = None
        cta_audio_duration = 0.0
        if "cta" in track:
            cta_narration, cta_result, cta_audio_duration = track["cta"]
        safe_print(f"  → 스토리 목표 발화 속도 적용: {audio_tempo:.3f}배")
        post_tempo_adjustments = _retime_story_narrations(
            None,
            None,
            narration_files,
            scene_tts_results,
            cta_narration,
            cta_result,
            audio_tempo,
            ffmpeg_path,
        )
        for scene in scenes:
            scene_number = scene["n"]
            narration = narration_files[scene_number]
            audio_duration = _duration(narration, ffmpeg_path)
            audio_durations[scene_number] = audio_duration
            scene_durations[scene_number] = _scene_duration(
                float(scene["duration_sec"]), audio_duration
            )
        if cta_narration is not None:
            cta_audio_duration = _duration(cta_narration, ffmpeg_path)

        body_duration = sum(scene_durations.values())
        story_timing = build_story_timing(
            0.0, body_duration, cta_audio_duration, padding=0.0
        )
        intro_result = scene_tts_results[hook["n"]]
        intro_audio_duration = audio_durations[hook["n"]]

        safe_print("  → 무료 미디어 선별 및 2~4초 샷 생성 중...")
        scene_videos = []
        global_shot_n = 0
        last_media = None
        last_metadata = {}
        actual_visuals = _plan_visuals(scenes, scene_durations, visual_choices, prepared_reserve)
        sources = _visual_rows(actual_visuals, ai_metadata, max_ai_duration)
        require_visual_quality(sources, body_duration)
        allocated = iter(actual_visuals)
        if opening_source["ai_generation"] is not None:
            opening_source["ai_generation"]["used_duration_sec"] = 0.0
        for scene in scenes:
            shots = _scene_shots(scene, scene_durations[scene["n"]])
            visual_clips = []
            for _ in shots:
                global_shot_n += 1
                shot, media, metadata = next(allocated)
                if media is None:
                    media = tmp_path / f"fallback-{global_shot_n:03d}.jpg"
                    _create_fallback_image(media, scene["n"])
                if global_shot_n == 1:
                    first_metadata = metadata
                last_media = media
                last_metadata = metadata
                clip = tmp_path / f"shot-{global_shot_n:03d}.mp4"
                ai_duration, rest_duration = _opening_segment_durations(
                    shot["duration_sec"], global_shot_n == 1 and ai_media is not None, max_ai_duration
                )
                if ai_duration > 0:
                    ai_clip = tmp_path / "hook-ai.mp4"
                    _encode_visual(ai_media, ai_clip, ai_duration, ffmpeg_path)
                    visual_clips.append(ai_clip)
                    opening_source["ai_generation"]["used_duration_sec"] = ai_duration
                if rest_duration > 0:
                    _encode_visual(
                        media,
                        clip,
                        rest_duration,
                        ffmpeg_path,
                        preserve_full=_preserve_composition(metadata),
                        motion_index=global_shot_n - 1,
                    )
                    visual_clips.append(clip)

            scene_visual = tmp_path / f"scene-visual-{scene['n']:02d}.mp4"
            _concat_files(visual_clips, scene_visual, ffmpeg_path, tmp_path)
            scene_video = tmp_path / f"scene-{scene['n']:02d}.mp4"
            _attach_narration(
                scene_visual,
                narration_files[scene["n"]],
                scene_video,
                scene_durations[scene["n"]],
                ffmpeg_path,
            )
            scene_videos.append(scene_video)

        if last_media is None:
            raise RuntimeError("CTA 엔딩에 재사용할 마지막 시각 소스가 없습니다")

        if cta_plan["append"]:
            if reserve_media:
                last_media, last_metadata = reserve_media[global_shot_n % len(reserve_media)]
            cta_visual = tmp_path / "cta-visual.mp4"
            _encode_visual(
                last_media,
                cta_visual,
                cta_audio_duration,
                ffmpeg_path,
                preserve_full=_preserve_composition(last_metadata),
                darken=True,
            )
            cta_video = tmp_path / "scene-cta.mp4"
            _attach_narration(
                cta_visual,
                cta_narration,
                cta_video,
                cta_audio_duration,
                ffmpeg_path,
            )
            scene_videos.append(cta_video)

        concat_video = tmp_path / "story-concat.mp4"
        _concat_files(scene_videos, concat_video, ffmpeg_path, tmp_path)
        srt_path = tmp_path / "subs.srt"
        _write_srt(
            script,
            scene_durations,
            audio_durations,
            srt_path,
            cta={
                "text": cta_text,
                "start": story_timing["cta_start"],
                "end": story_timing["cta_end"],
            } if cta_plan["append"] else None,
        )
        title_overlay = tmp_path / "title-overlay.png"
        title_metadata = _create_title_overlay(script["title"], title_overlay)

        transition_times = _transition_times(
            script, scene_durations, story_timing["body_start"]
        )
        transition_tone = tmp_path / "transition.wav"
        if not _create_transition_tone(transition_tone, ffmpeg_path):
            transition_tone = None

        output_mp4 = work_dir / "output.mp4"
        _finish_video(
            concat_video,
            output_mp4,
            srt_path,
            title_overlay,
            ffmpeg_path,
            tmp_path,
            transition_tone=transition_tone,
            transition_times=transition_times,
        )
        actual_duration = _duration(output_mp4, ffmpeg_path)
        cta_log_result = cta_result or scene_tts_results[script["scenes"][-1]["n"]]

    produce_log = {
        "date": run_id,
        "timestamp": datetime.now().isoformat(),
        "format": "story",
        "output_file": str(output_mp4.resolve()),
        "planned_duration": script.get("total_duration_sec", 0),
        "actual_duration": round(actual_duration, 1),
        "script_sha256": hashlib.sha256(script_file.read_bytes()).hexdigest(),
        "tts": summarize_tts(tts_results),
        "audio_tempo_adjustment": audio_tempo,
        "post_tempo_adjustments": post_tempo_adjustments,
        "layout": {**STORY_LAYOUT, "title": title_metadata},
        "retention_editing": {
            "subtitle_margin_v": 90,
            "highlighting": True,
            "transition_times": transition_times if transition_tone else [],
            "shot_count": len(sources),
        },
        "intro": {
            "mode": "hook_narration",
            "text": hook["narration"],
            "scene_n": hook["n"],
            "start_sec": 0.0,
            "body_start": story_timing["body_start"],
            "audio_duration": round(intro_audio_duration, 3),
            "duration": scene_durations[hook["n"]],
            "tts": {
                "provider": intro_result.provider,
                "voice": intro_result.voice,
                "speaking_rate": intro_result.speaking_rate,
            },
            "visual_source": first_metadata,
            "opening_evidence": opening_evidence,
            "ai_generation": opening_source["ai_generation"],
        },
        "cta": {
            "text": cta_text,
            "audio_duration": round(cta_audio_duration, 3),
            "fallback_used": cta_plan["fallback_used"],
            "embedded_in_body": cta_plan["embedded_in_body"],
            "tts": {
                "provider": cta_log_result.provider,
                "voice": cta_log_result.voice,
                "speaking_rate": cta_log_result.speaking_rate,
            },
            "visual_source": last_metadata,
        },
        "sources": sources,
        "visual_relevance": {
            **build_visual_relevance(identity, sources, scene_queries),
            "source_diversity": source_diversity_summary(sources, story_timing["total_duration"]),
            "source_manifest_version": 1,
            "opening_strategy": opening_source["strategy"],
            **({"opening_policy": "verified_subject"} if strict_opening else {}),
        },
        "fallback_shots": sum(1 for item in sources if item.get("fallback")),
        "experiment": "story_v1_retention",
    }
    (work_dir / "produce_log.json").write_text(
        json.dumps(produce_log, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return produce_log
