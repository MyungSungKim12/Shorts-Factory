"""스토리형 Shorts용 무료 미디어 검색, 선별, 중복 방지."""
import json
import os
import html
import re
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests

from app.console import safe_print
from app.services.registered_media import approved_license, canonical_cc_url, find_registered, public_url


DEFAULT_MAX_VIDEO_BYTES = 80 * 1024 * 1024
DEFAULT_MAX_IMAGE_BYTES = 15 * 1024 * 1024
DOWNLOAD_CHUNK_BYTES = 1024 * 1024
_QUERY_NOISE_TOKENS = frozenset({
    "file", "image", "photo", "landscape", "the", "of", "in", "at",
    "aerial", "view", "closeup", "drone",
})
_GENERIC_EXACT_TOKENS = _QUERY_NOISE_TOKENS
_STOCK_NOISE_TOKENS = _QUERY_NOISE_TOKENS | frozenset({
    "pexels", "pixabay", "com", "www", "video", "photo", "image", "stock",
    "natural", "nature", "wild", "moving", "footage", "portrait", "over",
    "under", "with", "and", "from",
})
_PROPER_QUERY_NOISE = _STOCK_NOISE_TOKENS | frozenset({
    "ancient", "abandoned", "underground", "structure", "building", "city",
    "cave", "tunnel", "mine", "mountain", "river", "lake", "desert",
    "storm", "cloud", "lightning", "forest", "stone", "rock", "ruins",
})
_OPENING_CONNECTORS = _QUERY_NOISE_TOKENS | frozenset({
    "a", "an", "for", "on", "to", "by", "with", "and", "from",
    "video", "footage", "portrait", "photograph", "shot",
})
_GENERIC_SINGLE_OPENING_SUBJECTS = _PROPER_QUERY_NOISE | frozenset({
    "arch", "artifact", "bridge", "crater", "fossil", "glacier", "ice", "ocean",
    "park", "reservoir", "road", "sign", "volcano", "waterfall", "window",
})
_OPENING_CONTEXT = frozenset({
    "sign", "signs", "signage", "signboard", "signpost", "poster", "placard",
    "map", "diagram", "illustration", "animation", "rendering", "reconstruction",
    "replica", "miniature", "souvenir", "logo", "stamp", "exhibit", "mockup",
})
_INDIRECT_SUBJECT = re.compile(
    r"\b(?:near|nearby|outside|toward|towards|en route to|direction to|road to|"
    r"trail to|entrance to|model of|diagram of|ai generated)\b"
)
_RESERVE_HOSTS = frozenset({
    "commons.wikimedia.org", "nps.gov", "usgs.gov",
})
_WIKI_VIDEO_AGENT = "ShortsFactory/1.1 (https://github.com/MyungSungKim12/Shorts-Factory)"
_commons_video_retry_at = 0.0


class MediaTooLarge(requests.RequestException):
    """무료 미디어가 설정된 다운로드 상한을 초과했다."""


class OpeningSourceRejected(RuntimeError):
    """Automatic publication cannot proceed without evidence for its real opening."""

    code = "visual_opening_evidence"

    def __init__(self, detail: str = "검증된 실제 오프닝 소스 없음"):
        super().__init__(f"{self.code}: {detail}")


@dataclass(frozen=True)
class MediaCandidate:
    provider: str
    media_id: str
    source_url: str
    download_url: str
    width: int
    height: int
    media_type: str
    keyword: str
    license: str = ""
    attribution: str = ""
    description: str = ""
    alternate_download_url: str = ""
    license_url: str = ""

    @property
    def unique_id(self) -> str:
        return f"{self.provider}:{self.media_id}"


def _distinctive_tokens(value: str) -> set[str]:
    """Return normalized title tokens that can identify a real subject."""
    return {
        token
        for token in re.findall(r"[^\W_]+", (value or "").lower())
        if token not in _GENERIC_EXACT_TOKENS
    }


def _canonical_anchor_tokens(value: str) -> set[str]:
    """Extract every canonical subject term while dropping search-only modifiers."""
    return {
        token
        for token in re.findall(r"[^\W_]+", (value or "").lower())
        if token not in _GENERIC_EXACT_TOKENS
    }


def exact_candidate_matches(query: str, candidate: MediaCandidate) -> bool:
    """Require a Wikimedia title to share the query's canonical subject anchor."""
    normalized_query = (query or "").removeprefix("exact:").strip()
    anchors = _canonical_anchor_tokens(normalized_query)
    evidence = _distinctive_tokens(f"{candidate.media_id} {candidate.description}")
    return bool(anchors) and anchors.issubset(evidence)


