"""무료 미디어 후보 선별, 출처 기록, 중복 방지 테스트."""
import asyncio
import json
from dataclasses import replace

import pytest

from app.services import media_library
from app.services.media_library import MediaCandidate, choose_candidate, exact_candidate_matches


@pytest.fixture(autouse=True)
def no_extra_live_providers(monkeypatch):
    monkeypatch.setenv("SHORTS_COMMONS_VIDEO_ENABLED", "false")
    monkeypatch.setenv("SHORTS_PEXELS_WIDE_ENABLED", "false")


def candidate(media_id, width, height, provider="pexels_video", media_type="video", keyword="desert lake"):
    return MediaCandidate(
        provider=provider,
        media_id=str(media_id),
        source_url=f"https://source/{media_id}",
        download_url=f"https://download/{media_id}",
        width=width,
        height=height,
        media_type=media_type,
        keyword=keyword,
    )


def test_portrait_unique_candidate_wins():
    chosen = choose_candidate(
        [candidate(1, 1920, 1080), candidate(2, 1080, 1920), candidate(3, 720, 1280)],
        {"pexels_video:2"},
    )
    assert chosen.media_id == "3"


def test_higher_resolution_wins_between_portrait_candidates():
    chosen = choose_candidate([candidate(1, 720, 1280), candidate(2, 1080, 1920)], set())
    assert chosen.media_id == "2"


def test_output_sized_variant_wins_over_4k():
    chosen = media_library._best_variant([
        {"link": "4k", "width": 2160, "height": 3840},
        {"link": "output", "width": 1080, "height": 1920},
        {"link": "small", "width": 720, "height": 1280},
    ], "link")
    assert chosen["link"] == "output"


def test_all_duplicates_return_none():
    assert choose_candidate([candidate(1, 1080, 1920)], {"pexels_video:1"}) is None


def test_fetch_records_provenance_and_marks_id_used(tmp_path, monkeypatch):
    picked = candidate(9, 1080, 1920)
    monkeypatch.setattr(media_library, "_wikimedia_image_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_nasa_image_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pexels_video_candidates", lambda keyword: [picked])
    monkeypatch.setattr(media_library, "_pixabay_video_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pexels_photo_candidates", lambda keyword: [])

    def fake_download(item, output):
        output.write_bytes(b"video")

    monkeypatch.setattr(media_library, "_download_candidate", fake_download)
    monkeypatch.setattr(media_library, "_is_usable_download", lambda path: True)
    used = set()
    path, meta = asyncio.run(
        media_library.fetch_story_media(["desert lake", "dry desert"], tmp_path / "shot", used)
    )

    assert path == tmp_path / "shot.mp4"
    assert used == {"pexels_video:9"}
    assert meta == {
        "provider": "pexels_video",
        "media_id": "9",
        "source_url": "https://source/9",
        "keyword": "desert lake",
        "fallback": False,
        "width": 1080,
        "height": 1920,
        "download_bytes": 5,
        "rejected_candidates": 0,
    }


def test_fetch_uses_next_keyword_without_reusing_media(tmp_path, monkeypatch):
    duplicate = candidate(1, 1080, 1920, keyword="first keyword")
    fresh = candidate(2, 1080, 1920, keyword="second keyword")
    monkeypatch.setattr(media_library, "_wikimedia_image_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_nasa_image_candidates", lambda keyword: [])

    def videos(keyword):
        return [duplicate] if keyword == "first keyword" else [fresh]

    monkeypatch.setattr(media_library, "_pexels_video_candidates", videos)
    monkeypatch.setattr(media_library, "_pixabay_video_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pexels_photo_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_download_candidate", lambda item, output: output.write_bytes(b"ok"))
    monkeypatch.setattr(media_library, "_is_usable_download", lambda path: True)

    path, meta = asyncio.run(
        media_library.fetch_story_media(
            ["first keyword", "second keyword"],
            tmp_path / "fallback",
            {"pexels_video:1"},
        )
    )
    assert path.name == "fallback.mp4"
    assert meta["media_id"] == "2"
    assert meta["fallback"] is True


def test_fetch_returns_black_metadata_when_no_source_exists(tmp_path, monkeypatch):
    monkeypatch.setattr(media_library, "_wikimedia_image_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_nasa_image_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pexels_video_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pixabay_video_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pexels_photo_candidates", lambda keyword: [])
    path, meta = asyncio.run(media_library.fetch_story_media(["missing place"], tmp_path / "none", set()))
    assert path is None
    assert meta["provider"] == "black_bg"
    assert meta["fallback"] is True


