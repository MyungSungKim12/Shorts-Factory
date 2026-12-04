"""Operator-verified source files, separate from generated assets."""
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from PIL import Image


_IMAGES = {".jpg", ".jpeg", ".png", ".webp"}
_VIDEOS = {".mp4", ".webm", ".ogv"}
_ID = re.compile(r"[a-f0-9]{64}")


def public_url(value: str) -> bool:
    try:
        u = urlsplit(value)
        if not (u.scheme == "https" and u.hostname and u.path not in {"", "/"}
                and u.port in (443, None) and not u.username and not u.password and not u.fragment
                and not any(ch.isspace() or ch in "<>" for ch in value)):
            return False
        if not u.query:
            return True
        if u.hostname != "www.kogl.or.kr" or u.path not in {
            "/recommend/recommendDivView.do", "/recommend/recommendView.do",
        }:
            return False
        fields = parse_qsl(u.query, strict_parsing=True, max_num_fields=4)
        ids = {"recommendIdx", "dataIdx", "idx"}
        return (
            len({k for k, _ in fields}) == len(fields)
            and any(key in ids for key, _ in fields)
            and all(
                (key == "division" and bool(re.fullmatch(r"[a-z]{1,16}", item)))
                or (key in ids and bool(re.fullmatch(r"[0-9]{1,16}", item)))
                for key, item in fields
            )
        )
    except (TypeError, ValueError):
        return False


def approved_license(license_name: str, license_url: str) -> bool:
    normalized = " ".join(re.findall(r"[a-z0-9.]+", license_name.casefold()))
    if normalized == "public domain":
        return not license_url or license_url.startswith("https://creativecommons.org/publicdomain/mark/")
    if normalized in {"kogl 0", "kogl 1"}:
        return public_url(license_url) and urlsplit(license_url).hostname == "www.kogl.or.kr"
    if normalized in {"cc0", "cc0 1.0"}:
        return license_url.rstrip("/") == "https://creativecommons.org/publicdomain/zero/1.0"
    match = re.fullmatch(r"cc by ([1-4]\.0|2\.5)", normalized)
    return bool(match and license_url.rstrip("/") == f"https://creativecommons.org/licenses/by/{match[1]}")


def canonical_cc_url(value: str) -> str:
    url = urlsplit("https:" + value if value.startswith("//") else value)
    if url.netloc != "creativecommons.org" or url.scheme not in {"http", "https"}:
        return value
    path = re.sub(r"/deed\.[a-zA-Z0-9_-]+/?$", "", url.path).rstrip("/") + "/"
    return url._replace(scheme="https", path=path, query="", fragment="").geturl()


def digest_file(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _probe(path: Path, ffprobe: str) -> tuple[str, int, int]:
    if path.suffix.lower() in _IMAGES:
        with Image.open(path) as image:
            width, height = image.size
            if image.format not in {"JPEG", "PNG", "WEBP"} or getattr(image, "is_animated", False):
                raise ValueError("unsupported still image")
            image.verify()
        return "image", width, height
    if path.suffix.lower() not in _VIDEOS:
        raise ValueError("unsupported media file type")
    result = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height:format=duration", "-of", "json", str(path.resolve())],
        capture_output=True, check=True, timeout=15)
    info = json.loads(result.stdout)
    if float(info.get("format", {}).get("duration") or 0) <= 0:
        raise ValueError("video has no playable duration")
    stream = info["streams"][0]
    return "video", int(stream["width"]), int(stream["height"])


def register_media(data_dir: Path, path: Path, *, subjects: list[str], keywords: list[str],
                   title: str, source_url: str, credit: str, license_name: str,
                   license_url: str = "", opening: bool = False, ffprobe: str = "ffprobe") -> dict:
    if not approved_license(license_name, license_url):
        raise ValueError("license not approved for automatic reuse")
    subjects = list(dict.fromkeys(value.strip() for value in subjects if _words(value)))
    keywords = list(dict.fromkeys(value.strip() for value in keywords if _words(value)))
    if not subjects or not title.strip() or not credit.strip() or not public_url(source_url):
        raise ValueError("a subject, title, credit and public HTTPS source page are required")
    max_bytes = (15 if path.suffix.lower() in _IMAGES else 80) * 1024 * 1024
    if not path.is_file() or not 0 < path.stat().st_size <= max_bytes:
        raise ValueError("missing or oversized media")
    kind, width, height = _probe(path, ffprobe)
    if min(width, height) < 300:
        raise ValueError("media is smaller than 300 pixels")
    root = Path(data_dir) / "media" / "registered"
    root.mkdir(parents=True, exist_ok=True)
    asset_id = digest_file(path)
    dest = root / asset_id
    if dest.exists():
        raise FileExistsError("this source file is already registered")
    filename = "media" + path.suffix.lower()
    record = dict(asset_id=asset_id, filename=filename, subjects=subjects, keywords=keywords,
                  title=title.strip(), credit=credit.strip(), source_url=source_url,
                  license=license_name, license_url=license_url, opening=bool(opening),
                  kind=kind, width=width, height=height)
    with tempfile.TemporaryDirectory(prefix=".register-", dir=root) as temp:
        stage = Path(temp) / asset_id
        stage.mkdir()
        shutil.copyfile(path, stage / filename)
        if digest_file(stage / filename) != asset_id:
            raise ValueError("source file changed while registering")
        (stage / "asset.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        stage.rename(dest)
    return record


def _words(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.removeprefix("exact:").casefold()))


def _contains(query: str, keyword: str) -> bool:
    query, keyword = _words(query), _words(keyword)
    return bool(keyword and f" {keyword} " in f" {query} ")


def find_registered(data_dir: Path, query: str, used: set[str], *, exact_subject: str = ""):
    root = Path(data_dir) / "media" / "registered"
    matches = []
    for record_path in root.glob("*/asset.json"):
        try:
            if record_path.parent.is_symlink() or record_path.is_symlink():
                continue
            asset = json.loads(record_path.read_text(encoding="utf-8"))
            asset_id = asset["asset_id"]
            path = record_path.parent / asset["filename"]
            if not (_ID.fullmatch(asset_id) and asset_id == record_path.parent.name and
                    asset["filename"] == "media" + path.suffix and path.suffix in (_IMAGES | _VIDEOS) and
                    path.is_file() and not path.is_symlink() and f"registered_media:{asset_id}" not in used and
                    public_url(asset["source_url"]) and approved_license(asset["license"], asset["license_url"])):
                continue
            if exact_subject:
                if asset["opening"] is not True or not any(_words(s) == _words(exact_subject) for s in asset["subjects"]):
                    continue
            elif (not any(_contains(query, s) for s in asset["subjects"]) or
                  (asset["keywords"] and not any(_contains(query, k) for k in asset["keywords"]))):
                continue
            matches.append((path, asset))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    for path, asset in sorted(matches, key=lambda row: (row[1]["kind"] != "video", row[1]["asset_id"])):
        try:
            if digest_file(path) == asset["asset_id"]:
                return path, asset
        except OSError:
            continue
    return None