def exact_source_matches(source: dict) -> bool:
    """Revalidate persisted producer metadata instead of trusting exact_match."""
    if not source.get("exact_match"):
        return False
    query = source.get("keyword")
    if source.get("provider") == "curated_reserve":
        return opening_source_evidence({"exact_queries": [query]}, source) == "curated_reserve"
    if source.get("provider") not in {"wikimedia_image", "wikimedia_video"}:
        return False
    media_id = source.get("media_id")
    if not isinstance(query, str) or not isinstance(media_id, str):
        return False
    candidate = MediaCandidate(
        provider="wikimedia_image",
        media_id=media_id,
        source_url="",
        download_url="",
        width=0,
        height=0,
        media_type="image",
        keyword=query,
        description=str(source.get("subject_evidence") or ""),
    )
    return exact_candidate_matches(query, candidate)


def stock_candidate_matches(query: str, candidate: MediaCandidate) -> bool:
    """Reject stock metadata with no meaningful query-token overlap."""
    if not candidate.description.strip():
        # Compatibility for injected/legacy candidates. Live collectors always
        # populate provider metadata before this filter is reached.
        return True
    query_tokens = {
        token
        for token in re.findall(r"[^\W_]+", (query or "").lower())
        if token not in _STOCK_NOISE_TOKENS and not token.isdigit()
    }
    evidence_tokens = {
        token
        for token in re.findall(
            r"[^\W_]+",
            f"{candidate.source_url} {candidate.description}".lower(),
        )
        if token not in _STOCK_NOISE_TOKENS and not token.isdigit()
    }
    named_tokens = {
        token.lower()
        for token in re.findall(r"\b[A-Z][A-Za-z0-9'-]{2,}\b", query or "")
        if token.lower() not in _PROPER_QUERY_NOISE
    }
    if named_tokens and not named_tokens.issubset(evidence_tokens):
        return False
    return bool(query_tokens & evidence_tokens)


def _opening_words(value: str) -> list[str]:
    text = re.sub(r"\bclose[ _-]+up\b", "closeup", value.casefold())
    return re.findall(r"[^\W_]+", text)


def _shows_different_subject(anchor: list[str], words: list[str]) -> bool:
    return bool(
        (_OPENING_CONTEXT & set(words)) - set(anchor)
        or _INDIRECT_SUBJECT.search(" ".join(words))
    )


def _shows_opening_subject(anchor: list[str], evidence: str) -> bool:
    words = _opening_words(evidence)
    if _shows_different_subject(anchor, words):
        return False
    significant = [word for word in words if word not in _OPENING_CONNECTORS]
    return any(
        significant[index:index + len(anchor)] == anchor
        for index in range(len(significant) - len(anchor) + 1)
    )


def _commons_license_allows_reuse(value: str) -> bool:
    normalized = " ".join(_opening_words(value))
    return bool(re.fullmatch(
        r"public domain|cc0(?: \d+(?: \d+)*)?|cc by(?: sa)?(?: \d+(?: \d+)*)?",
        normalized,
    ))


def _canonical_opening_subject(identity: dict) -> str:
    queries = identity.get("exact_queries") or []
    # Later search variants may drop the subject; only the canonical query proves it.
    canonical = next(
        (value.strip() for value in queries if isinstance(value, str) and value.strip()), "",
    )
    return canonical[len("exact:"):].strip() if canonical.lower().startswith("exact:") else canonical


