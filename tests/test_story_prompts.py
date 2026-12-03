"""스토리 리서치·대본 프롬프트와 작가 라우팅 테스트."""
import json
import asyncio
import sqlite3
from datetime import datetime, timedelta

from app.agents import orchestrator, researcher, writer


def _topic():
    return {
        "format": "story",
        "topic": "사막 한가운데 호수가 마르지 않는 이유",
        "category": "place_nature",
        "hook_angle": "비가 거의 없는데 물은 남아 있다",
        "target_keyword": "desert lake",
        "core_question": "물은 어디에서 오는가",
        "facts": [{
            "claim": "지하수 공급",
            "value": "지하 대수층에서 물이 공급된다",
            "source": "공공 지질기관",
            "source_url": "https://example.com/geology",
        }],
        "visual_plan": [{"beat": "hook", "keywords": ["desert lake aerial", "dry lake shore"]}],
        "verification_method": "grounded_search",
        "verified_at": "2026-07-20T12:00:00+09:00",
    }


def _fallback_topic():
    topic = _topic()
    evidence = [
        "사막의 호수를 둘러싼 일부 구간에는 바닥에서 샘이 솟는 작은 웅덩이가 있어요.",
        "연구진은 물가의 여러 지점에서 온도를 재고, 유입수가 나오는 자리를 표시했어요.",
        "여러 달에 걸쳐 나란히 비교한 사진을 보면, 비가 오지 않은 때도 물이 남아 있어요.",
        "지표에 내린 빗물은 단단한 바위 사이에 난 틈과 자갈층을 지나 아래로 내려갑니다.",
        "지하 대수층에서 물이 공급되면서, 호수는 고인 물이 증발한 뒤에도 다시 채워져요.",
        "바위에 하얀 얼룩을 남긴 것은 물이 줄어드는 동안 가장자리에서 자라난 소금 결정이에요.",
        "월별 수위와 주변 강수량은 따로 적어 두었고, 두 기록이 항상 같은 방향으로 움직이지는 않아요.",
    ]
    topic["facts"] = [
        {**topic["facts"][0], "claim": f"관측 기록 {n}", "value": value}
        for n, value in enumerate(evidence, 1)
    ]
    return topic


def _script():
    roles = [
        "hook", "context", "problem", "mechanism", "mechanism",
        "mechanism", "payoff", "payoff", "close",
    ]
    return {
        "format": "story",
        "title": "사막의 호수는 왜 마르지 않을까",
        "description": "검증된 장소 이야기",
        "tags": ["사막", "호수"],
        "hook": "비가 없는데 호수가 마르지 않습니다.",
        "scenes": [{
            "n": n, "role": roles[n - 1],
            "narration": "검증된 기록은 구체적인 관측값과 그 의미, 아직 남은 한계를 함께 보여줍니다.",
            "visuals": ["desert lake aerial", "desert water closeup"],
            "duration_sec": 8, "emphasis": ["호수"],
        } for n in range(1, 10)],
        "cta": "이런 자연의 비밀이 더 궁금하다면, 구독과 좋아요 부탁드립니다.",
        "total_duration_sec": 72,
    }


def test_research_prompt_requires_sources_and_visual_plan():
    prompt = researcher._story_researcher_prompt({"recent_topics": []}, grounded=True)
    assert "source_url" in prompt
    assert "verification_method" in prompt
    assert "visual_plan" in prompt
    assert "visual_identity" in prompt
    assert "검증 가능한 자연·과학" in prompt
    assert "최신 뉴스" in prompt
    assert "이상한 지구기록" in prompt
    assert "동물 중심 소재는 선택하지 마라" in prompt
    assert "science_mystery" in prompt
    assert "hidden_world" in prompt
    assert "history_mystery" in prompt


def test_requested_topic_contract_prompt_preserves_story_schema_and_grounding():
    prompt = researcher.requested_topic_contract_prompt()

    assert '"needs_clarification"' in prompt
    assert '"interpretations"' in prompt
    assert '"channel_fit"' in prompt
    assert '"topic"' in prompt
    assert '"visual_identity"' in prompt
    assert '"source_url"' in prompt
    assert '"verification_method": "grounded_search"' in prompt
    assert '"safety"' in prompt
    assert '"allowed"' in prompt
    assert prompt.count('"source_url"') >= 2
    assert "채널 밖 실제 분류명" in prompt


def test_recent_topics_include_both_uploaded_title_and_original_topic(tmp_path):
    db = sqlite3.connect(tmp_path / "videos.sqlite")
    db.execute(
        "CREATE TABLE videos (video_id TEXT, date TEXT, title TEXT, topic TEXT, status TEXT)"
    )
    db.execute(
        "INSERT INTO videos VALUES (?, ?, ?, ?, ?)",
        (
            "video-1",
            datetime.now().strftime("%Y%m%d") + "-1",
            "빛 없는 심해의 비밀",
            "빛도 산소도 없는 심해 4,000m 생명체의 비밀",
            "uploaded",
        ),
    )
    db.commit()
    db.close()

    recent = researcher._load_recent_topics(tmp_path)

    assert recent == [
        "빛 없는 심해의 비밀",
        "빛도 산소도 없는 심해 4,000m 생명체의 비밀",
    ]