def test_fetch_tries_next_candidate_after_invalid_download(tmp_path, monkeypatch):
    broken = candidate(1, 1080, 1920)
    valid = candidate(2, 1080, 1920)
    monkeypatch.setattr(
        media_library, "_pexels_video_candidates", lambda keyword: [broken, valid]
    )
    monkeypatch.setattr(media_library, "_nasa_image_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pixabay_video_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pexels_photo_candidates", lambda keyword: [])
    monkeypatch.setattr(
        media_library,
        "_is_usable_download",
        lambda path: path.read_bytes() == b"valid",
        raising=False,
    )
    monkeypatch.setattr(
        media_library,
        "_download_candidate",
        lambda item, output: output.write_bytes(
            b"broken" if item.media_id == "1" else b"valid"
        ),
    )

    path, metadata = asyncio.run(
        media_library.fetch_story_media(["storm"], tmp_path / "shot", set())
    )

    assert path.read_bytes() == b"valid"
    assert metadata["media_id"] == "2"


def test_exact_keyword_prefers_licensed_wikimedia_image(tmp_path, monkeypatch):
    exact = MediaCandidate(
        provider="wikimedia_image",
        media_id="File:Blood Falls.jpg",
        source_url="https://commons.wikimedia.org/wiki/File:Blood_Falls.jpg",
        download_url="https://upload.wikimedia.org/blood-falls.jpg",
        width=1600,
        height=1200,
        media_type="image",
        keyword="Blood Falls Antarctica",
        license="CC BY-SA 4.0",
        attribution="Jane Scientist",
        description="Blood Falls Antarctica",
    )
    generic = candidate(88, 1080, 1920)
    monkeypatch.setattr(media_library, "_wikimedia_image_candidates", lambda keyword: [exact])
    monkeypatch.setattr(media_library, "_pexels_video_candidates", lambda keyword: [generic])
    monkeypatch.setattr(media_library, "_nasa_image_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pixabay_video_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pexels_photo_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_download_candidate", lambda item, output: output.write_bytes(b"image"))
    monkeypatch.setattr(media_library, "_is_usable_download", lambda path: True)

    path, meta = asyncio.run(media_library.fetch_story_media(
        ["exact: Blood Falls Antarctica", "antarctica glacier"],
        tmp_path / "exact-shot",
        set(),
    ))
    assert path.suffix == ".jpg"
    assert meta["provider"] == "wikimedia_image"
    assert meta["license"] == "CC BY-SA 4.0"
    assert meta["attribution"] == "Jane Scientist"


def test_exact_candidate_rejects_unrelated_title():
    moon = MediaCandidate(
        provider="wikimedia_image",
        media_id="File:Moon surface.jpg",
        source_url="x",
        download_url="x",
        width=1200,
        height=1600,
        media_type="image",
        keyword="Richat Structure Mauritania",
    )

    assert exact_candidate_matches("Richat Structure Mauritania", moon) is False


@pytest.mark.parametrize(
    ("query", "media_id"),
    [
        ("Richat Structure Mauritania", "File:Flag of Mauritania.jpg"),
        ("Eiffel Tower Paris", "File:Paris skyline at dusk.jpg"),
        ("Lake Baikal Russia", "File:Lake Tahoe in summer.jpg"),
        ("Mount Fuji Japan", "File:Mount Everest from base camp.jpg"),
        ("Blood Falls Antarctica", "File:Blood donation campaign.jpg"),
        ("Great Barrier Reef", "File:Great Barrier Island.jpg"),
        ("Golden Gate Bridge", "File:Golden Gate Park.jpg"),
        ("desert lake aerial", "File:Sahara desert dunes.jpg"),
    ],
)
def test_exact_candidate_rejects_context_only_overlap(query, media_id):
    context_only = MediaCandidate(
        provider="wikimedia_image",
        media_id=media_id,
        source_url="x",
        download_url="x",
        width=1200,
        height=1600,
        media_type="image",
        keyword=query,
    )

    assert exact_candidate_matches(query, context_only) is False


