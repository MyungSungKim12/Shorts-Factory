# Shorts Factory 운영 매뉴얼

자동 스토리형 숏츠 파이프라인의 규칙·현황·명령어 모음. 문제 생겼을 때 여기부터 본다.

> 모든 SSH 명령의 접속 키: `D:\ms\ssh-key-2026-07-10.key`, 서버: `ubuntu@168.107.15.146`
> 편의상 아래 예시는 `ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "..."` 형태.

---

## 1. 시스템 개요

| 항목 | 값 |
|------|-----|
| 서버 | Oracle Cloud, Ubuntu 24.04, IP `168.107.15.146` (E2.1.Micro 1GB + 스왑 4GB) |
| 프로젝트 경로(서버) | `/home/ubuntu/shorts-factory-be` |
| 프로젝트 경로(로컬) | `D:\ms\shorts-factory-be` (백), `D:\ms\shorts-factory-fe` (대시보드) |
| 대시보드 API | `http://168.107.15.146:8000` (systemd `shorts-dashboard`, 24시간 상시) |
| 대시보드 화면 | Vercel 배포 (프론트) |
| 자동 실행 | cron, 캐시 워밍 1회 + 사전 제작 4회 + 업로드 4회 (KST) |

### 파이프라인 흐름
`리서처(소재+검증) → 작가(대본) → 프로듀서(TTS·영상·자막) → 업로더(YouTube) → 분석가(성과 갱신)`

---

## 2. 업로드 스케줄 (하루 4회)

| 회차 | 소재 입력 마감·사전 제작(KST) | 업로드(KST) | 카테고리 |
|------|-------------------------------|-------------|----------|
| 1 | 09:00 | 11:00 | 과학의 경계/미해결 관측 |
| 2 | 12:00 | 14:00 | 숨겨진 세계/금지된 구조 |
| 3 | 15:00 | 17:00 | 과학의 경계/미해결 관측 |
| 4 | 19:00 | 21:00 | 숨겨진 세계/금지된 구조 |

- 기술적 상한은 하루 6회 (YouTube API 쿼터 10,000 ÷ 업로드당 1,600).
- 운영 cron은 하루 4회이며 코드의 기술적 상한은 하루 6회다.
- 회차 = `run_id`의 `-N` (예: `20260716-2` = 7/16 2회차).

### 대시보드 수동 예약 절차

1. 서버 `.env`에 설정된 `DASHBOARD_TOKEN`을 대시보드 상단 **관리자 토큰** 칸에 입력한다. 프론트엔드는 이 값을 현재 브라우저 탭의 `sessionStorage`에만 저장하며 서버 로그나 영구 저장소에는 기록하지 않는다.
2. 오늘 또는 내일 회차를 선택하고 소재, 강조점, 포함·제외 조건, 참고 링크를 입력한 뒤 **소재 확인**을 누른다. `needs_input`이면 해석 후보를 선택해 다시 확인하고, `reservable`이면 검증 방식과 미디어 가능성을 검토한다.
3. **이 소재 예약**을 눌러 `reserved`를 확인한다. 입력과 예약 변경은 표의 사전 제작 시각 직전까지만 가능하며, 마감부터는 제작 작업자가 회차를 잠근다.
4. 사전 제작이 끝나면 `review_ready` 영상과 제목·설명·태그·QC 결과를 검토한다. 이 상태에서는 승인 전 YouTube 업로드가 일어나지 않는다.
5. 업로드 시각 전에 승인하면 `approved`로 대기하고 정시 cron이 업로드한다. 정시까지 승인하지 않으면 `held`로 보류하며 자동 영상으로 대체하지 않는다. `held` 또는 업로드 시각이 지난 `review_ready`를 승인하면 API가 즉시 업로드 작업을 한 번 시작한다.
6. 반려할 때는 사유를 입력한다. 활성 `data/work/{run_id}` 산출물은 `data/rejected/{run_id}-attempt-{N}`으로 이동하고 `REJECTED_RETENTION_DAYS`(기본 7일) 후 정리된다. 이벤트와 반려 사유는 장애 분석을 위해 남는다.

제작 전 자동 모드로 복귀하려면 카드의 **수동 예약 취소**를 사용한다. 마감 전에만 취소할 수 있으며, 완료 후 해당 회차는 자동 제작·업로드 경로로 돌아간다. 다음을 확인한다.

- 취소 응답 뒤 새로고침한 카드가 `mode=auto`, `state=auto`인지 확인한다.
- 카드와 API 응답이 `mode=auto`, `state=auto`인지 확인한다.
- 제작이 `locked` 이후로 진행됐거나 입력 마감이 지난 회차는 취소하지 않는다.