def test_research_prompt_requires_selected_domain_and_semantic_deduplication():
    prompt = researcher._story_researcher_prompt(
        {
            "recent_topics": ["기존 우주 신호 소재"],
            "performance_feedback": {
                "winning_patterns": [{
                    "title": "유럽 지하, 2만 명 살던 도시가 버려진 미스터리",
                    "topic": "유럽 지하에 숨겨진 고대 지하 도시의 비밀",
                    "views": 3409,
                    "pattern_tags": ["지하", "고대", "숫자", "버려진"],
                }],
                "avoid_subjects": ["유럽 지하에 숨겨진 고대 지하 도시의 비밀"],
                "evergreen_buckets": ["지하 도시·동굴·터널", "폐쇄·금지 시설"],
                "longform_candidates": [{
                    "title": "유럽 지하, 2만 명 살던 도시가 버려진 미스터리",
                    "topic": "유럽 지하 도시",
                    "views": 3409,
                    "expansion_brief": "롱폼에서는 발견 기록과 내부 구조를 챕터로 확장",
                }],
            },
            "focus_domain": {
                "name": "대기·기상",
                "desc": "극한 기상과 설명하기 어려운 대기 관측",
                "examples": "상층 번개, 원통 구름",
            },
        },
        grounded=True,
    )

    assert "대기·기상" in prompt
    assert "상층 번개" in prompt
    assert "핵심 대상·사건·관측값" in prompt
    assert "성과 기반 추천 방식" in prompt
    assert "유럽 지하, 2만 명 살던 도시가 버려진 미스터리" in prompt
    assert "같은 장소·대상·사건 재포장 금지" in prompt
    assert "소재가 부족하면" in prompt
    assert "롱폼 후보" in prompt
    assert "발견 기록과 내부 구조" in prompt


def test_research_prompt_labels_conversion_examples_with_window_and_sample():
    prompt = researcher._story_researcher_prompt(
        {"performance_feedback": {"winning_patterns": [{
            "title": "도시의 설계",
            "views": 1500,
            "engaged_views": 800,
            "subscribers_gained_per_1000_engaged_views": 6.25,
            "age_window": "7d",
            "age_window_sample_videos": 10,
        }]}},
        grounded=True,
    )

    assert "약 7일 스냅샷, 비교 표본 10개" in prompt
    assert "참여 조회 800회, 참여 조회 1,000회당 구독 6.25명: 도시의 설계" in prompt
    assert "조회 1500회: 도시의 설계" not in prompt


def test_research_prompt_penalizes_recent_space_and_ocean_overuse():
    prompt = researcher._story_researcher_prompt(
        {
            "recent_topics": [
                "암흑물질이 없는 은하",
                "블랙홀 질량 공백",
                "심해 열수구의 비밀",
                "해저 구조 미스터리",
            ],
            "focus_domain": {
                "name": "지하·금지 시설",
                "desc": "지하와 산속에 감춰진 실제 시설·터널·공간",
                "examples": "폐쇄 지하기지, 암반 터널",
            },
        },
        grounded=True,
    )

    assert "최근 과다 노출 영역" in prompt
    assert "우주·천문" in prompt
    assert "바다·심해" in prompt
    assert "특별히 강한 실물 장면" in prompt


def test_research_prompt_hard_blocks_abstract_space_topics():
    prompt = researcher._story_researcher_prompt(
        {
            "recent_topics": [],
            "focus_domain": {
                "name": "지구 기록·탐사 이상",
                "desc": "지상 탐사와 계측 기록에서 확인된 예상 밖 결과",
                "examples": "자연 핵반응로, 극한 압력 기록",
            },
        },
        grounded=True,
    )

    assert "추상 우주·천문 소재는 자동 제작 금지" in prompt
    assert "암흑물질" in prompt
    assert "블랙홀" in prompt
    assert "행성 대기" in prompt
    assert "지하·빙하·동굴·도시·폐쇄 구역" in prompt


def test_research_prompt_requires_selection_from_ranked_asset_candidates():
    prompt = researcher._story_researcher_prompt(
        {
            "recent_topics": [],
            "asset_candidates": [{
                "subject_key": "strong-place-underground",
                "title_ko": "강한 지하 장소",
                "exact_query": "Strong Place Underground",
                "category": "지하시설",
                "ready_video_count": 5,
                "has_ai_image": True,
                "selection_score": 82,
            }],
        },
        grounded=True,
    )

    assert "제작 가능 자산 후보" in prompt
    assert "강한 지하 장소" in prompt
    assert "Strong Place Underground" in prompt
    assert "목록 밖 소재를 선택하지 않는다" in prompt