def test_required_exact_media_skips_unrelated_wikimedia_candidate(tmp_path, monkeypatch):
    unrelated = candidate(
        "File:Moon surface.jpg", 1200, 1600,
        provider="wikimedia_image", media_type="image",
        keyword="Richat Structure Mauritania",
    )
    monkeypatch.setattr(media_library, "_wikimedia_image_candidates", lambda query: [unrelated])

    with pytest.raises(RuntimeError, match="exact Wikimedia"):
        media_library.fetch_required_exact_media(
            {"exact_queries": ["exact: Richat Structure Mauritania"]},
            tmp_path / "required-exact",
            set(),
        )


def test_strict_opening_skips_lunar_crater_even_for_exact_query(tmp_path, monkeypatch):
    lunar = replace(
        candidate(16090235, 1080, 1920),
        source_url="https://www.pexels.com/video/lunar-surface-crater-16090235/",
        description="Lunar surface crater",
    )
    actual = replace(
        candidate(215, 720, 1280),
        source_url="https://www.pexels.com/video/patomskiy-crater-in-siberia-215/",
        description="Patomskiy crater in Siberia",
    )
    monkeypatch.setattr(media_library, "_wikimedia_image_candidates", lambda _: [])
    monkeypatch.setattr(media_library, "_pexels_video_candidates", lambda _: [lunar, actual])
    monkeypatch.setattr(media_library, "_download_candidate", lambda item, path: path.write_bytes(item.media_id.encode()))
    monkeypatch.setattr(media_library, "_is_usable_download", lambda path: True)
    used = set()

    result, metadata = asyncio.run(media_library.fetch_story_media(
        ["exact: Patomskiy crater", "crater"], tmp_path / "intro", used,
        opening_identity={"exact_queries": ["exact: Patomskiy crater", "exact: crater"]},
    ))

    assert result.read_bytes() == b"215"
    assert metadata["opening_evidence"] == "stock_subject"
    assert used == {"pexels_video:215"}


def test_strict_exact_search_skips_a_sign_named_for_the_crater(tmp_path, monkeypatch):
    def commons(name, width, height):
        return replace(
            candidate(f"File:{name}.jpg", width, height, provider="wikimedia_image", media_type="image"),
            source_url=f"https://commons.wikimedia.org/wiki/File:{name.replace(' ', '_')}.jpg",
            description="Patomskiy crater",
            license="CC BY-SA 4.0",
        )

    sign = commons("Patomskiy crater direction sign", 1080, 1920)
    crater = commons("Patomskiy crater aerial view", 1280, 720)
    monkeypatch.setattr(media_library, "_wikimedia_image_candidates", lambda _: [sign, crater])
    monkeypatch.setattr(media_library, "_download_candidate", lambda item, path: path.write_bytes(item.media_id.encode()))
    monkeypatch.setattr(media_library, "_is_usable_download", lambda path: True)

    result, metadata = media_library.fetch_required_exact_media(
        {"exact_queries": ["exact: Patomskiy crater"]}, tmp_path / "intro", set(),
        verify_opening=True,
    )

    assert result.read_bytes() == b"File:Patomskiy crater aerial view.jpg"
    assert metadata["opening_evidence"] == "wikimedia_exact"


@pytest.mark.parametrize(
    ("source_url", "description", "expected"),
    [
        ("https://www.pexels.com/video/airport-escalator-step-grooves-42/", "Escalator step grooves", "stock_subject"),
        ("https://www.pexels.com/video/airport-escalator-step-grooves-42/", "An animation of the grooves", None),
        ("https://www.pexels.com/video/escalator-in-a-mall-42/", "An escalator", None),
        ("https://www.pexels.com/video/train-platform-42/", "Train platform near the escalator step grooves exhibit", None),
        ("https://www.pexels.com/video/escalator-step-grooves-direction-sign-42/", "Escalator step grooves direction sign", None),
        ("https://www.pexels.com.evil.example/video/escalator-step-grooves-42/", "Escalator step grooves", None),
    ],
)
def test_opening_stock_requires_independent_multiword_subject_evidence(source_url, description, expected):
    source = {
        "provider": "pexels_video", "media_id": "42", "source_url": source_url,
        "subject_evidence": description, "keyword": "escalator step grooves",
    }
    assert media_library.opening_source_evidence(
        {"exact_queries": ["exact: escalator step grooves", "exact: escalator"]}, source,
    ) == expected