수동 소재 확인이 실패하거나 해당 소재를 더 사용하지 않으려면 **자동 소재로 전환**을 사용한다. 활성 작업자가 없는 수동 게이트를 제거하며 시각별 동작은 다음과 같다.

- 제작 시작 전: 기존 사전 제작 cron과 업로드 cron을 그대로 기다린다.
- 제작 시작 후·업로드 전: 해당 회차 자동 영상을 즉시 사전 제작하고 기존 업로드 cron이 정시에 올린다.
- 업로드 시각 후: 해당 회차 자동 제작·업로드 파이프라인을 즉시 한 번 실행한다.
- 이미 검토·승인·업로드 단계이거나 활성 작업자가 있는 회차는 자동 전환할 수 없다.

### 실패·재시도 운영

- `failed` 또는 `rejected`이고 활성 작업자/전역 잠금이 없을 때만 재시도하거나 건너뛸 수 있다.
- **같은 소재 재시도**는 저장된 검증 결과를 재사용해 새 attempt를 `reserved`로 만든다. **새 소재로 재검사**는 저장된 입력으로 검사부터 다시 시작하며, 마감 전에는 반려 카드에서 완전히 다른 소재를 입력할 수도 있다.
- 각 재시도는 attempt 번호를 올리고 이전 반려 산출물을 덮어쓰지 않는다. 반려 보관본과 이벤트 이력으로 시도별 원인을 추적한다.
- 실패·반려 수동 회차는 임의로 자동 대체하지 않는다. 운영자가 **자동 소재로 전환**을 누른 경우에만 기존 자동 경로로 복구하며, 업로드하지 않으려면 **건너뛰기**로 종료한다. 검수 대기·보류 회차는 승인 전 업로드하지 않는다.
- 업로드 실패는 상태를 `failed`로 돌려 작업자 점유를 해제한다. 원인을 확인한 뒤 재시도하고, 이미 업로드된 `video_id`가 있는지 먼저 확인해 중복 업로드를 막는다.

---

## 3. 절대 규칙 (CLAUDE.md / AGENTS.md)

1. `.env`, `credentials/` **커밋 금지**
2. 업로드 **일 6건 한도** (코드가 `min(설정,6)`으로 강제)
3. **사실 검증**: `grounded_search`(검색) 또는 `verified_cache`(검증 캐시) 우선.
   불변 기록·수치 소재(산 높이·바다 깊이 등)에 한해 `model_memory`(모델 지식) 허용.
   최신 변동 소재(구독자·매출 순위 등)는 `model_memory` 금지.
4. 영상 길이: 새 대본은 본문 60~68초·최종 70~85초를 목표로 하며, 제목·CTA 포함 최종 상한은 90초다. 콘텐츠 최소 길이는 두지 않는다.
5. `verification_method`는 topic.json·로그에 항상 기록.

### LLM 폴백 순서
- 리서처(검색): Gemini 그라운딩 → (실패) 검증 캐시 → (없음) 보수 모드 model_memory
- 작가(대본): Groq gpt-oss-120b → (실패) Gemini
- 429: 분당 한도는 30/60/120초 백오프, 일일 한도는 즉시 다음 제공자

---

## 4. 상태·로그 확인 명령어

### 오늘 회차별 성공/실패 한눈에
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "cd shorts-factory-be/data/logs && for f in run-$(date +%Y%m%d)-*.json; do echo \"== $f ==\"; grep -E 'success|message|status' \$f; done"
```

### 실시간 로그 따라가기 (Ctrl+C로 빠져나옴)
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "tail -f shorts-factory-be/data/cron.log"
```

### 최근 로그 40줄
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "tail -40 shorts-factory-be/data/cron.log"
```

### 실패한 회차만 찾기
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "grep -A2 '파이프라인 실패' shorts-factory-be/data/cron.log | tail -20"
```

### 특정 회차 상세 (예: 오늘 2회차)
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "cat shorts-factory-be/data/logs/run-20260716-2.json"
```

### 서버 상태 종합 (시각·서비스·cron·디스크)
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "date; systemctl is-active shorts-dashboard; crontab -l; df -h / | tail -1"
```

### 대시보드 API 헬스체크 (로컬에서)
```powershell
Invoke-RestMethod "http://168.107.15.146:8000/api/health"
```

### 업로드된 영상 목록 / 성과 리포트
```powershell
(Invoke-RestMethod "http://168.107.15.146:8000/api/videos").videos
Invoke-RestMethod "http://168.107.15.146:8000/api/report"
```

---

## 5. 자주 쓰는 운영 작업