def test_grounded_everyday_slot_can_choose_stock_outside_saved_assets(tmp_path, monkeypatch):
    candidate = {
        "title_ko": "오르비에토 지하도시", "exact_query": "Orvieto Underground",
        "category": "지하도시", "ready_video_count": 2, "selection_score": 94,
    }
    topic = {
        **_topic(),
        "topic": "에스컬레이터 발판에 홈이 있는 이유",
        "category": "science_mystery",
        "target_keyword": "escalator treads",
        "core_question": "홈은 끝부분에서 어떤 역할을 할까?",
        "hook_angle": "발판과 끝부분의 빗살이 맞물린다",
        "facts": [{"claim": "빗살이 발판 홈과 맞물린다", "value": "발판 홈",
                   "source": "공식 기술 자료", "source_url": "https://example.org/escalator"}],
        "visual_plan": [{"beat": "hook", "keywords": ["escalator treads", "escalator comb plate"]}],
        "visual_identity": {"exact_queries": ["exact:escalator treads"],
                            "safe_fallbacks": ["escalator comb plate"], "required_exact": True},
    }
    monkeypatch.setattr(researcher, "rank_asset_backed_candidates", lambda *args, **kwargs: [candidate])
    monkeypatch.setattr(researcher, "call_agent", lambda **kwargs: json.dumps(topic))

    result = researcher.run_researcher(
        tmp_path, "20260804-1", recent_topics=[], content_format="story",
        use_cache=False, verification_policy="grounded_only",
    )

    assert result["topic"] == topic["topic"]
    assert result["verification_method"] == "grounded_search"


def test_writer_prompt_uses_current_story_playback_tempo(monkeypatch):
    monkeypatch.setenv("TTS_SPEED", "1.1")

    assert "1.1배로 재생" in writer._story_writer_prompt(_topic())


def test_writer_prompt_contains_retention_beats():
    prompt = writer._story_writer_prompt(_topic())
    assert "완성 영상 목표는 70~80초" in prompt
    assert "320~440자" in prompt
    assert "75자 이하" in prompt
    assert "duration_sec 합계는 반드시 60~68초" in prompt
    assert "구독" in prompt
    assert "좋아요" in prompt
    assert "8~10개" in prompt
    assert "알아보겠습니다" in prompt
    assert "아직 불확실한 부분" in prompt
    assert "문장부호 없이 여러 절을 이어 쓰지" in prompt
    assert "종결 문장부호" in prompt
    assert "12~15초" in prompt
    assert "25~30초" in prompt
    assert "45~50초" in prompt
    assert "60~70초" not in prompt
    assert '"visuals"' in prompt
    assert "인사" in prompt
    assert "exact:" in prompt
    assert "visual_identity" in prompt
    assert "Wikimedia Commons" in prompt
    assert "NARRATIVE_PATTERN:" in prompt
    assert "CHANNEL_EDITORIAL_VIEW" in prompt
    assert "SUBJECT_ANCHORED_VISUALS" in prompt
    assert "제목에서 '비밀'과 '미스터리'에 기대지 말고" in prompt
    assert "실제 대상과 눈에 보이는 단서" in prompt
    assert "추상 우주·천문 소재" in prompt
    assert "짧고 자연스러운 해요체" in prompt
    assert "한 문장에는 한 가지 내용" in prompt
    assert "~다체" in prompt
    assert "close 본문에는 \"\uad6c독\"과 \"좋아요\"를 절대 넣지 마라" in prompt
    assert '"title": "100자 이하 제목"' not in prompt


def test_story_information_density_rejects_short_preview_only_narration():
    script = _script()
    for scene in script["scenes"]:
        scene["narration"] = "이제 자세히 알아보겠습니다."

    try:
        writer.ensure_story_information_density(script)
    except ValueError as exc:
        assert "320~440" in str(exc) or "preview-only" in str(exc)
    else:
        raise AssertionError("information-poor story was accepted")


def test_story_information_density_rejects_repeated_plain_declarative_tone():
    script = _script()
    for scene in script["scenes"]:
        scene["narration"] = scene["narration"].replace("보여줍니다.", "보여준다.")

    try:
        writer.ensure_story_information_density(script)
    except ValueError as exc:
        assert "friendly honorific tone" in str(exc)
    else:
        raise AssertionError("repeated plain declarative tone was accepted")


def test_writer_routes_story_format_and_saves_validated_json(tmp_path, monkeypatch):
    run_id = "sample-story"
    work_dir = tmp_path / "work" / run_id
    work_dir.mkdir(parents=True)
    (work_dir / "topic.json").write_text(json.dumps(_topic(), ensure_ascii=False), encoding="utf-8")
    captured = {}

    def fake_call_agent(**kwargs):
        captured.update(kwargs)
        return json.dumps(_script(), ensure_ascii=False)

    monkeypatch.setattr(writer, "call_agent", fake_call_agent)
    result = writer.run_writer(tmp_path, run_id, content_format="story")

    assert result["format"] == "story"
    assert "70~80초" in captured["prompt"]
    assert json.loads((work_dir / "script.json").read_text(encoding="utf-8"))["format"] == "story"


def test_writer_regenerates_once_when_model_returns_incomplete_json(tmp_path, monkeypatch):
    run_id = "retry-incomplete-story"
    work_dir = tmp_path / "work" / run_id
    work_dir.mkdir(parents=True)
    (work_dir / "topic.json").write_text(
        json.dumps(_topic(), ensure_ascii=False), encoding="utf-8"
    )
    prompts = []

    def fake_call_agent(**kwargs):
        prompts.append(kwargs["prompt"])
        if len(prompts) == 1:
            return '{"format":"story","title":"truncated'
        return json.dumps(_script(), ensure_ascii=False)

    monkeypatch.setattr(writer, "call_agent", fake_call_agent)

    result = writer.run_writer(tmp_path, run_id, content_format="story")

    assert result["format"] == "story"
    assert len(prompts) == 2
    assert "RETRY_JSON_ONLY" in prompts[1]
    assert "더 짧고 완결된" in prompts[1]


