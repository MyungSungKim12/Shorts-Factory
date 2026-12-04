"""업로더 에이전트 — YouTube Data API v3 자동 업로드."""
import json
import os
import re
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from app.services.quality_gate import validate_upload_package
from app.models import validate_public_title

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
CRED_DIR = Path("credentials")


def _description_with_hashtags(
    description: str,
    tags: Iterable[object],
    *,
    max_hashtags: int = 5,
    max_length: int = 5000,
) -> str:
    """기존 설명을 보존하면서 정제된 주제 해시태그를 마지막 줄에 추가한다."""
    base = str(description or "").rstrip()
    existing = {
        hashtag.casefold()
        for hashtag in re.findall(r"#([\w가-힣]+)", base)
    }
    hashtags: list[str] = []
    seen = set(existing)

    for raw in tags or []:
        clean = re.sub(
            r"[^\w가-힣]",
            "",
            str(raw).strip().lstrip("#"),
        )
        key = clean.casefold()
        if not clean or key in seen:
            continue

        candidate = f"#{clean}"
        suffix = " ".join([*hashtags, candidate])
        combined = f"{base}\n\n{suffix}" if base else suffix
        if len(combined) > max_length:
            continue

        hashtags.append(candidate)
        seen.add(key)
        if len(hashtags) >= max_hashtags:
            break

    if not hashtags:
        return base

    suffix = " ".join(hashtags)
    return f"{base}\n\n{suffix}" if base else suffix


def _description_with_wikimedia_credits(
    description: str,
    sources: Iterable[object],
    *,
    max_length: int = 5000,
) -> str:
    """Append public media attribution once per source URL."""
    base = str(description or "").rstrip()
    sources = list(sources or [])
    required, required_keys, required_urls = [], set(), set()
    from app.services.registered_media import approved_license, public_url
    for raw in sources:
        if not isinstance(raw, dict):
            continue
        pexels = raw.get("provider") == "pexels_video" and raw.get("license") == "Pexels License"
        if not pexels and raw.get("provider") not in {"registered_media", "wikimedia_video"}:
            continue
        url = str(raw.get("source_url") or "").strip()
        title = str(raw.get("asset_title") or ("Pexels 영상" if pexels else _public_wikimedia_title(raw.get("media_id")))).strip()
        author = str(raw.get("attribution") or "").strip()
        title, author = (re.sub(r"[\x00-\x1f<>]", " ", value).strip() for value in (title, author))
        name = str(raw.get("license") or "").strip()
        license_url = str(raw.get("license_url") or "").strip()
        valid_license = (
            license_url == "https://www.pexels.com/license/" and url.startswith(("https://www.pexels.com/", "https://pexels.com/"))
            if pexels else approved_license(name, license_url)
        )
        if not (public_url(url) and author and title and valid_license):
            raise ValueError("영상 출처 또는 라이선스 표기가 불완전합니다")
        key = (url, title, author, name, license_url)
        if key not in required_keys:
            required.append(f"- {title} — {author} / {name} (발췌·화면용 편집)\n  {url}" +
                            (f"\n  {license_url}" if license_url else ""))
            required_urls.add(url)
            required_keys.add(key)
    mandatory = "자료 출처 (검증 영상·사진)\n" + "\n".join(required) if required else ""
    left = max_length - len(mandatory.encode("utf-8")) - (2 if mandatory else 0)
    if left < 0:
        raise ValueError("영상 출처 표기가 설명란 한도를 초과합니다")
    if mandatory:
        base = base.encode("utf-8")[:left].decode("utf-8", "ignore").rstrip()
    if mandatory:
        base = f"{base}\n\n{mandatory}" if base else mandatory
    credits: list[str] = []
    nasa_credits: list[str] = []
    reserve_credits: list[str] = []
    seen_urls: set[str] = set(required_urls)

    for raw in sources or []:
        if not isinstance(raw, dict):
            continue
        source_url = str(raw.get("source_url") or "").strip()
        if not source_url or source_url in seen_urls:
            continue
        provider = raw.get("provider")
        if provider == "wikimedia_image":
            title = _public_wikimedia_title(raw.get("media_id"))
            attribution = str(raw.get("attribution") or "저작자 정보는 원본 페이지 참조").strip()
            license_name = str(raw.get("license") or "라이선스는 원본 페이지 참조").strip()
            credit = f"- {title} — {attribution} / {license_name}\n  {source_url}"
            candidate_sections = []
            if credits or credit:
                candidate_sections.append(
                    "자료 출처 (Wikimedia Commons)\n" + "\n".join([*credits, credit])
                )
            if nasa_credits:
                candidate_sections.append("자료 출처 (NASA)\n" + "\n".join(nasa_credits))
        elif provider == "nasa_image":
            title = str(raw.get("media_id") or "NASA 이미지 자료").strip()
            attribution = str(raw.get("attribution") or "NASA").strip()
            license_name = str(raw.get("license") or "Public domain (NASA)").strip()
            credit = f"- {title} — {attribution} / {license_name}\n  {source_url}"
            candidate_sections = []
            if credits:
                candidate_sections.append("자료 출처 (Wikimedia Commons)\n" + "\n".join(credits))
            candidate_sections.append(
                "자료 출처 (NASA)\n" + "\n".join([*nasa_credits, credit])
            )
        elif provider == "curated_reserve":
            title = str(raw.get("asset_title") or raw.get("subject_evidence") or "영상 자료").strip()
            attribution = str(raw.get("attribution") or "").strip()
            license_name = str(raw.get("license") or "").strip()
            credit = f"- {title} — {attribution} / {license_name} (화면용 편집)\n  {source_url}"
            candidate_sections = []
            if credits:
                candidate_sections.append("자료 출처 (Wikimedia Commons)\n" + "\n".join(credits))
            if nasa_credits:
                candidate_sections.append("자료 출처 (NASA)\n" + "\n".join(nasa_credits))
        else:
            continue
        curated = [*reserve_credits, credit] if provider == "curated_reserve" else reserve_credits
        if curated:
            candidate_sections.append("자료 출처 (사전 검증 자료)\n" + "\n".join(curated))
        section = "\n\n".join(candidate_sections)
        combined = f"{base}\n\n{section}" if base else section
        if len(combined.encode("utf-8")) > max_length:
            continue
        if provider == "wikimedia_image":
            credits.append(credit)
        elif provider == "curated_reserve":
            reserve_credits.append(credit)
        else:
            nasa_credits.append(credit)
        seen_urls.add(source_url)

    sections = []
    if credits:
        sections.append("자료 출처 (Wikimedia Commons)\n" + "\n".join(credits))
    if nasa_credits:
        sections.append("자료 출처 (NASA)\n" + "\n".join(nasa_credits))
    if reserve_credits:
        sections.append("자료 출처 (사전 검증 자료)\n" + "\n".join(reserve_credits))
    if not sections:
        return base
    section = "\n\n".join(sections)
    return f"{base}\n\n{section}" if base else section