### 특정 회차 수동 재실행 (예: 2회차)
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "cd shorts-factory-be && venv/bin/python -u scripts/run_daily.py 2"
```
> 이미 만든 산출물(topic/script/output)이 있으면 건너뛰고 남은 단계만 진행(이어하기).

### 특정 회차 처음부터 다시 (기록 삭제 후 재실행)
```bash
# 예: 오늘 2회차 완전 초기화
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "cd shorts-factory-be && rm -rf data/work/20260716-2 data/logs/run-20260716-2.json && venv/bin/python -c \"import sqlite3; d=sqlite3.connect('data/videos.sqlite'); d.execute('DELETE FROM videos WHERE date=?',('20260716-2',)); d.commit()\""
```
> ⚠️ 이미 유튜브에 올라간 영상이 있으면 **스튜디오에서 수동 삭제** 필요 (중복 방지).

### 특정 시각 1회성 예약 실행 (예: 오늘 15시에 2회차)
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "echo 'cd /home/ubuntu/shorts-factory-be && venv/bin/python -u scripts/run_daily.py 2 >> /home/ubuntu/shorts-factory-be/data/cron.log 2>&1' | at 15:00; atq"
```

### 대시보드 API 재시작 (코드 반영 후)
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "sudo systemctl restart shorts-dashboard && systemctl is-active shorts-dashboard"
```

### 테스트 실행
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "cd shorts-factory-be && venv/bin/python -m pytest -q tests/"
```

### 스케줄 변경 (cron 편집)
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "crontab -l"   # 현재 확인
# 편집은 로컬에서 새 crontab 파일 만들어 scp 후 'crontab 파일명'으로 적용 (대화형 편집기 회피)
```

---

## 6. 백업 & 배포

### 배포 전 백업 (코드 + DB)
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "cd shorts-factory-be && TS=$(date +%Y%m%d_%H%M%S) && mkdir -p ~/backups && cp -r app ~/backups/app_\$TS && cp data/videos.sqlite ~/backups/videos_\$TS.sqlite && ls -t ~/backups | head"
```
> git은 소스만 백업. 서버의 `videos.sqlite`·`.env`·OAuth 토큰·cron은 위 명령으로 따로 백업.

### 파일 배포 (로컬 → 서버)
```powershell
scp -i "D:\ms\ssh-key-2026-07-10.key" "D:\ms\shorts-factory-be\app\agents\파일.py" ubuntu@168.107.15.146:~/shorts-factory-be/app/agents/
```

### git 커밋 (로컬)
```powershell
cd D:\ms\shorts-factory-be
git add . ; git commit -m "메시지" ; git push
```

---

## 7. 디스크 / 용량

- 작업 폴더는 **7일 보관 후 자동 삭제** (`run_daily.py`의 cleanup). 하루 4회 × 7일 ≈ 2~4GB 유지.
- 영상 원본은 유튜브에 있으므로 로컬 삭제해도 손실 없음.
- AI 자산은 `data/media/ai_openings/`에 별도 저장하며 **자동 삭제하지 않는다**. 검증 실패 자산도 `rejected` 상태로 보존하고 재사용에서만 제외한다.
- AI 라이브러리는 같은 실제 대상 자산을 먼저 재사용한다. 신규 생성은 검증된 실제 이미지가 있을 때만 허용하며, 실패·할당량·크레딧 소진 시 무료 스톡으로 폴백한다.
```bash
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "df -h / | tail -1; du -sh shorts-factory-be/data shorts-factory-be/data/media/ai_openings 2>/dev/null; ls shorts-factory-be/data/work"
```

---

## 8. 주요 파일·설정