def test_curated_media_counts_as_exact_only_with_verified_provenance():
    source = {
        "provider": "curated_reserve", "media_id": "delicate-arch/first.jpg",
        "source_url": "https://www.nps.gov/arch/planyourvisit/delicate-arch.htm",
        "license": "Public domain", "exact_match": True, "verified_subject": True,
        "keyword": "Delicate Arch", "subject_evidence": "Delicate Arch",
    }
    assert media_library.exact_source_matches(source)
    assert not media_library.exact_source_matches({**source, "verified_subject": False})


@pytest.mark.parametrize(
    ("anchor", "filename", "license_name", "expected"),
    [
        ("Richat Structure", "Richat Structure aerial.jpg", "CC BY-SA 4.0", "wikimedia_exact"),
        ("Richat Structure", "Richat Structure aerial.jpg", "CC BY-NC 4.0", None),
        ("Patomskiy crater", "Meteor Crater, Arizona.jpg", "CC BY-SA 4.0", None),
        ("Patomskiy crater", "Village near Patomskiy crater.jpg", "CC BY-SA 4.0", None),
        ("crater", "Lunar crater.jpg", "CC BY-SA 4.0", None),
        ("Stonehenge", "Stonehenge aerial.jpg", "CC BY-SA 4.0", "wikimedia_exact"),
    ],
)
def test_commons_opening_evidence_needs_direct_subject_and_reusable_license(anchor, filename, license_name, expected):
    source = {
        "provider": "wikimedia_image", "media_id": f"File:{filename}",
        "source_url": f"https://commons.wikimedia.org/wiki/File:{filename.replace(' ', '_')}",
        "license": license_name,
    }
    assert media_library.opening_source_evidence({"exact_queries": [f"exact: {anchor}"]}, source) == expected


def test_wikimedia_download_sends_identifying_user_agent(tmp_path, monkeypatch):
    exact = MediaCandidate(
        provider="wikimedia_image", media_id="File:Blood Falls.jpg",
        source_url="https://commons.wikimedia.org/wiki/File:Blood_Falls.jpg",
        download_url="https://upload.wikimedia.org/blood-falls.jpg",
        width=1600, height=1200, media_type="image", keyword="Blood Falls Antarctica",
        license="Public domain", attribution="US Antarctic Program",
        description="Blood Falls Antarctica",
    )
    captured = {}

    class Response:
        headers = {"Content-Length": "5"}
        def raise_for_status(self):
            return None
        def iter_content(self, chunk_size):
            yield b"image"

    def fake_get(url, **kwargs):
        captured.update(kwargs)
        return Response()

    monkeypatch.setattr(media_library.requests, "get", fake_get)
    media_library._download_candidate(exact, tmp_path / "image.jpg")
    assert "ShortsFactory" in captured["headers"]["User-Agent"]


def test_wikimedia_download_retries_original_when_thumbnail_is_rate_limited(tmp_path, monkeypatch):
    exact = MediaCandidate(
        provider="wikimedia_image", media_id="File:Richat Structure.jpg",
        source_url="https://commons.wikimedia.org/wiki/File:Richat_Structure.jpg",
        download_url="https://upload.wikimedia.org/thumb/richat.jpg",
        width=1800, height=1200, media_type="image", keyword="Richat Structure Mauritania",
        license="Public domain", attribution="NASA",
        description="Richat Structure Mauritania",
        alternate_download_url="https://upload.wikimedia.org/original/richat.jpg",
    )
    requested = []

    class RateLimitedResponse:
        headers = {}

        def raise_for_status(self):
            response = media_library.requests.Response()
            response.status_code = 429
            raise media_library.requests.HTTPError(response=response)

    class OriginalResponse:
        headers = {"Content-Length": "5"}

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size):
            yield b"image"

    def fake_get(url, **kwargs):
        requested.append(url)
        return RateLimitedResponse() if "/thumb/" in url else OriginalResponse()

    monkeypatch.setattr(media_library.requests, "get", fake_get)
    output = tmp_path / "richat.jpg"

    assert media_library._download_candidate(exact, output) == 5
    assert output.read_bytes() == b"image"
    assert requested == [exact.download_url, exact.alternate_download_url]


