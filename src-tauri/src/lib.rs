//! 따뜻한 영상 — 따뜻한교회 감사 영상 만들기 (Tauri 2)
//!
//! · 모든 처리는 이 컴퓨터 안에서만 (외부 통신 없음)
//! · 사진·동영상 폴더 선택(rfd) → 미리보기 썸네일 생성(image crate, EXIF 회전 반영)
//! · 영상 엔진: 번들된 Python 3.12(Pillow·NumPy·OpenCV) + FFmpeg 로 D:\\...\\따뜻한교회_영상\\*.mp4 생성

use std::collections::hash_map::DefaultHasher;
use std::fs;
use std::hash::{Hash, Hasher};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

use base64::Engine as _;
use image::{ImageDecoder, ImageEncoder};
use serde::{Deserialize, Serialize};
use tauri::Manager;

const IMG_EXT: &[&str] = &["jpg", "jpeg", "png", "webp", "bmp", "gif"];
const VID_EXT: &[&str] = &["mp4", "mov", "m4v", "mkv", "webm", "avi"];
const OUTPUT_FOLDER: &str = "따뜻한교회_영상";

// ───────────────────────────── 공통 유틸 ─────────────────────────────

fn b64(bytes: &[u8]) -> String {
    base64::engine::general_purpose::STANDARD.encode(bytes)
}

#[cfg(windows)]
fn hide_console(cmd: &mut Command) {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    cmd.creation_flags(CREATE_NO_WINDOW);
}

#[cfg(not(windows))]
fn hide_console(_cmd: &mut Command) {}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

fn copy_dir_all(src: &Path, dst: &Path) -> std::io::Result<()> {
    fs::create_dir_all(dst)?;
    for entry in fs::read_dir(src)? {
        let entry = entry?;
        let ty = entry.file_type()?;
        let to = dst.join(entry.file_name());
        if ty.is_dir() {
            copy_dir_all(&entry.path(), &to)?;
        } else {
            fs::copy(entry.path(), &to)?;
        }
    }
    Ok(())
}

/// 번들된 렌더 엔진(스크립트·글꼴·로고)을 쓰기 가능한 앱 데이터 폴더로 복사해서 준비.
fn engine_dir(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let res = app
        .path()
        .resource_dir()
        .map_err(|e| format!("앱 리소스 폴더를 찾지 못했어요: {e}"))?
        .join("engine");
    let dst = app
        .path()
        .app_local_data_dir()
        .map_err(|e| format!("앱 데이터 폴더를 찾지 못했어요: {e}"))?
        .join("engine");
    if !dst.join("render_warm_video_v2.py").is_file() {
        copy_dir_all(&res, &dst).map_err(|e| format!("렌더 엔진을 준비하지 못했어요: {e}"))?;
    }
    Ok(dst)
}

/// 번들된 Python(python/python.exe) 우선, 없으면 시스템 파이썬.
fn python_cmd(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    if let Ok(res) = app.path().resource_dir() {
        let bundled = res.join("python").join("python.exe");
        if bundled.is_file() {
            return Ok(bundled);
        }
    }
    for name in ["python", "python3", "py"] {
        let mut c = Command::new(name);
        c.arg("--version");
        hide_console(&mut c);
        if c.output().map(|o| o.status.success()).unwrap_or(false) {
            return Ok(PathBuf::from(name));
        }
    }
    Err("이 컴퓨터에서 파이썬을 찾지 못했어요. 앱을 다시 설치해 주세요.".into())
}

fn ffmpeg_exe(app: &tauri::AppHandle) -> PathBuf {
    if let Ok(res) = app.path().resource_dir() {
        let p = res.join("binaries").join("ffmpeg.exe");
        if p.is_file() {
            return p;
        }
    }
    PathBuf::from("ffmpeg")
}