### .env 키 (서버 `/home/ubuntu/shorts-factory-be/.env`)
| 키 | 용도 |
|----|------|
| `GEMINI_API_KEY` / `GEMINI_MODEL` | 리서처 검색 그라운딩 |
| `GROQ_API_KEY` / `GROQ_MODEL` | 작가 주력 (gpt-oss-120b) |
| `YOUTUBE_API_KEY` | 분석가 조회수 수집 (공개 데이터, OAuth 아님) |
| `PEXELS_API_KEY` / `PIXABAY_API_KEY` | 스톡 영상 (2단 폴백) |
| `FFMPEG_PATH` | `/usr/bin/ffmpeg` (서버) |
| `SUBTITLE_FONT` | `Jua` (주아체) |
| `TTS_SPEAKING_RATE` | TTS 요청 속도. Chirp 3 HD는 공급자 제한으로 1.0 사용 |
| `SHORTS_LOCAL_NATIVE_RATE` | 쇼츠의 로컬 합성 속도. `TTS_SPEED`와 같게 두면 후처리 배속 변환을 하지 않는다. 롱폼과 랭킹에는 적용하지 않는다. |
| `SHORTS_CHIRP_VOICE` / `SHORTS_CHIRP_QUOTA_PROJECT` | 둘 다 비우면 쇼츠 Chirp 요청 없음. 결제와 ADC 사용 권한을 별도 확인한 뒤 `ko-KR-Chirp3-HD-Aoede` 또는 `ko-KR-Chirp3-HD-Leda`와 전용 할당량 프로젝트를 명시한다. 호출 또는 음성 유효성 검사 실패 시 전체 내레이션을 로컬로 생성한다. |
| `SHORTS_CHIRP_CHAR_LIMIT` | Chirp 사용 시 최근 31일간 이 앱의 합성 시도 문자 한도(기본 60,000, 최대 100,000). 요청 전 본문·CTA 전체를 데이터 디렉터리의 SQLite 장부에 예약하며 다른 앱의 사용량이나 실제 청구액은 제어하지 않는다. |
| `NARRATION_TARGET_LUFS` | 제목·본문·CTA 나레이션 정규화 목표(기본 -16 LUFS) |
| `CHANNEL_NAME` | 오프닝 브랜딩 (비우면 생략, 현재 비어있음) |
| `UPLOAD_PRIVACY` | `public` |
| `DAILY_UPLOAD_LIMIT` | 4 (운영 회차, 코드의 기술적 상한은 6) |
| `GOOGLE_CLOUD_PROJECT` / `GOOGLE_CLOUD_LOCATION` | Vertex AI 프로젝트와 리전 |
| `VEO_OPENING_ENABLED` / `VEO_MODEL` | 실제 이미지 기반 AI 오프닝 활성화와 모델 |
| `VEO_OPENING_MAX_SEC` | 제목 인트로에서 AI 편집본을 사용할 최대 길이(기본 3초) |
| `AI_CREDIT_MODE` | `auto`는 예상 잔액에 따라 프리미엄/무료 자동 전환, `free`는 신규 유료 호출 금지 |
| `CLOUD_CREDIT_START_KRW` / `CLOUD_CREDIT_FLOOR_KRW` | 로컬 원장의 시작 잔액과 자동 무료 전환 하한(운영 80,000원) |
| `CLOUD_USD_TO_KRW` | 유료 호출 예상비용 원화 환산율 |
| `GEMINI_TTS_MODEL` / `GEMINI_TTS_VOICE` | 프리미엄 내레이션 모델과 여성 음성 |
| `VEO_CANDIDATES` | 동일한 검증 이미지로 생성·비교할 Veo 후보 수(최대 2) |
| `DISK_USAGE_WARN_PERCENT` / `AI_LIBRARY_WARN_BYTES` | AI 자산을 삭제하지 않고 Telegram 경고만 보낼 저장공간 기준 |
| `DASHBOARD_TOKEN` | 대시보드 수동실행 보호 토큰 |

### credentials/ (서버, 커밋 금지)
- `client_secret.json` — YouTube OAuth 클라이언트
- `token.json` — 발급된 업로드 토큰 (프로덕션 게시라 만료 없음)

---

## 9. 트러블슈팅

| 증상 | 원인 / 조치 |
|------|-------------|
| 회차 실패 `Gemini 일일 한도 초과` | 정상 — 보수 모드(model_memory)로 폴백됨. 영상은 나옴 |
| 회차 실패 `캐시에 쓸 소재 없음` (구버전) | 규칙 완화로 해소됨. 지금은 보수 모드로 진행 |
| `허용되지 않은 검증 방식` | verification_method 값 확인. UPLOADABLE_VERIFICATION(models.py)에 있어야 함 |
| 자막/순위 텍스트 깨짐 | 항목명이 너무 긺 → producer의 short_name이 괄호 제거·절단 처리 |
| 영상에 사람 등 엉뚱한 장면 | 스톡 검색 실패 → 카테고리 안전어 폴백. produce_log의 `fallback_scenes` 확인 |
| 업로드 안 됨 `허용 범위 위반` | 영상이 손상된 0초 파일이거나 90초 초과. TTS 길이 과다 → 대본 축약 |
| `제목 지시문이 실제 제목에 포함됨` | 모델이 JSON 작성 예시를 복사함. 작가가 한 번 재작성하고 계속 실패하면 검증 템플릿 사용 |
| 품질검사 `dark_content` | 본문 영역이 전체 25% 초과 또는 6초 이상 연속 저휘도. 다른 소스 또는 제한 밝기 보정 후 재제작 |
| 품질검사 `audio_loudness_range` | 최종 음량 범위가 10 LU 초과. 제목·본문·CTA 개별 정규화 단계와 TTS 공급자 확인 |
| 대시보드 접속 안 됨 | `systemctl restart shorts-dashboard`, 오라클 콘솔 8000 포트 개방 확인 |
| 서버 코드 오류 롤백 | `~/backups/app_타임스탬프`에서 복원 |

---

## 10. 오류 해결 이력 (구축 중 겪은 문제와 조치)

