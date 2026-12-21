#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
따뜻한 영상 v2 — 핵심 FFmpeg 영상 엔진 (0원 · 로컬 전용 · 유료 API/외부 업로드 없음)

  사진 + 동영상 클립이 섞인 폴더 + 행사 정보(JSON) + BGM  →  1920x1080 30fps MP4

  v1 프로토타입에서 새로 들어간 것
    · 공식 컬러 로고 원본(assets/warm-church-logo-color.png, .ai 에서 추출한 투명 PNG)
        - 오프닝 카드 : 어두운 올리브 배경 위 **라운드 크림 배지** 안에 컬러 로고 그대로
        - 우상단 워터마크 : 사진 장면에만 **라운드 크림 배지 + 소프트 그림자** (투명도 94%)
        - 엔딩 카드 : 크림 배경 위 컬러 로고 그대로
    · 실제 동영상 클립(.mp4/.mov/...) 합류 — 1080p30 규격으로 스케일, 세로 영상은 블러 배경 + 중앙 원본
    · 원본 동영상 소리 3모드 — off(끄기) / low(작게 −18dB + BGM 덕킹) / high(크게)
    · 구간(청크) 분할 렌더링 — 6~8장 단위 청크로 xfade 렌더 → concat → 최종 자막·로고·오디오
    · auto_select.py 연동 — 무작위 사진에서 자동 선별된 베스트 컷만 렌더 (--auto-select / --select-json)

  사용 예
    python3 render_warm_video_v2.py \
        --media sample/demo-media --auto-select \
        --event-json sample/event-v2.json \
        --bgm sample/bgm/warm_pad_piano_72bpm.wav \
        --sound low --total-seconds 33 --chunk-size 6 \
        --out demo-warm-video-v2-1080p.mp4 --report-json render_report_v2.json
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

HERE = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(HERE, "assets", "fonts")
LOGO_COLOR = os.path.join(HERE, "assets", "warm-church-logo-color.png")
F_GB_R = os.path.join(FONT_DIR, "GowunBatang-Regular.ttf")
F_GB_B = os.path.join(FONT_DIR, "GowunBatang-Bold.ttf")
F_NS_R = os.path.join(FONT_DIR, "NotoSansKR-400.ttf")
F_NS_M = os.path.join(FONT_DIR, "NotoSansKR-500.ttf")
F_NS_B = os.path.join(FONT_DIR, "NotoSansKR-700.ttf")

W, H, FPS = 1920, 1080, 30
PW, PH = 2560, 1440                 # Ken Burns 작업판(1.33x)
CW, CH = 2560, 1440                 # 카드 작업판
CREAM = (250, 247, 240)
OLIVE = (40, 75, 54)                # #284B36
OLIVE_DEEP = (26, 48, 35)
GOLD = (150, 111, 51)               # #966F33
GOLD_LIGHT = (226, 197, 138)

IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic"}
VID_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}

FF_ENV = os.environ.copy()
WM_MARGIN = 26                      # 워터마크 배지 그림자 여백(px)
CLIP_TIMESCALE = "30000"


# ════════════════════════════════════════════════════════════════════════
#  작은 유틸
# ════════════════════════════════════════════════════════════════════════
def run(cmd, quiet=False):
    if not quiet:
        print("  $", " ".join(str(c) for c in cmd[:6]), "…" if len(cmd) > 6 else "")
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=FF_ENV)
    if p.returncode != 0:
        tail = "\n".join(p.stderr.strip().splitlines()[-14:])
        raise RuntimeError(f"명령 실패 (exit {p.returncode}):\n{tail}")
    return p.stderr


def setup_fontconfig(work):
    conf = os.path.join(work, "fonts.conf")
    with open(conf, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
                "<fontconfig>\n"
                f"  <dir>{FONT_DIR}</dir>\n"
                f"  <cachedir>{os.path.join(work, 'fc_cache')}</cachedir>\n"
                "</fontconfig>\n")
    FF_ENV["FONTCONFIG_FILE"] = conf
    return conf


