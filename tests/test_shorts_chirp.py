import base64
from collections import Counter
from types import SimpleNamespace

from app.agents import story_producer
from app.services import shorts_chirp
from app.services.tts import TTSResult


def test_cloud_is_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("SHORTS_CHIRP_VOICE", raising=False)
    assert shorts_chirp.start_batch(tmp_path, ["안녕하세요."]) is None
    assert not list(tmp_path.iterdir())


def test_chirp_reserves_full_video_bytes_as_characters_and_caps_followup(tmp_path, monkeypatch):
    monkeypatch.setenv("SHORTS_CHIRP_VOICE", "ko-KR-Chirp3-HD-Aoede")
    monkeypatch.setenv("SHORTS_CHIRP_QUOTA_PROJECT", "isolated-tts")
    monkeypatch.setenv("SHORTS_CHIRP_CHAR_LIMIT", "12")
    seen = []
    data = [("하나 둘.", tmp_path / "one.mp3"), ("셋 넷.", tmp_path / "two.mp3")]

    class Session:
        def __init__(self, creds):
            assert creds.quota_project_id == "isolated-tts"

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def post(self, url, *, json, timeout):
            seen.append(json)
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"audioContent": base64.b64encode(b"mp3").decode()},
            )

    monkeypatch.setattr(shorts_chirp, "AuthorizedSession", Session)
    monkeypatch.setattr(shorts_chirp.google.auth, "default",
                        lambda **kw: (SimpleNamespace(quota_project_id=kw["quota_project_id"]), None))
    batch = shorts_chirp.start_batch(tmp_path, [text for text, _ in data])

    assert batch is not None
    for text, path in data:
        result = batch(text, path)
        assert result == TTSResult(path, "google-chirp", "ko-KR-Chirp3-HD-Aoede", 1.0)
        assert path.read_bytes() == b"mp3"
    assert [entry["input"] for entry in seen] == [{"text": text} for text, _ in data]
    assert shorts_chirp.start_batch(tmp_path, ["새 문장입니다."]) is None


def test_cloud_failure_rebuilds_entire_track_locally(tmp_path, monkeypatch):
    monkeypatch.setenv("TTS_SPEED", "1.1")
    jobs = {1: "첫 장면입니다.", 2: "두 번째예요.", "cta": "다음에 또 봐요."}
    calls = []

    def batch(text, path):
        calls.append(("cloud", text))
        if text == jobs[2]:
            raise shorts_chirp.ChirpUnavailable("429")
        return TTSResult(path, "google-chirp", "Leda", 1.0)

    def prepare(text, raw, wav, ffmpeg, *, cloud=None, **kw):
        if cloud:
            return cloud(text, raw), 2.0
        calls.append(("F4", text))
        return TTSResult(raw, "supertonic", "F4", 1.1), 2.0

    monkeypatch.setattr(story_producer, "_prepare_narration", prepare)
    monkeypatch.setattr(story_producer.shorts_chirp, "start_batch", lambda *_: batch)
    results, tempo = story_producer._prepare_story_track(tmp_path, tmp_path, jobs, "ffmpeg", local_only=False)
    assert Counter(call for kind, call in calls if kind == "F4") == Counter(jobs.values())
    assert {result.voice for _, result, _ in results.values()} == {"F4"}
    assert tempo == 1.1


def test_curated_reserve_never_opens_cloud_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(story_producer.shorts_chirp, "start_batch",
                        lambda *args: (_ for _ in ()).throw(AssertionError("reserve must stay offline")))
    monkeypatch.setattr(story_producer, "_prepare_narration", lambda *a, **kw: (
        TTSResult(a[1], "supertonic", "F4", 1.1), 2.0,
    ))
    track, _ = story_producer._prepare_story_track(tmp_path, tmp_path, {1: "한 문장."}, "ffmpeg", local_only=True)
    assert track[1][1].provider == "supertonic"


def test_shorts_use_native_target_without_a_second_tempo_change(tmp_path, monkeypatch):
    from app.services import tts

    monkeypatch.setenv("TTS_PROVIDER", "supertonic")
    monkeypatch.setenv("SUPERTONIC_SPEED", "1.2")
    monkeypatch.setenv("SUPERTONIC_VOICE", "F4")
    monkeypatch.setenv("TTS_SPEED", "1.1")
    monkeypatch.setenv("SHORTS_LOCAL_NATIVE_RATE", "1.1")
    monkeypatch.delenv("SHORTS_CHIRP_VOICE", raising=False)
    speeds = []
    monkeypatch.setattr(tts, "_synthesize_supertonic", lambda text, path, voice, speed: speeds.append(speed))
    monkeypatch.setattr(story_producer, "_trim_narration", lambda *_: None)
    monkeypatch.setattr(story_producer, "_duration", lambda *_: 1.25)
    track, target = story_producer._prepare_story_track(
        tmp_path, tmp_path, {1: "그런데 왜 그런 걸까요?", "cta": "다음에 또 봐요."}, "ffmpeg", local_only=False,
    )
    assert [result.speaking_rate for _, result, _ in track.values()] == [target, target]
    assert speeds == [1.1, 1.1]
    tts.synthesize("롱폼 속도는 기존 그대로.", tmp_path / "unchanged.wav")
    assert speeds == [1.1, 1.1, 1.2]