def opening_source_evidence(identity: dict, source: dict) -> str | None:
    """Prove the displayed source depicts the topic, not merely the search query."""
    anchor = [
        word for word in _opening_words(_canonical_opening_subject(identity))
        if word not in _OPENING_CONNECTORS
    ]
    if not anchor or not isinstance(source, dict):
        return None
    if len(anchor) == 1 and anchor[0] in _GENERIC_SINGLE_OPENING_SUBJECTS:
        return None
    media_id = str(source.get("media_id") or "").strip()
    if not media_id:
        return None
    try:
        url = urlsplit(str(source.get("source_url") or ""))
        if url.scheme != "https" or url.username or url.password or url.port not in {None, 443}:
            return None
        host = url.hostname or ""
    except ValueError:
        return None
    path = unquote(url.path)
    provider = source.get("provider")
    description = str(source.get("subject_evidence") or "")
    license_name = str(source.get("license") or "").strip()

    if provider == "registered_media":
        return "registered_exact" if (
            source.get("opening_verified") is True and public_url(source.get("source_url", ""))
            and approved_license(license_name, source.get("license_url", ""))
            and any(
                isinstance(value, str)
                and [w for w in _opening_words(value) if w not in _OPENING_CONNECTORS] == anchor
                for value in source.get("verified_subjects", [])
            )
        ) else None

    if provider == "curated_reserve":
        if (
            source.get("verified_subject") is True
            and license_name
            and path not in {"", "/"}
            and any(host == allowed or host.endswith(f".{allowed}") for allowed in _RESERVE_HOSTS)
            and _shows_opening_subject(anchor, description)
        ):
            return "curated_reserve"
        return None

    # A filename/URL can name the right place while the provider describes a
    # sign or illustration. Description alone is not affirmative provenance.
    if description and _shows_different_subject(anchor, _opening_words(description)):
        return None

    if provider in {"wikimedia_image", "wikimedia_video"}:
        if host != "commons.wikimedia.org" or not path.startswith("/wiki/File:"):
            return None
        filename = path.removeprefix("/wiki/").replace("_", " ")
        if filename.casefold() != media_id.replace("_", " ").casefold():
            return None
        title = filename.removeprefix("File:").rsplit(".", 1)[0]
        if _commons_license_allows_reuse(license_name) and _shows_opening_subject(anchor, title):
            return "wikimedia_exact"
        return None

    # With stock, a single generic word (e.g. 'crater') cannot prove the class
    # of object, much less a location. Use the provider's asset-specific caption.
    if len(set(anchor)) < 2:
        return None
    if provider in {"pexels_video", "pexels_image"} and host in {"pexels.com", "www.pexels.com"}:
        section = "video" if provider == "pexels_video" else "photo"
    elif provider == "pixabay_video" and host in {"pixabay.com", "www.pixabay.com"}:
        section = "videos"
    else:
        return None
    match = re.fullmatch(rf"/(?:[a-z]{{2}}(?:-[a-z]{{2}})?/)?{section}/([^/]+)-{re.escape(media_id)}/?", path)
    if match and _shows_opening_subject(anchor, match[1]):
        return "stock_subject"
    return None


def _candidate_opening_evidence(identity: dict, candidate: MediaCandidate) -> str | None:
    return opening_source_evidence(identity, {
        "provider": candidate.provider,
        "media_id": candidate.media_id,
        "source_url": candidate.source_url,
        "subject_evidence": candidate.description,
        "license": candidate.license,
    })


def _resolution_quality(width: int, height: int) -> tuple:
    adequate = width >= 720 and height >= 1280
    within_output = width <= 1080 and height <= 1920
    pixels = width * height
    if adequate and within_output:
        return 3, pixels
    if adequate:
        excess = max(width - 1080, 0) * max(height - 1920, 0)
        return 2, -excess, -pixels
    return 1, pixels


def _quality(candidate: MediaCandidate) -> tuple:
    portrait = candidate.height > candidate.width
    video = candidate.media_type == "video"
    return portrait, _resolution_quality(candidate.width, candidate.height), video


def choose_candidate(
    candidates: list[MediaCandidate],
    used_ids: set[str],
) -> MediaCandidate | None:
    """이미 사용한 소스를 제외하고 세로·고해상도·비디오 순으로 선택한다."""
    ranked = choose_candidates(candidates, used_ids)
    return ranked[0] if ranked else None


def choose_candidates(
    candidates: list[MediaCandidate],
    used_ids: set[str],
) -> list[MediaCandidate]:
    available = [item for item in candidates if item.unique_id not in used_ids]
    return sorted(available, key=_quality, reverse=True)


def _best_variant(variants: list[dict], url_key: str) -> dict | None:
    usable = [item for item in variants if item.get(url_key)]
    if not usable:
        return None
    return max(
        usable,
        key=lambda item: (
            int(item.get("height", 0)) > int(item.get("width", 0)),
            _resolution_quality(
                int(item.get("width", 0)), int(item.get("height", 0))
            ),
        ),
    )


def _pexels_video_candidates(keyword: str, *, portrait: bool = True) -> list[MediaCandidate]:
    api_key = os.getenv("PEXELS_API_KEY", "").strip()
    if not api_key:
        return []
    try:
        params = {"query": keyword, "per_page": 8}
        if portrait:
            params["orientation"] = "portrait"
        response = requests.get(
            "https://api.pexels.com/v1/videos/search",
            headers={"Authorization": api_key},
            params=params,
            timeout=15,
        )
        response.raise_for_status()
        candidates = []
        for video in response.json().get("videos", []):
            variant = _best_variant(video.get("video_files", []), "link")
            if not variant:
                continue
            candidates.append(MediaCandidate(
                provider="pexels_video",
                media_id=str(video.get("id", "")),
                source_url=video.get("url", ""),
                download_url=variant["link"],
                width=int(variant.get("width", video.get("width", 0))),
                height=int(variant.get("height", video.get("height", 0))),
                media_type="video",
                keyword=keyword,
                license="Pexels License",
                license_url="https://www.pexels.com/license/",
                attribution=str((video.get("user") or {}).get("name") or "Pexels"),
                description=str(video.get("url") or ""),
            ))
        return candidates
    except (requests.RequestException, ValueError, TypeError) as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        safe_print(f"  · Pexels 영상 검색 오류: {status or type(exc).__name__}")
        return []