/// 자식 프로세스 PATH 맨 앞에 앱이 번들한 ffmpeg 폴더를 넣는다.
fn with_ffmpeg_path(cmd: &mut Command, ffmpeg: &Path) {
    let mut paths: Vec<PathBuf> = Vec::new();
    if let Some(dir) = ffmpeg.parent() {
        if !dir.as_os_str().is_empty() {
            paths.push(dir.to_path_buf());
        }
    }
    if let Ok(existing) = std::env::var("PATH") {
        paths.extend(std::env::split_paths(&existing));
    }
    if let Ok(joined) = std::env::join_paths(paths) {
        cmd.env("PATH", joined);
    }
    cmd.env("PYTHONUTF8", "1");
    cmd.env("PYTHONIOENCODING", "utf-8");
}

fn tail_chars(s: &str, n: usize) -> String {
    let chars: Vec<char> = s.chars().collect();
    if chars.len() <= n {
        s.to_string()
    } else {
        chars[chars.len() - n..].iter().collect()
    }
}

// ───────────────────────────── 1) 폴더 선택 ─────────────────────────────

#[tauri::command]
async fn pick_media_folder() -> Option<String> {
    let folder = rfd::AsyncFileDialog::new()
        .set_title("행사 사진·동영상 폴더 선택")
        .pick_folder()
        .await;
    folder.map(|f| f.path().to_string_lossy().into_owned())
}

// ───────────────────────────── 2) 폴더 스캔·썸네일 ─────────────────────────────

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct MediaFile {
    path: String,
    name: String,
    kind: String,
    bytes: u64,
    modified_ms: u64,
    thumb: String,
    width: u32,
    height: u32,
    duration: f64,
}

fn video_placeholder() -> String {
    let svg = r##"<svg xmlns="http://www.w3.org/2000/svg" width="360" height="225"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#1A3023"/><stop offset="1" stop-color="#3D6449"/></linearGradient></defs><rect width="360" height="225" fill="url(#g)"/><circle cx="180" cy="112" r="34" fill="rgba(250,247,240,.92)"/><polygon points="170,94 170,130 202,112" fill="#284B36"/></svg>"##;
    format!("data:image/svg+xml;base64,{}", b64(svg.as_bytes()))
}

fn probe_duration(ffmpeg: &Path, path: &Path) -> f64 {
    let mut c = Command::new(ffmpeg);
    c.args(["-hide_banner", "-i"]).arg(path);
    hide_console(&mut c);
    if let Ok(o) = c.output() {
        let s = String::from_utf8_lossy(&o.stderr);
        if let Some(i) = s.find("Duration:") {
            let t = s[i + 9..].trim_start();
            let hms: String = t
                .chars()
                .take_while(|ch| ch.is_ascii_digit() || *ch == '.' || *ch == ':')
                .collect();
            let parts: Vec<&str> = hms.split(':').collect();
            if parts.len() == 3 {
                let h: f64 = parts[0].parse().unwrap_or(0.0);
                let m: f64 = parts[1].parse().unwrap_or(0.0);
                let sec: f64 = parts[2].parse().unwrap_or(0.0);
                return h * 3600.0 + m * 60.0 + sec;
            }
        }
    }
    0.0
}

