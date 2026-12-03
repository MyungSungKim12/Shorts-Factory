import json

import pytest

from app.agents import writer


def _make_topic(*sentences):
    return {
        "format": "story",
        "topic": "바람이 지나가는 모래 언덕의 기록",
        "category": "place_nature",
        "hook_angle": "모래 언덕이 움직인다",
        "core_question": "바람은 모래를 어떻게 옮길까요?",
        "target_keyword": "sand dune",
        "facts": [{
            "claim": f"기록 {index}", "value": sentence,
            "source": "공공 지질기관", "source_url": "https://example.com/geology",
        } for index, sentence in enumerate(sentences, 1)],
        "visual_plan": [{"beat": "hook", "keywords": ["sand dune", "sand dune ripple"]}],
        "verification_method": "grounded_search", "verified_at": "2026-07-20",
    }


def test_verified_template_keeps_meaningful_korean_sentences_without_cutting_them():
    evidence = [
        "넓은 모래 언덕을 자세히 보면 표면에 파도처럼 일렁이는 작은 물결무늬가 있어요.",
        "바람이 강해지면 가벼운 모래알이 땅에서 떨어져 낮게 튀어 앞으로 이동해요.",
        "뛰어오른 알갱이가 땅에 내려앉을 때 옆에 있는 다른 모래알에도 부딪혀요.",
        "바람을 마주 보는 언덕 쪽은 반대편보다 길게 펼쳐지는 완만한 비탈이에요.",
        "마루를 넘은 모래알이 쌓여 가파르게 기울면 작은 모래사태가 일어나요.",
        "바람 아래쪽 사면에서 모래가 미끄러지며 이전에 없었던 새로운 층이 생겨요.",
        "시간을 두고 대조한 항공 사진에서는 언덕의 중심선이 옮겨 가는 모습을 볼 수 있어요.",
        "모래 언덕으로 바람의 방향을 읽을 때는 바람이 부는 쪽과 쌓이는 쪽을 구분해야 해요.",
    ]
    topic = _make_topic(
        "This is an English source sentence, not Korean narration입니다.",
        "모래 알갱이와 바람의 방향을 따라서",
        *evidence, evidence[2],
    )

    result = writer.build_verified_story_script(topic)
    narration = [scene["narration"] for scene in result["scenes"]]

    assert narration[0] == result["hook"] == "모래 언덕이 움직입니다."
    assert narration[1:] == evidence
    assert writer.ensure_story_information_density(writer.validate_script(result, "story"))


def test_provider_outage_never_saves_a_repeated_or_foreign_language_template(tmp_path, monkeypatch):
    work_dir = tmp_path / "work" / "too-little-evidence"
    work_dir.mkdir(parents=True)
    topic = _make_topic(*(["Wind moves fine particles over the dune surface입니다."] * 8))
    (work_dir / "topic.json").write_text(json.dumps(topic, ensure_ascii=False), encoding="utf-8")

    def unavailable(**_kwargs):
        raise RuntimeError("writer unavailable")

    monkeypatch.setattr(writer, "call_agent", unavailable)

    with pytest.raises(ValueError, match="insufficient distinct Korean evidence"):
        writer.run_writer(tmp_path, "too-little-evidence", content_format="story")
    assert not (work_dir / "script.json").exists()
