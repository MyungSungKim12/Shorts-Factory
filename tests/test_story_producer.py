"""스토리 샷 계획, 렌더링 필터, 프로듀서 라우팅 테스트."""
import asyncio
import json
import shutil
from pathlib import Path

import pytest

from app.agents import producer
from app.agents import story_producer


@pytest.mark.parametrize("curated, strict", [(False, False), (False, True), (True, True)])
def test_story_starts_with_first_scene_once_and_keeps_title_on_screen(tmp_path, monkeypatch, curated, strict):
    work_dir = tmp_path / "work" / "opening"
    work_dir.mkdir(parents=True)
    topic = {"topic": "Richat Structure", "visual_identity": _visual_identity()}
    if curated:
        topic["curated_reserve_id"] = "richat"
    (work_dir / "topic.json").write_text(json.dumps(topic), encoding="utf-8")
    hook = "사막에 거대한 원이 있어요."
    title = "사막의 원을 하늘에서 보면"
    scene_texts = [hook, "동그란 암석층이 이어져요."]
    script = dict(
        title=title, hook=hook, cta="구독과 좋아요 부탁드려요.",
        scenes=[{
            "n": n, "role": role, "narration": text, "duration_sec": 3,
            "visuals": ["Richat Structure", "Mauritania Richat Structure"],
        } for n, (role, text) in enumerate(zip(("hook", "close"), scene_texts), 1)],
    )
    (work_dir / "script.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    reference = tmp_path / "proof.jpg"
    closeup = tmp_path / "proof-close.jpg"
    for path in (reference, closeup):
        path.touch()
    source = {
        "provider": "curated_reserve" if curated else "wikimedia_image",
        "media_id": "File:Richat Structure Mauritania.jpg",
        "keyword": "exact: Richat Structure Mauritania",
        "source_url": "https://commons.wikimedia.org/wiki/File:Richat_Structure_Mauritania.jpg",
        "subject_evidence": "Richat Structure Mauritania",
        "license": "Public domain",
        "exact_match": True,
        "verified_subject": True,
    }
    spoken = []
    visuals = []
    finish = {}

    def prepare(text, raw, wav, ffmpeg, **kwargs):
        spoken.append(text)
        return story_producer.TTSResult(wav, "supertonic", "F4", 1.1), 2.4

    def fake_finish(concat, output, srt, title_overlay, *args, **kwargs):
        finish["subtitles"] = srt.read_text(encoding="utf-8")

    def visual(media, output, duration, ffmpeg, **kwargs):
        visuals.append(media)

    def unexpected(*args, **kwargs):
        pytest.fail("curated artwork must not trigger online source selection")

    async def fetch(*args, **kwargs):
        if curated:
            unexpected()
        return closeup, source

    monkeypatch.setattr(story_producer, "load_reserve_media", lambda *args: (
        [(reference, source), (closeup, {**source, "media_id": "Richat Structure Mauritania closeup"})]
        if curated else []
    ), raising=False)
    monkeypatch.setattr(story_producer, "_select_opening_source", unexpected if curated else lambda *args, **kwargs: {
        "required_media": reference, "required_metadata": source, "ai_generation": None,
        "ai_media": None, "strategy": "exact_stock",
    })
    monkeypatch.setattr(story_producer, "_prepare_narration", prepare)
    monkeypatch.setattr(story_producer, "fetch_story_media", fetch)
    monkeypatch.setattr(story_producer, "_encode_visual", visual)
    monkeypatch.setattr(story_producer, "_duration", lambda *args: 2.4)
    monkeypatch.setattr(story_producer, "_concat_files", lambda *args: None)
    monkeypatch.setattr(story_producer, "_attach_narration", lambda *args: None)
    monkeypatch.setattr(story_producer, "_create_transition_tone", lambda *args: False)
    monkeypatch.setattr(story_producer, "_create_title_overlay", lambda text, path: {"text": text})
    monkeypatch.setattr(story_producer, "_finish_video", fake_finish)
    monkeypatch.setenv("TTS_SPEED", "1.1")

    result = asyncio.run(story_producer.run_story_producer(
        tmp_path, "opening", "ffmpeg", strict_opening=strict,
    ))

    assert spoken == [*scene_texts, script["cta"]]
    assert result["layout"]["title"]["text"] == title
    assert title not in finish["subtitles"]
    assert finish["subtitles"].startswith("1\n00:00:00,000 --> 00:00:02,400\n")
    assert result["intro"]["mode"] == "hook_narration"
    assert result["intro"]["text"] == hook
    assert result["intro"]["start_sec"] == result["intro"]["body_start"] == 0
    assert result["intro"]["tts"]["voice"] == "F4"
    assert visuals[0] == reference
    if strict:
        assert result["visual_relevance"]["opening_policy"] == "verified_subject"
    if curated:
        assert set(visuals) == {reference, closeup}
        assert result["visual_relevance"]["opening_strategy"] == "curated_reserve"


def _visual_identity():
    return {
        "required_exact": True,
        "exact_queries": ["exact: Richat Structure Mauritania"],
        "safe_fallbacks": ["desert aerial"],
    }


def test_strict_story_rejects_unverified_first_shot_before_synthesizing(tmp_path, monkeypatch):
    work_dir = tmp_path / "work" / "invalid-opener"
    work_dir.mkdir(parents=True)
    (work_dir / "topic.json").write_text(json.dumps({
        "topic": "Richat Structure", "visual_identity": _visual_identity(),
    }), encoding="utf-8")
    (work_dir / "script.json").write_text(json.dumps({
        "title": "Richat Structure", "scenes": [{
            "n": 1, "role": "hook", "narration": "사막에 거대한 원이 있어요.",
            "visuals": ["Richat Structure", "Mauritania Richat Structure"],
        }],
    }), encoding="utf-8")

    monkeypatch.setattr(story_producer, "_select_opening_source", lambda *args, **kwargs: {
        "required_media": None, "required_metadata": {}, "ai_generation": None,
        "ai_media": None, "strategy": "stock_only",
    })

    async def unrelated(*args, opening_identity, data_dir):
        assert opening_identity == _visual_identity()
        assert data_dir == tmp_path
        return tmp_path / "desert.jpg", {
            "provider": "pexels_image", "media_id": "321",
            "source_url": "https://www.pexels.com/photo/sandy-desert-321/",
            "keyword": "Richat Structure Mauritania",
        }

    monkeypatch.setattr(story_producer, "fetch_story_media", unrelated)
    monkeypatch.setattr(story_producer, "_prepare_narration", lambda *args, **kwargs: pytest.fail(
        "an unverified opening should fail before synthesis",
    ))

    with pytest.raises(story_producer.OpeningSourceRejected):
        asyncio.run(story_producer.run_story_producer(
            tmp_path, "invalid-opener", "ffmpeg", strict_opening=True,
        ))
    assert not (work_dir / "produce_log.json").exists()


def _opening_call(tmp_path, **kwargs):
    return story_producer._select_opening_source(
        _visual_identity(),
        {"topic": "Richat Structure"},
        tmp_path,
        tmp_path / "temporary",
        set(),
        ffmpeg_path="ffmpeg",
        run_id="20260722-1",
        **kwargs,
    )


def test_existing_exact_ai_asset_prevents_new_veo_call(tmp_path):
    from app.services.ai_opening_library import AiOpeningLibrary

    library = AiOpeningLibrary(tmp_path)
    asset_id, asset_dir = library.create_asset_workspace("richat-structure-mauritania")
    reference = asset_dir / "reference.jpg"
    master = asset_dir / "master.mp4"
    opening = asset_dir / "opening.mp4"
    for path in (reference, master, opening):
        path.write_bytes(b"asset")
    library.register_asset(metadata={
        "asset_id": asset_id,
        "subject_key": "richat-structure-mauritania",
        "reuse_scope": "exact_subject",
        "status": "ready",
        "reference_path": str(reference),
        "master_path": str(master),
        "opening_path": str(opening),
        "source_url": "https://commons.wikimedia.org/wiki/File:Richat.jpg",
        "license": "CC BY-SA 4.0",
        "model": "veo-3.1-fast-generate-001",
        "prompt": "slow push",
    })

    selected = _opening_call(
        tmp_path,
        library=library,
        generator=lambda *args, **kwargs: pytest.fail("Veo must not be called"),
    )

    assert selected["strategy"] == "ai_library"
    assert selected["ai_media"] == opening
    assert selected["required_media"] == reference
    assert selected["ai_generation"]["reused"] is True


def test_verified_exact_image_can_seed_veo_opening(tmp_path, monkeypatch):
    exact = tmp_path / "exact.jpg"
    exact.write_bytes(b"image")
    monkeypatch.setattr(
        story_producer,
        "fetch_required_exact_media",
        lambda *args: (
            exact,
            {
                "provider": "wikimedia_image", "exact_match": True,
                "source_url": "https://commons.wikimedia.org/wiki/File:Richat.jpg",
                "license": "CC BY-SA 4.0", "media_id": "File:Richat.jpg",
                "keyword": "Richat Structure Mauritania",
            },
        ),
    )

    def fake_generator(reference, output, subject):
        from app.services.vertex_video import VeoGenerationResult

        output.write_bytes(b"master")
        return VeoGenerationResult(output, "veo-test", 4, 2.0)

    def fake_derivative(master, output, **kwargs):
        shutil.copy2(master, output)
        return output

    selected = _opening_call(
        tmp_path,
        generator=fake_generator,
        validator=lambda *args, **kwargs: {"passed": True, "failures": []},
        derivative_builder=fake_derivative,
    )

    assert selected["strategy"] == "vertex_veo_image"
    assert selected["ai_media"].read_bytes() == b"master"
    assert selected["required_media"].read_bytes() == b"image"
    assert "media/ai_openings" in selected["ai_media"].as_posix()


def test_automatic_verified_opening_keeps_real_image_and_skips_veo(tmp_path, monkeypatch):
    exact = tmp_path / "exact.jpg"
    exact.write_bytes(b"verified original")
    source = {"provider": "wikimedia_image", "exact_match": True, "media_id": "File:Richat.jpg"}
    monkeypatch.setattr(story_producer, "fetch_required_exact_media", lambda *args, **kwargs: (exact, source))
    selection = _opening_call(
        tmp_path, strict_opening=True,
        generator=lambda *args: pytest.fail("Automatic first shot must use the real source"),
    )
    assert selection["required_media"] == exact
    assert selection["ai_media"] is None
    assert selection["strategy"] == "verified_reference_only"


def test_two_veo_candidates_keep_both_and_select_closest_reference(
    tmp_path, monkeypatch
):
    exact = tmp_path / "exact.jpg"
    exact.write_bytes(b"image")
    monkeypatch.setenv("VEO_CANDIDATES", "2")
    monkeypatch.setattr(
        story_producer,
        "fetch_required_exact_media",
        lambda *args: (
            exact,
            {
                "provider": "wikimedia_image",
                "exact_match": True,
                "source_url": "https://commons.wikimedia.org/wiki/File:Richat.jpg",
                "license": "CC BY-SA 4.0",
                "media_id": "File:Richat.jpg",
            },
        ),
    )
    generated_count = 0

    def fake_generator(reference, output, subject):
        nonlocal generated_count
        from app.services.vertex_video import VeoGenerationResult

        generated_count += 1
        output.write_bytes(f"candidate-{generated_count}".encode())
        return VeoGenerationResult(output, "veo-test", 4, 0.32)

    def fake_validator(reference, master, **kwargs):
        distance = 30 if master.read_bytes() == b"candidate-1" else 8
        return {
            "passed": True,
            "failures": [],
            "report": {"reference_frame_distance": distance, "dark_content_ratio": 0.0},
        }

    selected = _opening_call(
        tmp_path,
        generator=fake_generator,
        validator=fake_validator,
        derivative_builder=lambda master, output, **kwargs: shutil.copy2(master, output),
    )

    assert generated_count == 2
    assert selected["ai_media"].read_bytes() == b"candidate-2"
    assert selected["ai_generation"]["candidate_count"] == 2
    assert len(list((tmp_path / "media" / "ai_openings").iterdir())) == 2


def test_missing_exact_stock_does_not_invent_real_subject_with_ai(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        story_producer,
        "fetch_required_exact_media",
        lambda *args: (_ for _ in ()).throw(RuntimeError("no exact stock")),
    )

    selected = _opening_call(tmp_path)

    assert selected["required_media"] is None
    assert selected["strategy"] == "stock_after_exact_failure"
    assert selected["ai_generation"]["status"] == "skipped_unverified_real_subject"
    assert "no exact stock" in selected["ai_generation"]["exact_media_error"]


def test_exact_failure_stock_fallback_is_nonfatal(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        story_producer,
        "fetch_required_exact_media",
        lambda *args: (_ for _ in ()).throw(RuntimeError("no exact stock")),
    )

    selected = _opening_call(tmp_path)

    assert selected["strategy"] == "stock_after_exact_failure"
    assert selected["ai_generation"]["status"] == "skipped_unverified_real_subject"


def test_veo_failure_keeps_verified_exact_stock(tmp_path, monkeypatch):
    from app.services.vertex_video import VeoGenerationFailed

    exact = tmp_path / "exact.jpg"
    exact.write_bytes(b"image")
    monkeypatch.setattr(
        story_producer,
        "fetch_required_exact_media",
        lambda *args: (
            exact,
            {
                "provider": "wikimedia_image", "exact_match": True,
                "source_url": "https://commons.wikimedia.org/wiki/File:Richat.jpg",
                "license": "CC BY-SA 4.0", "media_id": "File:Richat.jpg",
                "keyword": "Richat Structure Mauritania",
            },
        ),
    )

    def fail_generation(*args, **kwargs):
        raise VeoGenerationFailed("quota unavailable")

    selected = _opening_call(tmp_path, generator=fail_generation)

    assert selected["strategy"] == "stock_after_veo_failure"
    assert selected["required_media"].read_bytes() == b"image"
    assert selected["ai_media"] is None
    assert "quota unavailable" in selected["ai_generation"]["error"]


def test_intro_title_comma_becomes_explicit_short_ssml_pause():
    assert story_producer._intro_pause_ssml(
        "사하라의 눈, 리차트 구조의 비밀"
    ) == (
        '<speak>사하라의 눈<break time="250ms"/>'
        "리차트 구조의 비밀</speak>"
    )


def test_intro_title_without_separator_keeps_plain_text_input():
    assert story_producer._intro_pause_ssml("끝까지 보면 놀라운 이야기") is None


def test_tts_text_removes_thousands_separators_before_reading_metric_units():
    assert story_producer._tts_text(
        "깊이는 12,262m이고, 목표는 12,000m였습니다."
    ) == "깊이는 12262미터이고, 목표는 12000미터였습니다."


def test_tts_text_turns_hard_separators_into_natural_reading_commas():
    assert story_producer._tts_text(
        "1위: 블러드 폴스 - 붉은 빙하의 기록"
    ) == "1위, 블러드 폴스, 붉은 빙하의 기록"


def test_tts_ssml_adds_short_breaths_without_inserting_spoken_words():
    ssml = story_producer._tts_ssml("사하라의 눈, 리차트 구조의 비밀입니다.")

    assert ssml == (
        '<speak>사하라의 눈,<break time="120ms"/> '
        '리차트 구조의 비밀입니다.<break time="220ms"/></speak>'
    )
    assert "잠깐" not in ssml


def test_story_cta_keeps_topic_aware_copy_with_both_actions():
    value, fallback = story_producer.normalize_story_cta(
        "이런 자연의 비밀이 더 궁금하다면 구독과 좋아요 부탁드립니다."
    )
    assert value.startswith("이런 자연의 비밀")
    assert fallback is False


@pytest.mark.parametrize("value", ["", "다음 이야기도 구독해 주세요.", "좋아요 부탁드립니다."])
def test_story_cta_falls_back_when_an_action_is_missing(value):
    normalized, fallback = story_producer.normalize_story_cta(value)
    assert normalized == "이런 이야기가 더 궁금하다면, 구독과 좋아요 부탁드립니다."
    assert fallback is True


def test_cta_plan_does_not_append_when_last_scene_already_reads_same_cta():
    cta = "이 신비로운 자연의 비밀이 흥미로우셨다면 구독과 좋아요 부탁드립니다."
    script = {
        "cta": cta,
        "scenes": [{
            "n": 7,
            "role": "close",
            "narration": f"데스밸리의 돌들입니다. {cta}",
        }],
    }

    plan = story_producer.build_story_cta_plan(script)

    assert plan["text"] == cta
    assert plan["embedded_in_body"] is True
    assert plan["append"] is False


def test_cta_plan_appends_when_close_has_no_subscription_request():
    script = {
        "cta": "이번 이야기가 더 궁금하다면 구독과 좋아요 부탁드립니다.",
        "scenes": [{"n": 7, "role": "close", "narration": "대자연이 만든 결과였습니다."}],
    }

    plan = story_producer.build_story_cta_plan(script)

    assert plan["embedded_in_body"] is False
    assert plan["append"] is True


def test_caption_split_never_breaks_korean_word_mid_token():
    chunks = story_producer._split_caption("1년에 300일 동안 번개가 칩니다.", max_len=8)
    assert "300일" in " ".join(chunks).split()
    assert all(chunk not in {"30", "0일"} for chunk in chunks)


def test_caption_keeps_unspaced_long_token_whole():
    token = "초장문공백없는한국어토큰"
    assert story_producer._split_caption(token, max_len=5) == [token]


def test_title_wrap_uses_at_most_two_lines_without_breaking_words():
    title = "1년에 300일 동안 번개가 치는 호수의 비밀"
    lines = story_producer._wrap_title(title, max_chars=12, max_lines=2)
    assert len(lines) == 2
    assert " ".join(lines) == title
    assert "300일" in lines[0] or "300일" in lines[1]


def test_each_story_beat_becomes_short_visual_shots():
    script = {"scenes": [{
        "n": 1,
        "role": "hook",
        "narration": "비가 없는데 물이 남아 있습니다.",
        "visuals": ["desert lake aerial", "cracked desert ground"],
        "duration_sec": 8,
        "emphasis": ["물이 남아 있습니다"],
    }]}
    shots = story_producer.build_shot_plan(script)
    assert len(shots) == 4
    assert all(1.8 <= shot["duration_sec"] <= 2.2 for shot in shots)
    assert {shot["keyword"] for shot in shots} == {
        "desert lake aerial", "cracked desert ground"
    }
    assert [shot["shot_n"] for shot in shots] == [1, 2, 3, 4]


def test_long_beat_adds_shots_instead_of_exceeding_four_seconds():
    script = {"scenes": [{
        "n": 3, "role": "mechanism", "narration": "긴 설명",
        "visuals": ["underground water", "desert spring"],
        "duration_sec": 15, "emphasis": [],
    }]}
    shots = story_producer.build_shot_plan(script)
    assert len(shots) == 5
    assert all(2.2 <= shot["duration_sec"] <= 3.0 for shot in shots)
    assert abs(sum(shot["duration_sec"] for shot in shots) - 15) < 0.01


def test_retention_shot_ranges_are_role_specific():
    assert story_producer._shot_duration_range("hook") == (1.8, 2.2)
    assert story_producer._shot_duration_range("context") == (2.4, 3.2)
    assert story_producer._shot_duration_range("mechanism") == (2.2, 3.0)
    assert story_producer._shot_duration_range("payoff") == (2.0, 2.8)
    assert story_producer._shot_duration_range("close") == (2.5, 3.5)


def test_spoken_intro_keeps_the_complete_topic_phrase():
    assert (
        story_producer._spoken_intro("300일 동안 번개가 멈추지 않는 마을의 비밀")
        == "300일 동안 번개가 멈추지 않는 마을의 비밀"
    )


def test_spoken_intro_never_cuts_a_title_mid_phrase():
    title = "딸기우유 빛깔 호수가 분홍빛을 유지하는 신비로운 이유"
    assert story_producer._spoken_intro(title) == title


def test_still_image_filter_has_fixed_framing_without_ranking_bands():
    vf = story_producer.visual_filter("shot.jpg", duration=3.0)
    assert "zoompan" not in vf
    assert "crop=1080:1330" in vf
    assert "pad=1080:1920:0:260:black" in vf
    assert "setsar=1" in vf


def test_video_filter_is_full_frame_vertical():
    vf = story_producer.visual_filter("shot.mp4", duration=3.0)
    assert "scale=1080:1330" in vf
    assert "crop=1080:1330" in vf
    assert "pad=1080:1920:0:260:black" in vf
    assert "setsar=1" in vf
    assert "zoompan" not in vf


def test_video_does_not_add_motion_by_shot_index():
    first = story_producer.visual_filter("shot.mp4", 2.5, motion_index=0)
    second = story_producer.visual_filter("shot.mp4", 2.5, motion_index=1)
    assert "scale=1080:1330" in first
    assert first == second
    assert "crop=1080:1330" in first
    assert "crop=1080:1330" in second


def test_encode_visual_rerenders_dark_shot_with_limited_brightness_fix(
    tmp_path, monkeypatch
):
    media = tmp_path / "space.mp4"
    output = tmp_path / "shot.mp4"
    media.write_bytes(b"video")
    commands = []
    luma_values = iter([24.0, 56.0])

    def fake_run_ffmpeg(command, cwd=None, timeout=None):
        commands.append(command)
        Path(command[-1]).write_bytes(b"encoded")

    monkeypatch.setattr(story_producer, "_run_ffmpeg", fake_run_ffmpeg)
    monkeypatch.setattr(
        story_producer,
        "_average_content_luma",
        lambda *args, **kwargs: next(luma_values),
    )

    story_producer._encode_visual(media, output, 3.0, "ffmpeg")

    assert len(commands) == 2
    first_filter = commands[0][commands[0].index("-vf") + 1]
    second_filter = commands[1][commands[1].index("-vf") + 1]
    assert "eq=brightness" not in first_filter
    assert "eq=brightness=0.06:gamma=1.15" in second_filter


def test_exact_landscape_image_can_preserve_full_composition():
    vf = story_producer.visual_filter("blood-falls.jpg", duration=3.0, preserve_full=True)
    assert "force_original_aspect_ratio=decrease" in vf
    assert "boxblur" in vf
    assert "overlay" in vf
    assert "pad=1080:1920:0:260:black" in vf
    assert "zoompan" not in vf


def test_tts_summary_reports_mixed_provider():
    results = [
        type("R", (), {"provider": "google", "voice": "ko-KR-Neural2-C", "speaking_rate": 1.05})(),
        type("R", (), {"provider": "gtts", "voice": "ko", "speaking_rate": 1.0})(),
    ]
    assert story_producer.summarize_tts(results)["provider"] == "mixed"


def test_subtitles_end_with_actual_audio_instead_of_scene_padding(tmp_path):
    script = {"scenes": [{
        "n": 1,
        "narration": "첫 문장입니다. 두 번째 문장입니다.",
        "duration_sec": 8,
    }]}
    output = tmp_path / "subs.srt"

    story_producer._write_srt(
        script,
        scene_durations={1: 8.0},
        audio_durations={1: 6.0},
        output=output,
    )

    subtitles = output.read_text(encoding="utf-8")
    assert "00:00:06,000" in subtitles
    assert "00:00:08,000" not in subtitles


def test_story_subtitle_style_uses_smaller_font():
    style = story_producer._subtitle_style("Malgun Gothic")
    assert "FontSize=16" in style
    assert "MarginV=90" in style


def test_subtitle_style_disables_renderer_auto_wrap_inside_korean_words():
    style = story_producer._subtitle_style("Malgun Gothic")
    assert "WrapStyle=2" in style


def test_wrap_caption_breaks_only_between_words():
    wrapped = story_producer._wrap_caption(
        "사하라의 눈 리차트 구조의 놀라운 비밀",
        width=13,
    )

    assert wrapped == "사하라의 눈 리차트\n구조의 놀라운 비밀"
    assert "리차\n트" not in wrapped


def test_subtitle_style_moves_caption_to_lower_middle():
    style = story_producer._subtitle_style("Malgun Gothic")
    assert "Alignment=2" in style
    assert "MarginV=90" in style


def test_caption_highlights_only_one_number_or_keyword():
    highlighted = story_producer._highlight_caption("무려 300일 동안 번개가 칩니다")
    assert highlighted.count('<font color="#FFD700">') == 1
    assert highlighted.count("</font>") == 1
    assert "300일" in highlighted


def test_missing_source_reuses_last_valid_media(tmp_path):
    previous = tmp_path / "previous.mp4"
    previous.write_bytes(b"valid-media")

    media, metadata, is_new_source = story_producer._resolve_story_media(
        media=None,
        metadata={"provider": "black_bg", "fallback": True},
        last_media=previous,
        last_metadata={"provider": "pexels", "id": "123"},
    )

    assert media == previous
    assert metadata["provider"] == "pexels"
    assert metadata["fallback"] is True
    assert metadata["reused_previous"] is True
    assert is_new_source is False


def test_visual_relevance_counts_one_reused_exact_source():
    result = story_producer.build_visual_relevance(
        {"required_exact": True},
        [
            {
                "provider": "wikimedia_image",
                "media_id": "File:Richat.jpg",
                "keyword": "Richat Structure Mauritania",
                "subject_evidence": "Richat Structure Mauritania",
                "exact_match": True,
            },
            {
                "provider": "wikimedia_image",
                "media_id": "File:Richat.jpg",
                "keyword": "Richat Structure Mauritania",
                "subject_evidence": "Richat Structure Mauritania",
                "exact_match": True,
            },
            {"provider": "pexels_video", "media_id": "123"},
        ],
        {1: ["exact: Richat Structure Mauritania"], 2: ["desert aerial"]},
    )

    assert result == {
        "required_exact": True,
        "exact_source_count": 1,
        "generic_fallback_count": 1,
        "unrelated_fallback_count": 0,
        "queries": {
            "1": ["exact: Richat Structure Mauritania"],
            "2": ["desert aerial"],
        },
    }


def test_visual_relevance_rejects_context_only_exact_source():
    result = story_producer.build_visual_relevance(
        {"required_exact": True},
        [{
            "provider": "wikimedia_image",
            "media_id": "File:Flag of Mauritania.jpg",
            "keyword": "Richat Structure Mauritania",
            "exact_match": True,
        }],
        {1: ["exact: Richat Structure Mauritania"]},
    )

    assert result["exact_source_count"] == 0
    assert result["unrelated_fallback_count"] == 1


def test_trim_narration_removes_only_leading_and_trailing_silence(tmp_path, monkeypatch):
    seen = {}
    source = tmp_path / "raw.mp3"
    output = tmp_path / "clean.wav"

    monkeypatch.setattr(
        story_producer,
        "_run_ffmpeg",
        lambda cmd, cwd=None, timeout=None: seen.update(cmd=cmd, cwd=cwd, timeout=timeout),
    )

    story_producer._trim_narration(source, output, "ffmpeg")

    audio_filter = seen["cmd"][seen["cmd"].index("-af") + 1]
    assert audio_filter.count("silenceremove=start_periods=1") == 2
    assert audio_filter.count("areverse") == 2
    assert "stop_periods" not in audio_filter
    assert seen["cmd"][-1] == str(output)


def test_scene_duration_follows_clean_audio_instead_of_planned_padding():
    assert story_producer._scene_duration(7.0, 5.8) == 5.86


def test_finish_video_normalizes_both_overlay_aspect_ratios(tmp_path, monkeypatch):
    seen = {}

    monkeypatch.setattr(story_producer, "_pick_bgm", lambda: None)
    monkeypatch.setattr(
        story_producer,
        "_run_ffmpeg",
        lambda cmd, cwd=None, timeout=None: seen.update(cmd=cmd, cwd=cwd, timeout=timeout),
    )

    story_producer._finish_video(
        tmp_path / "concat.mp4",
        tmp_path / "output.mp4",
        tmp_path / "subs.srt",
        tmp_path / "title.png",
        "ffmpeg",
        tmp_path,
    )

    filters = seen["cmd"][seen["cmd"].index("-filter_complex") + 1]
    assert "[0:v]setsar=1,subtitles=" in filters
    assert "[1:v]setsar=1[title]" in filters
    assert "[subbed][title]overlay=0:0" in filters
    title_input = seen["cmd"].index(str(tmp_path / "title.png"))
    assert seen["cmd"][title_input - 3:title_input] == ["-loop", "1", "-i"]
    assert "overlay=0:0:shortest=1" in filters
    assert filters.count("loudnorm=I=-16.0:LRA=7:TP=-1.5") == 1
    assert "[0:a]loudnorm=I=-16.0:LRA=7:TP=-1.5[voice]" in filters
    assert seen["cmd"][seen["cmd"].index("-map") + 3] == "[voice]"
    assert seen["timeout"] == 900


def test_transition_events_are_limited_to_hook_and_payoff():
    script = {"scenes": [
        {"n": 1, "role": "hook"},
        {"n": 2, "role": "context"},
        {"n": 3, "role": "payoff"},
        {"n": 4, "role": "close"},
    ]}
    assert story_producer._transition_scene_numbers(script) == [1, 3]


def test_finish_video_mixes_two_transition_cues(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(story_producer, "_pick_bgm", lambda: None)
    monkeypatch.setattr(
        story_producer,
        "_run_ffmpeg",
        lambda cmd, cwd=None, timeout=None: seen.update(cmd=cmd, cwd=cwd, timeout=timeout),
    )

    story_producer._finish_video(
        tmp_path / "concat.mp4",
        tmp_path / "output.mp4",
        tmp_path / "subs.srt",
        tmp_path / "title.png",
        "ffmpeg",
        tmp_path,
        transition_tone=tmp_path / "transition.wav",
        transition_times=[0.0, 12.5],
    )

    filters = seen["cmd"][seen["cmd"].index("-filter_complex") + 1]
    assert "asplit=2" in filters
    assert "adelay=12500:all=1" in filters
    assert "amix=inputs=3" in filters
    assert seen["cmd"][seen["cmd"].index("-map") + 3] == "[finala]"


def test_story_layout_reserves_fixed_title_and_subtitle_bands():
    assert story_producer.STORY_LAYOUT == {
        "canvas_width": 1080,
        "canvas_height": 1920,
        "top_band": 260,
        "video_height": 1330,
        "bottom_band": 330,
    }


def test_title_overlay_is_full_canvas_and_at_most_two_lines(tmp_path):
    output = tmp_path / "title.png"
    metadata = story_producer._create_title_overlay(
        "A surprisingly long fixed story title for shorts", output
    )

    from PIL import Image

    with Image.open(output) as image:
        assert image.size == (1080, 1920)
        assert image.mode == "RGBA"
    assert metadata["line_count"] <= 2
    assert metadata["font_size"] >= 34


def test_cta_timing_uses_measured_audio_after_body():
    timing = story_producer.build_cta_timing(68.5, 3.2)
    assert timing == {"start": 68.5, "end": 71.7, "total_duration": 71.7}


def test_story_timing_places_spoken_title_before_body_and_cta():
    timing = story_producer.build_story_timing(3.0, 58.0, 4.0, padding=0.15)
    assert timing == {
        "intro_duration": 3.15,
        "body_start": 3.15,
        "cta_start": 61.15,
        "cta_end": 65.15,
        "total_duration": 65.15,
    }


def test_story_playback_tempo_defaults_to_1_1(monkeypatch):
    monkeypatch.delenv("TTS_SPEED", raising=False)

    assert story_producer.story_playback_tempo() == 1.1


@pytest.mark.parametrize("value", ["invalid", "0.7", "1.6"])
def test_story_playback_tempo_rejects_unsafe_values(monkeypatch, value):
    monkeypatch.setenv("TTS_SPEED", value)

    assert story_producer.story_playback_tempo() == 1.1


def test_story_playback_tempo_accepts_configured_value(monkeypatch):
    monkeypatch.setenv("TTS_SPEED", "1.25")

    assert story_producer.story_playback_tempo() == 1.25


def test_story_post_tempo_skips_native_target_rate():
    result = type("Result", (), {"speaking_rate": 1.2})()

    assert story_producer._post_tempo(1.2, result) == 1.0


def test_story_post_tempo_accelerates_slower_provider():
    result = type("Result", (), {"speaking_rate": 1.0})()

    assert story_producer._post_tempo(1.2, result) == 1.2


def test_only_slower_story_narrations_are_retimed(tmp_path, monkeypatch):
    intro = tmp_path / "intro.wav"
    scenes = {1: tmp_path / "scene-1.wav", 2: tmp_path / "scene-2.wav"}
    cta = tmp_path / "cta.wav"
    calls = []

    native = type("Result", (), {"speaking_rate": 1.2})()
    slower = type("Result", (), {"speaking_rate": 1.0})()

    monkeypatch.setattr(
        story_producer,
        "_retime_audio",
        lambda source, tempo, ffmpeg: calls.append((source, tempo, ffmpeg)),
    )

    adjustments = story_producer._retime_story_narrations(
        intro,
        native,
        scenes,
        {1: slower, 2: native},
        cta,
        slower,
        1.2,
        "ffmpeg",
    )

    assert calls == [
        (scenes[1], 1.2, "ffmpeg"),
        (cta, 1.2, "ffmpeg"),
    ]
    assert adjustments == {
        "intro": 1.0,
        "scene_1": 1.2,
        "scene_2": 1.0,
        "cta": 1.2,
    }


def test_retime_audio_uses_atempo_and_replaces_source(tmp_path, monkeypatch):
    source = tmp_path / "narration.wav"
    source.write_bytes(b"before")
    captured = {}

    def fake_run_checked(command, *, timeout, cwd=None, text=False):
        captured["command"] = command
        captured["timeout"] = timeout
        Path(command[-1]).write_bytes(b"after")

    monkeypatch.setattr(story_producer, "run_checked", fake_run_checked)

    story_producer._retime_audio(source, 0.9, "ffmpeg")

    audio_filter = captured["command"][
        captured["command"].index("-filter:a") + 1
    ]
    assert "atempo=0.900000" in audio_filter
    assert "alimiter=limit=0.841395" in audio_filter
    assert captured["timeout"] == 180
    assert source.read_bytes() == b"after"


def test_normalize_narration_targets_consistent_shortform_loudness(
    tmp_path, monkeypatch
):
    source = tmp_path / "narration.wav"
    source.write_bytes(b"before")
    captured = {}

    def fake_run_checked(command, *, timeout, cwd=None, text=False):
        captured["command"] = command
        captured["timeout"] = timeout
        Path(command[-1]).write_bytes(b"normalized")

    monkeypatch.setattr(story_producer, "run_checked", fake_run_checked)

    story_producer._normalize_narration(source, "ffmpeg")

    audio_filter = captured["command"][
        captured["command"].index("-filter:a") + 1
    ]
    assert audio_filter == "loudnorm=I=-16.0:LRA=7:TP=-1.5"
    assert captured["timeout"] == 180
    assert source.read_bytes() == b"normalized"


def test_repeated_narration_duration_is_rejected_but_normal_duration_is_allowed():
    text = "남극 얼음 아래 숨겨진 고대 바다의 지배자들"

    assert story_producer._narration_duration_is_plausible(text, 4.8)
    assert not story_producer._narration_duration_is_plausible(text, 7.6)


def test_prepare_narration_falls_back_when_generated_audio_is_implausibly_long(
    tmp_path, monkeypatch
):
    raw = tmp_path / "narration.mp3"
    output = tmp_path / "narration.wav"
    providers = []
    durations = iter([7.6, 4.8])

    def fake_synthesize(text, path, provider=None, ssml=None):
        providers.append(provider)
        path.write_bytes(b"audio")
        return type(
            "Result",
            (),
            {
                "path": path,
                "provider": provider or "gemini_tts",
                "voice": "Kore",
                "speaking_rate": 1.0,
            },
        )()

    monkeypatch.setattr(story_producer, "synthesize", fake_synthesize)
    monkeypatch.setattr(
        story_producer,
        "_trim_narration",
        lambda source, target, ffmpeg: target.write_bytes(source.read_bytes()),
    )
    monkeypatch.setattr(
        story_producer,
        "_normalize_narration",
        lambda *args: (_ for _ in ()).throw(
            AssertionError("individual narration must not be normalized")
        ),
    )
    monkeypatch.setattr(story_producer, "_duration", lambda *args: next(durations))

    result, duration = story_producer._prepare_narration(
        "남극 얼음 아래 숨겨진 고대 바다의 지배자들",
        raw,
        output,
        "ffmpeg",
    )

    assert providers == [None, "supertonic"]
    assert result.provider == "supertonic"
    assert duration == 4.8


def test_story_timing_allows_natural_audio_over_target_under_short_limit():
    timing = story_producer.build_story_timing(4.0, 68.0, 4.0)
    assert timing["total_duration"] == 76.15


def test_story_timing_rejects_total_over_90_seconds():
    with pytest.raises(RuntimeError, match="90초 초과"):
        story_producer.build_story_timing(4.0, 83.0, 4.0)


def test_story_timing_accepts_final_video_under_60_seconds():
    timing = story_producer.build_story_timing(3.0, 51.0, 3.0)
    assert timing["total_duration"] == 57.15


def test_cta_timing_allows_natural_audio_over_target_under_short_limit():
    assert story_producer.build_cta_timing(73.0, 3.0)["total_duration"] == 76.0


def test_cta_timing_rejects_final_video_over_90_seconds():
    with pytest.raises(RuntimeError, match="90초 초과"):
        story_producer.build_cta_timing(88.0, 3.0)


def test_cta_timing_accepts_final_video_under_60_seconds():
    assert story_producer.build_cta_timing(55.0, 3.0)["total_duration"] == 58.0


def test_story_srt_appends_cta_for_exact_audio_window(tmp_path):
    script = {"scenes": [{"n": 1, "narration": "본문입니다.", "duration_sec": 6}]}
    output = tmp_path / "subs.srt"

    story_producer._write_srt(
        script,
        scene_durations={1: 6.0},
        audio_durations={1: 5.5},
        output=output,
        cta={"text": "구독과 좋아요 부탁드립니다.", "start": 6.0, "end": 9.2},
    )

    subtitles = output.read_text(encoding="utf-8")
    assert "00:00:06,000" in subtitles
    assert "00:00:09,200" in subtitles
    assert "구독" in subtitles
    assert "좋아요" in subtitles


def test_long_cta_is_split_into_short_caption_cues(tmp_path):
    output = tmp_path / "subs.srt"
    story_producer._write_srt(
        {"scenes": []},
        scene_durations={},
        audio_durations={},
        output=output,
        cta={
            "text": "사막의 신비로운 자연 이야기를 계속 보고 싶으시다면 구독과 좋아요 부탁드립니다!",
            "start": 60.0,
            "end": 66.0,
        },
    )

    subtitles = output.read_text(encoding="utf-8")
    assert subtitles.count("-->") >= 2
    assert "00:01:00,000" in subtitles
    assert "00:01:06,000" in subtitles


def test_story_srt_starts_with_title_and_shifts_body(tmp_path):
    script = {"title": "Spoken story title", "scenes": [{
        "n": 1, "narration": "Body narration", "duration_sec": 6,
    }]}
    output = tmp_path / "subs.srt"

    story_producer._write_srt(
        script,
        scene_durations={1: 6.0},
        audio_durations={1: 5.5},
        output=output,
        intro={"text": script["title"], "audio_end": 3.0, "body_start": 3.15},
    )

    subtitles = output.read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:03,000" in subtitles
    assert "Spoken story title" in subtitles.replace(chr(10), " ")
    assert "00:00:03,150" in subtitles


def test_cta_visual_filter_adds_dark_overlay():
    vf = story_producer.visual_filter("shot.mp4", duration=3.2, darken=True)
    assert "drawbox" in vf
    assert "black@0.35" in vf


def test_producer_routes_story_without_entering_ranking_renderer(tmp_path, monkeypatch):
    seen = {}

    async def fake_story(data_dir, run_id, ffmpeg_path, work_root="work"):
        seen.update(run_id=run_id, work_root=work_root)
        return {"format": "story", "output_file": "sample.mp4"}

    monkeypatch.setattr(story_producer, "run_story_producer", fake_story)
    result = asyncio.run(producer.run_producer(
        tmp_path, "sample-1", "ffmpeg", content_format="story", work_root="samples"
    ))
    assert result["format"] == "story"
    assert seen == {"run_id": "sample-1", "work_root": "samples"}
