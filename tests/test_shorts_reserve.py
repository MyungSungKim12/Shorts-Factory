import asyncio
import hashlib
import json
from pathlib import Path

from PIL import Image
import pytest

from app.services import shorts_reserve as reserve
from app.agents import orchestrator
from app.services.media_library import OpeningSourceRejected
from tests.test_story_prompts import _topic


def _catalog(tmp_path, monkeypatch):
    topics = ("빗살 모양 발판이 맞물리는 이유", "철교에 움직일 틈을 남긴 이유")
    entries = []
    for n, title in enumerate(topics):
        identifier = f"subject-{n}"
        folder = tmp_path / "media" / "shorts_reserve" / identifier
        folder.mkdir(parents=True)
        assets = []
        for i in (1, 2, 3, 4):
            filename = f"shot-{i}.jpg"
            file = folder / filename
            Image.new("RGB", (320, 320), (50 * i, 15, 128)).save(file)
            assets.append({
                "filename": filename, "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
                "license": "Public domain", "credit": "USGS",
                "source_url": f"https://www.usgs.gov/media/images/{identifier}-{i}",
            })
        topic = {**_topic(), "topic": title, "target_keyword": f"example object {n}",
                 "visual_identity": {"exact_queries": [f"exact:example object {n}"],
                 "safe_fallbacks": [f"example object {n}"], "required_exact": True},
                 "facts": [
                    {"claim": "구조와 실제 배치", "value": "검증한 설명", "source": "USGS",
                     "source_url": "https://www.usgs.gov/media/images/one"},
                    {"claim": "두 번째 관찰", "value": "추가 검증 설명", "source": "FHWA",
                     "source_url": "https://www.fhwa.dot.gov/bridge/two"},
                ]}
        narrations = [
            "철판 사이의 이 작은 틈에는 이유가 있어요.",
            "발판 두 장을 나란히 놓으면, 사이에 길고 얇은 선 하나가 눈에 들어오죠.",
            "겉으로는 같은 철판처럼 보여도, 양쪽이 완전히 붙어 있는 건 아니에요.",
            "움직이는 쪽과 고정된 쪽을 나눠서 보면, 선을 어디에 뒀는지 이해하기 쉬워요.",
            "그림에서 먼저 양쪽 끝을 보고, 가운데가 어떤 모양으로 연결되는지 확인해 보세요.",
            "이 간격 때문에, 움직이는 쪽과 멈춘 쪽이 바로 맞닿지 않고 제자리를 지켜요.",
            "평소에는 위만 보기 쉽지만, 옆에서 보면 이 부품의 역할이 훨씬 선명하게 보여요.",
            "다음에 비슷한 구조를 만나면, 무엇이 움직이고 어디가 고정됐는지 비교해 보세요.",
        ]
        script = {"format":"story","title":title, "hook":narrations[0],
                  "cta":"이런 생활 속 이야기가 궁금하면, 구독과 좋아요 눌러 주세요.",
                  "total_duration_sec":64, "scenes":[
                    {"n":i, "role":role, "duration_sec":8, "narration":text,
                     "visuals":["example object", "example detail"]}
                    for i,(role,text) in enumerate(zip(("hook","context","problem","mechanism","mechanism","payoff","payoff","close"),narrations),1)]}
        entries.append({"id":identifier,"topic":topic,"script":script,"media":assets})
    manifest = tmp_path / "catalog.json"
    manifest.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(reserve, "CATALOG_PATH", manifest)
    return entries


def test_only_unused_and_intact_reserve_is_ready(tmp_path, monkeypatch):
    entries = _catalog(tmp_path, monkeypatch)
    first = reserve.ready_cards(tmp_path)
    assert [card["id"] for card in first] == ["subject-0","subject-1"]
    work = tmp_path / "work" / "20261127-2"
    work.mkdir(parents=True)
    reserve.install_card(first[0], work)
    raw = json.loads((work/"topic.json").read_text(encoding="utf-8"))
    assert raw["verification_method"] == "verified_cache"
    assert len(reserve.load_reserve_media(tmp_path, raw)) == 4
    assert [card["id"] for card in reserve.ready_cards(tmp_path)] == ["subject-1"]
    assert [card["id"] for card in reserve.ready_cards(tmp_path, run_id=work.name)] == ["subject-0","subject-1"]
    path = tmp_path / "media" / "shorts_reserve" / entries[1]["id"] / "shot-1.jpg"
    path.write_bytes(b"unrelated bytes")
    assert reserve.ready_cards(tmp_path) == []