def test_nasa_image_candidates_record_public_domain_provenance(monkeypatch):
    monkeypatch.setenv("NASA_MEDIA_ENABLED", "true")

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "collection": {
                    "items": [{
                        "data": [{
                            "nasa_id": "PIA00001",
                            "title": "Richat Structure from orbit",
                            "description": "Sahara Richat Structure earth observation",
                            "keywords": ["Richat", "Sahara", "Earth"],
                        }],
                        "links": [{
                            "href": "https://images-assets.nasa.gov/image/PIA00001/PIA00001~orig.jpg",
                            "rel": "preview",
                            "render": "image",
                        }],
                    }]
                }
            }

    monkeypatch.setattr(media_library.requests, "get", lambda *args, **kwargs: Response())

    candidates = media_library._nasa_image_candidates("Richat Structure")

    assert candidates[0].provider == "nasa_image"
    assert candidates[0].media_id == "PIA00001"
    assert candidates[0].source_url == "https://images.nasa.gov/details/PIA00001"
    assert candidates[0].license == "Public domain (NASA)"
    assert candidates[0].attribution == "NASA"
    assert "Richat" in candidates[0].description


def test_fetch_uses_nasa_image_before_generic_stock_photo(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "empty-data"))
    nasa = candidate(
        "PIA00001", 1600, 900,
        provider="nasa_image", media_type="image", keyword="Richat Structure",
    )
    nasa = media_library.MediaCandidate(
        **{**nasa.__dict__, "description": "Richat Structure Sahara"}
    )
    photo = candidate(
        44, 1080, 1920,
        provider="pexels_image", media_type="image", keyword="Richat Structure",
    )
    monkeypatch.setattr(media_library, "_wikimedia_image_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pexels_video_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pixabay_video_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_nasa_image_candidates", lambda keyword: [nasa])
    monkeypatch.setattr(media_library, "_pexels_photo_candidates", lambda keyword: [photo])
    monkeypatch.setattr(media_library, "_download_candidate", lambda item, output: output.write_bytes(b"image"))
    monkeypatch.setattr(media_library, "_is_usable_download", lambda path: True)

    path, meta = asyncio.run(
        media_library.fetch_story_media(["Richat Structure"], tmp_path / "shot", set())
    )

    assert path == tmp_path / "shot.jpg"
    assert meta["provider"] == "nasa_image"
    assert meta["media_id"] == "PIA00001"


def test_download_rejects_oversized_content_length_without_reading(tmp_path, monkeypatch):
    picked = candidate(31, 1080, 1920)
    output = tmp_path / "large.mp4"

    class Response:
        headers = {"Content-Length": "7"}
        content = b"ignored"
        iterated = False

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size):
            self.iterated = True
            yield b"ignored"

    response = Response()
    monkeypatch.setenv("MEDIA_MAX_VIDEO_BYTES", "6")
    monkeypatch.setattr(media_library.requests, "get", lambda *args, **kwargs: response)

    with pytest.raises(media_library.MediaTooLarge):
        media_library._download_candidate(picked, output)

    assert response.iterated is False
    assert not output.exists()
    assert not (tmp_path / "large.mp4.part").exists()


def test_download_stops_unknown_length_stream_at_limit(tmp_path, monkeypatch):
    picked = candidate(32, 1080, 1920)
    output = tmp_path / "stream.mp4"

    class Response:
        headers = {}
        content = b"12345678"

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size):
            yield b"1234"
            yield b"5678"

    monkeypatch.setenv("MEDIA_MAX_VIDEO_BYTES", "6")
    monkeypatch.setattr(media_library.requests, "get", lambda *args, **kwargs: Response())

    with pytest.raises(media_library.MediaTooLarge):
        media_library._download_candidate(picked, output)

    assert not output.exists()
    assert not (tmp_path / "stream.mp4.part").exists()
def test_stock_candidate_without_keyword_overlap_is_rejected():
    candidate = media_library.MediaCandidate(
        provider="pexels_video",
        media_id="1",
        source_url="https://www.pexels.com/video/sunset-glows-over-city-1/",
        download_url="https://example.com/1.mp4",
        width=1080,
        height=1920,
        media_type="video",
        keyword="tiger keelback snake defensive posture",
        description="sunset over a city",
    )

    assert media_library.stock_candidate_matches(
        "tiger keelback snake defensive posture", candidate
    ) is False


def test_stock_candidate_with_subject_overlap_is_kept():
    candidate = media_library.MediaCandidate(
        provider="pexels_video",
        media_id="2",
        source_url="https://www.pexels.com/video/snake-moving-over-planks-2/",
        download_url="https://example.com/2.mp4",
        width=1080,
        height=1920,
        media_type="video",
        keyword="tiger keelback snake defensive posture",
        description="close up snake moving",
    )

    assert media_library.stock_candidate_matches(
        "tiger keelback snake defensive posture", candidate
    ) is True