구축 과정에서 실제로 부딪힌 오류들. 같은 문제 재발 시 참고.

### LLM / 검증 관련
| 오류 | 원인 | 해결 |
|------|------|------|
| 로컬 모델(Mistral/Orca2)이 엉뚱한 순위 생성 (예: "가장 강한 사람"에 오바마) | 7B 로컬 모델이 프롬프트 이해·사실성 부족 | Ollama 포기 → Gemini 무료 API로 전환 |
| Gemini `404 model not found` | 예비 모델명이 구식(gemini-2.5-flash 등 신규 제공 종료) | 키로 실제 사용 가능 모델 조회 후 목록 갱신, 404는 재시도 없이 다음 모델로 |
| Gemini `429 Too Many Requests` 반복 | 무료 그라운딩(검색) 할당량이 별도로 작아 금방 소진 | 분당 한도는 30/60/120초 백오프, 일일 한도는 즉시 제공자 전환. Groq 폴백 추가 |
| Gemini `503 high demand` | 무료 티어 서버 혼잡(우리 문제 아님) | 재시도 + 예비 모델 자동 전환 로직 |
| JSON `Extra data: line N` (리서처/작가 실패) | 그라운딩 응답이 JSON 뒤에 인용·설명을 덧붙임 | `json_extract.py`: 중괄호 균형 맞춰 첫 완전한 객체만 추출 (코드펜스·머리말·후행텍스트 제거) |
| `max_tokens must be ≤ 8192` (Groq 400) | Groq 상한 초과 요청(16000) | Groq 호출 시 8192로 캡 |
| Groq compound `413 Request Entity Too Large` | 무료 티어에서 compound 검색 모델 사용 불가 | 검색 폴백에서 compound 제거, Gemini 그라운딩만 사용 |
| **검증 캐시 데드락** (모든 회차 중단) | 캐시를 채우려면 그라운딩 성공 필요 → 할당량 소진으로 캐시가 영영 안 채워짐 | 규칙 완화: 불변 기록 소재에 한해 model_memory 허용 (CLAUDE.md/AGENTS.md 수정) |
| `허용되지 않은 검증 방식` (규칙 완화 후에도 업로드 차단) | 업로더에 하드코딩된 옛 허용목록이 model_memory 누락 | 업로더도 `models.UPLOADABLE_VERIFICATION` 참조하도록 통일 |

### 검증(Pydantic) 게이트 관련
| 오류 | 원인 | 해결 |
|------|------|------|
| `순위 씬이 역순이 아님: [0,5,4,3,2,0,1,0]` | 작가가 hook·긴장·CTA 씬에 `rank:0`을 넣음 → 검증기가 0을 순위로 오인 | `rank 0 → None` 자동 정규화 + 작가 프롬프트에 "비순위 씬은 null" 명시 |
| `씬 duration 합계 ≠ total_duration_sec` | 모델이 총 길이를 씬 합계와 다르게 적음 | 실패 대신 합계값으로 자동 보정 |

### 영상 제작(TTS/ffmpeg) 관련
| 오류 | 원인 | 해결 |
|------|------|------|
| edge-tts `403 WSServerHandshake` | MS 음성 서버 연결 차단 | edge-tts → pyttsx3 → 최종 **gTTS(한국어)**로 정착 |
| pyttsx3 무한 대기 | 시스템에 한국어 음성 없음 | gTTS로 교체 |
| gTTS `Language not supported: auto` | `lang='auto'` 미지원 | `lang='ko'` 고정 |
| ffmpeg `WinError 2 파일 없음` | FFMPEG_PATH가 소스 폴더(실행파일 없음) 가리킴 | ffmpeg Windows 빌드 다운로드 후 `-essentials_build` 경로로 수정 |
| ffmpeg `returned non-zero` (입력=출력 동일) | 다운로드 원본과 인코딩 출력 파일명이 같음 | 출력은 `enc_` 접두어로 분리 |
| ffmpeg `No such file or directory` (출력) | 자막 처리로 cwd를 tmp로 바꾸며 상대경로 출력 실패 | 출력 파일은 절대경로로 지정 |
| 자막이 영상에 안 나옴 (서버만) | 리눅스에서 ffprobe 경로 유도 실패(.exe 치환) → 자막 길이 0초 | `_ffprobe_path`로 OS별 처리 + 측정 실패 시 대본 길이로 대체 |
| 자막이 "일위/이위"로 표시 | 모델이 순위를 한글로 씀 | 표기 규칙(숫자) + 자막 단계에서 한글순위→숫자 자동 변환 |
| 보이스가 "km²"를 "케이엠"으로 읽음 | TTS가 위첨자 기호 못 읽음 | TTS 직전 단위기호→한글 발음 치환 (자막은 원본 유지) |
| 좌측 순위 텍스트 깨짐 (역사 회차) | 항목명 길어 "…"(주아체 글리프 없음) 붙음 | 괄호 부연 제거 + "…"→".." + 절단 |
| 영상에 사람 등 엉뚱한 장면 | 서술형 검색어 0건 → 첫 단어("afghan") 재검색이 사람/풍경 끌어옴 | 첫 단어 재검색 제거, 카테고리 안전어 폴백 도입 |
| 영상 길이 오류 | 과거 검증 상한과 현재 운영 기준 불일치 | 콘텐츠 최소 길이는 두지 않고 최종 90초 상한을 일관 적용 |