def _public_wikimedia_title(media_id: object) -> str:
    """공개 설명에서는 Commons의 기술 접두사와 이미지 확장자를 숨긴다."""
    title = re.sub(r"^File:\s*", "", str(media_id or ""), flags=re.IGNORECASE)
    title = re.sub(
        r"\.(?:jpe?g|png|webp|gif|tiff?|webm|ogv|mp4)$",
        "",
        title,
        flags=re.IGNORECASE,
    ).strip()
    return title or "Wikimedia Commons 이미지 자료"


def _uses_synthetic_media(produce_log: dict) -> bool:
    """Return true when realistic generated video or imagery is rendered."""
    ai_generation = (produce_log.get("intro") or {}).get("ai_generation") or {}
    if (
        ai_generation.get("provider") == "vertex_veo"
        and ai_generation.get("status") == "ready"
        and float(ai_generation.get("used_duration_sec") or 0) > 0
    ):
        return True
    return any(
        isinstance(source, dict)
        and source.get("provider") == "ai_asset_bank_image"
        and source.get("ai_generated") is True
        for source in produce_log.get("sources") or []
    )


def run_uploader(data_dir: Path, date_str: str) -> dict:
    """
    output.mp4를 YouTube에 업로드하고 DB에 기록한다.

    Returns:
        {"status": "uploaded"|"skipped", "video_id": ..., ...}
    """
    work_dir = data_dir / "work" / date_str
    video_file = work_dir / "output.mp4"
    script_file = work_dir / "script.json"

    if not video_file.exists():
        raise FileNotFoundError(f"업로드할 영상이 없습니다: {video_file}")
    if not script_file.exists():
        raise FileNotFoundError(f"메타데이터(script.json)가 없습니다: {script_file}")

    script = json.loads(script_file.read_text(encoding="utf-8"))
    db = _init_db(data_dir)

    try:
        # 1. 오늘 이 영상이 이미 업로드됐으면 건너뜀 (중복 업로드 방지)
        existing = db.execute(
            "SELECT video_id FROM videos WHERE date = ? AND status = 'uploaded'",
            (date_str,),
        ).fetchone()
        if existing:
            return {"status": "skipped", "video_id": existing[0], "reason": "오늘 영상 이미 업로드됨"}

        # 2. 일 업로드 한도 확인 — API 쿼터상 절대 한도 6건을 설정으로도 초과 불가.
        #    카운트는 '실제 업로드된 달력 날짜(uploaded_at)' 기준 — YouTube 쿼터가 달력 하루 단위이고,
        #    과거 회차(예: 어제 영상)를 오늘 재업로드해도 오늘 몫으로 정확히 집계되게 하기 위함.
        limit = min(int(os.getenv("DAILY_UPLOAD_LIMIT", "6")), 6)
        today = datetime.now().strftime("%Y-%m-%d")
        today_count = db.execute(
            "SELECT COUNT(*) FROM videos WHERE status = 'uploaded' AND substr(uploaded_at, 1, 10) = ?",
            (today,),
        ).fetchone()[0]
        if today_count >= limit:
            return {"status": "skipped", "reason": f"일 업로드 한도({limit}건) 도달 — 내일 재시도"}

        # 3-0. 사실 검증 방식 확인 — 허용 목록(models.UPLOADABLE_VERIFICATION)에 있어야 업로드.
        #      규칙 완화(2026-07-16)로 model_memory도 허용 목록에 포함됨.
        from app.models import UPLOADABLE_VERIFICATION
        topic_file = work_dir / "topic.json"
        vmethod = "model_memory"
        if topic_file.exists():
            try:
                vmethod = json.loads(topic_file.read_text(encoding="utf-8")).get("verification_method", "model_memory")
            except (json.JSONDecodeError, OSError):
                pass
        if vmethod not in UPLOADABLE_VERIFICATION:
            raise ValueError(f"허용되지 않은 검증 방식(verification_method={vmethod}) — 업로드 불가")

        # 3. 업로드 전 메타데이터 검증
        title = validate_public_title(script.get("title", ""))
        if not title:
            raise ValueError("script.json에 title이 없습니다")
        if len(title) > 100:
            # 조용히 자르면 SEO 설계가 깨진 채 올라감 — 실패시켜서 재작성 유도
            raise ValueError(f"제목이 100자 초과({len(title)}자) — 업로드 중단")

        # 태그 총 길이 500자 제한 (초과분은 뒤에서부터 제거 — 태그는 보조 신호라 잘라도 안전)
        tags = []
        total_len = 0
        for t in script.get("tags", []):
            if total_len + len(t) > 480:
                break
            tags.append(t)
            total_len += len(t)

        # 4. 영상 파일 검증 (손상/규격 미달 영상이 올라가는 것 차단)
        quality = validate_upload_package(
            work_dir, os.getenv("FFMPEG_PATH", "ffmpeg")
        )
        produce = json.loads(
            (work_dir / "produce_log.json").read_text(encoding="utf-8")
        )

        # 5. 채널 설정 로드
        channel_cfg = {}
        cfg_file = Path("config/channel.json")
        if cfg_file.exists():
            channel_cfg = json.loads(cfg_file.read_text(encoding="utf-8"))

        # 6. 업로드 실행
        description = _description_with_hashtags(
            script.get("description", ""),
            script.get("tags", []),
        )
        description = _description_with_wikimedia_credits(
            description,
            produce.get("sources", []),
        )
        youtube = _get_youtube_client()
        body = {
            "snippet": {
                "title": title,
                "description": description,
                "tags": tags[:30],
                "categoryId": str(channel_cfg.get("category_id", "24")),
                "defaultLanguage": "ko",
            },
            "status": {
                "privacyStatus": os.getenv("UPLOAD_PRIVACY", "unlisted"),
                "selfDeclaredMadeForKids": bool(channel_cfg.get("made_for_kids", False)),
                "containsSyntheticMedia": _uses_synthetic_media(produce),
            },
        }

        media = MediaFileUpload(str(video_file), mimetype="video/mp4", resumable=True)
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

        response = None
        while response is None:
            _, response = request.next_chunk()

        video_id = response["id"]

        # 7. DB 기록 (video_id 수신 = 업로드 성공 기준). topic은 분석가의 소재별 성과 비교용.
        topic_str = ""
        category_str = None
        topic_file = work_dir / "topic.json"
        if topic_file.exists():
            try:
                topic_payload = json.loads(topic_file.read_text(encoding="utf-8"))
                topic_str = topic_payload.get("topic", "")
                category_str = topic_payload.get("category")
            except (json.JSONDecodeError, OSError):
                pass

        db.execute(
            "INSERT INTO videos "
            "(video_id, date, title, topic, category, status, uploaded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                video_id,
                date_str,
                title,
                topic_str,
                category_str,
                "uploaded",
                datetime.now().isoformat(),
            ),
        )
        db.commit()

        return {
            "status": "uploaded",
            "video_id": video_id,
            "url": f"https://youtube.com/shorts/{video_id}",
            "privacy": body["status"]["privacyStatus"],
            "quality_gate": quality,
        }
    finally:
        db.close()


