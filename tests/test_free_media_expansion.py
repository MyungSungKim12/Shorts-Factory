import asyncio
import pytest
from PIL import Image

from app.services import media_library as media


class Response:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body

    def raise_for_status(self):
        pass


def test_commons_reads_original_video_and_explicit_credit(monkeypatch):
    requests = []

    def get(url, *, params, **kwargs):
        requests.append(params)
        pages = {}
        for n, license in enumerate(("CC BY 3.0", "CC BY-NC 4.0", "CC BY-SA 4.0")):
            title = f"File:Railway ballast {n}.webm"
            pages[str(n)] = {"title": title, "fullurl": f"https://commons.wikimedia.org/wiki/{title.replace(' ', '_')}",
                "videoinfo": [{"url": f"https://upload.wikimedia.org/wikipedia/commons/a/ab/{n}.webm?utm_source=commons.wikimedia.org",
                    "width": 1920, "height": 1080, "mime": "video/webm", "extmetadata": {
                        "LicenseShortName": {"value": license}, "Artist": {"value": "<b>Creator</b>"},
                        "LicenseUrl": {"value": "https://creativecommons.org/licenses/by/3.0/"}}}]}
        return Response({"query": {"pages": pages}})

    monkeypatch.setattr(media.requests, "get", get)
    videos = media._wikimedia_video_candidates("railway ballast")
    assert requests[0]["gsrsearch"] == "railway ballast filetype:video"
    assert len(videos) == 1
    assert videos[0].media_type == "video" and videos[0].download_url.endswith("/0.webm")
    assert videos[0].license_url == "https://creativecommons.org/licenses/by/3.0/"
    assert videos[0].attribution == "Creator"


def test_commons_rate_limit_honors_retry_after(monkeypatch):
    monkeypatch.setattr(media, "_commons_video_retry_at", 0)
    monkeypatch.setattr(media.time, "monotonic", lambda: 100)
    media._pause_commons_video(type("RateLimit", (), {"headers": {"Retry-After": "95"}})())
    monkeypatch.setattr(media.requests, "get", lambda *a, **kw: pytest.fail("must back off"))
    assert media._commons_video_retry_at == 195
    assert media._wikimedia_video_candidates("railway") == []


def test_pexels_wide_uses_documented_endpoint_without_orientation(monkeypatch):
    calls = []

    def get(url, *, params, **kwargs):
        calls.append((url, params))
        return Response({"videos": []})

    monkeypatch.setenv("PEXELS_API_KEY", "fake")
    monkeypatch.setattr(media.requests, "get", get)
    assert media._pexels_video_candidates("ballast") == []
    assert media._pexels_wide_video_candidates("ballast") == []
    assert [c[0] for c in calls] == ["https://api.pexels.com/v1/videos/search"] * 2
    assert calls[0][1]["orientation"] == "portrait"
    assert "orientation" not in calls[1][1]


def test_registered_asset_requires_matching_subject_and_approved_rights(tmp_path, monkeypatch):
    from app.services.registered_media import register_media

    picture = tmp_path / "own.jpg"
    Image.new("RGB", (800, 600), "orange").save(picture)
    kwargs = dict(subjects=["railway ballast"], keywords=["track drainage"], title="Railway drainage",
                  source_url="https://example.org/railway-drainage", credit="Example archive",
                  license_url="https://creativecommons.org/licenses/by/4.0/", opening=True)
    with pytest.raises(ValueError, match="license"):
        register_media(tmp_path / "data", picture, license_name="CC BY-NC 4.0", **kwargs)
    result = register_media(tmp_path / "data", picture, license_name="CC BY 4.0", **kwargs)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    identity = {"exact_queries": ["exact: railway ballast"]}
    output, provenance = asyncio.run(media.fetch_story_media(
        ["railway ballast track drainage"], tmp_path / "fetch", set(), opening_identity=identity,
    ))
    assert output.read_bytes() == picture.read_bytes()
    assert provenance["provider"] == "registered_media" and provenance["media_id"] == result["asset_id"]
    assert media.opening_source_evidence(identity, provenance) == "registered_exact"


def test_webm_and_ogv_not_misidentified_as_mp4(tmp_path):
    for ext, header in ((".webm", b"\x1a\x45\xdf\xa3"), (".ogv", b"OggS"), (".mp4", b"\0\0\0\x18ftyp")):
        path = tmp_path / f"video{ext}"
        path.write_bytes(header + b"x" * 1500)
        assert media._is_usable_download(path)
        path.write_bytes(b"<html>not video" + b"x" * 1500)
        assert not media._is_usable_download(path)


def test_new_sources_always_keep_attribution_even_with_long_description():
    from app.agents.uploader import _description_with_wikimedia_credits

    source = {"provider": "wikimedia_video", "media_id": "File:Ballast tamper.webm",
              "attribution": "Example author", "source_url": "https://commons.wikimedia.org/wiki/File:Ballast_tamper.webm",
              "license": "CC BY 3.0", "license_url": "https://creativecommons.org/licenses/by/3.0/"}
    result = _description_with_wikimedia_credits("글자" * 900, [source, source], max_length=400)
    assert len(result.encode("utf-8")) <= 400
    assert result.count("Example author") == 1
    assert "화면용 편집" in result and source["license_url"] in result
    with pytest.raises(ValueError, match="라이선스"):
        _description_with_wikimedia_credits("", [{**source, "license_url": ""}])
    same_page = {**source, "attribution": "Second author"}
    assert "Second author" in _description_with_wikimedia_credits("", [source, same_page])


def test_landscape_video_can_keep_entire_subject():
    from app.agents.story_producer import _preserve_composition, visual_filter

    assert _preserve_composition({"provider": "wikimedia_video", "width": 1920, "height": 1080})
    vf = visual_filter("sample.webm", 3.0, preserve_full=True)
    assert "force_original_aspect_ratio=decrease" in vf
    assert "crop" not in vf


def test_accepts_known_cc0_deed_without_trusting_other_hosts():
    from app.services.registered_media import approved_license, canonical_cc_url

    verified = canonical_cc_url("http://creativecommons.org/publicdomain/zero/1.0/deed.en")
    assert verified == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert approved_license("CC0 1.0", verified)
    other = canonical_cc_url("http://creativecommons.org.example.org/publicdomain/zero/1.0/deed.en")
    assert not approved_license("CC0 1.0", other)


def test_kogl_source_keeps_public_item_selector_but_not_tokens():
    from app.services.registered_media import public_url

    url = "https://www.kogl.or.kr/recommend/recommendDivView.do?division=video&recommendIdx=59559"
    assert public_url(url)
    assert not public_url(url + "&token=anything")
    assert not public_url(url.replace("www.kogl.or.kr", "www.kogl.or.kr.example.org"))
