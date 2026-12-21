# 따뜻한 영상 — Windows 설치 파일(.exe) 배포 저장소

따뜻한교회 행사 사진·동영상으로 **1080p 감사 영상(MP4)** 을 만드는 데스크톱 앱입니다.
Tauri 2 + 번들 Python 3.12 + FFmpeg 로 동작하며, **모든 처리는 이 컴퓨터 안에서만** 이루어집니다 (유료 API·외부 업로드 없음).

- 앱 이름: **따뜻한 영상** · 버전 `1.1.0`
- 저장소: **공개(public)** · `zusarang1925-sketch/warm-church-video-maker`
- 설치 파일(로그인 없이 바로 다운로드): [Releases · v1.0.0-build.2](https://github.com/zusarang1925-sketch/warm-church-video-maker/releases/tag/v1.0.0-build.2) 의 `warm-church-video_1.1.0_x64-setup.exe` (약 107MB)
- 웹에서 바로 써 보기(설치 없음 · 폰·PC 브라우저): https://zusarang1925-sketch.github.io/warm-church-bible-2027/video/
- 바탕화면 바로가기: 설치 직후 자동 생성 (NSIS 훅 `windows/hooks.nsh` → `CreateOrUpdateDesktopShortcut`)

### 성도용 설치 안내 (Windows 10/11 64비트)

1. 위 Releases 링크에서 `warm-church-video_1.1.0_x64-setup.exe` 를 내려받아 실행합니다.
2. 처음 실행할 때 파란 화면 **Windows의 PC 보호(SmartScreen)** 가 뜨면 **“추가 정보” → “실행”** 을 누릅니다. (코드 서명 전이라 나오는 안내이며, 바이러스가 아닙니다.)
3. 설치가 끝나면 바탕화면의 **따뜻한 영상** 아이콘으로 실행합니다.
4. 사진·영상은 이 PC 안에서만 처리되고 바깥으로 전송되지 않습니다. 휴대폰에서는 같은 기능을 웹 버전(`/video/`)으로 쓸 수 있습니다.
5. 설치 파일에는 Python·FFmpeg 가 함께 들어 있어 용량이 100MB 안팎입니다.

## 1. 무엇이 들어 있나

| 경로 | 설명 |
|---|---|
| `web/index.html` | 4단계 화면 (담기 → 행사 정보 → 제목·자막 → 만들기·완성). Tauri 브리지 포함 |
| `web/assets/` | 공식 컬러 로고, 글꼴(고운바탕·Noto Sans KR), 포스터, 데모 썸네일 |
| `src-tauri/` | Rust(Tauri 2) 앱. `src/lib.rs` 에 네이티브 커맨드 |
| `src-tauri/engine/` | 영상 엔진(`render_warm_video_v2.py` v3 · `auto_select.py` · `tools/make_bgm.py` · 글꼴 · 로고) |
| `src-tauri/icons/` | 크림 라운드 배경 앱 아이콘 (`icon.ico` 16/32/48/64/128/256 멀티사이즈 + PNG) |
| `src-tauri/windows/hooks.nsh` | NSIS 설치 훅 — 바탕화면 바로가기 자동 생성 |
| `.github/workflows/build-windows.yml` | `windows-latest` 에서 번들 구성 → Tauri NSIS 빌드 → Artifact·Release 업로드 |

빌드 시 워크플로가 내려받는 파일(저장소에는 커밋하지 않음):
- Python 3.12.10 embeddable (`python-3.12.10-embed-amd64.zip`) + `pillow==13.0.0`, `numpy==2.5.4`, `opencv-python-headless==5.1.0.95` → `src-tauri/python/`
- FFmpeg 정적 빌드(`ffmpeg.exe` 1개 파일, gyan.dev essentials) → `src-tauri/binaries/ffmpeg.exe`

## 2. 네이티브 커맨드 (Rust → `web/index.html`)

| 커맨드 | 하는 일 |
|---|---|
| `pick_media_folder` | Windows 네이티브 폴더 선택 대화상자 (rfd) |
| `scan_folder` | 폴더의 사진·동영상 목록 + 미리보기 썸네일(base64 JPEG, EXIF 회전 반영) + 파일 시각 |
| `auto_select` | 번들 OpenCV로 중복·흔들림·노출 자동 선별 (`auto_select.py`) |
| `environment_info` | 번들 파이썬·패키지·FFmpeg 준비 상태 점검 |
| `render_video` | 사용자가 고른 순서 그대로 `render_warm_video_v2.py` 실행 → `바탕화면\따뜻한교회_영상\연도_제목.mp4` |
| `open_in_explorer` / `open_media_file` | 저장 폴더 열기(파일 선택 상태로) / 기본 플레이어로 영상 열기 |

## 3. v3 변경 — 오프닝·엔딩 카드 로고 35~40% 축소

| 카드 | v2 | v3 | 비율 |
|---|--:|--:|--:|
| 오프닝 카드 크림 배지 로고 가로 | 476px | **295px** | −38% |
| 엔딩 카드 로고 가로 | 580px | **360px** | −38% |

- 로고가 작아진 만큼 카드 전체 블록을 아래로 살짝 내려 위·아래 여백을 균형 있게 맞췄습니다 (오프닝 배지 윗선 152px, 엔딩 로고 윗선 190px).
- `index.html` 3단계 ‘오프닝·엔딩 미리보기’ 미니 카드도 같은 비율로 줄였습니다 (오프닝 배지 로고 높이 20→12.5px, 엔딩 로고 22→13.5px).
- 기준 이미지: `downloads/warm-video-v2/opening-card-v3.png`, `ending-card-v3.png`

## 3-1. v1.1.0 변경 — 🤝 AI랑 함께 만들기 (AI 협업 스튜디오)

- 3단계(제목·자막 확인) 오른쪽 위 **🤝 AI랑 함께 만들기** 버튼을 누르면 패널이 열립니다. (서버 0 · API 키 0 · 외부 요청 없음)
  - ① **영상 제목·챕터·자막 협업** — 행사 한 줄 메모·선택한 사진/영상 수·목표 길이·분위기 톤(따뜻함·유쾌함·감동·간결·초신자 친화)을 담은 JSON 프롬프트 자동 생성 → `[프롬프트 복사]` + `[Gemini 열기]` `[ChatGPT 열기]` `[Claude 열기]`
  - ② **AI 답변 붙여넣기 → 영상에 바로 적용** — JSON(코드펜스·한글 키 포함) 또는 `제목:/부제:/챕터:/엔딩:` 라벨 텍스트를 붙여 넣고 `[영상에 바로 적용]` → 오프닝 제목·부제·장면 자막 4개·엔딩 문구·엔딩 부제가 즉시 반영. `[예시 답변 넣기]` 포함
  - ③ **배경 이미지 & BGM 프롬프트** — 행사 주제·분위기 맞춤 16:9 오프닝 이미지 프롬프트(Imagen/ChatGPT/Canva) + 저작권 안전 Suno BGM 프롬프트(무료 플랜 공개·비상업 제한 안내 1줄 포함)
- Rust `RenderRequest` 에 `subtitle`·`ending`·`endingSub` 선택 필드를 더해, AI가 다듬은 **오프닝 부제**(제목 아래 금색 한 줄)와 **엔딩 문구**가 실제 MP4 렌더에도 들어갑니다. 값이 비면 예전 기본 문구 그대로.
- 기준 화면: `downloads/warm-video-v2/ai-collab-v3.png`

## 4. 정직한 적용 범위 (v1.1.0)

- **되는 것**: 네이티브 폴더 선택 · 실제 사진/동영상 목록(썸네일) · 선택·순서 변경 · 제목 3안·자막 4개 자동 뽑기(오프라인 키워드 생성기) · 🤝 AI랑 함께 만들기(프롬프트 생성·답변 파싱·이미지/BGM 프롬프트, 서버·API 키 0) · 자동 선별(번들 OpenCV) · 실제 MP4 렌더(오프닝/엔딩 카드 · 컬러 로고 워터마크 · Ken Burns · 동영상 클립 · 원본 소리 3모드 · 챕터 자막 · 자체 합성 BGM · −16 LUFS) · 완성 경로 표시 · 바로 보기 · 저장 폴더 열기 · 바탕화면 바로가기
- **아직 안 되는 것 / 시안 단계**:
  - 3단계 ‘음악 6곡’ 선택과 ‘내 MP3’ 는 엔진에 아직 연결되지 않아, 렌더에는 엔진 자체 합성 BGM 1곡이 들어갑니다.
  - AI 협업 패널의 **배경 이미지 프롬프트**로 만든 그림은 앱이 자동으로 넣지 않습니다 — 유튜브 썸네일·주보·포스터에 활용하는 용도입니다. (렌더에 들어가는 사진·동영상은 1단계에서 담은 것만)
  - 렌더링 중 진행률은 실제 진행률이 아니라 92%까지 서서히 오르는 대기 표시이며, ‘제작 취소’는 렌더 중 비활성화됩니다.
  - 완성 화면의 미리보기 그림은 데모 포스터(고정 이미지)입니다. 실제 결과는 ‘바로 보기’로 재생됩니다.
  - 촬영 시각 정렬은 EXIF가 아니라 파일 수정 시각 기준입니다(썸네일 방향은 EXIF 회전 반영).
  - 설치 직후 실행 시 Windows SmartScreen 경고가 뜰 수 있습니다(코드 서명 없음 → ‘추가 정보 → 실행’).
  - Python/OpenCV/FFmpeg 번들로 설치 파일 용량이 커집니다(100MB 안팎 예상).

## 5. 로컬에서 빌드하려면 (Windows)

```powershell
npm install -g @tauri-apps/cli@^2
# 워크플로의 "Bundle Python…" · "Bundle FFmpeg…" 단계와 같은 준비를 마친 뒤
tauri build --bundles nsis --ci
# 결과: src-tauri/target/release/bundle/nsis/따뜻한 영상_1.1.0_x64-setup.exe
```

## 6. 수정 규칙

- 교회 주소는 `경기 광주시 양벌로 195-40` 만 표기하고, 옛 행정동 이름이나 해시태그형 교회 명칭은 덧붙이지 않습니다.
- 유료 API·카드 결제 없음. 사진·영상 원본은 바깥으로 나가지 않습니다.
- 글꼴은 SIL Open Font License(OFL) 오픈 글꼴(고운바탕·Noto Sans KR)만 사용합니다.
- 문의: 따뜻한교회 https://warmchurch.org