def _init_db(data_dir: Path) -> sqlite3.Connection:
    """업로드 기록 DB 초기화 (+구버전 테이블에 topic 컬럼 마이그레이션)."""
    db_file = data_dir / "videos.sqlite"
    db = sqlite3.connect(db_file)
    db.execute("""
        CREATE TABLE IF NOT EXISTS videos (
            video_id TEXT PRIMARY KEY,
            date TEXT NOT NULL,
            title TEXT,
            topic TEXT,
            category TEXT,
            status TEXT NOT NULL,
            uploaded_at TEXT
        )
    """)
    # 기존 DB에 분석용 소재·카테고리 열이 없으면 추가한다.
    cols = [row[1] for row in db.execute("PRAGMA table_info(videos)")]
    if "topic" not in cols:
        db.execute("ALTER TABLE videos ADD COLUMN topic TEXT")
    if "category" not in cols:
        db.execute("ALTER TABLE videos ADD COLUMN category TEXT")
    if "topic" not in cols or "category" not in cols:
        db.commit()
    return db


def _validate_video_file(video_file: Path) -> None:
    """업로드 전 영상 규격 검증 — 하나라도 실패하면 업로드 중단."""
    import subprocess

    from app.agents.producer import _ffprobe_path

    ffprobe = _ffprobe_path(os.getenv("FFMPEG_PATH", "ffmpeg"))
    result = subprocess.run(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(video_file)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise ValueError(f"영상 파일 판독 불가 (손상 의심): {video_file}")

    info = json.loads(result.stdout)

    duration = float(info.get("format", {}).get("duration", 0))
    # 콘텐츠 최소 길이는 두지 않는다. 손상된 0초 파일과 채널 상한 초과만 차단한다.
    max_sec = int(os.getenv("MAX_VIDEO_SEC", "90"))
    if duration <= 0 or duration > max_sec:
        raise ValueError(f"영상 길이 {duration:.1f}초 — 허용 범위(0초 초과~{max_sec}초) 위반")

    video_stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if not video_stream:
        raise ValueError("비디오 스트림 없음")
    if (video_stream.get("width"), video_stream.get("height")) != (1080, 1920):
        raise ValueError(
            f"해상도 {video_stream.get('width')}x{video_stream.get('height')} — 1080x1920 아님"
        )

    if not any(s.get("codec_type") == "audio" for s in info.get("streams", [])):
        raise ValueError("오디오 스트림 없음 (나레이션 누락)")


def _get_youtube_client():
    """YouTube API 클라이언트 생성 (최초 1회 브라우저 인증 → 이후 토큰 재사용)."""
    creds = None
    token_file = CRED_DIR / "token.json"
    secret_file = CRED_DIR / "client_secret.json"

    if token_file.exists():
        creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not secret_file.exists():
                raise FileNotFoundError(
                    f"OAuth 클라이언트 파일이 없습니다: {secret_file}\n"
                    "Google Cloud Console에서 다운로드한 JSON을 이 경로에 저장하세요."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(secret_file), SCOPES)
            # 브라우저가 자동으로 열림 — 채널 소유 구글 계정으로 로그인
            creds = flow.run_local_server(port=0)
        token_file.write_text(creds.to_json(), encoding="utf-8")

    return build("youtube", "v3", credentials=creds)