### 인프라 / 배포 관련
| 오류 | 원인 | 해결 |
|------|------|------|
| YouTube `403 API not enabled` | OAuth 클라이언트 프로젝트에 YouTube Data API 미활성 | 해당 프로젝트에서 API 활성화 |
| OAuth `403 access_denied` | 앱이 테스트 모드, 테스트 사용자 미등록 | OAuth 동의화면에 본인 이메일 테스트 사용자 추가 |
| 토큰 7일 만료 우려 | 테스트 모드 앱의 refresh token 제약 | OAuth 앱 "게시"(프로덕션)로 전환 |
| 분석가 `403 insufficient scopes` | 업로드 토큰엔 통계 조회 권한 없음 | 공개 데이터는 OAuth 대신 **YouTube API 키**로 조회 (재인증 회피) |
| GitHub push 거부 (`secret detected`) | `.env.example`에 실제 API 키가 들어감 | 자리표시자로 교체 후 `--amend`, 이력 초기화 |
| 서버 로그가 실행 후에만 보임 | 파이썬 출력 버퍼링 | cron 명령에 `python -u`(unbuffered) 추가 |

## 11. 선제 제작·알림 운영

### 운영 cron 9개 (KST)

```cron
30 6 * * * cd /home/ubuntu/shorts-factory-be && venv/bin/python -u scripts/warm_verified_cache.py >> data/cron.log 2>&1
0 9 * * * cd /home/ubuntu/shorts-factory-be && venv/bin/python -u scripts/prepare_next_slot.py --slot 1 >> data/cron.log 2>&1
0 11 * * * cd /home/ubuntu/shorts-factory-be && venv/bin/python -u scripts/run_scheduled.py 1 >> data/cron.log 2>&1
0 12 * * * cd /home/ubuntu/shorts-factory-be && venv/bin/python -u scripts/prepare_next_slot.py --slot 2 >> data/cron.log 2>&1
0 14 * * * cd /home/ubuntu/shorts-factory-be && venv/bin/python -u scripts/run_scheduled.py 2 >> data/cron.log 2>&1
0 15 * * * cd /home/ubuntu/shorts-factory-be && venv/bin/python -u scripts/prepare_next_slot.py --slot 3 >> data/cron.log 2>&1
0 17 * * * cd /home/ubuntu/shorts-factory-be && venv/bin/python -u scripts/run_scheduled.py 3 >> data/cron.log 2>&1
0 19 * * * cd /home/ubuntu/shorts-factory-be && venv/bin/python -u scripts/prepare_next_slot.py --slot 4 >> data/cron.log 2>&1
0 21 * * * cd /home/ubuntu/shorts-factory-be && venv/bin/python -u scripts/run_scheduled.py 4 >> data/cron.log 2>&1
```

- 06:30 워머는 슬롯별 활성 검증 캐시를 기본 10건까지 채운다. 30일이 지난 항목은 전체 기록에는 남아도 활성 개수에는 포함하지 않는다.
- 워머는 `grounded_search`만 사용한다. 일일 그라운딩 할당량이 끝나면 남은 슬롯을 호출하지 않고 정상 종료하며, `verified_cache`나 `model_memory`로 우회하지 않는다.
- 09:00·12:00·15:00·19:00 사전 제작은 당일 지정 회차만 만든다. 회차 시간이 이미 지났거나 유효한 준비본/업로드 이력이 있으면 덮어쓰지 않는다.
- 업로드 시 유효한 `prepared.json`과 품질검사를 통과한 `output.mp4`가 있으면 재사용한다. 준비본이 없거나 무효이면 기존 즉시 생성 경로로 폴백한다.

### Telegram 알림

서버 `.env`에만 다음 값을 설정한다. Git, 채팅, 명령행 인자, 로그에는 실제 토큰을 남기지 않는다.