def _pexels_wide_video_candidates(keyword: str) -> list[MediaCandidate]:
    return [candidate for candidate in _pexels_video_candidates(keyword, portrait=False)
            if candidate.width >= candidate.height]


def _pixabay_video_candidates(keyword: str) -> list[MediaCandidate]:
    api_key = os.getenv("PIXABAY_API_KEY", "").strip()
    if not api_key:
        return []
    try:
        response = requests.get(
            "https://pixabay.com/api/videos/",
            params={"key": api_key, "q": keyword, "per_page": 8},
            timeout=15,
        )
        response.raise_for_status()
        candidates = []
        for hit in response.json().get("hits", []):
            variants = list((hit.get("videos") or {}).values())
            variant = _best_variant(variants, "url")
            if not variant:
                continue
            candidates.append(MediaCandidate(
                provider="pixabay_video",
                media_id=str(hit.get("id", "")),
                source_url=hit.get("pageURL", ""),
                download_url=variant["url"],
                width=int(variant.get("width", 0)),
                height=int(variant.get("height", 0)),
                media_type="video",
                keyword=keyword,
                description=str(hit.get("tags") or ""),
            ))
        return candidates
    except (requests.RequestException, ValueError, TypeError):
        return []


def _pexels_photo_candidates(keyword: str) -> list[MediaCandidate]:
    api_key = os.getenv("PEXELS_API_KEY", "").strip()
    if not api_key:
        return []
    try:
        response = requests.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": api_key},
            params={"query": keyword, "per_page": 8, "orientation": "portrait"},
            timeout=15,
        )
        response.raise_for_status()
        candidates = []
        for photo in response.json().get("photos", []):
            source = photo.get("src") or {}
            download_url = source.get("large2x") or source.get("portrait") or source.get("original")
            if not download_url:
                continue
            candidates.append(MediaCandidate(
                provider="pexels_image",
                media_id=str(photo.get("id", "")),
                source_url=photo.get("url", ""),
                download_url=download_url,
                width=int(photo.get("width", 0)),
                height=int(photo.get("height", 0)),
                media_type="image",
                keyword=keyword,
                description=str(photo.get("alt") or photo.get("url") or ""),
            ))
        return candidates
    except (requests.RequestException, ValueError, TypeError):
        return []


def _plain_text(value: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", value or "")).strip()


def _enabled(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _wikimedia_image_candidates(keyword: str) -> list[MediaCandidate]:
    """허용 라이선스가 명시된 Wikimedia Commons 비트맵을 검색한다."""
    try:
        response = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": f"{keyword} filetype:bitmap",
                "gsrnamespace": 6,
                "gsrlimit": 12,
                "prop": "imageinfo|info",
                "inprop": "url",
                "iiprop": "url|size|extmetadata",
                "iiurlwidth": 1800,
                "format": "json",
                "origin": "*",
            },
            headers={"User-Agent": "ShortsFactory/1.0 (local sample generator)"},
            timeout=20,
        )
        response.raise_for_status()
        candidates = []
        pages = (response.json().get("query") or {}).get("pages", {})
        for page in pages.values():
            image_info = (page.get("imageinfo") or [{}])[0]
            metadata = image_info.get("extmetadata") or {}
            license_name = _plain_text((metadata.get("LicenseShortName") or {}).get("value", ""))
            normalized = license_name.lower().replace("-", " ")
            if not any(token in normalized for token in ("public domain", "cc0", "cc by")):
                continue
            download_url = image_info.get("thumburl") or image_info.get("url")
            if not download_url:
                continue
            candidates.append(MediaCandidate(
                provider="wikimedia_image",
                media_id=str(page.get("title") or page.get("pageid") or ""),
                source_url=page.get("canonicalurl") or page.get("fullurl") or "",
                download_url=download_url,
                width=int(image_info.get("thumbwidth") or image_info.get("width") or 0),
                height=int(image_info.get("thumbheight") or image_info.get("height") or 0),
                media_type="image",
                keyword=keyword,
                license=license_name,
                attribution=_plain_text(
                    (metadata.get("Artist") or metadata.get("Credit") or {}).get("value", "")
                ),
                description=" ".join(filter(None, (
                    _plain_text((metadata.get("ObjectName") or {}).get("value", "")),
                    _plain_text((metadata.get("ImageDescription") or {}).get("value", "")),
                ))),
                alternate_download_url=(
                    image_info.get("url", "")
                    if image_info.get("url") != download_url else ""
                ),
            ))
        return candidates
    except (requests.RequestException, ValueError, TypeError):
        return []