def fmt_kr_date(d):
    m = re.match(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", (d or "").strip())
    if not m:
        return d or ""
    return f"{m.group(1)}년 {int(m.group(2))}월 {int(m.group(3))}일"


def wrap_text(draw, text, font, max_w):
    out, cur = [], ""
    for word in text.split():
        trial = (cur + " " + word).strip()
        if draw.textlength(trial, font=font) <= max_w:
            cur = trial
        else:
            if cur:
                out.append(cur)
            if draw.textlength(word, font=font) <= max_w:
                cur = word
            else:
                chunk = ""
                for ch in word:
                    if draw.textlength(chunk + ch, font=font) > max_w and chunk:
                        out.append(chunk); chunk = ""
                    chunk += ch
                cur = chunk
    if cur:
        out.append(cur)
    return out


def wrap_balanced(draw, text, font, max_w):
    if draw.textlength(text, font=font) <= max_w:
        return [text]
    words = text.split()
    best = None
    for i in range(1, len(words)):
        l1, l2 = " ".join(words[:i]), " ".join(words[i:])
        w1, w2 = draw.textlength(l1, font=font), draw.textlength(l2, font=font)
        if max(w1, w2) <= max_w:
            score = abs(w1 - w2)
            if best is None or score < best[0]:
                best = (score, [l1, l2])
    return best[1] if best else wrap_text(draw, text, font, max_w)


def probe_video(path):
    info = dict(duration=None, width=None, height=None, has_audio=False, creation_time=None)
    try:
        p = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,width,height:stream_tags=creation_time",
             "-of", "json", path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        j = json.loads(p.stdout or "{}")
        dur = (j.get("format") or {}).get("duration")
        info["duration"] = round(float(dur), 3) if dur else 0.0
        for s in j.get("streams") or []:
            if s.get("codec_type") == "video" and info["width"] is None:
                info["width"], info["height"] = s.get("width"), s.get("height")
                ct = (s.get("tags") or {}).get("creation_time")
                if ct:
                    info["creation_time"] = ct
            if s.get("codec_type") == "audio":
                info["has_audio"] = True
    except Exception as e:
        info["probe_error"] = str(e)
    return info


# ════════════════════════════════════════════════════════════════════════
#  0) 공식 컬러 로고 (.ai → 투명 PNG) — 배지·워터마크·엔딩
# ════════════════════════════════════════════════════════════════════════
def _color_logo(width):
    im = Image.open(LOGO_COLOR).convert("RGBA")
    bbox = im.getchannel("A").getbbox()
    im = im.crop(bbox)
    h = round(im.height * width / im.width)
    return im.resize((width, h), Image.LANCZOS)


def _logo_badge(logo_w, pad_x=None, pad_y=None, radius=None, bg=CREAM, shadow=True, border=GOLD_LIGHT):
    """컬러 로고를 크림색 라운드 배지에 담아 RGBA 로 반환 (어두운 배경·사진 위에서도 또렷)."""
    logo = _color_logo(logo_w)
    if pad_x is None:
        pad_x = round(logo_w * 0.105)
    if pad_y is None:
        pad_y = round(logo_w * 0.068)
    bw, bh = logo.width + pad_x * 2, logo.height + pad_y * 2
    if radius is None:
        radius = round(bh * 0.24)
    margin = WM_MARGIN if shadow else 0
    canvas = Image.new("RGBA", (bw + margin * 2, bh + margin * 2), (0, 0, 0, 0))
    if shadow:
        sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        sd = ImageDraw.Draw(sh)
        sd.rounded_rectangle([margin, margin + 7, margin + bw, margin + bh + 7], radius=radius, fill=(0, 0, 0, 135))
        sh = sh.filter(ImageFilter.GaussianBlur(13))
        canvas.alpha_composite(sh)
    card = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    cd.rounded_rectangle([0, 0, bw - 1, bh - 1], radius=radius, fill=bg + (255,),
                         outline=(border[0], border[1], border[2], 140), width=max(1, round(logo_w * 0.007)))
    card.alpha_composite(logo, (pad_x, pad_y))
    canvas.alpha_composite(card, (margin, margin))
    return canvas


def make_watermark_color(out_path, logo_w=176):
    """오른쪽 위 워터마크 — 라운드 크림 배지 위 컬러 로고, 투명도 94%."""
    badge = _logo_badge(logo_w, pad_x=20, pad_y=13, radius=18, shadow=True)
    arr = np.asarray(badge, np.float32).copy()
    arr[..., 3] *= 0.94
    Image.fromarray(arr.astype(np.uint8), "RGBA").save(out_path)
    return out_path


# ════════════════════════════════════════════════════════════════════════
#  1) 미디어 스캔 (사진 EXIF + 동영상 ffprobe) · 자동 선별 연동
# ════════════════════════════════════════════════════════════════════════
@dataclass
class Media:
    path: str
    kind: str                       # photo | video
    sort_kind: str = "mtime"        # exif | mtime | unknown
    when: float = float("inf")
    duration: float = 0.0           # video 길이(초)
    has_audio: bool = False
    w: int = 0
    h: int = 0
    orientation: str = ""
    selected: bool = True
    auto_badge: str = None
    quality_score: float = None
    dur_sec: float = 0.0            # 타임라인에서 이 장면이 차지하는 길이
    frames: int = 0


def scan_media(folder, paths=None):
    """paths 가 주어지면(= --media-list) 그 순서 그대로, 없으면 폴더를 촬영시각 순으로 정렬."""
    items = []
    sources = list(paths) if paths is not None else [os.path.join(folder, n) for n in sorted(os.listdir(folder))]
    for p in sources:
        name = os.path.basename(p)
        if not os.path.isfile(p):
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext in IMG_EXT:
            when, kind = None, "unknown"
            try:
                with Image.open(p) as im:
                    ex = im.getexif()
                    raw = ex.get(36867) or ex.get(306)
                    if raw:
                        try:
                            when = time.mktime(time.strptime(str(raw)[:19], "%Y:%m:%d %H:%M:%S")); kind = "exif"
                        except Exception:
                            pass
                    w0, h0 = im.size
            except Exception as e:
                print(f"  ! 열 수 없는 파일 건너뜀: {name} ({e})")
                continue
            if when is None:
                when = os.path.getmtime(p); kind = "mtime"
            it = Media(path=p, kind="photo", sort_kind=kind, when=when, w=w0, h=h0,
                       orientation="portrait" if h0 > w0 * 1.05 else "landscape")
        elif ext in VID_EXT:
            info = probe_video(p)
            when = os.path.getmtime(p); kind = "mtime"
            ct = info.get("creation_time")
            if ct:
                try:
                    when = time.mktime(time.strptime(ct[:19], "%Y-%m-%dT%H:%M:%S")); kind = "video-created"
                except Exception:
                    pass
            w0, h0 = info.get("width") or 0, info.get("height") or 0
            it = Media(path=p, kind="video", sort_kind=kind, when=when, duration=info.get("duration") or 0.0,
                       has_audio=bool(info.get("has_audio")), w=w0, h=h0,
                       orientation="portrait" if (h0 and h0 > w0 * 1.05) else "landscape")
        else:
            continue
        items.append(it)
    if paths is None:
        items.sort(key=lambda m: (m.when, m.path))
    return items


def apply_auto_select(media, args):
    """auto_select.py 를 돌리거나 저장된 보고서를 읽어 selected/badge/quality 를 채운다."""
    report = None
    if args.select_json:
        report = json.load(open(args.select_json, encoding="utf-8"))
    elif args.auto_select:
        sys.path.insert(0, HERE)
        import auto_select
        report = auto_select.analyze_folder(args.media, None, verbose=True)
        if args.auto_report_out:
            with open(args.auto_report_out, "w", encoding="utf-8") as f:
                json.dump(report, f, ensure_ascii=False, indent=2)
            print(f"  · 자동 선별 보고서 저장: {args.auto_report_out}")
    if report is None:
        return None
    by_name = {it["file"]: it for it in report["items"]}
    for m in media:
        r = by_name.get(os.path.basename(m.path))
        if r is None:
            continue
        m.selected = bool(r.get("selected", True))
        m.auto_badge = r.get("badge")
        m.quality_score = r.get("quality_score")
        m.auto_reason = r.get("primary_reason")
    return report


# ════════════════════════════════════════════════════════════════════════
#  2) 사진 → 2560x1440 작업판 (가로: 꽉 채워 크롭 / 세로: 블러 배경 + 중앙 원본)
# ════════════════════════════════════════════════════════════════════════
def cover_resize(im, tw, th):
    return ImageOps.fit(im.convert("RGB"), (tw, th), method=Image.LANCZOS, centering=(0.5, 0.5))


def make_plate(m: Media, out_path):
    src = Image.open(m.path)
    src = ImageOps.exif_transpose(src).convert("RGB")
    w, h = src.size
    m.w, m.h = w, h
    ratio = w / h
    if ratio >= 0.95:
        plate = cover_resize(src, PW, PH)
        m.orientation = "landscape"
    else:
        m.orientation = "portrait"
        bg = cover_resize(src, PW, PH).filter(ImageFilter.GaussianBlur(radius=64))
        bg = Image.blend(bg, Image.new("RGB", bg.size, (18, 26, 20)), 0.32)
        fg_h = PH
        fg_w = max(1, round(fg_h * w / h))
        fg = src.resize((fg_w, fg_h), Image.LANCZOS)
        shadow = Image.new("RGBA", (PW, PH), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        pad = 26
        sd.rectangle([(PW - fg_w) // 2 - pad, pad, (PW + fg_w) // 2 + pad, PH - pad + 30], fill=(0, 0, 0, 170))
        shadow = shadow.filter(ImageFilter.GaussianBlur(46))
        base = bg.convert("RGBA")
        base.alpha_composite(shadow)
        base.alpha_composite(fg.convert("RGBA"), ((PW - fg_w) // 2, 0))
        plate = base.convert("RGB")
    arr = np.asarray(plate, np.float32) / 255.0
    yy, xx = np.mgrid[0:PH, 0:PW].astype(np.float32)
    d = np.sqrt(((xx - PW / 2) / (PW / 2)) ** 2 + ((yy - PH / 2) / (PH / 2)) ** 2)
    vig = np.clip(1.0 - 0.16 * np.clip(d - 0.55, 0, 1) ** 1.5, 0, 1)[..., None]
    arr = np.clip(arr * vig, 0, 1)
    arr = np.clip(arr * np.array([1.015, 1.0, 0.975], np.float32), 0, 1)
    Image.fromarray((arr * 255).astype(np.uint8)).save(out_path, quality=95, subsampling=1)
    return out_path


# ════════════════════════════════════════════════════════════════════════
#  3) 카드·그라데이션 (2배 슈퍼샘플링 3840x2160 → 2560x1440)
# ════════════════════════════════════════════════════════════════════════
def _card_canvas(top, bottom, glow_xy, glow_r, glow_col, glow_strength=0.5, seed=7):
    s = 2
    w, h = W * s, H * s
    t = np.linspace(0, 1, h, dtype=np.float32)[:, None]
    c = (np.array(top, np.float32) * (1 - t) + np.array(bottom, np.float32) * t) / 255.0
    arr = np.repeat(c[:, None, :], w, axis=1)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    gx, gy = glow_xy[0] * s, glow_xy[1] * s
    dd = np.sqrt((xx - gx) ** 2 + (yy - gy) ** 2) / (glow_r * s)
    f = np.clip(1 - dd, 0, 1) ** 2.0 * glow_strength
    arr = arr * (1 - f[..., None]) + (np.array(glow_col, np.float32) / 255.0)[None, None, :] * f[..., None]
    img = Image.fromarray((np.clip(arr, 0, 1) * 255).astype(np.uint8)).convert("RGBA")
    rng = np.random.default_rng(seed)
    layer = Image.new("RGB", (w, h), (0, 0, 0))
    d = ImageDraw.Draw(layer)
    for _ in range(46):
        cx = rng.uniform(0, w); cy = rng.uniform(0, h * 0.9)
        r = rng.uniform(10, 46) * s / 2
        a = rng.uniform(0.25, 0.75)
        col = tuple(int(v * a) for v in (255, 208, 128))
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=col)
    layer = layer.filter(ImageFilter.GaussianBlur(10 * s / 2))
    a = np.asarray(img.convert("RGB"), np.float32) / 255.0
    b = np.asarray(layer, np.float32) / 255.0 * 0.5
    out = np.clip(a + b * (1 - a * 0.4), 0, 1)
    return Image.fromarray((out * 255).astype(np.uint8)).convert("RGBA")


def make_opening_card(event, out_path):
    """오프닝 — 딥 올리브 배경 + 금색 테두리 + **라운드 크림 배지 안 공식 컬러 로고**."""
    s = 2
    img = _card_canvas(OLIVE_DEEP, (44, 78, 58), (960, 380), 760, (150, 118, 62), 0.42, seed=11)
    d = ImageDraw.Draw(img)
    for inset, alpha, wd in ((58, 120, 2), (72, 60, 1)):
        d.rectangle([inset * s, inset * s, (W - inset) * s, (H - inset) * s],
                    outline=(226, 197, 138, alpha), width=wd * s)
    cx = W * s // 2
    for dy in (58, 72):
        r = 6 * s if dy == 58 else 3 * s
        d.polygon([(cx - r, dy * s), (cx, (dy - 5) * s), (cx + r, dy * s), (cx, (dy + 5) * s)],
                  fill=(226, 197, 138, 210))
    # 공식 컬러 로고 — 크림 라운드 배지 (2x 해상도)
    # v3(형철 님 피드백): 로고 476px → 295px (−38%) 로 줄여 위아래 여백을 넓고 균형 있게
    logo_w = 295
    badge = _logo_badge(logo_w * s, bg=(255, 253, 248), shadow=True, border=GOLD_LIGHT)
    badge_x = (W * s - badge.width) // 2
    # v3: 로고가 작아진 만큼 전체 블록을 아래로 살짝 내려 위·아래 여백을 균형 있게
    badge_top = 152                                  # 배지 보이는 윗선(@1x)
    badge_y = badge_top * s - WM_MARGIN              # 그림자 여백(2x px)만큼 위로 당김
    img.alpha_composite(badge, (badge_x, badge_y))
    # 배지 보이는 높이(그림자 여백 2×WM_MARGIN 제외) @1x
    badge_vis_h = (badge.height - WM_MARGIN * 2) / s
    y = badge_top + badge_vis_h + 36
    d = ImageDraw.Draw(img)
    f_event = ImageFont.truetype(F_NS_M, 40 * s)
    d.text((cx, y * s), event.get("event_name", "따뜻한교회 행사"), font=f_event, fill=(232, 205, 152, 255), anchor="ma")
    y += 72
    f_title = ImageFont.truetype(F_GB_B, 112 * s)
    lines = wrap_balanced(d, event.get("title") or event.get("event_name", ""), f_title, 1560 * s)
    if len(lines) > 2:
        f_title = ImageFont.truetype(F_GB_B, 88 * s)
        lines = wrap_balanced(d, event.get("title") or "", f_title, 1620 * s)
    for ln in lines:
        d.text((cx, y * s), ln, font=f_title, fill=CREAM + (255,), anchor="ma")
        y += 148 if f_title.size >= 112 * s else 118
    # v1.1.0(AI 협업): 오프닝 부제(subtitle) — 제목 아래 금색 한 줄 (값이 있을 때만 그림)
    sub = (event.get("subtitle") or "").strip()
    if sub:
        f_sub = ImageFont.truetype(F_GB_R, 46 * s)
        sub_lines = wrap_balanced(d, sub, f_sub, 1520 * s)
        if len(sub_lines) > 2:
            f_sub = ImageFont.truetype(F_GB_R, 40 * s)
            sub_lines = wrap_balanced(d, sub, f_sub, 1560 * s)[:2]
        for ln in sub_lines:
            d.text((cx, (y + 2) * s), ln, font=f_sub, fill=(232, 205, 152, 245), anchor="ma")
            y += 60 if f_sub.size >= 46 * s else 52
        y += 8
    y += 12
    lw = 300 * s
    d.line([(cx - lw, y * s), (cx - 22 * s, y * s)], fill=(226, 197, 138, 170), width=2 * s)
    d.line([(cx + 22 * s, y * s), (cx + lw, y * s)], fill=(226, 197, 138, 170), width=2 * s)
    d.polygon([(cx, y * s - 9 * s), (cx + 9 * s, y * s), (cx, y * s + 9 * s), (cx - 9 * s, y * s)],
              fill=(226, 197, 138, 230))
    y += 38
    f_date = ImageFont.truetype(F_NS_R, 42 * s)
    d.text((cx, y * s), fmt_kr_date(event.get("date", "")), font=f_date, fill=(250, 247, 240, 225), anchor="ma")
    y += 64
    f_small = ImageFont.truetype(F_GB_R, 36 * s)
    d.text((cx, y * s), event.get("church", "따뜻한교회"), font=f_small, fill=(226, 197, 138, 235), anchor="ma")
    img = img.resize((CW, CH), Image.LANCZOS)
    img.save(out_path)
    return out_path


def make_ending_card(event, out_path):
    """엔딩 — 크림 배경 위 **공식 컬러 로고 원본 그대로**."""
    s = 2
    img = _card_canvas((252, 249, 242), (244, 237, 222), (960, 420), 820, (255, 241, 210), 0.55, seed=23)
    d = ImageDraw.Draw(img)
    for inset, alpha, wd in ((58, 110, 2), (72, 55, 1)):
        d.rectangle([inset * s, inset * s, (W - inset) * s, (H - inset) * s],
                    outline=(150, 111, 51, alpha), width=wd * s)
    # 가운데 위: 공식 컬러 로고 (배지 없이 그대로)
    # v3(형철 님 피드백): 로고 580px → 360px (−38%) 로 줄여 크림 여백을 넓게
    logo = _color_logo(360 * s)
    lh = round(logo.height / s)
    img.alpha_composite(logo, ((W * s - logo.width) // 2, int(190 * s)))
    d = ImageDraw.Draw(img)
    cx = W * s // 2
    y = 190 + lh + 70
    f_main = ImageFont.truetype(F_GB_B, 86 * s)
    ending = (event.get("ending") or "함께 예배하고, 함께 사랑하며,\n함께 걸어갑니다.").replace(" / ", "\n")
    manual = "\n" in ending
    lines = ending.split("\n") if manual else wrap_balanced(d, ending, f_main, 1560 * s)
    if len(lines) > 2:
        f_main = ImageFont.truetype(F_GB_B, 70 * s)
        lines = ending.split("\n") if manual else wrap_balanced(d, ending, f_main, 1620 * s)
    for ln in lines:
        d.text((cx, y * s), ln, font=f_main, fill=OLIVE + (255,), anchor="ma")
        y += 116 if f_main.size >= 86 * s else 94
    y += 16
    lw2 = 260 * s
    d.line([(cx - lw2, y * s), (cx - 20 * s, y * s)], fill=(150, 111, 51, 150), width=2 * s)
    d.line([(cx + 20 * s, y * s), (cx + lw2, y * s)], fill=(150, 111, 51, 150), width=2 * s)
    d.polygon([(cx, y * s - 8 * s), (cx + 8 * s, y * s), (cx, y * s + 8 * s), (cx - 8 * s, y * s)],
              fill=(150, 111, 51, 220))
    y += 36
    f_sub = ImageFont.truetype(F_GB_R, 50 * s)
    d.text((cx, y * s), event.get("ending_sub") or "은혜의 순간을 기억합니다.", font=f_sub,
           fill=(110, 84, 44, 255), anchor="ma")
    y += 78
    f_small = ImageFont.truetype(F_NS_R, 30 * s)
    d.text((cx, y * s), f"{event.get('church', '따뜻한교회')} · {event.get('event_name', '')}".strip(" ·"),
           font=f_small, fill=(120, 102, 74, 235), anchor="ma")
    img = img.resize((CW, CH), Image.LANCZOS)
    img.save(out_path)
    return out_path


def make_bottom_gradient(out_path):
    arr = np.zeros((H, W, 4), np.float32)
    y = np.arange(H, dtype=np.float32)
    t = np.clip((y - (H - 470)) / 470.0, 0, 1) ** 1.7
    alpha = t * 0.66 * 255
    arr[..., 3] = alpha[:, None]
    Image.fromarray(arr.astype(np.uint8), "RGBA").save(out_path)
    return out_path


# ════════════════════════════════════════════════════════════════════════
#  4) ASS 자막 (장면별 실제 시작 시각 기준)
# ════════════════════════════════════════════════════════════════════════
def ass_time(t):
    t = max(0.0, t)
    h = int(t // 3600); m = int((t % 3600) // 60); s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def build_ass(chapters, starts, main_start, main_end, path):
    """starts: [item0_start, item1_start, ...] (초) — 마지막 장면 끝은 main_end."""
    head = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,Noto Sans KR,64,&H00FFFFFF,&H00FFFFFF,&H4A222A1E,&H96000000,-1,0,0,0,100,100,1.2,0,1,3.2,2.4,2,120,120,92,1
Style: Label,Noto Sans KR,34,&H008AC9E8,&H00FFFFFF,&H4A222A1E,&H96000000,0,0,0,0,100,100,4.0,0,1,2.4,1.6,2,120,120,176,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    n = len(starts)
    for ch in chapters:
        a, b = ch["photos"]
        a = max(0, min(n - 1, a)); b = max(a, min(n - 1, b))
        st = starts[a] + 0.35
        en = (starts[b + 1] if b + 1 < n else main_end) - 0.30
        if en - st < 0.8:
            en = st + 0.8
        label = ch.get("label")
        if label:
            ev.append(f"Dialogue: 0,{ass_time(st)},{ass_time(en)},Label,,0,0,0,,{{\\fad(500,450)}}{label}")
        text = ch.get("text", "")
        if text:
            ev.append(f"Dialogue: 0,{ass_time(st)},{ass_time(en)},Main,,0,0,0,,{{\\fad(550,500)}}{text}")
    with open(path, "w", encoding="utf-8") as f:
        f.write(head + "\n".join(ev) + "\n")
    return path


# ════════════════════════════════════════════════════════════════════════
#  5) 오디오 — BGM 정규화 · 원본 소리 3모드 · 덕킹 · 2패스 loudnorm
# ════════════════════════════════════════════════════════════════════════
def loudnorm_measure(path, total=None, fade_out=3.2, target=-16.0, stream_loop=False):
    af = ("atrim=0:{t:.3f},asetpts=PTS-STARTPTS,afade=t=in:st=0:d=0.8,"
          "afade=t=out:st={fo:.3f}:d={fod:.3f},loudnorm=I={tg}:TP=-1.5:LRA=11:print_format=json").format(
        t=total, fo=max(0.0, total - fade_out), fod=fade_out, tg=target)
    cmd = ["ffmpeg", "-hide_banner", "-nostats"]
    if stream_loop:
        cmd += ["-stream_loop", "-1"]
    cmd += ["-i", path, "-af", af, "-f", "null", "-"]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=FF_ENV)
    m = re.findall(r"\{\s*\"input_i\".*?\}", p.stderr, re.S)
    if not m:
        raise RuntimeError("loudnorm 측정 실패:\n" + "\n".join(p.stderr.splitlines()[-12:]))
    return json.loads(m[-1])


def loudnorm_measure_plain(path, total, target=-16.0):
    """이미 페이드가 끝난 wav 길이 total 을 그대로 측정."""
    af = f"atrim=0:{total:.3f},loudnorm=I={target}:TP=-1.5:LRA=11:print_format=json"
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-af", af, "-f", "null", "-"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=FF_ENV)
    m = re.findall(r"\{\s*\"input_i\".*?\}", p.stderr, re.S)
    if not m:
        raise RuntimeError("loudnorm 측정 실패:\n" + "\n".join(p.stderr.splitlines()[-12:]))
    return json.loads(m[-1])


def _ln_args(ln):
    return (f"measured_I={ln['input_i']}:measured_TP={ln['input_tp']}:measured_LRA={ln['input_lra']}:"
            f"measured_thresh={ln['input_thresh']}:offset={ln['target_offset']}:linear=true")


def wav_rms_db(path, t0=None, t1=None):
    with wave.open(path, "rb") as w:
        sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        raw = w.readframes(n)
    a = np.frombuffer(raw, "<i2").astype(np.float32) / 32768.0
    if ch > 1:
        a = a.reshape(-1, ch)
    if t0 is not None:
        a = a[int(t0 * sr): int(t1 * sr)]
    if a.size == 0:
        return None
    rms = float(np.sqrt(np.mean(a ** 2)) + 1e-9)
    return round(20 * np.log10(rms), 2)


def build_original_track(video_scenes, total, out_path):
    """동영상 클립의 원본 소리를 타임라인 위치에 맞춰 한 트랙으로 모음.
       video_scenes: [{'path','start','dur'}] — start는 장면 시작(초), dur는 장면 길이(초)."""
    if not video_scenes:
        return None
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    for s in video_scenes:
        cmd += ["-i", s["path"]]
    fc, labels = [], []
    for k, s in enumerate(video_scenes):
        d = s["dur"]
        fo = max(0.0, d - 0.25)
        fc.append(
            f"[{k}:a]aresample=48000:async=1,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=0:{d:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d=0.12,afade=t=out:st={fo:.3f}:d=0.25,"
            f"adelay={int(round(s['start'] * 1000))}:all=1[a{k}]")
        labels.append(f"[a{k}]")
    if len(labels) == 1:
        fc.append(f"{labels[0]}apad=whole_dur={total:.3f},atrim=0:{total:.3f}[aout]")
    else:
        fc.append(f"{''.join(labels)}amix=inputs={len(labels)}:duration=longest:normalize=0,"
                  f"apad=whole_dur={total:.3f},atrim=0:{total:.3f}[aout]")
    cmd += ["-filter_complex", ";".join(fc), "-map", "[aout]",
            "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", out_path]
    run(cmd, quiet=True)
    return out_path


def build_audio_mix(bgm, total, mode, orig_track, work, target=-16.0, fade_out=3.2, have_orig=False):
    """BGM + 원본 소리 최종 믹스 (2패스 loudnorm). 반환: (audio_final.wav, info dict)

       off  : BGM만 (원본 소리 끄기)
       low  : 원본 −18dB + BGM 덕킹(sidechaincompress) → 함께 믹스
       high : 원본 0dB(그대로) + BGM −9dB + 가벼운 덕킹 → 현장 소리가 주인공
    """
    fade_out = min(fade_out, total * 0.25)
    bgm_ln = loudnorm_measure(bgm, total, fade_out=fade_out, target=target, stream_loop=True)
    info = {"mode": mode, "bgm_loudnorm_measured": {"I": bgm_ln["input_i"], "TP": bgm_ln["input_tp"], "LRA": bgm_ln["input_lra"]}}

    # 1) BGM을 목표 음량으로 선(先)정규화해서 bgm_norm.wav 로 (페이드 포함)
    bgm_norm = os.path.join(work, "bgm_norm.wav")
    af = (f"atrim=0:{total:.3f},asetpts=PTS-STARTPTS,afade=t=in:st=0:d=0.8,"
          f"afade=t=out:st={total - fade_out:.3f}:d={fade_out:.3f},"
          f"loudnorm=I={target}:TP=-1.5:LRA=11:{_ln_args(bgm_ln)}")
    run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-stream_loop", "-1", "-i", bgm,
         "-af", af, "-t", f"{total:.3f}", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", bgm_norm], quiet=True)

    pre = os.path.join(work, "mix_pre.wav")
    if mode == "off" or not have_orig or not orig_track:
        shutil.copyfile(bgm_norm, pre)
        if not have_orig and mode != "off":
            info["note"] = "동영상 원본 소리가 없어 BGM만 사용했습니다."
        info["original_track"] = "muted" if mode == "off" else "none"
        info["mix_filter"] = "BGM only (loudnorm linear)"
    else:
        if mode == "low":
            mix_fc = (
                "[1:a]volume=-18dB,asplit=2[origv][origsc];"
                "[0:a][origsc]sidechaincompress=threshold=0.02:ratio=6:attack=25:release=600[bgmd];"
                "[bgmd][origv]amix=inputs=2:duration=first:normalize=0[aout]"
            )
            info["original_gain_db"] = -18.0
            info["ducking"] = "sidechaincompress(threshold=0.02, ratio=6, attack=25ms, release=600ms)"
            # 덕킹 실측용: 원본 소리가 있을 때 BGM이 얼마나 눌리는지 따로 렌더
            duck_wav = os.path.join(work, "bgm_ducked.wav")
            run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", bgm_norm, "-i", orig_track,
                 "-filter_complex", "[1:a]volume=-18dB[sc];[0:a][sc]sidechaincompress=threshold=0.02:ratio=6:attack=25:release=600[out]",
                 "-map", "[out]", "-t", f"{total:.3f}", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", duck_wav], quiet=True)
            info["_duck_wav"] = duck_wav
        else:  # high
            mix_fc = (
                "[0:a]volume=-9dB[bgm9];"
                "[1:a]volume=0dB,asplit=2[origv][origsc];"
                "[bgm9][origsc]sidechaincompress=threshold=0.05:ratio=3:attack=20:release=400[bgmd];"
                "[bgmd][origv]amix=inputs=2:duration=first:normalize=0[aout]"
            )
            info["original_gain_db"] = 0.0
            info["bgm_gain_db"] = -9.0
            info["ducking"] = "sidechaincompress(threshold=0.05, ratio=3, attack=20ms, release=400ms)"
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", bgm_norm, "-i", orig_track,
               "-filter_complex", mix_fc, "-map", "[aout]", "-t", f"{total:.3f}",
               "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", pre]
        run(cmd, quiet=True)
        info["original_track"] = "mixed"
        info["mix_filter"] = mix_fc
    info["bgm_norm_wav"] = bgm_norm

    # 2) 2패스 loudnorm: 믹스 결과를 측정 → linear 적용
    mix_ln = loudnorm_measure_plain(pre, total, target=target)
    final = os.path.join(work, "audio_final.wav")
    af = (f"loudnorm=I={target}:TP=-1.5:LRA=11:{_ln_args(mix_ln)},"
          f"atrim=0:{total:.3f},asetpts=PTS-STARTPTS")
    run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", pre, "-af", af,
         "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", final], quiet=True)
    info["mix_loudnorm_measured"] = {"I": mix_ln["input_i"], "TP": mix_ln["input_tp"], "LRA": mix_ln["input_lra"]}
    info["pre_norm_rms_db"] = wav_rms_db(pre)
    info["final_rms_db"] = wav_rms_db(final)
    return final, info


# ════════════════════════════════════════════════════════════════════════
#  6) 씬 클립 — 사진(Ken Burns) · 동영상(1080p30 정규화)
# ════════════════════════════════════════════════════════════════════════
def make_photo_clip(plate, out_path, frames, zoom=1.04, zoom_out=False, fade_in=0.0, fade_out=0.0,
                    crf=15, preset="veryfast", threads="0"):
    if fade_out > 0:
        f_out_start = max(0.0, frames / FPS - fade_out)
    if zoom_out:
        zexpr = f"{zoom}-({zoom - 1.0})*on/{frames - 1}"
    else:
        zexpr = f"1+({zoom - 1.0})*on/{frames - 1}"
    vf = (f"scale=in_range=full:out_range=tv:flags=lanczos,format=yuv420p,"
          f"zoompan=z='{zexpr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
          f"d=1:s={W}x{H}:fps={FPS},format=yuv420p")
    if fade_in > 0:
        vf += f",fade=t=in:st=0:d={fade_in:.3f}"
    if fade_out > 0:
        vf += f",fade=t=out:st={f_out_start:.3f}:d={fade_out:.3f}"
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-loop", "1", "-framerate", str(FPS), "-i", plate,
           "-vf", vf, "-frames:v", str(frames),
           "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
           "-pix_fmt", "yuv420p", "-r", str(FPS), "-an", "-threads", threads,
           "-video_track_timescale", CLIP_TIMESCALE, out_path]
    run(cmd, quiet=True)
    return out_path


def make_video_clip_norm(video_path, out_path, frames, orientation, crf=15, preset="veryfast"):
    """실제 동영상 클립 → 1920x1080 30fps yuv420p 통일.
       세로 영상은 같은 영상을 확대·블러한 배경 위에 원본 비율 그대로 중앙 배치."""
    tpad = f"tpad=stop_mode=clone:stop_duration=0.5"
    if orientation == "portrait":
        fc = (
            f"[0:v]fps={FPS},split=2[bg][fg];"
            f"[bg]scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},"
            f"gblur=sigma=40,eq=brightness=-0.10:saturation=0.92[bg2];"
            f"[fg]scale=-2:{H}:flags=lanczos[fg2];"
            f"[bg2][fg2]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p,{tpad}[v]"
        )
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", video_path,
               "-filter_complex", fc, "-map", "[v]"]
    else:
        vf = (f"fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
              f"crop={W}:{H},setsar=1,format=yuv420p,{tpad}")
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", video_path, "-vf", vf]
    cmd += ["-frames:v", str(frames), "-an", "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-r", str(FPS), "-threads", "2", "-filter_complex_threads", "1",
            "-video_track_timescale", CLIP_TIMESCALE, out_path]
    run(cmd, quiet=True)
    return out_path


def make_preroll(clip_path, start_frame, fade_frames, out_path):
    """청크 경계 크로스페이드용 — 앞 장면 클립의 마지막 fade_frames 프레임만 잘라낸다."""
    vf = f"select='gte(n\\,{start_frame})',setpts=PTS-STARTPTS"
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", clip_path,
           "-vf", vf, "-frames:v", str(fade_frames), "-an",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", "-pix_fmt", "yuv420p",
           "-r", str(FPS), "-video_track_timescale", CLIP_TIMESCALE, out_path]
    run(cmd, quiet=True)
    return out_path


# ════════════════════════════════════════════════════════════════════════
#  7) 청크(구간) 분할 렌더 + concat
# ════════════════════════════════════════════════════════════════════════
def plan_chunks(n_media, chunk_size):
    """세그먼트 0=오프닝, 1..n=미디어, n+1=엔딩.
       앞 청크에 오프닝, 마지막 청크에 엔딩을 붙이고 미디어는 chunk_size 개씩 나눈다."""
    chunks = []
    start = 1
    if n_media == 0:
        chunks = [[]]
    while start <= n_media:
        end = min(n_media, start + chunk_size - 1)
        chunks.append(list(range(start, end + 1)))
        start = end + 1
    chunks[0] = [0] + chunks[0]
    chunks[-1] = chunks[-1] + [n_media + 1]
    return chunks


def render_chunk(ci, seg_idxs, clip_paths, seg_frames, fade_frames, fade, work, out_path, crf=15):
    a, b = seg_idxs[0], seg_idxs[-1]
    chunk_frames = sum(seg_frames[a:b + 1])
    inputs, fc = [], []
    if a == 0:
        for j in seg_idxs:
            inputs += ["-i", clip_paths[j]]
        prev, inp = "[0:v]", 1
        for j in range(a, b):
            off = sum(seg_frames[a:j + 1]) / FPS
            fc.append(f"{prev}[{inp}:v]xfade=transition=fade:duration={fade:.3f}:offset={off:.4f}[x{j}]")
            prev = f"[x{j}]"; inp += 1
        out_label = prev.strip("[]")
    else:
        pre_path = os.path.join(work, "clips", f"preroll_{ci - 1:02d}.mp4")
        make_preroll(clip_paths[a - 1], seg_frames[a - 1], fade_frames, pre_path)
        inputs += ["-i", pre_path]
        for j in seg_idxs:
            inputs += ["-i", clip_paths[j]]
        fc.append(f"[0:v][1:v]xfade=transition=fade:duration={fade:.3f}:offset=0.0000[x{a}]")
        prev, inp = f"[x{a}]", 2
        for j in range(a, b):
            off = sum(seg_frames[a:j + 1]) / FPS
            fc.append(f"{prev}[{inp}:v]xfade=transition=fade:duration={fade:.3f}:offset={off:.4f}[x{j}]")
            prev = f"[x{j}]"; inp += 1
        out_label = prev.strip("[]")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-threads", "2", "-filter_complex_threads", "1"]
    cmd += inputs
    if fc:
        cmd += ["-filter_complex", ";".join(fc), "-map", f"[{out_label}]"]
    else:
        cmd += ["-map", "0:v"]
    cmd += ["-frames:v", str(chunk_frames), "-an", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", str(crf), "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-video_track_timescale", CLIP_TIMESCALE, out_path]
    run(cmd, quiet=True)
    return out_path, chunk_frames


# ════════════════════════════════════════════════════════════════════════
#  8) 메인
# ════════════════════════════════════════════════════════════════════════
def render(args):
    t_start = time.time()
    timings = {}
    event = json.load(open(args.event_json, encoding="utf-8"))
    if getattr(args, "media_list", None):
        media_all = scan_media(args.media or os.path.dirname(json.load(open(args.media_list, encoding="utf-8"))[0]),
                               paths=json.load(open(args.media_list, encoding="utf-8")))
    else:
        media_all = scan_media(args.media)
    if not media_all:
        raise SystemExit("사진·동영상이 없습니다: " + (args.media or ""))

    # ── 자동 선별 ───────────────────────────────────────────────────────
    report = None if getattr(args, "media_list", None) else apply_auto_select(media_all, args)
    excluded = [m for m in media_all if not m.selected]
    media = [m for m in media_all if m.selected]
    if not media:
        raise SystemExit("자동 선별 후 남은 장면이 없습니다.")
    print(f"■ 담긴 파일 {len(media_all)}개 → 이번 영상에 쓰는 장면 {len(media)}개"
          + (f" (자동 선별 제외 {len(excluded)}개)" if excluded else ""))

    # ── 타임라인 계산 ───────────────────────────────────────────────────
    fade = args.fade
    fade_frames = int(round(fade * FPS))
    opening = float(event.get("opening_seconds", args.opening))
    ending = float(event.get("ending_seconds", args.ending))
    photos = [m for m in media if m.kind == "photo"]
    videos = [m for m in media if m.kind == "video"]
    for v in videos:
        v.dur_sec = max(1.5, min(v.duration or args.clip_max, args.clip_max))
    vid_total = sum(v.dur_sec for v in videos)
    if args.total_seconds:
        photo_len = (args.total_seconds - opening - ending - vid_total) / max(1, len(photos))
        if photo_len < 1.5:
            raise SystemExit("장면 수에 비해 목표 길이가 너무 짧습니다.")
    else:
        photo_len = float(event.get("photo_duration", args.photo_duration))
    for p in photos:
        p.dur_sec = photo_len
    for v in videos:
        v.dur_sec = round(v.dur_sec * FPS) / FPS

    n = len(media)
    seg_frames = [int(round(opening * FPS))] + [int(round(m.dur_sec * FPS)) for m in media] + [int(round(ending * FPS))]
    clip_frames = [seg_frames[i] + (fade_frames if i < len(seg_frames) - 1 else 0) for i in range(len(seg_frames))]
    total_frames = sum(seg_frames)
    total = total_frames / FPS
    k = len(seg_frames)
    starts = [sum(seg_frames[:i + 1]) / FPS for i in range(k)]   # 세그먼트별 시작 시각
    main_start = starts[0]
    main_end = total - seg_frames[-1] / FPS
    print(f"■ 길이 구성: 오프닝 {seg_frames[0] / FPS:.2f}s + 장면 {n}개"
          f"(사진 {len(photos)}×{photo_len:.2f}s" + (f" + 동영상 {len(videos)}×평균 {vid_total / max(1, len(videos)):.2f}s" if videos else "")
          + f") + 엔딩 {seg_frames[-1] / FPS:.2f}s − 디졸브 {fade}s×{k - 1} = 총 {total:.2f}s ({total_frames}프레임)")

    chunks = plan_chunks(n, args.chunk_size)
    print(f"■ 청크 분할: 미디어 {n}개 → 청크 {len(chunks)}개 (청크당 최대 {args.chunk_size}장면): "
          + ", ".join(f"[{c[0]}..{c[-1]}]" for c in chunks))

    work = args.workdir or tempfile.mkdtemp(prefix="warm_render_v2_", dir=HERE)
    os.makedirs(work, exist_ok=True)
    setup_fontconfig(work)
    plates_dir = os.path.join(work, "plates"); os.makedirs(plates_dir, exist_ok=True)
    clips_dir = os.path.join(work, "clips"); os.makedirs(clips_dir, exist_ok=True)
    chunks_dir = os.path.join(work, "chunks"); os.makedirs(chunks_dir, exist_ok=True)

    # ── BGM (없으면 자체 합성) ──────────────────────────────────────────
    bgm = args.bgm
    if not bgm or not os.path.isfile(bgm):
        sys.path.insert(0, os.path.join(HERE, "tools"))
        import make_bgm
        bgm = os.path.join(work, "synth_bgm.wav")
        print("■ BGM 파일이 없어 자체 합성 BGM을 만듭니다 (0원·저작권 없음)")
        L, R = make_bgm.render()
        with wave.open(bgm, "wb") as w:
            w.setnchannels(2); w.setsampwidth(2); w.setframerate(make_bgm.SR)
            inter = np.empty(len(L) * 2, np.float32); inter[0::2] = L; inter[1::2] = R
            w.writeframes((np.clip(inter, -1, 1) * 32767).astype("<i2").tobytes())

    # ── Stage 0: 작업판·카드·워터마크·자막 ─────────────────────────────
    t0 = time.time()
    plates = {}
    for i, m in enumerate(media):
        if m.kind == "photo":
            pl = os.path.join(plates_dir, f"plate_{i:02d}.jpg")
            make_plate(m, pl)
            plates[i] = pl
            print(f"   작업판 {i + 1}/{n}: {os.path.basename(m.path)} → {m.orientation} ({m.w}x{m.h})")
        else:
            print(f"   동영상 클립 {i + 1}/{n}: {os.path.basename(m.path)} → {m.orientation} ({m.w}x{m.h}, {m.duration:.2f}s 중 {m.dur_sec:.2f}s 사용"
                  + (", 원본 소리 있음)" if m.has_audio else ", 원본 소리 없음)"))
    opening_png = make_opening_card(event, os.path.join(work, "card_opening.png"))
    ending_png = make_ending_card(event, os.path.join(work, "card_ending.png"))
    wm_png = make_watermark_color(os.path.join(work, "watermark.png"), logo_w=args.watermark_width)
    grad_png = make_bottom_gradient(os.path.join(work, "bottom_gradient.png"))

    chapters = event.get("chapters") or []
    if not chapters:
        chapters = [{"text": "", "photos": [0, n - 1]}]
    for i, ch in enumerate(chapters):
        if "photos" not in ch:
            a = round(i * n / len(chapters)); b = round((i + 1) * n / len(chapters)) - 1
            ch["photos"] = [min(a, n - 1), max(a, min(b, n - 1))]
        else:
            ch["photos"] = [max(0, int(ch["photos"][0])), min(n - 1, int(ch["photos"][1]))]
    ass_path = build_ass(chapters, starts[0:n], main_start, main_end, os.path.join(work, "chapters.ass"))
    timings["prepare_assets"] = round(time.time() - t0, 2)
    print(f"■ 준비 완료: 자막 {len(chapters)}장 · 컬러 로고 카드/워터마크 생성 ({timings['prepare_assets']}s)")

    # ── Stage A: 씬 클립 ────────────────────────────────────────────────
    t0 = time.time()
    clip_paths = [None] * k
    clip_paths[0] = make_photo_clip(opening_png, os.path.join(clips_dir, "c00_opening.mp4"),
                                    clip_frames[0], zoom=1.015, fade_in=0.7)
    zoom = float(event.get("zoom", args.zoom))
    for i, m in enumerate(media):
        out = os.path.join(clips_dir, f"c{i + 1:02d}_scene.mp4")
        if m.kind == "photo":
            clip_paths[i + 1] = make_photo_clip(plates[i], out, clip_frames[i + 1], zoom=zoom, zoom_out=(i % 2 == 1))
        else:
            clip_paths[i + 1] = make_video_clip_norm(m.path, out, clip_frames[i + 1], m.orientation)
        print(f"   씬 클립 {i + 1}/{n} 완료 ({m.kind})")
    clip_paths[k - 1] = make_photo_clip(ending_png, os.path.join(clips_dir, f"c{k - 1:02d}_ending.mp4"),
                                        clip_frames[-1], zoom=1.02, zoom_out=True, fade_out=1.0)
    timings["stageA_clips"] = round(time.time() - t0, 2)
    print(f"■ Stage A (씬 클립 {k}개 — 사진 Ken Burns + 동영상 1080p30 정규화) 완료: {timings['stageA_clips']}s")

    # ── Stage B: 청크(구간) 분할 렌더 → concat ──────────────────────────
    t0 = time.time()
    chunk_files, chunk_ranges = [], []
    for ci, segs in enumerate(chunks):
        cf = os.path.join(chunks_dir, f"chunk_{ci:02d}.mp4")
        _, cframes = render_chunk(ci, segs, clip_paths, seg_frames, fade_frames, fade, work, cf, crf=15)
        chunk_files.append(cf); chunk_ranges.append([segs[0], segs[-1], cframes])
        print(f"   청크 {ci + 1}/{len(chunks)}: 세그먼트 {segs[0]}~{segs[-1]} · {cframes / FPS:.2f}s → {os.path.basename(cf)}")
    if len(chunk_files) == 1:
        concat_video = chunk_files[0]
    else:
        concat_txt = os.path.join(work, "concat.txt")
        with open(concat_txt, "w", encoding="utf-8") as f:
            for cf in chunk_files:
                f.write(f"file '{os.path.abspath(cf).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'\n")
        concat_video = concat_txt
    timings["stageB_chunks"] = round(time.time() - t0, 2)
    print(f"■ Stage B (청크 {len(chunks)}개 렌더 + concat 준비) 완료: {timings['stageB_chunks']}s")

    # ── Stage C: 오디오 믹스 (원본 소리 3모드) ──────────────────────────
    t0 = time.time()
    sound_mode = {"off": "off", "mute": "off", "low": "low", "high": "high"}.get(args.sound, "off")
    video_scenes = []
    for i, m in enumerate(media):
        if m.kind == "video" and m.has_audio:
            video_scenes.append({"path": m.path, "start": starts[i], "dur": seg_frames[i + 1] / FPS,
                                 "file": os.path.basename(m.path)})
    orig_track = None
    if sound_mode != "off" and video_scenes:
        orig_track = build_original_track(video_scenes, total, os.path.join(work, "orig_track.wav"))
    audio_final, audio_info = build_audio_mix(bgm, total, sound_mode, orig_track, work,
                                              target=args.lufs, fade_out=3.2, have_orig=bool(orig_track))
    audio_info["video_scenes_with_audio"] = video_scenes
    if orig_track:
        audio_info["orig_track_rms_db"] = wav_rms_db(orig_track)
        if video_scenes:
            s0 = video_scenes[0]["start"]; s1 = s0 + video_scenes[0]["dur"]
            audio_info["window"] = {"t0": round(s0, 3), "t1": round(s1, 3),
                                    "orig_rms_db": wav_rms_db(orig_track, s0, s1),
                                    "bgm_only_rms_db": wav_rms_db(audio_info["bgm_norm_wav"], s0, s1),
                                    "final_mix_rms_db": wav_rms_db(audio_final, s0, s1)}
            duck = audio_info.pop("_duck_wav", None)
            if duck and os.path.isfile(duck):
                bg = wav_rms_db(audio_info["bgm_norm_wav"], s0, s1)
                dk = wav_rms_db(duck, s0, s1)
                audio_info["ducking_measured"] = {"window": [round(s0, 3), round(s1, 3)], "bgm_only_rms_db": bg,
                                                  "bgm_ducked_rms_db": dk, "duck_amount_db": round(bg - dk, 2)}
    audio_info.pop("_duck_wav", None)
    audio_info.pop("bgm_norm_wav", None)
    timings["audio_mix"] = round(time.time() - t0, 2)
    print(f"■ 오디오 믹스 ({sound_mode}): 원본 트랙 {len(video_scenes)}개 클립"
          + (f" · 덕킹 {audio_info.get('ducking')}" if audio_info.get("ducking") else "")
          + f" ({timings['audio_mix']}s)")

    # ── Stage D: 최종 인코딩 — concat + 그라데이션·워터마크·자막 ─────────
    t0 = time.time()
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-threads", "2", "-filter_complex_threads", "1"]
    if concat_video == chunk_files[0]:
        cmd += ["-i", concat_video]
    else:
        cmd += ["-f", "concat", "-safe", "0", "-i", concat_video]
    cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{total:.4f}", "-i", grad_png]
    cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{total:.4f}", "-i", wm_png]
    cmd += ["-i", audio_final]

    fc = ["[0:v][1:v]overlay=0:0:format=auto[ov1]"]
    wm_start = main_start + 0.15
    wm_end = main_end - 0.15
    if args.logo:
        wm_x = f"W-w-{40 - WM_MARGIN}"; wm_y = f"{40 - WM_MARGIN}"
        fc.append(f"[ov1][2:v]overlay={wm_x}:{wm_y}:format=auto:enable='between(t,{wm_start:.3f},{wm_end:.3f})'[ov2]")
    else:
        fc.append("[ov1]null[ov2]")
    ass_esc = ass_path.replace("\\", "/").replace(":", "\\:")
    font_esc = FONT_DIR.replace("\\", "/").replace(":", "\\:")
    fc.append(f"[ov2]ass=filename='{ass_esc}':fontsdir='{font_esc}'[vout]")
    cmd += ["-filter_complex", ";".join(fc), "-map", "[vout]", "-map", "3:a",
            "-c:v", "libx264", "-preset", args.preset, "-crf", str(args.crf),
            "-pix_fmt", "yuv420p", "-r", str(FPS), "-profile:v", "high",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart", "-t", f"{total:.4f}", args.out]
    run(cmd, quiet=True)
    timings["stageC_final"] = round(time.time() - t0, 2)
    timings["total"] = round(time.time() - t_start, 2)
    print(f"■ Stage C (최종 인코딩: concat + 그라데이션·컬러 로고 워터마크·자막·오디오) 완료: {timings['stageC_final']}s")
    print(f"■ 전체 렌더 시간 {timings['total']}s  →  {total_frames / timings['total']:.1f} fps, "
          f"영상 길이의 {timings['total'] / total:.2f}배")

    if not args.keep_work and not args.workdir:
        shutil.rmtree(work, ignore_errors=True)

    # 최종 음량 실측
    try:
        fin = loudnorm_measure_plain(audio_final, total, target=args.lufs) if not (args.keep_work or args.workdir) else None
    except Exception:
        fin = None
    if args.keep_work or args.workdir:
        try:
            fin = loudnorm_measure_plain(audio_final, total, target=args.lufs)
        except Exception:
            fin = None

    meta = {
        "engine": "render_warm_video_v2.py",
        "output": os.path.abspath(args.out),
        "width": W, "height": H, "fps": FPS,
        "duration_sec": round(total, 3), "frames": total_frames,
        "logo": {
            "color_logo_png": os.path.abspath(LOGO_COLOR),
            "opening_card": "공식 컬러 로고 — 라운드 크림 배지 (올리브 배경)",
            "watermark": "공식 컬러 로고 — 라운드 크림 배지 + 소프트 그림자,66~94% 투명도, 오른쪽 위 40px",
            "ending_card": "공식 컬러 로고 그대로 (크림 배경)",
            "watermark_enabled": bool(args.logo),
        },
        "timeline": {
            "opening_sec": seg_frames[0] / FPS, "ending_sec": seg_frames[-1] / FPS,
            "photo_len_sec": round(photo_len, 3), "video_len_sec": [v.dur_sec for v in videos],
            "fade_sec": fade, "scene_count": n,
            "media": [{"file": os.path.basename(m.path), "type": m.kind, "dur_sec": round(m.dur_sec, 3),
                       "orientation": m.orientation, "w": m.w, "h": m.h,
                       "quality_score": m.quality_score, "auto_badge": m.auto_badge,
                       "has_audio": bool(m.has_audio)} for m in media],
            "excluded_by_auto_select": [{"file": os.path.basename(m.path), "badge": m.auto_badge,
                                         "quality_score": m.quality_score} for m in excluded],
            "chapters": chapters,
        },
        "chunked_render": {
            "chunk_size": args.chunk_size, "chunk_count": len(chunks),
            "chunk_segment_ranges": chunk_ranges,
            "method": "청크별 xfade 렌더(veryfast crf15) → concat demuxer → 최종 오버레이·자막·오디오 1패스",
        },
        "sound": dict(audio_info, bgm=os.path.abspath(bgm), loudnorm_target=args.lufs,
                      final_measured=(None if not fin else {"I": fin["input_i"], "TP": fin["input_tp"], "LRA": fin["input_lra"]})),
        "zoom": zoom, "crf": args.crf, "preset": args.preset,
        "timings_sec": timings,
        "speed": {"fps": round(total_frames / timings["total"], 2), "x_realtime": round(total / timings["total"], 2)},
        "extrapolation": {
            "4_5min_1080p_sec": round(270 * FPS / (total_frames / timings["total"]), 1),
            "6_7min_1080p_sec": round(390 * FPS / (total_frames / timings["total"]), 1),
            "10_15min_1080p_sec": round(720 * FPS / (total_frames / timings["total"]), 1),
            "note": "이 작업실(4 vCPU) 실측 처리량 기준 단순 환산. 청크 분할로 메모리 사용은 장면 수와 거의 무관하게 일정.",
        },
        "workdir_kept": work if (args.keep_work or args.workdir) else None,
    }
    if args.report_json:
        with open(args.report_json, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        print("■ 보고서 저장:", args.report_json)
    return meta


def parse_args():
    ap = argparse.ArgumentParser(description="따뜻한 영상 v2 — 컬러 로고·동영상 합류·원본 소리·청크 분할 렌더")
    ap.add_argument("--media", "--photos", dest="media", required=False, default=None, help="사진·동영상이 섞인 폴더")
    ap.add_argument("--media-list", default=None, help="이 순서 그대로 렌더할 미디어 파일 절대경로 JSON 배열 (앱에서 선택·정렬한 순서)")
    ap.add_argument("--event-json", required=True, help="행사 정보·챕터 자막 JSON")
    ap.add_argument("--bgm", default=None, help="BGM 파일 (없으면 자체 합성 패드·피아노)")
    ap.add_argument("--out", required=True, help="출력 MP4")
    ap.add_argument("--total-seconds", type=float, default=None, help="목표 총 길이(초). 없으면 event.json/photo_duration")
    ap.add_argument("--opening", type=float, default=4.0, help="오프닝 카드 길이(초)")
    ap.add_argument("--ending", type=float, default=5.0, help="엔딩 카드 길이(초)")
    ap.add_argument("--photo-duration", type=float, default=4.5, help="사진 1장 길이(초) — --total-seconds 없을 때")
    ap.add_argument("--clip-max", type=float, default=8.0, help="동영상 클립 최대 사용 길이(초)")
    ap.add_argument("--sound", default="off", choices=["off", "mute", "low", "high"],
                    help="원본 동영상 소리: off(끄기) / low(작게 −18dB+BGM 덕킹) / high(크게)")
    ap.add_argument("--chunk-size", type=int, default=6, help="구간(청크)당 최대 장면 수 (기본 6, 6~8 권장)")
    ap.add_argument("--auto-select", action="store_true", help="auto_select.py 로 자동 선별 후 통과분만 렌더")
    ap.add_argument("--select-json", default=None, help="미리 돌린 auto-select-report.json 경로")
    ap.add_argument("--auto-report-out", default=None, help="--auto-select 결과 JSON 저장 경로")
    ap.add_argument("--logo", dest="logo", action="store_true", default=True, help="우상단 컬러 로고 워터마크 (기본 켜짐)")
    ap.add_argument("--no-logo", dest="logo", action="store_false", help="워터마크 끄기")
    ap.add_argument("--watermark-width", type=int, default=176, help="워터마크 컬러 로고 가로(px)")
    ap.add_argument("--zoom", type=float, default=1.04, help="Ken Burns 줌 끝 값 (기본 1.04)")
    ap.add_argument("--fade", type=float, default=0.5, help="디졸브 길이(초)")
    ap.add_argument("--crf", type=int, default=20)
    ap.add_argument("--preset", default="fast")
    ap.add_argument("--lufs", type=float, default=-16.0)
    ap.add_argument("--workdir", default=None)
    ap.add_argument("--keep-work", action="store_true")
    ap.add_argument("--report-json", default=None)
    return ap.parse_args()


if __name__ == "__main__":
    m = render(parse_args())
    print("✅ 완료:", m["output"])