def test_stock_candidate_rejects_generic_result_missing_named_place():
    candidate = media_library.MediaCandidate(
        provider="pexels_video",
        media_id="3",
        source_url="https://www.pexels.com/video/underground-subway-tunnel-3/",
        download_url="https://example.com/3.mp4",
        width=1080,
        height=1920,
        media_type="video",
        keyword="Orvieto underground",
        description="underground subway train tunnel",
    )

    assert media_library.stock_candidate_matches(
        "Orvieto underground", candidate
    ) is False


def test_stock_candidate_keeps_result_containing_named_place():
    candidate = media_library.MediaCandidate(
        provider="pexels_video",
        media_id="4",
        source_url="https://www.pexels.com/video/orvieto-underground-caves-4/",
        download_url="https://example.com/4.mp4",
        width=1080,
        height=1920,
        media_type="video",
        keyword="Orvieto underground",
        description="ancient Orvieto underground caves",
    )

    assert media_library.stock_candidate_matches(
        "Orvieto underground", candidate
    ) is True


def test_fetch_prefers_matching_saved_ai_image_before_external_stock(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    subject_dir = data_dir / "media" / "ai_asset_bank" / "richat-structure"
    subject_dir.mkdir(parents=True)
    image = subject_dir / "ai-image-vertical.jpg"
    image.write_bytes(b"\xff\xd8" + b"x" * 2048)
    (subject_dir / "ai-image-vertical.json").write_text(
        json.dumps({
            "asset_type": "synthetic_supporting_image",
            "subject_key": "richat-structure",
            "title_ko": "리차트 구조",
            "exact_query": "Richat Structure",
            "category": "지형",
            "path": str(image),
            "model": "gemini-image",
            "reuse_scope": "concept",
            "disclosure": "AI-generated supporting visual; not factual evidence",
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setenv("DATA_DIR", str(data_dir))

    path, meta = asyncio.run(media_library.fetch_story_media(
        ["Richat Structure aerial view"], tmp_path / "shot", set()
    ))

    assert path == tmp_path / "shot.jpg"
    assert path.read_bytes().startswith(b"\xff\xd8")
    assert meta["provider"] == "ai_asset_bank_image"
    assert meta["media_id"] == "richat-structure"
    assert meta["ai_generated"] is True


def test_exact_search_does_not_use_unrelated_stock_when_commons_is_empty(tmp_path, monkeypatch):
    wrong = media_library.MediaCandidate(
        provider="pexels_video", media_id="456", source_url="https://www.pexels.com/video/waves-456/",
        download_url="https://example.com/waves.mp4", width=1080, height=1920,
        media_type="video", keyword="arch", description="waves at the ocean",
    )
    for name in ("_wikimedia_image_candidates", "_pixabay_video_candidates",
                 "_nasa_image_candidates", "_pexels_photo_candidates"):
        monkeypatch.setattr(media_library, name, lambda _: [])
    monkeypatch.setattr(media_library, "_pexels_video_candidates", lambda _: [wrong])
    monkeypatch.setattr(media_library, "_download_candidate", lambda *_: pytest.fail("unrelated video"))

    path, _ = asyncio.run(media_library.fetch_story_media(["exact: Delicate Arch"], tmp_path / "exact", set()))
    assert path is None


def test_fetch_does_not_reuse_saved_ai_image_in_same_video(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    subject_dir = data_dir / "media" / "ai_asset_bank" / "richat-structure"
    subject_dir.mkdir(parents=True)
    image = subject_dir / "ai-image-vertical.jpg"
    image.write_bytes(b"\xff\xd8" + b"x" * 2048)
    (subject_dir / "ai-image-vertical.json").write_text(
        json.dumps({
            "subject_key": "richat-structure",
            "title_ko": "리차트 구조",
            "exact_query": "Richat Structure",
            "path": str(image),
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setattr(media_library, "_pexels_video_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pixabay_video_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_nasa_image_candidates", lambda keyword: [])
    monkeypatch.setattr(media_library, "_pexels_photo_candidates", lambda keyword: [])
    used = {"ai_asset_bank_image:richat-structure"}

    path, meta = asyncio.run(media_library.fetch_story_media(
        ["Richat Structure"], tmp_path / "shot", used
    ))

    assert path is None
    assert meta["provider"] == "black_bg"