def _pause_commons_video(response) -> None:
    global _commons_video_retry_at
    raw = response.headers.get("Retry-After", "") if response is not None else ""
    try:
        delay = int(raw)
    except ValueError:
        try:
            delay = (parsedate_to_datetime(raw) - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError):
            delay = 60
    _commons_video_retry_at = max(_commons_video_retry_at, time.monotonic() + max(60, delay))


def _commons_download_url(value: str, suffix: str) -> str:
    raw = urlsplit(value)
    clean = raw._replace(query="", fragment="").geturl()
    if (public_url(clean) and raw.hostname == "upload.wikimedia.org"
            and raw.path.startswith("/wikipedia/commons/") and raw.path.lower().endswith(suffix)):
        return clean
    return ""


def _wikimedia_video_candidates(keyword: str) -> list[MediaCandidate]:
    """Prefer a size-appropriate Commons derivative with verified license metadata."""
    if time.monotonic() < _commons_video_retry_at:
        return []
    try:
        response = requests.get(
            "https://commons.wikimedia.org/w/api.php", params={
                "action": "query", "generator": "search",
                "gsrsearch": f"{keyword} filetype:video", "gsrnamespace": 6,
                "gsrlimit": 10, "prop": "videoinfo|info", "inprop": "url",
                "viprop": "url|size|mime|extmetadata|derivatives", "format": "json",
            }, headers={"User-Agent": _WIKI_VIDEO_AGENT},
            timeout=12,
        )
        response.raise_for_status()
        pages = (response.json().get("query") or {}).get("pages", {})
    except (requests.RequestException, ValueError, TypeError) as exc:
        upstream = getattr(exc, "response", None)
        status = getattr(upstream, "status_code", None)
        if status == 429:
            _pause_commons_video(upstream)
        safe_print(f"  · Commons 영상 검색 오류: {status or type(exc).__name__}")
        return []
    candidates = []
    extensions = {"video/webm": ".webm", "video/ogg": ".ogv", "application/ogg": ".ogv"}
    for page in pages.values():
        try:
            info = page["videoinfo"][0]
            metadata = info.get("extmetadata") or {}
            def field(name):
                return _plain_text((metadata.get(name) or {}).get("value", ""))
            title = page.get("title", "")
            source = page.get("canonicalurl") or page.get("fullurl") or ""
            suffix = extensions.get(info.get("mime"))
            download = _commons_download_url(info.get("url") or "", suffix) if suffix else ""
            license_name = field("LicenseShortName")
            license_url = canonical_cc_url(field("LicenseUrl"))
            author = field("Artist") or field("Credit")
            width, height = int(info["width"]), int(info["height"])
            derivative = []
            for row in info.get("derivatives") or []:
                w, h = int(row.get("width") or 0), int(row.get("height") or 0)
                src = _commons_download_url(row.get("src") or "", ".webm")
                if row.get("transcodekey") and src and min(w, h) >= 360 and max(w, h) <= 1280:
                    derivative.append((w * h, w, h, src))
            if derivative:
                _, width, height, download = max(derivative)
            elif int(info.get("size") or 0) > media_limit("video"):
                continue
            if not (download and public_url(source) and urlsplit(source).hostname == "commons.wikimedia.org"
                    and unquote(urlsplit(source).path).removeprefix("/wiki/").replace("_", " ").casefold()
                    == title.replace("_", " ").casefold()
                    and author and approved_license(license_name, license_url)
                    and min(width, height) >= 300):
                continue
            candidates.append(MediaCandidate(
                "wikimedia_video", title, source, download, width, height, "video", keyword,
                license=license_name, license_url=license_url, attribution=author,
                description=f"{title} {field('ImageDescription')}".strip(),
            ))
        except (AttributeError, IndexError, KeyError, ValueError, TypeError):
            continue
    return candidates