fn video_thumb(ffmpeg: &Path, path: &Path) -> Option<String> {
    let dir = std::env::temp_dir().join("warm-video-thumbs");
    fs::create_dir_all(&dir).ok()?;
    let mut hasher = DefaultHasher::new();
    path.to_string_lossy().hash(&mut hasher);
    let key = hasher.finish();
    let out = dir.join(format!("{key}.jpg"));
    let mut c = Command::new(ffmpeg);
    c.args(["-hide_banner", "-loglevel", "error", "-y", "-ss", "0.5", "-i"])
        .arg(path)
        .args(["-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "6"])
        .arg(&out);
    hide_console(&mut c);
    let ok = c.output().map(|o| o.status.success()).unwrap_or(false);
    if ok && out.is_file() {
        let bytes = fs::read(&out).ok()?;
        let _ = fs::remove_file(&out);
        return Some(format!("data:image/jpeg;base64,{}", b64(&bytes)));
    }
    None
}

fn image_thumb(path: &Path) -> Option<(String, u32, u32)> {
    let reader = image::ImageReader::open(path).ok()?.with_guessed_format().ok()?;
    let mut decoder = reader.into_decoder().ok()?;
    let orientation = decoder.orientation().unwrap_or(image::metadata::Orientation::NoTransforms);
    let mut img = image::DynamicImage::from_decoder(decoder).ok()?;
    img.apply_orientation(orientation);
    let (w, h) = (img.width(), img.height());
    let thumb = img.thumbnail(360, 270).to_rgb8();
    let mut cursor = std::io::Cursor::new(Vec::new());
    let encoder = image::codecs::jpeg::JpegEncoder::new_with_quality(&mut cursor, 76);
    thumb.write_with_encoder(encoder).ok()?;
    let bytes = cursor.into_inner();
    Some((format!("data:image/jpeg;base64,{}", b64(&bytes)), w, h))
}

#[tauri::command]
async fn scan_folder(app: tauri::AppHandle, path: String) -> Result<Vec<MediaFile>, String> {
    tauri::async_runtime::spawn_blocking(move || do_scan_folder(app, path))
        .await
        .map_err(|e| format!("폴더를 읽다가 오류가 났어요: {e}"))?
}

fn do_scan_folder(app: tauri::AppHandle, path: String) -> Result<Vec<MediaFile>, String> {
    let dir = Path::new(&path);
    if !dir.is_dir() {
        return Err(format!("폴더를 열 수 없어요: {path}"));
    }
    let ffmpeg = ffmpeg_exe(&app);
    let mut out: Vec<MediaFile> = Vec::new();
    let entries = fs::read_dir(dir).map_err(|e| format!("폴더를 읽지 못했어요: {e}"))?;
    for entry in entries.flatten() {
        let p = entry.path();
        if !p.is_file() {
            continue;
        }
        let name = entry.file_name().to_string_lossy().into_owned();
        let ext = p
            .extension()
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .to_lowercase();
        let meta = match entry.metadata() {
            Ok(m) => m,
            Err(_) => continue,
        };
        let modified_ms = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);
        let bytes = meta.len();
        if IMG_EXT.contains(&ext.as_str()) {
            if let Some((thumb, w, h)) = image_thumb(&p) {
                out.push(MediaFile {
                    path: p.to_string_lossy().into_owned(),
                    name,
                    kind: "photo".into(),
                    bytes,
                    modified_ms,
                    thumb,
                    width: w,
                    height: h,
                    duration: 0.0,
                });
            }
        } else if VID_EXT.contains(&ext.as_str()) {
            let thumb = video_thumb(&ffmpeg, &p).unwrap_or_else(video_placeholder);
            let duration = probe_duration(&ffmpeg, &p);
            out.push(MediaFile {
                path: p.to_string_lossy().into_owned(),
                name,
                kind: "video".into(),
                bytes,
                modified_ms,
                thumb,
                width: 0,
                height: 0,
                duration,
            });
        }
    }
    out.sort_by(|a, b| a.modified_ms.cmp(&b.modified_ms).then_with(|| a.name.cmp(&b.name)));
    Ok(out)
}

// ───────────────────────────── 3) 환경 점검 ─────────────────────────────

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct EnvInfo {
    ffmpeg: bool,
    python: bool,
    python_version: String,
    render_ready: bool,
    auto_select_ready: bool,
    detail: String,
}

#[tauri::command]
fn environment_info(app: tauri::AppHandle) -> EnvInfo {
    let res = app.path().resource_dir().ok();
    let ff = res.as_ref().map(|r| r.join("binaries").join("ffmpeg.exe"));
    let py = res.as_ref().map(|r| r.join("python").join("python.exe"));
    let ffmpeg_ok = ff.as_ref().map(|p| p.is_file()).unwrap_or(false);
    let python_ok = py.as_ref().map(|p| p.is_file()).unwrap_or(false);
    let mut py_ver = String::new();
    let mut render_ready = false;
    let mut auto_ready = false;
    if python_ok {
        if let Some(py_path) = &py {
            let mut c = Command::new(py_path);
            c.args(["-c", "import sys;print(sys.version.split()[0])"]);
            hide_console(&mut c);
            if let Ok(o) = c.output() {
                py_ver = String::from_utf8_lossy(&o.stdout).trim().to_string();
            }
            let mut c = Command::new(py_path);
            c.args(["-c", "import PIL, numpy"]);
            hide_console(&mut c);
            render_ready = ffmpeg_ok && c.output().map(|o| o.status.success()).unwrap_or(false);
            let mut c = Command::new(py_path);
            c.args(["-c", "import cv2"]);
            hide_console(&mut c);
            auto_ready = c.output().map(|o| o.status.success()).unwrap_or(false);
        }
    }
    let detail = if render_ready {
        format!("번들 파이썬 {py_ver} · FFmpeg 준비 완료")
    } else if !python_ok {
        "번들 파이썬을 찾지 못했어요".to_string()
    } else if !ffmpeg_ok {
        "FFmpeg를 찾지 못했어요".to_string()
    } else {
        "파이썬 패키지(Pillow·NumPy)를 불러오지 못했어요".to_string()
    };
    EnvInfo {
        ffmpeg: ffmpeg_ok,
        python: python_ok,
        python_version: py_ver,
        render_ready,
        auto_select_ready: auto_ready,
        detail,
    }
}

// ───────────────────────────── 4) 자동 선별 ─────────────────────────────

#[tauri::command]
async fn auto_select(app: tauri::AppHandle, folder: String) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || do_auto_select(app, folder))
        .await
        .map_err(|e| format!("자동 선별 중 오류: {e}"))?
}

