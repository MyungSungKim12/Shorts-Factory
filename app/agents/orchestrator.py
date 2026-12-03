"""오케스트레이터 — 전체 파이프라인 지휘."""
import asyncio
import hashlib
import json
from datetime import datetime
from pathlib import Path

from app.content_format import get_content_format
from app.agents.producer import run_producer
from app.agents.researcher import is_story_prompt_example, run_researcher
from app.agents.uploader import run_uploader
from app.agents.writer import run_writer
from app.services.manual_slot_actions import (
    fail_upload_claim,
    record_upload_result,
    upload_decision,
)
from app.services.slot_reservations import slot_window
from app.services.quality_gate import validate_upload_package
from app.services.shorts_reserve import can_use_reserve, install_card, is_subject_rejection, ready_cards
from app.services.story_rejections import mark_rejected_story, rejected_story_keys, story_keys
from app.services.shorts_visual_quality import visual_quality_failures


def _output_matches_script(work_dir: Path) -> bool:
    """기존 output.mp4가 '현재 script.json'으로 만들어졌는지 해시로 확인.

    produce_log.json에 기록된 script_sha256과 현재 script.json 해시를 비교.
    다르면(대본 수정됨) 기존 영상은 폐기 대상 → False.
    """
    output = work_dir / "output.mp4"
    script = work_dir / "script.json"
    plog = work_dir / "produce_log.json"
    if not (output.exists() and script.exists() and plog.exists()):
        return False
    try:
        recorded = json.loads(plog.read_text(encoding="utf-8")).get("script_sha256", "")
        current = hashlib.sha256(script.read_bytes()).hexdigest()
        return bool(recorded) and recorded == current
    except (json.JSONDecodeError, OSError):
        return False


def _next_slot(data_dir: Path, date_str: str) -> int:
    """오늘 아직 업로드 안 된 첫 회차 반환 (수동 실행용 자동 회차 선택)."""
    import sqlite3

    uploaded = set()
    db_file = data_dir / "videos.sqlite"
    if db_file.exists():
        db = sqlite3.connect(db_file)
        try:
            rows = db.execute(
                "SELECT date FROM videos WHERE date LIKE ? AND status = 'uploaded'",
                (f"{date_str}%",),
            ).fetchall()
        finally:
            db.close()
        uploaded = {r[0] for r in rows}

    for i in range(1, 7):
        if f"{date_str}-{i}" not in uploaded:
            return i
    return 6


def _load_prepared_marker(work_dir: Path, run_id: str) -> dict | None:
    marker = work_dir / "prepared.json"
    if not marker.is_file():
        return None
    try:
        value = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict) or value.get("run_id") != run_id:
        return None
    quality_gate = value.get("quality_gate")
    if not isinstance(quality_gate, dict) or quality_gate.get("passed") is not True:
        return None
    return value