def _nasa_image_candidates(keyword: str) -> list[MediaCandidate]:
    """NASA Images에서 공개 지구관측·탐사 이미지를 키 없이 검색한다."""
    if not _enabled(os.getenv("NASA_MEDIA_ENABLED", "false")):
        return []
    try:
        response = requests.get(
            "https://images-api.nasa.gov/search",
            params={"q": keyword, "media_type": "image", "page_size": 10},
            headers={"User-Agent": "ShortsFactory/1.0 (local sample generator)"},
            timeout=20,
        )
        response.raise_for_status()
        candidates = []
        for item in (response.json().get("collection") or {}).get("items", []):
            data = (item.get("data") or [{}])[0]
            links = item.get("links") or []
            image_link = next(
                (
                    link
                    for link in links
                    if link.get("href") and link.get("render") == "image"
                ),
                None,
            )
            if not image_link:
                continue
            nasa_id = str(data.get("nasa_id") or "").strip()
            if not nasa_id:
                continue
            title = _plain_text(str(data.get("title") or ""))
            description = _plain_text(str(data.get("description") or ""))
            keywords = data.get("keywords") or []
            keyword_text = " ".join(str(value) for value in keywords)
            candidates.append(MediaCandidate(
                provider="nasa_image",
                media_id=nasa_id,
                source_url=f"https://images.nasa.gov/details/{nasa_id}",
                download_url=str(image_link["href"]),
                width=1600,
                height=900,
                media_type="image",
                keyword=keyword,
                license="Public domain (NASA)",
                attribution="NASA",
                description=" ".join(
                    value for value in (title, description, keyword_text) if value
                ),
            ))
        return candidates
    except (requests.RequestException, ValueError, TypeError, AttributeError):
        return []


def _positive_env_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
        return value if value > 0 else default
    except ValueError:
        return default


def media_limit(media_type: str) -> int:
    if media_type == "video":
        return _positive_env_int("MEDIA_MAX_VIDEO_BYTES", DEFAULT_MAX_VIDEO_BYTES)
    return _positive_env_int("MEDIA_MAX_IMAGE_BYTES", DEFAULT_MAX_IMAGE_BYTES)


def _download_candidate(candidate: MediaCandidate, output: Path) -> int:
    headers = (
        {"User-Agent": (_WIKI_VIDEO_AGENT if candidate.provider == "wikimedia_video"
                        else "ShortsFactory/1.0 (local sample generator)")}
        if candidate.provider in {"wikimedia_image", "wikimedia_video", "nasa_image"} else None
    )
    connect_timeout = _positive_env_int("MEDIA_CONNECT_TIMEOUT_SEC", 10)
    read_timeout = _positive_env_int("MEDIA_READ_TIMEOUT_SEC", 30)
    download_urls = [candidate.download_url]
    if candidate.alternate_download_url and candidate.alternate_download_url != candidate.download_url:
        download_urls.append(candidate.alternate_download_url)
    response = None
    for index, download_url in enumerate(download_urls):
        response = requests.get(
            download_url,
            headers=headers,
            stream=True,
            timeout=(connect_timeout, read_timeout),
        )
        try:
            response.raise_for_status()
            break
        except requests.HTTPError as exc:
            status_code = getattr(exc.response, "status_code", None)
            has_alternate = index + 1 < len(download_urls)
            if status_code == 429 and has_alternate:
                continue
            raise
    assert response is not None
    limit = media_limit(candidate.media_type)
    try:
        declared = int(response.headers.get("Content-Length", "0"))
    except (TypeError, ValueError):
        declared = 0
    if declared > limit:
        raise MediaTooLarge(f"미디어 크기 상한 초과: {declared}>{limit}")

    output.parent.mkdir(parents=True, exist_ok=True)
    partial = Path(f"{output}.part")
    written = 0
    try:
        with partial.open("wb") as stream:
            for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_BYTES):
                if not chunk:
                    continue
                written += len(chunk)
                if written > limit:
                    raise MediaTooLarge(f"미디어 크기 상한 초과: {written}>{limit}")
                stream.write(chunk)
        partial.replace(output)
        return written
    except Exception:
        partial.unlink(missing_ok=True)
        output.unlink(missing_ok=True)
        raise