```dotenv
TELEGRAM_ALERTS_ENABLED=true
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

- `TELEGRAM_ALERTS_ENABLED=true`가 아니면 토큰이 있어도 HTTP 요청을 보내지 않는다.
- 알림 실패·잠금 경합·Telegram 장애는 제작과 업로드의 성공/실패 결과를 바꾸지 않는다.
- 토큰 노출이 의심되면 Telegram의 `@BotFather`에서 `/revoke`로 즉시 폐기하고 새 토큰을 서버 `.env`에만 입력한다.

### 배포 전 백업과 원복

1. `/home/ubuntu/backups/<timestamp>/` 아래에 `app`, `scripts`, `tests`, `config`, `.env`, `credentials`, `data`와 현재 `crontab -l` 출력을 백업한다.
2. 백업 디렉터리의 필수 항목과 용량만 확인하고 비밀 파일 내용은 출력하지 않는다.
3. 추적된 Git 파일만 배포하고 서버의 `.env`, `credentials`, `data`, `venv`는 보존한다.
4. 변경 범위 테스트와 `compileall`, 대시보드 재시작, `/api/health` 확인 후에만 cron을 변경한다.
5. 원복 시 백업 코드를 복원하고 cron은 직전 4회 운영(11:00·14:00·17:00·21:00)으로 되돌린다. DB·준비본은 백업본과 현재 상태를 비교한 뒤 복원한다.

### 검증된 쇼츠 예비 소재

- `config/shorts_reserve.json`에는 사람이 검증한 사실·한국어 대본·자료 출처·파일 해시를 둔다. 원본 자료는 `data/media/shorts_reserve/<id>/`에 저장한다.
- `GET /api/shorts-reserve`의 `ready`는 이미 사용되거나 준비된 소재와 파일이 없거나 해시가 다른 소재를 제외한 건수다. 4건 아래면 새 소재를 검증해 보충한다.
- 자동 사전 제작·즉시 제작에서 리서치, 대체 대본, 첫 장면 증거가 실패하면 유효한 예비 카드 최대 2건을 순서대로 시도한다. 로컬 음성과 사전 확보 자료로만 제작하며, 사람이 승인한 수동 예약은 바꾸지 않는다.
- 예비 카드는 소모된다. 잔량이 없으면 출처 없는 소재나 이미 업로드한 소재를 재발행하지 않는다. 공유 라이선스는 화면용 편집·저작자·원본 URL과 함께 설명에 기록한다.

### 감독 검증

- 다음 미래 회차를 수동 사전 제작하고 `prepared.json`의 `quality_gate.passed=true`, exact source, 1080x1920 H.264/AAC, 60~75초, 오디오 길이 차이 0.5초 이하, 내부 무음 1.2초 미만을 확인한다.
- 임시 디렉터리와 전역 잠금이 정리됐는지, Telegram 사전 제작 성공 알림에 제목·길이·검증방식·QC 결과가 포함됐는지 확인한다.
- 예약 시각 이후 SQLite에 해당 run ID 업로드 행이 정확히 1개인지, Shorts URL과 업로더 성공 로그가 있는지, 대시보드가 정상인지, 업로드 성공 알림이 도착했는지 확인한다.

---

## 12. 다음 개선 후보 (미구현)

- 무료 웹검색(DuckDuckGo) 붙여 model_memory 비중 줄이고 실제 검증 강화
- YouTube Analytics(시청지속·24/72h 성과) — 재인증 필요
- 두 소재군의 2주 성과를 구독 전환 기준으로 재평가
# YouTube Analytics 독립 성과 수집

## 최초 1회 읽기 인증

Google Cloud 프로젝트에서 YouTube Analytics API와 YouTube Data API v3가 활성화되어 있어야 한다. 채널 소유 Google 계정으로 다음 명령을 로컬에서 실행한다.

```powershell
cd D:\ms\shorts-factory-be
venv\Scripts\python.exe scripts\auth_youtube_analytics.py
```

브라우저에서 다음 읽기 전용 권한을 승인한다.

- `youtube.readonly`
- `yt-analytics.readonly`

성공하면 `credentials/analytics_token.json`이 생성된다. 이 파일은 Git에 포함하지 않으며 기존 업로드 토큰 `credentials/token.json`과 서로 독립적이다.

## 서버 전송과 최초 역수집

```powershell
scp -i "D:\ms\ssh-key-2026-07-10.key" "D:\ms\shorts-factory-be\credentials\analytics_token.json" ubuntu@168.107.15.146:~/shorts-factory-be/credentials/analytics_token.json
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "chmod 600 shorts-factory-be/credentials/analytics_token.json"
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "cd shorts-factory-be && venv/bin/python -u scripts/collect_performance.py"
```

정상 결과는 `status=success`다. Analytics 최신 날짜가 아직 확정되지 않았거나 한 API만 실패하면 `status=partial`이지만 성공한 공개 통계는 저장된다. 두 데이터 소스가 모두 실패할 때만 종료 코드 1을 반환한다.

## 독립 cron

기존 제작·업로드 cron 행은 그대로 보존하고 다음 행 하나만 추가한다.

```cron
20 2,8,14,20 * * * cd /home/ubuntu/shorts-factory-be && venv/bin/python -u scripts/collect_performance.py >> data/performance.log 2>&1
```

KST 02:20·08:20·14:20·20:20에 공개 통계 스냅샷을 만들고, API가 제공하는 최신 확정일까지 Analytics 지표를 갱신한다. 작업 로그는 기존 `data/cron.log`가 아닌 `data/performance.log`에만 기록한다.

## 확인

```powershell
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "tail -40 shorts-factory-be/data/performance.log"
ssh -i "D:\ms\ssh-key-2026-07-10.key" ubuntu@168.107.15.146 "cd shorts-factory-be && python3 -c \"import json; r=json.load(open('data/reports/performance_latest.json',encoding='utf-8')); print(r['collection']); print(r['summary'])\""
```

## 쇼츠 원본 반복 방지

본문 25초 이상 쇼츠는 고유 원본 4개 이상, 사진별 본문 점유율 최대 25%, 두 원본 교대 반복 없음이 기준이다. 이 검사를 내레이션 생성 전과 실제 합성 시간, 업로드 직전에 적용한다. 예비 카드도 동일 기준이라 사진 두 장만 있는 예전 예비 카드는 더 이상 선택되지 않는다. 유효한 예비 카드가 없으면 최근 실패 대상으로 기록한 뒤 새 후보를 한 번만 더 시도한다.

## 쇼츠 무료 소스 확장

검색 후보에는 Commons 실제 WebM/OGV와 Pexels의 가로 영상이 포함된다. Commons에서 공식 경량 파일을 제공하면 먼저 사용하고 요청이 제한되면 정해진 시간 동안 이 경로를 쉰다. Pexels는 세로 결과를 먼저 사용하며, 가로 결과는 엄격한 검색어 일치 조건을 통과한 후보에 한해 원본 구도를 보존한다. 운영 중 각각 `SHORTS_COMMONS_VIDEO_ENABLED=false`, `SHORTS_PEXELS_WIDE_ENABLED=false`로 검색 확장을 끌 수 있다. 신규 유료 미디어 호출은 추가하지 않는다.

운영자가 원본을 직접 확인한 사진이나 영상을 서버에 전송한 뒤 프로젝트 루트에서 등록한다. 이 명령은 URL을 다운로드하지 않으며 영상 생성·업로드도 하지 않는다. 변형 가능 여부, 파일 단위 권리 및 해당 장면에 나오는 대상을 직접 확인한다. 원본 출처를 확인할 수 없는 영상은 등록하지 않는다.

```bash
venv/bin/python scripts/register_shorts_media.py /tmp/reviewed-ballast.webm \
  --title 'Railway ballast tamper' --subject 'railway ballast' --keyword 'ballast tamping' \
  --source 'https://commons.wikimedia.org/wiki/File:F.E.C._A.A.F._Ballast_Tamper-Regulator.webm' \
  --credit 'Bote Rail' --license 'CC BY 3.0' --license-url 'https://creativecommons.org/licenses/by/3.0/'