def test_quota_or_false_opening_selects_reserve_with_no_new_llm(tmp_path, monkeypatch):
    _catalog(tmp_path, monkeypatch)
    bad = tmp_path / "staging" / "bad"
    tries = []

    def make(path, card):
        tries.append((path, card and card["id"]))
        if card is None:
            raise RuntimeError("daily quota exhausted")
        assert (path / "script.json").is_file()
        return {"passed": True}

    path, quality = reserve.prepare_with_reserve(tmp_path, bad, "20261127-2", make)
    assert path.name == "bad-reserve-1"
    assert quality["passed"]
    assert [card for _,card in tries] == [None, "subject-0"]


def test_bad_opening_uses_next_vetted_card(tmp_path, monkeypatch):
    _catalog(tmp_path, monkeypatch)
    tries = []

    def build(path, card):
        tries.append(card and card["id"])
        if len(tries) <= 2:
            raise OpeningSourceRejected("first visual evidence rejected")
        return {"passed": True}

    path, quality = reserve.prepare_with_reserve(tmp_path, tmp_path / "stage", "20261127-3", build)
    assert path.name.endswith("-reserve-2")
    assert quality["passed"] and tries == [None, "subject-0", "subject-1"]


def test_failed_subject_is_excluded_before_retrying_another_candidate(tmp_path, monkeypatch):
    from app.services.story_rejections import rejected_story_keys
    from app.services.shorts_visual_quality import VisualDiversityRejected

    monkeypatch.setattr(reserve, "ready_cards", lambda *a, **kw: [])
    retries = []

    def build(path, card):
        retries.append(path.name)
        assert card is None
        if len(retries) == 1:
            path.mkdir(parents=True)
            (path / "topic.json").write_text(json.dumps({"target_keyword": "failed subject"}))
            raise VisualDiversityRejected("same two shots")
        assert "failed-subject" in rejected_story_keys(tmp_path)
        return {"passed": True}

    target, result = reserve.prepare_with_reserve(tmp_path, tmp_path / "staging" / "first", "20261203-4", build)
    assert retries == ["first", "first-reselect"]
    assert target.name == "first-reselect" and result["passed"]


def test_just_in_time_quota_uses_local_reserve_before_upload(tmp_path, monkeypatch):
    _catalog(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setenv("CONTENT_FORMAT", "story")

    def research(*args, **kwargs):
        calls.append("research")
        raise RuntimeError("daily quota exhausted")

    async def producer(data_dir, staging_id, *args, **kwargs):
        calls.append("render")
        stage = data_dir / kwargs["work_root"] / staging_id
        assert kwargs["strict_opening"]
        assert json.loads((stage / "script.json").read_text(encoding="utf-8"))["writer_mode"] == "curated_reserve"
        (stage / "output.mp4").write_bytes(b"fake video")
        (stage / "produce_log.json").write_text(json.dumps({
            "script_sha256": hashlib.sha256((stage / "script.json").read_bytes()).hexdigest(),
        }), encoding="utf-8")
        return {"output_file": str(stage / "output.mp4")}

    def upload(data_dir, run_id):
        calls.append("upload")
        out = data_dir / "work" / run_id / "output.mp4"
        assert out.read_bytes() == b"fake video"
        return {"status": "uploaded"}

    monkeypatch.setattr(orchestrator, "run_researcher", research)
    monkeypatch.setattr(orchestrator, "run_writer", lambda *_a, **_kw: pytest.fail("writer must not run"))
    monkeypatch.setattr(orchestrator, "run_producer", producer)
    monkeypatch.setattr(orchestrator, "validate_upload_package", lambda *_: {"passed": True})
    monkeypatch.setattr(orchestrator, "run_uploader", upload)
    monkeypatch.setattr("app.agents.analyst.run_analyst", lambda *_: {})
    result = asyncio.run(orchestrator.run_pipeline(tmp_path, "ffmpeg", run_id_override="20261127-2"))
    assert result["success"] and result["curated_reserve_id"] == "subject-0"
    assert calls == ["research", "render", "upload"]


def test_prebuild_uses_scheduled_focus_not_staging_folder(tmp_path, monkeypatch):
    from app.agents import researcher

    prompts = []
    monkeypatch.setenv("PIPELINE_RUN_ID", "20260804-1")
    monkeypatch.setattr(researcher, "call_agent", lambda **kw: prompts.append(kw["prompt"]) or json.dumps(_topic()))
    result = researcher.run_researcher(
        tmp_path, "prebuild-20260804-090000-1", recent_topics=[],
        content_format="story", work_root="staging", use_cache=False,
    )
    assert result["verification_method"] == "grounded_search"
    assert "익숙한 물건의 생활 과학" in prompts[0]