def test_writer_uses_verified_template_after_two_invalid_responses(tmp_path, monkeypatch):
    run_id = "verified-template-story"
    work_dir = tmp_path / "work" / run_id
    work_dir.mkdir(parents=True)
    topic = _fallback_topic()
    (work_dir / "topic.json").write_text(
        json.dumps(topic, ensure_ascii=False), encoding="utf-8"
    )
    calls = []

    def fake_call_agent(**kwargs):
        calls.append(kwargs)
        return '{"format":"story","title":"truncated'

    monkeypatch.setattr(writer, "call_agent", fake_call_agent)

    result = writer.run_writer(tmp_path, run_id, content_format="story")

    assert len(calls) == 2
    assert result["writer_mode"] == "verified_template"
    assert len(result["scenes"]) == 8
    assert 60 <= result["total_duration_sec"] <= 75
    narration = " ".join(scene["narration"] for scene in result["scenes"])
    assert 320 <= sum(len(scene["narration"]) for scene in result["scenes"]) <= 440
    assert all(scene["narration"].endswith((".", "?", "!")) for scene in result["scenes"])
    assert writer.story_tone_reason(result) is None
    assert topic["facts"][0]["value"] in narration
    assert "지하 대수층" in narration
    allowed_visuals = {
        keyword
        for item in topic["visual_plan"]
        for keyword in item["keywords"]
    }
    assert {
        visual for scene in result["scenes"] for visual in scene["visuals"]
    } <= allowed_visuals


