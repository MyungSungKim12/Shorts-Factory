"""영상을 업로드하지 않고 제작·검증한 뒤 다음 예약 회차로 배치한다."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from app.agents.producer import run_producer  # noqa: E402
from app.agents.researcher import run_researcher  # noqa: E402
from app.agents.writer import run_writer  # noqa: E402
from app.content_format import get_content_format  # noqa: E402
from app.services.quality_gate import validate_upload_package  # noqa: E402
from app.services.shorts_reserve import prepare_with_reserve  # noqa: E402
from app.services.recovery import acquire_global_lock, release_owned_lock  # noqa: E402
from app.services.notifications import safe_error, send_alert  # noqa: E402
from app.services.manual_slot_pipeline import run_manual_prebuild  # noqa: E402
from app.services.slot_prebuild import (  # noqa: E402
    KST,
    ensure_target_available,
    load_valid_prepared_package,
    manual_reservation_for_prebuild,
    next_scheduled_slot,
    promote_staging,
    scheduled_run,
)


def _wait_for_lock(
    path: Path,
    owner_id: str,
    now_fn: Callable[[], datetime],
    wait_seconds: int,
    poll_seconds: int,
) -> None:
    waited = 0
    while not acquire_global_lock(path, owner_id, now_fn()):
        if waited >= wait_seconds:
            raise RuntimeError("사전 제작 전역 파이프라인 잠금 대기 시간 초과")
        duration = min(poll_seconds, wait_seconds - waited)
        time.sleep(duration)
        waited += duration


def _notify(data_dir: Path, event_key: str, text: str) -> None:
    """Notifications remain optional even if the adapter is unexpectedly broken."""
    try:
        send_alert(data_dir, event_key, text=text)
    except Exception:
        return


def _alert_run_id(slot: int | None) -> str:
    now = datetime.now(tz=KST)
    if slot is not None:
        return f"{now:%Y%m%d}-{slot}"
    return next_scheduled_slot(now)[0]


_RUN_ID_PATTERN = re.compile(r"\d{8}-[1-6]")
_FAILURE_DIAGNOSTICS = {
    "lock": ("lock_timeout", "global_lock_timeout"),
    "target": ("target_failed", "target_unavailable"),
    "researcher": ("researcher_failed", "research_failure"),
    "writer": ("writer_failed", "script_generation_failure"),
    "producer": ("producer_failed", "media_generation_failure"),
    "quality_gate": ("quality_gate_failed", "quality_gate_failure"),
    "promotion": ("promotion_failed", "promotion_failure"),
    "unknown": ("pipeline_failure", "unknown_pipeline_failure"),
}


def _safe_run_id(value: object) -> str:
    return value if isinstance(value, str) and _RUN_ID_PATTERN.fullmatch(value) else "unknown"


def _run_stage(stage: str, action: Callable[[], object]):
    """Preserve the original exception while attaching one allowlisted stage."""
    try:
        return action()
    except Exception as exc:
        try:
            setattr(exc, "prebuild_stage", stage)
        except Exception:
            pass
        raise


def _failure_alert_fields(exc: Exception) -> tuple[str, str, str]:
    stage = getattr(exc, "prebuild_stage", "unknown")
    if stage not in _FAILURE_DIAGNOSTICS:
        stage = "unknown"
    category, diagnostic = _FAILURE_DIAGNOSTICS[stage]
    return stage, category, diagnostic


def _ensure_future_slot(scheduled_at: datetime, current: datetime, slot: int) -> None:
    if scheduled_at <= current.astimezone(KST):
        raise RuntimeError(f"이미 지난 예약 회차: {slot}")


def _read_alert_metadata(result: dict) -> tuple[str, str, str]:
    """Read only the fields approved for a prebuild notification."""
    title = "unknown"
    verification_method = "unknown"
    duration = "unknown"
    try:
        destination = Path(result["destination"])
        script = json.loads((destination / "script.json").read_text(encoding="utf-8"))
        topic = json.loads((destination / "topic.json").read_text(encoding="utf-8"))
        if isinstance(script.get("title"), str):
            title = safe_error(RuntimeError(script["title"]))[:100] or "unknown"
        if topic.get("verification_method") in {
            "grounded_search", "verified_cache", "model_memory"
        }:
            verification_method = topic["verification_method"]
        report = result.get("quality_gate", {}).get("report", {})
        if isinstance(report.get("duration"), (int, float)):
            duration = str(report["duration"])
    except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError):
        pass
    return title, duration, verification_method


def prepare_next_slot(
    data_dir: Path,
    ffmpeg_path: str,
    *,
    now_fn: Callable[[], datetime] | None = None,
    use_lock: bool = True,
    lock_wait_seconds: int = 5400,
    lock_poll_seconds: int = 30,
) -> dict:
    """분리된 staging에서 완성한 패키지만 다음 미래 회차로 승격한다."""
    return _prepare(
        data_dir,
        ffmpeg_path,
        now_fn=now_fn,
        use_lock=use_lock,
        lock_wait_seconds=lock_wait_seconds,
        lock_poll_seconds=lock_poll_seconds,
    )


def prepare_slot(
    data_dir: Path,
    ffmpeg_path: str,
    slot: int,
    *,
    now_fn: Callable[[], datetime] | None = None,
    use_lock: bool = True,
    lock_wait_seconds: int = 5400,
    lock_poll_seconds: int = 30,
) -> dict:
    """명시한 오늘의 예약 회차만 사전 제작한다."""
    data_dir = Path(data_dir)
    now_fn = now_fn or (lambda: datetime.now(tz=KST))
    initial_target = _run_stage("target", lambda: scheduled_run(now_fn(), slot))
    manual = manual_reservation_for_prebuild(data_dir, initial_target[0])
    if manual is not None:
        return run_manual_prebuild(data_dir, ffmpeg_path, initial_target[0])
    return _prepare(
        data_dir,
        ffmpeg_path,
        slot=slot,
        now_fn=now_fn,
        use_lock=use_lock,
        lock_wait_seconds=lock_wait_seconds,
        lock_poll_seconds=lock_poll_seconds,
        initial_target=initial_target,
    )


def _prepare(
    data_dir: Path,
    ffmpeg_path: str,
    *,
    slot: int | None = None,
    now_fn: Callable[[], datetime] | None = None,
    use_lock: bool = True,
    lock_wait_seconds: int = 5400,
    lock_poll_seconds: int = 30,
    initial_target: tuple[str, datetime] | None = None,
) -> dict:
    """staging 제작을 수행하고 명시 회차면 처음 선택한 대상에만 승격한다."""
    data_dir = Path(data_dir)
    now_fn = now_fn or (lambda: datetime.now(tz=KST))
    if initial_target is not None:
        initial_run_id, initial_scheduled_at = initial_target
    elif slot is None:
        initial_run_id, initial_scheduled_at = _run_stage(
            "target", lambda: next_scheduled_slot(now_fn())
        )
    else:
        initial_run_id, initial_scheduled_at = _run_stage(
            "target", lambda: scheduled_run(now_fn(), slot)
        )
    initial_slot = initial_run_id.rsplit("-", 1)[1]
    staging_id = f"prebuild-{now_fn().strftime('%Y%m%d-%H%M%S')}-{initial_slot}"
    staging_dir = data_dir / "staging" / staging_id
    previous_pipeline_run_id = os.environ.get("PIPELINE_RUN_ID")
    os.environ["PIPELINE_RUN_ID"] = initial_run_id
    lock_path = data_dir / "recovery" / "pipeline.lock"
    lock_owner = f"staging:{staging_id}"
    lock_owned = False

    if use_lock:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        _run_stage(
            "lock",
            lambda: _wait_for_lock(
                lock_path,
                lock_owner,
                now_fn,
                lock_wait_seconds,
                lock_poll_seconds,
            ),
        )
        lock_owned = True

    try:
        if slot is not None:
            _run_stage(
                "target",
                lambda: _ensure_future_slot(initial_scheduled_at, now_fn(), slot),
            )
            existing = _run_stage(
                "target",
                lambda: load_valid_prepared_package(data_dir, initial_run_id),
            )
            if existing is not None:
                return {
                    **existing,
                    "scheduled_at": initial_scheduled_at,
                }
            _run_stage(
                "target", lambda: ensure_target_available(data_dir, initial_run_id)
            )
        selected = get_content_format()
        def build(path: Path, card: dict | None) -> dict:
            if card is None:
                _run_stage("researcher", lambda: run_researcher(
                    data_dir, path.name, content_format=selected, work_root="staging",
                ))
                _run_stage("writer", lambda: run_writer(
                    data_dir, path.name, content_format=selected, work_root="staging",
                ))
            if slot is not None:
                _run_stage("target", lambda: _ensure_future_slot(initial_scheduled_at, now_fn(), slot))
            options = {"strict_opening": True} if selected == "story" else {}
            _run_stage("producer", lambda: asyncio.run(
                run_producer(
                    data_dir, path.name, ffmpeg_path, content_format=selected,
                    work_root="staging", **options,
                )
            ))
            return _run_stage("quality_gate", lambda: validate_upload_package(path, ffmpeg_path))

        if selected == "story":
            staging_dir, quality = prepare_with_reserve(data_dir, staging_dir, initial_run_id, build)
            staging_id = staging_dir.name
        else:
            quality = build(staging_dir, None)
        if slot is None:
            run_id, scheduled_at = _run_stage(
                "target", lambda: next_scheduled_slot(now_fn())
            )
        else:
            _run_stage(
                "target",
                lambda: _ensure_future_slot(initial_scheduled_at, now_fn(), slot),
            )
            run_id, scheduled_at = initial_run_id, initial_scheduled_at
        destination = _run_stage(
            "promotion",
            lambda: promote_staging(
                data_dir, staging_id, run_id, scheduled_at, quality
            ),
        )
        return {
            "run_id": run_id,
            "scheduled_at": scheduled_at,
            "destination": destination,
            "quality_gate": quality,
        }
    finally:
        if previous_pipeline_run_id is None:
            os.environ.pop("PIPELINE_RUN_ID", None)
        else:
            os.environ["PIPELINE_RUN_ID"] = previous_pipeline_run_id
        if lock_owned:
            release_owned_lock(lock_path, lock_owner, os.getpid())


def main() -> None:
    os.chdir(ROOT)
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="검증된 영상을 다음 11/14/17/21시 예약 회차에 사전 배치"
    )
    parser.add_argument("--slot", type=int, choices=(1, 2, 3, 4))
    parser.add_argument("--lock-wait-seconds", type=int, default=5400)
    args = parser.parse_args()

    data_dir = Path(os.getenv("DATA_DIR", "./data"))
    ffmpeg_path = os.getenv("FFMPEG_PATH", "ffmpeg")
    alert_run_id = _alert_run_id(args.slot)
    try:
        if args.slot is None:
            result = prepare_next_slot(
                data_dir,
                ffmpeg_path,
                lock_wait_seconds=args.lock_wait_seconds,
            )
        else:
            result = prepare_slot(
                data_dir,
                ffmpeg_path,
                args.slot,
                lock_wait_seconds=args.lock_wait_seconds,
            )
    except Exception as exc:
        stage, error_category, diagnostic = _failure_alert_fields(exc)
        _notify(
            data_dir,
            f"prebuild:{alert_run_id}:failure",
            f"Prebuild failed\nrun_id: {alert_run_id}\nstage: {stage}"
            f"\nerror_category: {error_category}"
            f"\ndiagnostic: {diagnostic}",
        )
        raise
    title, duration, verification_method = _read_alert_metadata(result)
    run_id = _safe_run_id(result.get("run_id"))
    _notify(
        data_dir,
        f"prebuild:{run_id}:success",
        "Prebuild succeeded"
        f"\nrun_id: {run_id}"
        f"\ntitle: {title}"
        f"\nduration: {duration}"
        f"\nverification_method: {verification_method}"
        "\nqc_passed: true",
    )
    print(f"사전 제작 완료: {result['destination'].resolve()}")
    print(f"예약 회차: {run_id} ({result['scheduled_at'].isoformat()})")
    print("현재는 업로드하지 않았으며 해당 cron 회차가 업로드합니다.")


if __name__ == "__main__":
    main()
