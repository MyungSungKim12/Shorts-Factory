import hashlib
import json

import pytest

from app.agents import uploader
from app.services import quality_gate
from app.services.media_library import OpeningSourceRejected


def _package(tmp_path):
    script = {
        "format": "story",
        "title": "끝까지 읽어야 하는 이상한 지구 이야기!",
        "cta": "다음 기록도 궁금하다면 구독과 좋아요 부탁드립니다.",
        "scenes": [
            {"n": 1, "role": "hook", "narration": "첫 장면입니다."},
            {"n": 2, "role": "close", "narration": "처음의 질문은 이렇게 이어집니다."},
        ],
    }
    script_path = tmp_path / "script.json"
    script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    produce = {
        "script_sha256": hashlib.sha256(script_path.read_bytes()).hexdigest(),
        "intro": {"text": "끝까지 읽어야 하는 이상한 지구 이야기"},
        "cta": {
            "text": script["cta"], "embedded_in_body": False,
            "audio_duration": 4.0,
        },
    }
    (tmp_path / "produce_log.json").write_text(
        json.dumps(produce, ensure_ascii=False), encoding="utf-8"
    )
    (tmp_path / "output.mp4").write_bytes(b"video")
    return script, produce


def _valid_probe():
    return {
        "width": 1080, "height": 1920, "duration": 66.0,
        "video_codec": "h264", "audio_codec": "aac", "has_audio": True,
        "black_ratio": 0.01, "audio_duration": 65.9,
        "duration_delta": 0.1, "internal_silence_max": 0.0,
    }


def test_complete_upload_package_passes_and_persists_report(tmp_path, monkeypatch):
    _package(tmp_path)
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    result = quality_gate.validate_upload_package(tmp_path, "ffmpeg")

    assert result["passed"] is True
    saved = json.loads((tmp_path / "produce_log.json").read_text(encoding="utf-8"))
    assert saved["quality_gate"] == result


