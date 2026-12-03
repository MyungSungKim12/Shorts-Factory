import json
from datetime import datetime, timedelta

import pytest

from app.agents.story_producer import visual_filter
from app.services.asset_catalog import _candidate_duplicate


def test_photo_and_video_keep_fixed_framing():
    for name in ("photo.jpg", "clip.mp4"):
        left = visual_filter(name, 4, motion_index=0)
        right = visual_filter(name, 4, motion_index=1)
        assert left == right
        assert "zoompan" not in left


def test_photo_extends_one_prepared_frame_without_reprocessing_for_cut_duration(tmp_path, monkeypatch):
    from app.agents import story_producer

    for preserve in (False, True):
        commands = []
        monkeypatch.setattr(story_producer, "_run_ffmpeg", commands.append)
        monkeypatch.setattr(story_producer, "_average_content_luma", lambda *a: 65)
        story_producer._encode_visual(tmp_path / "still.jpg", tmp_path / "out.mp4",
                                      4, "ffmpeg", preserve_full=preserve)
        options = commands[0]
        assert options[options.index("-t") + 1] == "0.1"
        assert options.index("-t") < options.index("-i")
        assert "trim=end_frame=1,tpad=stop_mode=clone" in " ".join(options)


@pytest.mark.parametrize(("candidate", "prior"), [
    ("오르비에토 지하도시", "쿠버페디 지하도시"),
    ("파리 카타콤", "이집트 지하, 수천만 동물 미라의 거대 카타콤"),
    ("에든버러 지하 금고", "북극 지하 130m, 인류 최후의 씨앗 금고"),
])
def test_generic_subject_categories_do_not_hide_different_locations(candidate, prior):
    assert not _candidate_duplicate({"title_ko": candidate, "category": "지하유적"}, [prior])


def test_common_subject_with_particle_is_still_duplicate():
    assert _candidate_duplicate({"title_ko": "파리 카타콤"}, ["파리의 지하 카타콤에 남은 기록"])


def _shots(ids, seconds=5):
    return [
        {"provider": "curated_reserve", "media_id": key, "kind": "image", "duration_sec": seconds}
        for key in ids
    ]


def test_distinct_sources_instead_of_counting_encoded_cuts():
    from app.services.shorts_visual_quality import visual_quality_failures

    assert "visual_too_few_sources" in visual_quality_failures(_shots("ABABABAB"), 40)
    assert "visual_repeated_pair" in visual_quality_failures(_shots("ABABABAB"), 40)
    assert visual_quality_failures(_shots("ABCDEFAB"), 40) == []


def test_duplicate_bytes_and_long_photo_do_not_pass_as_distinct_cuts():
    from app.services.shorts_visual_quality import visual_quality_failures

    sources = _shots("ABCDEFGH")
    sources[0].update(duration_sec=10, content_sha256="a" * 64)
    sources[1].update(content_sha256="a" * 64)
    assert "visual_source_overexposed" in visual_quality_failures(sources, 45)


def test_same_provider_id_with_different_encodings_still_counts_once():
    from app.services.shorts_visual_quality import visual_quality_failures

    sources = _shots("AABC", seconds=10)
    sources[0]["content_sha256"] = "c" * 64
    sources[1]["content_sha256"] = "d" * 64
    assert "visual_too_few_sources" in visual_quality_failures(sources, 40)


def test_long_scene_does_not_generate_an_artificial_alternating_pair():
    from app.agents.story_producer import _plan_visuals

    scene = {"n": 1, "role": "context", "visuals": ["outside", "detail"]}
    timeline = _plan_visuals([scene], {1: 15}, {1: [
        ("a.jpg", {"media_id": "A"}), ("b.jpg", {"media_id": "B"}),
    ]}, [])
    ids = "".join(meta["media_id"] for _, _, meta in timeline)
    assert ids.startswith("AA") and ids.endswith("BB")
    assert "BA" not in ids


def test_rejected_subject_uses_exact_identity_not_title_and_expires(tmp_path):
    from app.services.story_rejections import mark_rejected_story, rejected_story_keys, story_keys

    topic = {"topic": "전자레인지 첫 제목", "visual_identity": {"exact_queries": ["exact: Microwave Door Mesh"]}}
    when = datetime(2026, 12, 3, 11)
    work = tmp_path / "try"
    work.mkdir()
    (work / "topic.json").write_text(json.dumps(topic), encoding="utf-8")
    assert mark_rejected_story(tmp_path, work, now=when)
    renamed = {**topic, "topic": "제목 다시 작성"}
    other = {"topic": "다른 주제", "target_keyword": "microwave turntable"}
    assert story_keys(renamed) & rejected_story_keys(tmp_path, now=when + timedelta(hours=1))
    assert not story_keys(other) & rejected_story_keys(tmp_path, now=when + timedelta(hours=1))
    assert rejected_story_keys(tmp_path, now=when + timedelta(hours=37)) == set()