async def _render_reserve_after_failure(data_dir: Path, run_id: str, ffmpeg_path: str, error: Exception):
    if not can_use_reserve(error):
        raise error
    target = data_dir / "work" / run_id
    if is_subject_rejection(error):
        mark_rejected_story(data_dir, target)
    cards = ready_cards(data_dir, run_id=run_id)
    last = error
    for card in cards[:2]:
        staging_id = f"fallback-{run_id}-{card['id']}"
        staging = data_dir / "staging" / staging_id
        install_card(card, staging)
        try:
            rendered = await run_producer(
                data_dir, staging_id, ffmpeg_path, content_format="story",
                work_root="staging", strict_opening=True,
            )
            validate_upload_package(staging, ffmpeg_path)
        except Exception as exc:
            if not can_use_reserve(exc):
                raise
            if is_subject_rejection(exc):
                mark_rejected_story(data_dir, staging)
            last = exc
            continue
        log_path = staging / "produce_log.json"
        rendered = {**rendered, "output_file": str(target / "output.mp4")}
        log_payload = json.loads(log_path.read_text(encoding="utf-8"))
        log_payload["output_file"] = rendered["output_file"]
        log_path.write_text(json.dumps(log_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        for name in ("topic.json", "script.json", "produce_log.json", "output.mp4"):
            (staging / name).replace(target / name)
        return card, rendered
    raise last


async def run_pipeline(
    data_dir: Path,
    ffmpeg_path: str,
    slot: int = None,
    *,
    run_id_override: str | None = None,
) -> dict:
    """
    전체 파이프라인 실행: 리서처 → 작가 → 프로듀서 → 업로더

    Args:
        data_dir: 데이터 저장 경로
        ffmpeg_path: ffmpeg 실행 파일 경로
        slot: 오늘의 회차 (cron이 1/4/2/3 지정, None이면 자동 선택)

    Returns:
        run_log dict (각 단계 결과)
    """
    content_format = get_content_format()
    now = datetime.now().astimezone()
    if run_id_override is not None:
        window = slot_window(run_id_override)
        override_slot = int(window.run_id.rsplit("-", 1)[1])
        if slot is not None and slot != override_slot:
            raise ValueError("run_id override slot does not match slot")
        slot = override_slot
        run_id = window.run_id
    else:
        date_str = now.strftime("%Y%m%d")
        if slot is None:
            slot = _next_slot(data_dir, date_str)
        run_id = f"{date_str}-{slot}"

    decision = upload_decision(data_dir, run_id, now)
    if decision == "hold":
        run_log = {
            "date": run_id,
            "timestamp": now.isoformat(),
            "content_format": content_format,
            "stages": {
                "uploader": {
                    "status": "skipped",
                    "reason": "manual_review_required",
                }
            },
            "success": True,
            "message": "수동 영상 승인 대기",
        }
        log_file = data_dir / "logs" / f"run-{run_id}.json"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(
            json.dumps(run_log, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return run_log

    work_dir = data_dir / "work" / run_id
    work_dir.mkdir(parents=True, exist_ok=True)

    run_log = {
        "date": run_id,
        "timestamp": datetime.now().isoformat(),
        "content_format": content_format,
        "stages": {},
        "success": True,
        "message": "",
    }
    prepared = _load_prepared_marker(work_dir, run_id)
    if prepared is not None:
        run_log["prepared"] = prepared

    try:
        # 1. 트렌드 리서처 (오늘 결과가 이미 있고 검증 통과 시에만 재사용)
        from app.models import validate_topic, validate_script

        topic_file = work_dir / "topic.json"
        topic = None
        reserve_result = None
        package_format = content_format
        ignore_saved_script = False
        if topic_file.exists():
            try:
                saved_topic = json.loads(topic_file.read_text(encoding="utf-8"))
                if decision == "approved":
                    from app.models import validate_manual_story_topic

                    topic = validate_manual_story_topic(saved_topic)
                    package_format = topic["format"]
                else:
                    topic = validate_topic(saved_topic, content_format)
                    if content_format == "story" and not _output_matches_script(work_dir) and (
                        is_story_prompt_example(topic) or story_keys(topic) & rejected_story_keys(data_dir)
                    ):
                        topic = None
                        ignore_saved_script = True
                        raise ValueError("기존 자동 소재를 새로 선택합니다")
                    if isinstance(saved_topic.get("curated_reserve_id"), str):
                        run_log["curated_reserve_id"] = saved_topic["curated_reserve_id"]
                run_log["stages"]["researcher"] = {"status": "skipped", "topic": topic.get("topic", "")}
                print(f"[1/4] 리서처 건너뜀 (오늘 소재 이미 있음: {topic.get('topic', '')})")
            except Exception as e:
                if decision == "approved":
                    raise RuntimeError("승인된 수동 소재 파일이 유효하지 않습니다") from e
                print(f"[1/4] 기존 topic.json 검증 실패({e}) — 재생성")
        if topic is None:
            if decision == "approved":
                raise RuntimeError("승인된 수동 소재 파일이 없습니다")
            print("[1/4] 트렌드 리서처 실행 중...")
            try:
                topic = run_researcher(data_dir, run_id, content_format=content_format)
            except (RuntimeError, ValueError) as exc:
                if content_format != "story" or decision == "approved":
                    raise
                exc.prebuild_stage = "researcher"
                reserve_result = await _render_reserve_after_failure(data_dir, run_id, ffmpeg_path, exc)
                topic = reserve_result[0]["topic"]
            run_log["stages"]["researcher"] = {
                "status": "reserve" if reserve_result else "success",
                "topic": topic.get("topic", ""),
                "items_count": len(topic.get("items", [])),
            }
            print(f"✓ 소재 선정: {topic['topic']}")

        # 2. 대본 작가 (오늘 대본이 이미 있고 검증 통과 시에만 재사용)
        script_file = work_dir / "script.json"
        script = None
        if script_file.exists() and (not ignore_saved_script or reserve_result is not None):
            try:
                saved_script = json.loads(script_file.read_text(encoding="utf-8"))
                script = validate_script(
                    saved_script, package_format
                )
                if saved_script.get("writer_mode") in {"llm", "llm_retry", "verified_template", "curated_reserve"}:
                    script["writer_mode"] = saved_script["writer_mode"]
                run_log["stages"]["writer"] = {
                    "status": "skipped",
                    "title": script.get("title", ""),
                    "writer_mode": script.get("writer_mode", "legacy"),
                }
                print(f"[2/4] 작가 건너뜀 (오늘 대본 이미 있음: {script.get('title', '')})")
            except Exception as e:
                if decision == "approved":
                    raise RuntimeError("승인된 수동 대본 파일이 유효하지 않습니다") from e
                print(f"[2/4] 기존 script.json 검증 실패({e}) — 재생성")
        if script is None:
            if decision == "approved":
                raise RuntimeError("승인된 수동 대본 파일이 없습니다")
            print("[2/4] 대본 작가 실행 중...")
            try:
                script = run_writer(data_dir, run_id, content_format=content_format)
            except (RuntimeError, ValueError) as exc:
                if content_format != "story" or decision == "approved":
                    raise
                reserve_result = await _render_reserve_after_failure(data_dir, run_id, ffmpeg_path, exc)
                script = reserve_result[0]["script"]
                run_log["stages"]["researcher"] = {
                    "status": "reserve", "topic": reserve_result[0]["topic"]["topic"],
                }
            run_log["stages"]["writer"] = {
                "status": "success",
                "title": script.get("title", ""),
                "scenes_count": len(script.get("scenes", [])),
                "total_duration": script.get("total_duration_sec", 0),
                "writer_mode": script.get("writer_mode", "legacy"),
            }
            print(f"✓ 대본 생성: {script['title']} ({script.get('total_duration_sec')}초)")

        # 3. 영상 프로듀서 (영상이 있고 '그 영상을 만든 대본'과 현재 대본이 같을 때만 재사용)
        output_file = work_dir / "output.mp4"
        fresh = _output_matches_script(work_dir)
        if fresh and decision != "approved":
            existing_log = json.loads((work_dir / "produce_log.json").read_text(encoding="utf-8"))
            fresh = (existing_log.get("quality_gate") or {}).get("passed") is not False
            visual = existing_log.get("visual_relevance") or {}
            if fresh and (visual.get("opening_policy") == "verified_subject" or visual.get("source_manifest_version") == 1):
                cta_seconds = float((existing_log.get("cta") or {}).get("audio_duration") or 0)
                duration = float(existing_log.get("actual_duration") or 0) - cta_seconds
                fresh = not visual_quality_failures(existing_log.get("sources") or [], duration)
        if output_file.exists() and fresh:
            run_log["stages"]["producer"] = {"status": "skipped", "output_file": str(output_file)}
            print(f"[3/4] 프로듀서 건너뜀 (영상이 현재 대본과 일치)")
        else:
            if decision == "approved":
                raise RuntimeError("승인된 수동 영상 패키지가 유효하지 않습니다")
            if output_file.exists() and not fresh:
                print("[3/4] 기존 영상이 현재 대본 또는 품질 기준과 불일치 — 다시 제작")
            print("[3/4] 영상 프로듀서 실행 중...")
            options = {"strict_opening": True} if content_format == "story" else {}
            try:
                produce_log = await run_producer(
                    data_dir, run_id, ffmpeg_path, content_format=content_format, **options,
                )
                # Live story producer logs this marker. Older finished packages
                # and direct preview stubs keep their existing upload gate.
                if (produce_log.get("visual_relevance") or {}).get("opening_policy") == "verified_subject":
                    validate_upload_package(work_dir, ffmpeg_path)
            except (RuntimeError, ValueError) as exc:
                if content_format != "story" or decision == "approved":
                    raise
                reserve_result = await _render_reserve_after_failure(data_dir, run_id, ffmpeg_path, exc)
                card, produce_log = reserve_result
                run_log["stages"]["researcher"] = {"status": "reserve", "topic": card["topic"]["topic"]}
                run_log["stages"]["writer"] = {
                    "status": "reserve", "title": card["script"]["title"], "writer_mode": "curated_reserve",
                }
            run_log["stages"]["producer"] = {
                "status": "success",
                "output_file": produce_log.get("output_file", ""),
                "duration": produce_log.get("video_duration", 0),
            }
            print(f"✓ 영상 생성: {produce_log.get('output_file')}")
        if reserve_result:
            run_log["curated_reserve_id"] = reserve_result[0]["id"]

        # 4. 업로더 (중복/한도 체크는 업로더 내부에서 처리)
        print("[4/4] 업로더 실행 중...")
        upload_result = run_uploader(data_dir, run_id)
        run_log["stages"]["uploader"] = upload_result
        if decision == "approved":
            record_upload_result(
                data_dir, run_id, upload_result, datetime.now().astimezone()
            )
        if upload_result.get("status") == "uploaded":
            print(f"✓ 업로드 완료: {upload_result.get('url')}")
        else:
            print(f"[4/4] 업로드 건너뜀: {upload_result.get('reason', '')}")

        # 5. 분석가 — 기존 영상 성과 수집 + 카테고리별 리포트 갱신 (실패해도 파이프라인 성공 유지)
        try:
            print("[분석] 성과 리포트 갱신 중...")
            from app.agents.analyst import run_analyst
            report = run_analyst(data_dir)
            run_log["stages"]["analyst"] = {"status": "success", "insight": report.get("insight", "")}
            print(f"  ✓ {report.get('insight', '')}")
        except Exception as e:
            run_log["stages"]["analyst"] = {"status": "error", "error": str(e)}
            print(f"  ⚠️ 분석가 실패(무시): {e}")

        # 메시지를 확정한 뒤 로그 저장 (저장 후 설정하면 파일에 빈 메시지가 남는 버그 방지)
        run_log["message"] = "파이프라인 완료"
        log_file = data_dir / "logs" / f"run-{run_id}.json"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(json.dumps(run_log, ensure_ascii=False, indent=2), encoding="utf-8")

        return run_log

    except Exception as e:
        if decision == "approved":
            try:
                fail_upload_claim(data_dir, run_id, datetime.now().astimezone())
            except Exception:
                pass
        run_log["success"] = False
        run_log["message"] = str(e)
        # 실패한 단계 표시 (성공 기록된 단계 다음이 실패 지점)
        stage_order = ["researcher", "writer", "producer", "uploader"]
        done = set(run_log["stages"].keys())
        failed_stage = next((s for s in stage_order if s not in done), "unknown")
        run_log["stages"][failed_stage] = {"status": "error", "error": str(e)}

        log_file = data_dir / "logs" / f"run-{run_id}.json"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(json.dumps(run_log, ensure_ascii=False, indent=2), encoding="utf-8")

        raise