fn do_auto_select(app: tauri::AppHandle, folder: String) -> Result<serde_json::Value, String> {
    let engine = engine_dir(&app)?;
    let python = python_cmd(&app)?;
    let out = app
        .path()
        .app_local_data_dir()
        .map_err(|e| e.to_string())?
        .join("auto-select-report.json");
    let _ = fs::remove_file(&out);
    let mut c = Command::new(&python);
    c.arg(engine.join("auto_select.py"))
        .arg("--folder")
        .arg(&folder)
        .arg("--out")
        .arg(&out)
        .arg("--quiet");
    c.current_dir(&engine);
    with_ffmpeg_path(&mut c, &ffmpeg_exe(&app));
    hide_console(&mut c);
    let o = c
        .output()
        .map_err(|e| format!("자동 선별을 실행하지 못했어요: {e}"))?;
    if !o.status.success() || !out.is_file() {
        let err = String::from_utf8_lossy(&o.stderr);
        return Err(format!(
            "자동 선별이 실패했어요: {}",
            tail_chars(err.trim(), 300)
        ));
    }
    let txt = fs::read_to_string(&out).map_err(|e| e.to_string())?;
    serde_json::from_str(&txt).map_err(|e| format!("자동 선별 결과를 읽지 못했어요: {e}"))
}