def test_writer_uses_verified_template_when_all_llm_providers_are_unavailable(
    tmp_path, monkeypatch
):
    run_id = "provider-outage-story"
    work_dir = tmp_path / "work" / run_id
    work_dir.mkdir(parents=True)
    (work_dir / "topic.json").write_text(
        json.dumps(_fallback_topic(), ensure_ascii=False), encoding="utf-8"
    )
    calls = []

    def unavailable(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("모든 LLM 제공자 실패: 일일 할당량 소진")

    monkeypatch.setattr(writer, "call_agent", unavailable)

    result = writer.run_writer(tmp_path, run_id, content_format="story")

    assert len(calls) == 1
    assert result["writer_mode"] == "verified_template"
    assert 60 <= result["total_duration_sec"] <= 75
    assert (work_dir / "script.json").exists()


def test_story_researcher_reuses_older_verified_unused_cache_on_provider_outage(
    tmp_path, monkeypatch
):
    from app.services.fact_cache import save_verified

    cached = _topic()
    cached["topic"] = "오래됐지만 검증된 미사용 지구 기록"
    save_verified(tmp_path, 0, cached)
    with sqlite3.connect(tmp_path / "videos.sqlite") as db:
        db.execute(
            "UPDATE verified_topics SET verified_at = ? WHERE topic = ?",
            (
                (datetime.now() - timedelta(days=90)).isoformat(),
                cached["topic"],
            ),
        )

    monkeypatch.setattr(
        researcher,
        "call_agent",
        lambda **kwargs: (_ for _ in ()).throw(
            RuntimeError("모든 LLM 제공자 실패: 일일 할당량 소진")
        ),
    )
    monkeypatch.setattr(
        researcher,
        "build_research_feedback",
        lambda *_: {
            "winning_patterns": [],
            "avoid_subjects": [],
            "evergreen_buckets": [],
        },
    )
    monkeypatch.setattr(
        researcher, "rank_asset_backed_candidates", lambda *args, **kwargs: []
    )

    result = researcher.run_researcher(
        tmp_path,
        "20261120-3",
        recent_topics=[],
        content_format="story",
    )

    assert result["topic"] == cached["topic"]
    assert result["verification_method"] == "verified_cache"


def test_verified_template_skips_long_verified_facts_without_cutting_them():
    topic = _fallback_topic()
    long_sentence = "호숫가에서 여러 해에 걸쳐 수위를 기록하는 동안 측정 지점마다 조사 시간을 달리했고, 일부 지점은 접근 조건에 따라 다른 도구를 사용해 관찰 결과를 따로 기록했어요."
    topic["facts"].insert(0, {**topic["facts"][0], "value": long_sentence})

    script = writer.build_verified_story_script(topic)
    lengths = [len(scene["narration"]) for scene in script["scenes"]]

    assert all("호숫가에서 여러 해에 걸쳐" not in scene["narration"] for scene in script["scenes"])
    assert max(lengths) <= 80
    assert 320 <= sum(lengths) <= 440
    assert writer.validate_script(script, "story")["format"] == "story"


def test_verified_template_does_not_repeat_process_boilerplate():
    script = writer.build_verified_story_script(_fallback_topic())
    narration = " ".join(scene["narration"] for scene in script["scenes"])

    assert "확인할 내용입니다" not in narration
    assert "차례로 보겠습니다" not in narration
    assert "따라가겠습니다" not in narration
    assert "의문을 분리해 보겠습니다" not in narration


def test_verified_template_avoids_source_names_and_compacts_title():
    topic = _fallback_topic()
    topic["topic"] = "아주 오랜 시간 비가 오지 않았는데도 사막 한가운데의 호수 공터에서 물이 사라지지 않는 신기한 이유"
    topic["facts"][0]["source"] = "University of Melbourne, Oceanwide Expeditions"

    script = writer.build_verified_story_script(topic)
    narration = " ".join(scene["narration"] for scene in script["scenes"])

    assert len(script["title"]) <= 42
    assert "University of Melbourne" not in narration
    assert "Oceanwide Expeditions" not in narration
    assert "관련 기록이 확인됐다" not in narration
    assert writer.ensure_story_information_density(script)["format"] == "story"


def test_verified_template_preserves_numeric_grouping_commas():
    topic = _fallback_topic()
    topic["facts"][0]["value"] = "관측 시기에 따라 샘물이 호수로 들어오는 지점은 해발 1,200m에서 2,000m 사이에 있어요."

    narration = " ".join(
        scene["narration"] for scene in writer.build_verified_story_script(topic)["scenes"]
    )

    assert "1,200m" in narration
    assert "2,000m" in narration


def test_ranking_writer_still_uses_existing_prompt(tmp_path, monkeypatch):
    run_id = "ranking"
    work_dir = tmp_path / "work" / run_id
    work_dir.mkdir(parents=True)
    topic = {
        "topic": "세계에서 높은 산 TOP 3", "ranking_size": 3,
        "items": [{"rank": r, "name": f"산{r}", "fact": f"{r}미터", "source": "기관"} for r in (1, 2, 3)],
        "verification_method": "grounded_search",
    }
    (work_dir / "topic.json").write_text(json.dumps(topic, ensure_ascii=False), encoding="utf-8")
    captured = {}

    def fake_call_agent(**kwargs):
        captured.update(kwargs)
        return json.dumps({
            "title": "세계에서 높은 산 TOP 3",
            "scenes": [
                {"n": 1, "rank": 3, "narration": "3위 설명", "duration_sec": 3},
                {"n": 2, "rank": 2, "narration": "2위 설명", "duration_sec": 3},
                {"n": 3, "rank": 1, "narration": "1위 설명", "duration_sec": 3},
            ],
            "total_duration_sec": 9,
        }, ensure_ascii=False)

    monkeypatch.setattr(writer, "call_agent", fake_call_agent)
    writer.run_writer(tmp_path, run_id, content_format="ranking")
    assert "랭킹 숏츠 전문" in captured["prompt"]


def test_orchestrator_passes_selected_format_to_researcher_and_writer(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setenv("CONTENT_FORMAT", "story")
    run_id = f"{datetime.now().strftime('%Y%m%d')}-1"
    work_dir = tmp_path / "work" / run_id
    work_dir.mkdir(parents=True)
    (work_dir / "prepared.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "scheduled_at": "2026-07-21T11:00:00+09:00",
                "quality_gate": {"passed": True},
            }
        ),
        encoding="utf-8",
    )

    def fake_researcher(data_dir, run_id, content_format=None):
        seen["researcher"] = content_format
        return {"topic": "스토리 소재", "facts": []}

    def fake_writer(data_dir, run_id, content_format=None):
        seen["writer"] = content_format
        return {
            "title": "스토리 영상 제목", "scenes": [], "total_duration_sec": 64,
            "writer_mode": "verified_template",
        }

    async def fake_producer(*args, **kwargs):
        seen["producer"] = kwargs.get("content_format")
        return {"output_file": str(tmp_path / "output.mp4"), "actual_duration": 64}

    monkeypatch.setattr(orchestrator, "run_researcher", fake_researcher)
    monkeypatch.setattr(orchestrator, "run_writer", fake_writer)
    monkeypatch.setattr(orchestrator, "run_producer", fake_producer)
    monkeypatch.setattr(orchestrator, "run_uploader", lambda *args: {"status": "skipped", "reason": "test"})

    result = asyncio.run(orchestrator.run_pipeline(tmp_path, "ffmpeg", slot=1))
    assert seen == {"researcher": "story", "writer": "story", "producer": "story"}
    assert result["content_format"] == "story"
    assert result["prepared"]["quality_gate"]["passed"] is True
    assert result["stages"]["writer"]["writer_mode"] == "verified_template"


def test_orchestrator_ignores_unpassed_prepared_marker(tmp_path):
    run_id = f"{datetime.now().strftime('%Y%m%d')}-1"
    work_dir = tmp_path / "work" / run_id
    work_dir.mkdir(parents=True)
    (work_dir / "prepared.json").write_text(
        json.dumps({"run_id": run_id, "quality_gate": {"passed": False}}),
        encoding="utf-8",
    )

    assert orchestrator._load_prepared_marker(work_dir, run_id) is None