def _is_usable_download(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size <= 1024:
            return False
        with path.open("rb") as media:
            header = media.read(12)
    except OSError:
        return False
    if path.suffix.lower() == ".mp4":
        return len(header) >= 8 and header[4:8] == b"ftyp"
    if path.suffix.lower() == ".webm":
        return header.startswith(b"\x1a\x45\xdf\xa3")
    if path.suffix.lower() == ".ogv":
        return header.startswith(b"OggS")
    if path.suffix.lower() in {".jpg", ".jpeg"}:
        return header.startswith(b"\xff\xd8")
    return True


def _matching_saved_ai_image(
    keyword: str,
    used_ids: set[str],
) -> tuple[Path, dict] | None:
    """Find one locally generated supporting image for the same named subject."""
    root = Path(os.getenv("DATA_DIR", "./data")) / "media" / "ai_asset_bank"
    if not root.is_dir():
        return None
    query_tokens = _distinctive_tokens(keyword)
    if not query_tokens:
        return None
    resolved_root = root.resolve()
    for metadata_file in sorted(root.glob("*/ai-image-vertical.json")):
        try:
            metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        subject_key = str(metadata.get("subject_key") or metadata_file.parent.name).strip()
        unique_id = f"ai_asset_bank_image:{subject_key}"
        if not subject_key or unique_id in used_ids:
            continue
        anchors = []
        for value in (
            metadata.get("title_ko"),
            metadata.get("exact_query"),
            subject_key.replace("-", " "),
        ):
            tokens = _distinctive_tokens(str(value or ""))
            if tokens:
                anchors.append(tokens)
        if not any(anchor.issubset(query_tokens) for anchor in anchors):
            continue
        source = Path(str(metadata.get("path") or ""))
        if not source.is_absolute():
            source = metadata_file.parent / source.name
        try:
            source = source.resolve()
            source.relative_to(resolved_root)
        except (OSError, ValueError):
            continue
        if not _is_usable_download(source):
            continue
        return source, {
            "provider": "ai_asset_bank_image",
            "media_id": subject_key,
            "source_url": "",
            "keyword": keyword,
            "width": 1080,
            "height": 1920,
            "license": "AI-generated",
            "ai_generated": True,
            "model": str(metadata.get("model") or ""),
            "synthetic_disclosure": str(
                metadata.get("disclosure")
                or "AI-generated supporting visual; not factual evidence"
            ),
        }
    return None


async def fetch_story_media(
    keywords: list[str],
    output_stem: Path,
    used_ids: set[str],
    *,
    opening_identity: dict | None = None,
    data_dir: Path | None = None,
) -> tuple[Path | None, dict]:
    """검색어 순서를 지키며 무료 소스를 내려받고 출처 메타데이터를 반환한다."""
    clean_keywords = list(dict.fromkeys(value.strip() for value in keywords if value.strip()))
    rejected_candidates = 0
    for keyword_index, raw_keyword in enumerate(clean_keywords):
        exact = raw_keyword.lower().startswith("exact:")
        keyword = raw_keyword.split(":", 1)[1].strip() if exact else raw_keyword
        registered = find_registered(
            Path(data_dir) if data_dir is not None else Path(os.getenv("DATA_DIR", "./data")), keyword, used_ids,
            exact_subject=_canonical_opening_subject(opening_identity) if opening_identity is not None else "",
        )
        if registered is not None:
            path, asset = registered
            record = {
                "provider": "registered_media", "media_id": asset["asset_id"], "source_url": asset["source_url"],
                "keyword": keyword, "width": asset["width"], "height": asset["height"], "kind": asset["kind"],
                "asset_title": asset["title"], "attribution": asset["credit"], "license": asset["license"],
                "license_url": asset["license_url"], "opening_verified": asset["opening"],
                "verified_subjects": asset["subjects"], "fallback": keyword_index > 0,
            }
            if opening_identity is None or opening_source_evidence(opening_identity, record):
                used_ids.add(f"registered_media:{asset['asset_id']}")
                return path, record
        if not exact and opening_identity is None:
            saved = _matching_saved_ai_image(keyword, used_ids)
            if saved is not None:
                source, metadata = saved
                output = Path(f"{output_stem}.jpg")
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, output)
                unique_id = f"ai_asset_bank_image:{metadata['media_id']}"
                used_ids.add(unique_id)
                metadata.update(
                    fallback=keyword_index > 0,
                    download_bytes=output.stat().st_size,
                    rejected_candidates=rejected_candidates,
                )
                return output, metadata
        commons_video = (
            (_wikimedia_video_candidates,) if _enabled(os.getenv("SHORTS_COMMONS_VIDEO_ENABLED", "true")) else ()
        )
        stock_video = (_pexels_video_candidates, _pixabay_video_candidates)
        primary = (
            commons_video + (_wikimedia_image_candidates,) + stock_video
            if exact else stock_video + commons_video
        )
        providers = primary + (
            (_pexels_wide_video_candidates,) if _enabled(os.getenv("SHORTS_PEXELS_WIDE_ENABLED", "true")) else ()
        ) + (
            _nasa_image_candidates,
            _pexels_photo_candidates,
        )
        for collect in providers:
            for candidate in choose_candidates(collect(keyword), used_ids):
                opening_evidence = None
                if opening_identity is not None:
                    opening_evidence = _candidate_opening_evidence(opening_identity, candidate)
                    if opening_evidence is None:
                        rejected_candidates += 1
                        continue
                elif (
                    exact
                    and candidate.provider in {"wikimedia_image", "wikimedia_video"}
                    and not exact_candidate_matches(keyword, candidate)
                ):
                    rejected_candidates += 1
                    continue
                elif (
                    (collect is _pexels_wide_video_candidates or candidate.provider == "wikimedia_video")
                    and not exact_candidate_matches(keyword, candidate)
                ):
                    rejected_candidates += 1
                    continue
                elif (
                    candidate.provider != "wikimedia_image"
                    and not stock_candidate_matches(keyword, candidate)
                ):
                    rejected_candidates += 1
                    continue
                suffix = (
                    Path(urlsplit(candidate.download_url).path).suffix.lower()
                    if candidate.provider == "wikimedia_video" else
                    ".mp4" if candidate.media_type == "video" else ".jpg"
                )
                output = Path(f"{output_stem}{suffix}")
                try:
                    downloaded = _download_candidate(candidate, output)
                except MediaTooLarge:
                    rejected_candidates += 1
                    continue
                except requests.HTTPError as exc:
                    if candidate.provider == "wikimedia_video" and getattr(exc.response, "status_code", None) == 429:
                        _pause_commons_video(exc.response)
                        safe_print("  · Commons 영상 다운로드 제한 — 다른 무료 출처로 전환")
                        break
                    continue
                except (requests.RequestException, OSError):
                    continue
                if not _is_usable_download(output):
                    output.unlink(missing_ok=True)
                    continue
                used_ids.add(candidate.unique_id)
                metadata = {
                    "provider": candidate.provider,
                    "media_id": candidate.media_id,
                    "source_url": candidate.source_url,
                    "keyword": keyword,
                    "fallback": keyword_index > 0,
                    "width": candidate.width,
                    "height": candidate.height,
                    "download_bytes": (
                        downloaded if isinstance(downloaded, int) else output.stat().st_size
                    ),
                    "rejected_candidates": rejected_candidates,
                }
                if candidate.license:
                    metadata["license"] = candidate.license
                if candidate.license_url:
                    metadata["license_url"] = candidate.license_url
                if candidate.attribution:
                    metadata["attribution"] = candidate.attribution
                if candidate.description:
                    metadata["subject_evidence"] = candidate.description
                if exact and candidate.provider in {"wikimedia_image", "wikimedia_video"}:
                    metadata["exact_match"] = opening_identity is None or exact_candidate_matches(
                        keyword, candidate,
                    )
                if opening_evidence:
                    metadata["opening_evidence"] = opening_evidence
                return output, metadata

    return None, {
        "provider": "black_bg",
        "media_id": "",
        "source_url": "",
        "keyword": clean_keywords[0] if clean_keywords else "",
        "fallback": True,
        "width": 1080,
        "height": 1920,
        "download_bytes": 0,
        "rejected_candidates": rejected_candidates,
    }