// ───────────────────────────── 5) 영상 렌더 ─────────────────────────────

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct ChapterIn {
    text: String,
    photos: [usize; 2],
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct RenderRequest {
    media: Vec<String>,
    event_name: String,
    date: String,
    title: String,
    chapters: Vec<ChapterIn>,
    sound: String,
    logo: bool,
    // v1.1.0(AI 협업): 선택 필드 — 없으면 예전 기본 문구를 그대로 씁니다.
    #[serde(default)]
    subtitle: Option<String>,
    #[serde(default)]
    ending: Option<String>,
    #[serde(default)]
    ending_sub: Option<String>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct RenderResult {
    output: String,
    size_mb: f64,
    total_scenes: usize,
}

fn sanitize_file_part(s: &str, max_chars: usize) -> String {
    let mut out = String::new();
    for ch in s.chars() {
        if out.chars().count() >= max_chars {
            break;
        }
        if ch.is_control() || "\\/:*?\"<>|".contains(ch) {
            continue;
        }
        out.push(ch);
    }
    let cleaned = out.trim().trim_matches('.').trim().to_string();
    cleaned
}

fn unique_output_path(dir: &Path, title: &str, date: &str) -> PathBuf {
    let year = date.chars().take(4).filter(|c| c.is_ascii_digit()).collect::<String>();
    let year = if year.len() == 4 { year } else { "영상".to_string() };
    let t = sanitize_file_part(title, 44);
    let t = if t.is_empty() { "따뜻한 영상".to_string() } else { t };
    let mut base = format!("{year}_{t}");
    let mut candidate = dir.join(format!("{base}.mp4"));
    let mut n = 2;
    while candidate.exists() {
        base = format!("{year}_{t} ({n})");
        candidate = dir.join(format!("{base}.mp4"));
        n += 1;
    }
    candidate
}

#[tauri::command]
async fn render_video(
    app: tauri::AppHandle,
    request: RenderRequest,
) -> Result<RenderResult, String> {
    tauri::async_runtime::spawn_blocking(move || do_render(app, request))
        .await
        .map_err(|e| format!("영상 만들기 중 오류: {e}"))?
}

fn do_render(app: tauri::AppHandle, req: RenderRequest) -> Result<RenderResult, String> {
    if req.media.is_empty() {
        return Err("영상에 넣을 사진·동영상이 없습니다".into());
    }
    let engine = engine_dir(&app)?;
    let python = python_cmd(&app)?;
    let ffmpeg = ffmpeg_exe(&app);

    let data_dir = app
        .path()
        .app_local_data_dir()
        .map_err(|e| format!("앱 데이터 폴더를 찾지 못했어요: {e}"))?;
    let work = data_dir.join("render-work").join(format!("run_{}", now_ms()));
    fs::create_dir_all(&work).map_err(|e| format!("작업 폴더를 만들지 못했어요: {e}"))?;

    let media_list_path = work.join("media.json");
    fs::write(
        &media_list_path,
        serde_json::to_string(&req.media).map_err(|e| e.to_string())?,
    )
    .map_err(|e| format!("장면 목록을 저장하지 못했어요: {e}"))?;

    let chapters: Vec<serde_json::Value> = req
        .chapters
        .iter()
        .map(|c| serde_json::json!({ "text": c.text, "photos": [c.photos[0], c.photos[1]] }))
        .collect();
    let subtitle = req.subtitle.clone().unwrap_or_default().trim().to_string();
    let ending = match req.ending.clone() {
        Some(s) if !s.trim().is_empty() => s.trim().to_string(),
        _ => "함께 예배하고, 함께 사랑하며,\n함께 걸어갑니다.".to_string(),
    };
    let ending_sub = match req.ending_sub.clone() {
        Some(s) if !s.trim().is_empty() => s.trim().to_string(),
        _ => "은혜의 순간을 기억합니다.".to_string(),
    };
    let event = serde_json::json!({
        "event_name": req.event_name.clone(),
        "title": req.title.clone(),
        "subtitle": subtitle,
        "date": req.date.clone(),
        "church": "따뜻한교회",
        "ending": ending,
        "ending_sub": ending_sub,
        "opening_seconds": 3.5,
        "ending_seconds": 4.5,
        "zoom": 1.04,
        "chapters": chapters
    });
    let event_path = work.join("event.json");
    fs::write(
        &event_path,
        serde_json::to_string_pretty(&event).map_err(|e| e.to_string())?,
    )
    .map_err(|e| format!("행사 정보를 저장하지 못했어요: {e}"))?;

    let desktop = app
        .path()
        .desktop_dir()
        .map_err(|e| format!("바탕화면 폴더를 찾지 못했어요: {e}"))?;
    let out_dir = desktop.join(OUTPUT_FOLDER);
    fs::create_dir_all(&out_dir).map_err(|e| format!("저장 폴더를 만들지 못했어요: {e}"))?;
    let out_path = unique_output_path(&out_dir, &req.title, &req.date);

    let first_parent = Path::new(&req.media[0])
        .parent()
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| out_dir.clone());
    let sound = match req.sound.as_str() {
        "low" | "high" => req.sound.as_str(),
        _ => "off",
    };

    let mut c = Command::new(&python);
    c.arg(engine.join("render_warm_video_v2.py"))
        .arg("--media")
        .arg(&first_parent)
        .arg("--media-list")
        .arg(&media_list_path)
        .arg("--event-json")
        .arg(&event_path)
        .arg("--out")
        .arg(&out_path)
        .arg("--sound")
        .arg(sound)
        .arg("--workdir")
        .arg(&work)
        .arg("--report-json")
        .arg(work.join("report.json"));
    if !req.logo {
        c.arg("--no-logo");
    }
    c.current_dir(&engine);
    with_ffmpeg_path(&mut c, &ffmpeg);
    hide_console(&mut c);

    let o = c
        .output()
        .map_err(|e| format!("영상 엔진을 실행하지 못했어요: {e}"))?;
    if !o.status.success() || !out_path.is_file() {
        let err = String::from_utf8_lossy(&o.stderr);
        let out = String::from_utf8_lossy(&o.stdout);
        let detail = if err.trim().is_empty() {
            tail_chars(out.trim(), 600)
        } else {
            tail_chars(err.trim(), 600)
        };
        return Err(format!(
            "영상 엔진이 멈췄어요 (exit {}).\n{}",
            o.status.code().unwrap_or(-1),
            detail
        ));
    }

    let size_bytes = fs::metadata(&out_path).map(|m| m.len()).unwrap_or(0);
    let _ = fs::remove_dir_all(&work);

    Ok(RenderResult {
        output: out_path.to_string_lossy().into_owned(),
        size_mb: (size_bytes as f64) / 1_048_576.0,
        total_scenes: req.media.len(),
    })
}

// ───────────────────────────── 6) 폴더·파일 열기 ─────────────────────────────

fn run_quiet(mut cmd: Command) -> Result<(), String> {
    hide_console(&mut cmd);
    cmd.spawn()
        .map(|_| ())
        .map_err(|e| format!("열지 못했어요: {e}"))
}

#[tauri::command]
fn open_in_explorer(app: tauri::AppHandle, path: Option<String>) -> Result<(), String> {
    let target: PathBuf = match path {
        Some(p) if Path::new(&p).exists() => PathBuf::from(p),
        _ => {
            let desktop = app
                .path()
                .desktop_dir()
                .map_err(|e| format!("바탕화면 폴더를 찾지 못했어요: {e}"))?;
            let dir = desktop.join(OUTPUT_FOLDER);
            fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
            dir
        }
    };
    #[cfg(windows)]
    {
        let mut c = Command::new("explorer");
        if target.is_dir() {
            c.arg(&target);
        } else {
            c.arg(format!("/select,{}", target.to_string_lossy()));
        }
        run_quiet(c)
    }
    #[cfg(not(windows))]
    {
        let mut c = Command::new("xdg-open");
        c.arg(&target);
        run_quiet(c)
    }
}

#[tauri::command]
fn open_media_file(path: String) -> Result<(), String> {
    if !Path::new(&path).is_file() {
        return Err("영상 파일을 찾지 못했어요".into());
    }
    #[cfg(windows)]
    {
        let mut c = Command::new("cmd");
        c.args(["/C", "start", "", path.as_str()]);
        run_quiet(c)
    }
    #[cfg(not(windows))]
    {
        let mut c = Command::new("xdg-open");
        c.arg(&path);
        run_quiet(c)
    }
}

// ───────────────────────────── run ─────────────────────────────

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![
            pick_media_folder,
            scan_folder,
            environment_info,
            auto_select,
            render_video,
            open_in_explorer,
            open_media_file
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