def test_orchestrator_replaces_old_two_image_package_before_auto_upload(tmp_path, monkeypatch):
    import hashlib

    run_id = "20261203-2"
    work = tmp_path / "work" / run_id
    work.mkdir(parents=True)
    (work / "topic.json").write_text(json.dumps(_topic()), encoding="utf-8")
    script = work / "script.json"
    script.write_text(json.dumps({"title": "old draft"}), encoding="utf-8")
    (work / "output.mp4").write_bytes(b"old")
    (work / "prepared.json").write_text(json.dumps({
        "run_id": run_id, "quality_gate": {"passed": True},
    }), encoding="utf-8")
    (work / "produce_log.json").write_text(json.dumps({
        "script_sha256": hashlib.sha256(script.read_bytes()).hexdigest(),
        "actual_duration": 40, "quality_gate": {"passed": True},
        "visual_relevance": {"opening_policy": "verified_subject"},
        "sources": [{"provider": "curated_reserve", "media_id": str(n % 2), "duration_sec": 4}
                    for n in range(10)],
    }), encoding="utf-8")
    monkeypatch.setenv("CONTENT_FORMAT", "story")
    monkeypatch.setattr(orchestrator, "upload_decision", lambda *args: "auto")
    monkeypatch.setattr("app.models.validate_script", lambda script, fmt: script)

    async def render(*args, **kwargs):
        (work / "output.mp4").write_bytes(b"new")
        return {"output_file": str(work / "output.mp4")}

    def uploader(*args):
        assert (work / "output.mp4").read_bytes() == b"new"
        return {"status": "skipped"}

    monkeypatch.setattr(orchestrator, "run_producer", render)
    monkeypatch.setattr(orchestrator, "run_uploader", uploader)
    monkeypatch.setattr("app.agents.analyst.run_analyst", lambda *_: {})
    result = asyncio.run(orchestrator.run_pipeline(tmp_path, "ffmpeg", run_id_override=run_id))
    assert (work / "output.mp4").read_bytes() == b"new"
    assert result["stages"]["producer"]["status"] == "success"


def test_orchestrator_without_prepared_marker_uses_just_in_time_generation(
    tmp_path, monkeypatch
):
    calls = []

    def fake_researcher(*args, **kwargs):
        calls.append("researcher")
        return {"topic": "즉시 생성 소재", "items": []}

    def fake_writer(*args, **kwargs):
        calls.append("writer")
        return {"title": "즉시 생성 대본", "scenes": [], "total_duration_sec": 0}

    async def fake_producer(*args, **kwargs):
        calls.append("producer")
        return {"output_file": str(tmp_path / "output.mp4")}

    monkeypatch.setattr(orchestrator, "run_researcher", fake_researcher)
    monkeypatch.setattr(orchestrator, "run_writer", fake_writer)
    monkeypatch.setattr(orchestrator, "run_producer", fake_producer)
    monkeypatch.setattr(
        orchestrator,
        "run_uploader",
        lambda *args: {"status": "skipped", "reason": "test"},
    )

    result = asyncio.run(orchestrator.run_pipeline(tmp_path, "ffmpeg", slot=1))

    assert calls == ["researcher", "writer", "producer"]
    assert "prepared" not in result


def test_sample_researcher_skips_sqlite_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(
        researcher,
        "call_agent",
        lambda **kwargs: json.dumps(_topic(), ensure_ascii=False),
    )
    result = researcher.run_researcher(
        tmp_path,
        "isolated",
        recent_topics=[],
        content_format="story",
        work_root="samples",
        use_cache=False,
    )
    assert result["verification_method"] == "grounded_search"
    assert (tmp_path / "samples" / "isolated" / "topic.json").exists()
    assert not (tmp_path / "videos.sqlite").exists()


def test_asset_backed_model_memory_topic_is_not_rejected_by_generic_history_words(
    tmp_path, monkeypatch
):
    candidate = {
        "subject_key": "orvieto-underground",
        "title_ko": "오르비에토 지하도시",
        "exact_query": "Orvieto Underground",
        "category": "지하도시",
        "ready_video_count": 2,
        "distinct_reference_count": 1,
        "has_ai_image": True,
        "selection_score": 94,
        "production_ready": True,
    }
    feedback = {
        "winning_patterns": [],
        "longform_candidates": [],
        "avoid_subjects": [
            "산 속에 숨겨진 핵전쟁 최후의 방어선, 25톤 방폭문 뒤의 지하 도시"
        ],
        "evergreen_buckets": [],
    }
    model_topic = {
        "format": "story",
        "topic": "오르비에토 지하 도시의 1,200개 동굴",
        "category": "hidden_world",
        "hook_angle": "도시 아래 또 하나의 도시가 이어진다",
        "target_keyword": "Orvieto Underground",
        "core_question": "오르비에토 아래 공간은 왜 만들어졌을까?",
        "facts": [{
            "claim": "도시 아래 지하 공간이 존재한다",
            "value": "여러 시대에 걸쳐 조성된 동굴과 통로가 남아 있다",
            "source": "Orvieto Underground",
            "source_url": "https://www.orvietounderground.it/",
        }],
        "visual_plan": [{
            "beat": "hook",
            "keywords": ["Orvieto underground caves", "Orvieto tunnels"],
        }],
        "visual_identity": {
            "exact_queries": ["exact:Orvieto Underground"],
            "safe_fallbacks": ["Orvieto underground caves"],
            "required_exact": True,
        },
        "verification_method": "model_memory",
        "verified_at": "2026-10-01T09:00:00+09:00",
    }
    calls = 0

    def fake_call_agent(**kwargs):
        nonlocal calls
        calls += 1
        if kwargs.get("grounded"):
            raise RuntimeError("Gemini 일일 한도 초과")
        return json.dumps(model_topic, ensure_ascii=False)

    monkeypatch.setattr(researcher, "build_research_feedback", lambda *_: feedback)
    monkeypatch.setattr(
        researcher,
        "rank_asset_backed_candidates",
        lambda *args, **kwargs: [candidate],
    )
    monkeypatch.setattr(researcher, "call_agent", fake_call_agent)

    result = researcher.run_researcher(
        tmp_path,
        "20261001-2",
        recent_topics=[],
        content_format="story",
        use_cache=False,
    )

    assert result["topic"] == "오르비에토 지하 도시의 1,200개 동굴"
    assert result["verification_method"] == "model_memory"
    assert calls == 2