def fetch_required_exact_media(
    identity: dict,
    destination: Path,
    used_ids: set[str],
    *,
    verify_opening: bool = False,
) -> tuple[Path, dict]:
    """Download one licensed Wikimedia asset that matches the subject anchor."""
    raw_queries = identity.get("exact_queries") or []
    queries = list(dict.fromkeys(
        value.removeprefix("exact:").strip()
        for value in raw_queries
        if isinstance(value, str) and value.removeprefix("exact:").strip()
    ))
    output = destination if destination.suffix else destination.with_suffix(".jpg")
    rejected_candidates = 0
    for query_index, query in enumerate(queries):
        for candidate in choose_candidates(_wikimedia_image_candidates(query), used_ids):
            opening_evidence = _candidate_opening_evidence(identity, candidate) if verify_opening else None
            matches = (
                opening_evidence == "wikimedia_exact" if verify_opening
                else exact_candidate_matches(query, candidate)
            )
            if not candidate.license.strip() or not matches:
                rejected_candidates += 1
                continue
            try:
                downloaded = _download_candidate(candidate, output)
            except MediaTooLarge:
                rejected_candidates += 1
                continue
            except (requests.RequestException, OSError):
                continue
            if not _is_usable_download(output):
                output.unlink(missing_ok=True)
                continue
            used_ids.add(candidate.unique_id)
            metadata = {
                "provider": candidate.provider,
                "media_id": candidate.media_id,
                "source_url": candidate.source_url,
                "keyword": query,
                "fallback": query_index > 0,
                "width": candidate.width,
                "height": candidate.height,
                "download_bytes": (
                    downloaded if isinstance(downloaded, int) else output.stat().st_size
                ),
                "rejected_candidates": rejected_candidates,
                "license": candidate.license,
                "exact_match": True,
            }
            if candidate.attribution:
                metadata["attribution"] = candidate.attribution
            if candidate.description:
                metadata["subject_evidence"] = candidate.description
            if opening_evidence:
                metadata["opening_evidence"] = opening_evidence
                metadata["search_keyword"] = query
                metadata["keyword"] = _canonical_opening_subject(identity)
            return output, metadata

    raise RuntimeError("required exact Wikimedia media is unavailable")