def test_quality_gate_rejects_missing_required_exact_source(tmp_path, monkeypatch):
    _, produce = _package(tmp_path)
    produce["visual_relevance"] = {
        "required_exact": True,
        "exact_source_count": 0,
        "generic_fallback_count": 4,
        "unrelated_fallback_count": 0,
    }
    (tmp_path / "produce_log.json").write_text(
        json.dumps(produce, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    with pytest.raises(RuntimeError, match="visual_exact_source"):
        quality_gate.validate_upload_package(tmp_path, "ffmpeg")

    saved = json.loads((tmp_path / "produce_log.json").read_text(encoding="utf-8"))
    assert "visual_exact_source" in saved["quality_gate"]["failures"]


def test_quality_gate_rejects_text_only_veo_as_exact_real_subject(
    tmp_path, monkeypatch
):
    _, produce = _package(tmp_path)
    produce["visual_relevance"] = {
        "required_exact": True,
        "exact_source_count": 0,
        "generic_fallback_count": 4,
        "unrelated_fallback_count": 0,
        "opening_strategy": "vertex_veo",
    }
    produce["intro"]["ai_generation"] = {
        "provider": "vertex_veo",
        "model": "veo-3.1-fast-generate-001",
        "subject_aligned": True,
    }
    (tmp_path / "produce_log.json").write_text(
        json.dumps(produce, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    with pytest.raises(RuntimeError, match="visual_exact_source"):
        quality_gate.validate_upload_package(tmp_path, "ffmpeg")


def test_quality_gate_rejects_ai_opening_without_reference_provenance(
    tmp_path, monkeypatch
):
    _, produce = _package(tmp_path)
    produce["visual_relevance"] = {
        "required_exact": False,
        "exact_source_count": 0,
        "generic_fallback_count": 0,
        "unrelated_fallback_count": 0,
        "opening_strategy": "vertex_veo_image",
    }
    produce["intro"]["ai_generation"] = {
        "provider": "vertex_veo",
        "status": "ready",
        "asset_id": "asset-1",
        "subject_key": "richat-structure",
    }
    (tmp_path / "produce_log.json").write_text(
        json.dumps(produce, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    with pytest.raises(RuntimeError, match="ai_opening_provenance"):
        quality_gate.validate_upload_package(tmp_path, "ffmpeg")


def test_quality_gate_accepts_logged_stock_fallback_when_exact_media_is_unavailable(
    tmp_path, monkeypatch
):
    _, produce = _package(tmp_path)
    produce["visual_relevance"] = {
        "required_exact": True,
        "exact_source_count": 0,
        "generic_fallback_count": 4,
        "unrelated_fallback_count": 0,
        "opening_strategy": "stock_after_exact_failure",
    }
    produce["intro"]["ai_generation"] = {
        "provider": "vertex_veo",
        "status": "skipped_unverified_real_subject",
        "exact_media_error": "required exact Wikimedia media is unavailable",
    }
    (tmp_path / "produce_log.json").write_text(
        json.dumps(produce, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    result = quality_gate.validate_upload_package(tmp_path, "ffmpeg")

    assert result["passed"] is True


def test_quality_gate_accepts_logged_stock_fallback_after_veo_failure(
    tmp_path, monkeypatch
):
    _, produce = _package(tmp_path)
    produce["visual_relevance"] = {
        "required_exact": True,
        "exact_source_count": 0,
        "generic_fallback_count": 4,
        "unrelated_fallback_count": 0,
        "opening_strategy": "stock_after_veo_failure",
    }
    produce["intro"]["ai_generation"] = {
        "provider": "vertex_veo",
        "status": "failed",
        "error": "quota unavailable",
    }
    (tmp_path / "produce_log.json").write_text(
        json.dumps(produce, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    result = quality_gate.validate_upload_package(tmp_path, "ffmpeg")

    assert result["passed"] is True


def test_strict_gate_rejects_lunar_intro_despite_logged_exact_failure_and_exact_body(
    tmp_path, monkeypatch
):
    _, produce = _package(tmp_path)
    (tmp_path / "topic.json").write_text(json.dumps({
        "visual_identity": {"exact_queries": ["exact: Patomskiy crater", "exact: crater"]},
    }), encoding="utf-8")
    produce["visual_relevance"] = {
        "opening_policy": "verified_subject",
        "required_exact": True,
        "opening_strategy": "stock_after_exact_failure",
    }
    produce["intro"]["ai_generation"] = {
        "provider": "vertex_veo", "status": "skipped_unverified_real_subject",
        "exact_media_error": "required exact Wikimedia media is unavailable",
    }
    produce["intro"]["visual_source"] = {
        "provider": "pexels_video", "media_id": "16090235",
        "source_url": "https://www.pexels.com/video/lunar-surface-crater-16090235/",
        "keyword": "Patomskiy crater", "subject_evidence": "Lunar surface crater",
    }
    produce["sources"] = [{
        "provider": "wikimedia_image", "media_id": "File:Patomskiy crater.jpg",
        "keyword": "Patomskiy crater", "exact_match": True,
    }]
    (tmp_path / "produce_log.json").write_text(json.dumps(produce), encoding="utf-8")
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    with pytest.raises(OpeningSourceRejected, match="visual_opening_evidence"):
        quality_gate.validate_upload_package(tmp_path, "ffmpeg")

    saved = json.loads((tmp_path / "produce_log.json").read_text(encoding="utf-8"))
    assert "visual_opening_evidence" in saved["quality_gate"]["failures"]


def test_strict_gate_accepts_curated_reserve_and_hook_narration(tmp_path, monkeypatch):
    script, produce = _package(tmp_path)
    (tmp_path / "topic.json").write_text(json.dumps({
        "target_keyword": "Delicate Arch",
        "visual_identity": {"exact_queries": ["exact: Delicate Arch"]},
    }), encoding="utf-8")
    produce["visual_relevance"] = {"required_exact": True, "opening_strategy": "curated_reserve"}
    produce["intro"].update({
        "mode": "hook_narration", "scene_n": 1, "start_sec": 0, "body_start": 0,
        "text": script["scenes"][0]["narration"],
        "visual_source": {
            "provider": "curated_reserve", "media_id": "delicate-arch", "license": "Public domain",
            "subject_evidence": "Delicate Arch", "verified_subject": True,
            "keyword": "Delicate Arch", "exact_match": True,
            "source_url": "https://www.nps.gov/arch/planyourvisit/delicate-arch.htm",
        },
    })
    produce["sources"] = [{"scene": 1, "shot": 1, "duration_sec": 15.5,
                           **produce["intro"]["visual_source"]}]
    produce["sources"].extend({
        "scene": n, "shot": n, "duration_sec": 15.5,
        "provider": "pexels_photo", "media_id": f"arch-view-{n}",
    } for n in (2, 3, 4))
    (tmp_path / "produce_log.json").write_text(json.dumps(produce), encoding="utf-8")
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    assert quality_gate.validate_upload_package(tmp_path, "ffmpeg", require_verified_opening=True)["passed"]


def test_upload_gate_rejects_repeated_pair_even_with_valid_video_and_audio(tmp_path, monkeypatch):
    from app.services.shorts_visual_quality import VisualDiversityRejected

    _, produce = _package(tmp_path)
    produce["visual_relevance"] = {"source_manifest_version": 1}
    produce["sources"] = [
        {"provider": "pexels_photo", "media_id": "A" if n % 2 else "B", "duration_sec": 6.2}
        for n in range(10)
    ]
    (tmp_path / "produce_log.json").write_text(json.dumps(produce), encoding="utf-8")
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())
    with pytest.raises(VisualDiversityRejected, match="visual_repeated_pair"):
        quality_gate.validate_upload_package(tmp_path, "ffmpeg")


def test_strict_hook_gate_rejects_proven_intro_metadata_for_a_different_first_shot(
    tmp_path, monkeypatch
):
    script, produce = _package(tmp_path)
    (tmp_path / "topic.json").write_text(json.dumps({
        "visual_identity": {"exact_queries": ["exact: airplane window breather hole"]},
    }), encoding="utf-8")
    proven_source = {
        "provider": "pexels_video", "media_id": "123",
        "source_url": "https://www.pexels.com/video/airplane-window-with-a-breather-hole-123/",
    }
    produce["intro"].update({
        "mode": "hook_narration", "scene_n": 1, "start_sec": 0, "body_start": 0,
        "text": script["scenes"][0]["narration"], "visual_source": proven_source,
    })
    produce["sources"] = [{
        "scene": 1, "shot": 1, "provider": "pexels_video", "media_id": "456",
        "source_url": "https://www.pexels.com/video/generic-airplane-window-456/",
    }, {"scene": 1, "shot": 2, **proven_source}]
    (tmp_path / "produce_log.json").write_text(json.dumps(produce), encoding="utf-8")
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    with pytest.raises(OpeningSourceRejected):
        quality_gate.validate_upload_package(tmp_path, "ffmpeg", require_verified_opening=True)


def test_quality_gate_rejects_hook_narration_that_repeats_title(tmp_path, monkeypatch):
    _, produce = _package(tmp_path)
    produce["intro"].update(mode="hook_narration", scene_n=1, start_sec=0, body_start=0)
    (tmp_path / "produce_log.json").write_text(json.dumps(produce), encoding="utf-8")
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    with pytest.raises(RuntimeError, match="intro_text"):
        quality_gate.validate_upload_package(tmp_path, "ffmpeg")


def test_quality_gate_rejects_unrelated_visual_fallback(tmp_path, monkeypatch):
    _, produce = _package(tmp_path)
    produce["visual_relevance"] = {
        "required_exact": False,
        "exact_source_count": 0,
        "generic_fallback_count": 0,
        "unrelated_fallback_count": 1,
    }
    (tmp_path / "produce_log.json").write_text(
        json.dumps(produce, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    with pytest.raises(RuntimeError, match="visual_unrelated_fallback"):
        quality_gate.validate_upload_package(tmp_path, "ffmpeg")


def test_quality_gate_revalidates_claimed_exact_sources(tmp_path, monkeypatch):
    _, produce = _package(tmp_path)
    produce["visual_relevance"] = {
        "required_exact": True,
        "exact_source_count": 1,
        "generic_fallback_count": 0,
        "unrelated_fallback_count": 0,
    }
    produce["sources"] = [{
        "provider": "wikimedia_image",
        "media_id": "File:Flag of Mauritania.jpg",
        "keyword": "Richat Structure Mauritania",
        "exact_match": True,
    }]
    (tmp_path / "produce_log.json").write_text(
        json.dumps(produce, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    with pytest.raises(RuntimeError, match="visual_exact_source"):
        quality_gate.validate_upload_package(tmp_path, "ffmpeg")

    saved = json.loads((tmp_path / "produce_log.json").read_text(encoding="utf-8"))
    assert "visual_exact_source" in saved["quality_gate"]["failures"]
    assert "visual_unrelated_fallback" in saved["quality_gate"]["failures"]


def test_quality_gate_rejects_animal_intro_for_non_animal_story(tmp_path, monkeypatch):
    script, produce = _package(tmp_path)
    script["title"] = "남극 얼음 밑, 바다괴물 알"
    script["hook"] = "남극 얼음 아래에서 고대 생물의 흔적이 나왔습니다."
    (tmp_path / "script.json").write_text(
        json.dumps(script, ensure_ascii=False), encoding="utf-8"
    )
    produce["script_sha256"] = hashlib.sha256((tmp_path / "script.json").read_bytes()).hexdigest()
    produce["intro"]["text"] = script["title"]
    produce["intro"]["visual_source"] = {
        "provider": "pexels_video",
        "keyword": "Antarctica marine reptile fossils",
        "source_url": "https://www.pexels.com/video/sea-turtles-swimming-11358398/",
        "subject_evidence": "sea turtles swimming in sea life sanctuary",
    }
    (tmp_path / "produce_log.json").write_text(
        json.dumps(produce, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: _valid_probe())

    with pytest.raises(RuntimeError, match="visual_intro_mismatch"):
        quality_gate.validate_upload_package(tmp_path, "ffmpeg")


@pytest.mark.parametrize(
    ("mutation", "failure"),
    [
        (lambda script, produce, report: produce.update(script_sha256="wrong"), "script_hash"),
        (lambda script, produce, report: produce["intro"].update(text="잘린 제목"), "intro_text"),
        (lambda script, produce, report: produce["cta"].update(embedded_in_body=True), "cta_duplicate"),
        (lambda script, produce, report: produce["cta"].update(text="다른 CTA"), "cta_text"),
        (lambda script, produce, report: report.update(duration_delta=0.8), "audio_duration_delta"),
        (lambda script, produce, report: report.update(internal_silence_max=1.5), "internal_silence"),
    ],
)
def test_upload_package_rejects_each_semantic_failure(
    tmp_path, monkeypatch, mutation, failure
):
    script, produce = _package(tmp_path)
    report = _valid_probe()
    mutation(script, produce, report)
    (tmp_path / "produce_log.json").write_text(
        json.dumps(produce, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(quality_gate, "probe_video", lambda *args: report)

    with pytest.raises(RuntimeError, match="업로드 품질검사 실패"):
        quality_gate.validate_upload_package(tmp_path, "ffmpeg")

    saved = json.loads((tmp_path / "produce_log.json").read_text(encoding="utf-8"))
    assert failure in saved["quality_gate"]["failures"]


def test_uploader_does_not_create_youtube_client_when_quality_gate_fails(
    tmp_path, monkeypatch
):
    work = tmp_path / "work" / "20260721-2"
    work.mkdir(parents=True)
    script, _ = _package(work)
    (work / "topic.json").write_text(json.dumps({
        "verification_method": "grounded_search"
    }), encoding="utf-8")
    called = []

    monkeypatch.setattr(uploader, "_validate_video_file", lambda path: None)
    monkeypatch.setattr(
        uploader, "validate_upload_package",
        lambda *args: (_ for _ in ()).throw(RuntimeError("QC blocked")),
        raising=False,
    )
    monkeypatch.setattr(uploader, "_get_youtube_client", lambda: called.append(True))

    with pytest.raises(RuntimeError, match="QC blocked"):
        uploader.run_uploader(tmp_path, "20260721-2")

    assert called == []