def test_model_memory_reselects_when_first_ready_asset_topic_is_duplicate(
    tmp_path, monkeypatch
):
    candidate = {
        "subject_key": "orvieto-underground",
        "title_ko": "오르비에토 지하도시",
        "exact_query": "Orvieto Underground",
        "category": "지하도시",
        "ready_video_count": 2,
        "distinct_reference_count": 1,
        "has_ai_image": True,
        "selection_score": 94,
        "production_ready": True,
    }
    duplicate_candidate = {
        **candidate,
        "subject_key": "onkalo-repository",
        "title_ko": "온칼로 핵폐기물 저장소",
        "exact_query": "Onkalo repository",
    }
    feedback = {
        "winning_patterns": [],
        "longform_candidates": [],
        "avoid_subjects": ["핀란드 지하 450m, 10만 년 핵폐기물 영원히 묻는 곳"],
        "evergreen_buckets": [],
    }
    base = {
        "format": "story",
        "category": "hidden_world",
        "facts": [{
            "claim": "검증된 지하 공간",
            "value": "실제 지하 통로가 남아 있다",
            "source": "공식 장소 안내",
            "source_url": "https://example.com/place",
        }],
        "visual_plan": [{
            "beat": "hook",
            "keywords": ["underground place", "stone tunnel"],
        }],
        "verification_method": "model_memory",
        "verified_at": "2026-10-01T09:00:00+09:00",
    }
    duplicate = {
        **base,
        "topic": "핀란드 온칼로 핵폐기물 저장소",
        "hook_angle": "10만 년 동안 닫히는 지하 시설",
        "target_keyword": "Onkalo repository",
        "core_question": "왜 이 시설은 10만 년을 버텨야 할까?",
        "visual_identity": {
            "exact_queries": ["exact:Onkalo repository"],
            "safe_fallbacks": ["nuclear waste tunnel"],
            "required_exact": True,
        },
    }
    fresh = {
        **base,
        "topic": "오르비에토 아래 이어진 지하 도시",
        "hook_angle": "도시 아래 또 하나의 도시가 이어진다",
        "target_keyword": "Orvieto Underground",
        "core_question": "오르비에토 아래 공간은 왜 만들어졌을까?",
        "visual_identity": {
            "exact_queries": ["exact:Orvieto Underground"],
            "safe_fallbacks": ["Orvieto underground caves"],
            "required_exact": True,
        },
    }
    responses = iter((duplicate, fresh))
    calls = 0
    prompts = []

    def fake_call_agent(**kwargs):
        nonlocal calls
        calls += 1
        prompts.append(kwargs["prompt"])
        if kwargs.get("grounded"):
            raise RuntimeError("Gemini 일일 한도 초과")
        return json.dumps(next(responses), ensure_ascii=False)

    monkeypatch.setattr(researcher, "build_research_feedback", lambda *_: feedback)
    monkeypatch.setattr(
        researcher,
        "rank_asset_backed_candidates",
        lambda *args, **kwargs: [duplicate_candidate, candidate],
    )
    monkeypatch.setattr(researcher, "call_agent", fake_call_agent)

    result = researcher.run_researcher(
        tmp_path,
        "20261001-2",
        recent_topics=[],
        content_format="story",
        use_cache=False,
    )

    assert result["topic"] == "오르비에토 아래 이어진 지하 도시"
    assert calls == 3
    assert "exact_query=Onkalo repository" not in prompts[-1]
    assert "Orvieto Underground" in prompts[-1]