```

`--subject`에는 피사체의 한국어/영어 이름을 반복 지정할 수 있고, `--keyword`에는 본문에서 이 장면이 설명해 줄 내용을 등록한다. 실제 대상 자체를 직접 보여주는 경우만 `--opening`을 추가한다. 이 옵션은 자동 오프닝의 기존 검증 조건을 면제하지 않는다. 파일과 권리 기록은 `data/media/registered/`에 저장되어 일반 회차 정리 대상에 포함하지 않는다. Commons 영상과 등록 자료는 저작자·원본·라이선스·편집 여부를 업로드 설명에 남긴다.

첫 연동 확인(2026-12-04): 운영 키의 검색 요청으로 철길 자갈, 점자블록, 전자레인지 문을 비교했다. `ballast tamper`는 Commons 영상 37건, `tactile paving`은 3건, `microwave oven metal mesh`는 0건이었다. 확장 Pexels 검색은 모두 결과가 늘었으나 무관한 검색 결과도 많아서 넓은 검색의 결과 건수를 품질 기준으로 사용하지 않는다.

## 원복

분석 기능을 중지할 때는 crontab에서 `scripts/collect_performance.py` 행 하나만 제거한다. 분석 테이블은 기존 `videos` 테이블과 분리되어 있으므로 자동 제작·업로드 설정이나 작업 파일을 복원할 필요가 없다. 분석 토큰을 폐기하려면 서버와 로컬의 `credentials/analytics_token.json`만 삭제하고 Google 계정의 앱 접근 권한을 취소한다.