def test_grounded_research_reselects_duplicate_before_cache_fallback(
    tmp_path, monkeypatch
):
    feedback = {
        "winning_patterns": [],
        "longform_candidates": [],
        "avoid_subjects": ["이미 다룬 온칼로 핵폐기물 저장소"],
        "evergreen_buckets": [],
    }
    base = {
        "format": "story",
        "category": "hidden_world",
        "facts": [{
            "claim": "검증된 지하 공간",
            "value": "실제 기록이 남아 있다",
            "source": "공식 기관",
            "source_url": "https://example.org/source",
        }],
        "visual_plan": [{
            "beat": "hook",
            "keywords": ["underground tunnel", "stone chamber"],
        }],
        "visual_identity": {
            "exact_queries": ["exact:verified underground place"],
            "safe_fallbacks": ["underground tunnel"],
            "required_exact": True,
        },
        "verification_method": "grounded_search",
        "verified_at": "2026-11-12T09:00:00+09:00",
    }
    duplicate = {
        **base,
        "topic": "온칼로 핵폐기물 저장소의 비밀",
        "hook_angle": "10만 년 동안 닫히는 지하 시설",
        "target_keyword": "Onkalo repository",
        "core_question": "왜 10만 년을 버텨야 할까?",
    }
    fresh = {
        **base,
        "topic": "폴란드 비엘리치카 소금광산의 지하 예배당",
        "hook_angle": "광부들이 소금 암반 속에 성당을 만들었다",
        "target_keyword": "Wieliczka salt mine chapel",
        "core_question": "지하에 거대한 예배당을 만든 이유는 무엇일까?",
    }
    responses = iter((duplicate, fresh))
    grounded_flags = []
    prompts = []

    def fake_call_agent(**kwargs):
        grounded_flags.append(kwargs.get("grounded"))
        prompts.append(kwargs["prompt"])
        return json.dumps(next(responses), ensure_ascii=False)

    monkeypatch.setattr(researcher, "build_research_feedback", lambda *_: feedback)
    monkeypatch.setattr(
        researcher, "rank_asset_backed_candidates", lambda *args, **kwargs: []
    )
    monkeypatch.setattr(researcher, "call_agent", fake_call_agent)

    result = researcher.run_researcher(
        tmp_path,
        "20261112-3",
        recent_topics=[],
        content_format="story",
        use_cache=False,
    )

    assert result["topic"].startswith("폴란드 비엘리치카")
    assert result["verification_method"] == "grounded_search"
    assert grounded_flags == [True, True]
    assert "온칼로 핵폐기물 저장소" in prompts[1]


def test_model_memory_reselects_duplicate_without_asset_candidates(
    tmp_path, monkeypatch
):
    feedback = {
        "winning_patterns": [],
        "longform_candidates": [],
        "avoid_subjects": ["이미 다룬 사하라의 눈 리차트 구조"],
        "evergreen_buckets": [],
    }
    base = {
        "format": "story",
        "category": "history_mystery",
        "hook_angle": "눈에 보이는 실제 구조의 반전",
        "core_question": "이 구조는 왜 만들어졌을까?",
        "facts": [{
            "claim": "불변 기록",
            "value": "공식 기록으로 확인된다",
            "source": "공식 기관",
            "source_url": "https://example.org/fact",
        }],
        "visual_plan": [{
            "beat": "hook",
            "keywords": ["ancient structure", "underground stone chamber"],
        }],
        "visual_identity": {
            "exact_queries": ["exact:ancient structure"],
            "safe_fallbacks": ["ancient stone structure"],
            "required_exact": True,
        },
        "verification_method": "model_memory",
        "verified_at": "2026-11-12T09:00:00+09:00",
    }
    duplicate = {
        **base,
        "topic": "사하라의 눈 리차트 구조의 비밀",
        "target_keyword": "Richat Structure",
    }
    fresh = {
        **base,
        "topic": "몰타 지하 신전 할 사플리에니의 음향 구조",
        "target_keyword": "Hal Saflieni Hypogeum",
    }
    responses = iter((duplicate, fresh))
    grounded_flags = []

    def fake_call_agent(**kwargs):
        grounded_flags.append(kwargs.get("grounded"))
        if kwargs.get("grounded"):
            raise RuntimeError("all grounded providers unavailable")
        return json.dumps(next(responses), ensure_ascii=False)

    monkeypatch.setattr(researcher, "build_research_feedback", lambda *_: feedback)
    monkeypatch.setattr(
        researcher, "rank_asset_backed_candidates", lambda *args, **kwargs: []
    )
    monkeypatch.setattr(researcher, "call_agent", fake_call_agent)

    result = researcher.run_researcher(
        tmp_path,
        "20261112-4",
        recent_topics=[],
        content_format="story",
        use_cache=False,
    )

    assert result["topic"].startswith("몰타 지하 신전")
    assert result["verification_method"] == "model_memory"
    assert grounded_flags == [True, False, False]


def test_writer_uses_manual_contract_for_prechecked_topic(tmp_path, monkeypatch):
    staging = tmp_path / "staging" / "manual"
    staging.mkdir(parents=True)
    topic = {**_topic(), "category": "economy"}
    (staging / "topic.json").write_text(
        json.dumps(topic, ensure_ascii=False), encoding="utf-8"
    )
    calls = []
    monkeypatch.setattr(
        writer,
        "validate_manual_story_topic",
        lambda value: calls.append("manual") or value,
        raising=False,
    )

    def reject_automatic_contract(*args):
        raise AssertionError("automatic topic contract rejected manual topic")

    monkeypatch.setattr(writer, "validate_topic", reject_automatic_contract)
    monkeypatch.setattr(writer, "call_agent", lambda **kwargs: '{"title":"ok"}')
    monkeypatch.setattr(writer, "validate_script", lambda value, selected: value)
    monkeypatch.setattr(writer, "ensure_story_information_density", lambda value: value)

    result = writer.run_writer(
        tmp_path,
        "manual",
        content_format="story",
        work_root="staging",
        manual_checked=True,
    )

    assert result["title"] == "ok"
    assert calls == ["manual"]
    assert json.loads((staging / "script.json").read_text(encoding="utf-8"))["title"] == "ok"
