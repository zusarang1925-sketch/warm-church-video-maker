#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
따뜻한 영상 v2 — 무작위 사진 스마트 자동 선별 + '좋은 사진' 종합 품질 점수 (auto_select.py)

사진 폴더를 그대로 받아서 **자동으로 체크할 사진**을 골라 준다. (0원 · 로컬 전용 · 파일 삭제/수정 절대 없음)

  [걸러내기 — 체크 해제 + 이유 배지]
  ① 중복·연사 유사 사진  — perceptual hash (dHash 64bit + pHash 64bit) 로 묶어
                            그중 가장 점수가 높은 **대표 1장만 체크**, 나머지는 `중복 · 대표만 선택`
  ② 흔들림(블러)          — 라플라시안 분산(Laplacian variance) 흐림 점수 → `흔들림 주의`
  ③ 노출(어둡/날아감)     — 평균 밝기 + 히스토그램(하이라이트 포화 비율) → `너무 어두움` / `너무 밝음 · 날아감`
  ④ 동영상 클립(.mp4 등)  — 분석 대상이 아니라 그대로 자동 선택 (`동영상`)

  [좋은 사진 종합 품질 점수 0~100점 — 잘 나온 사람·단체 사진에 가산점]
    · 선명도 25      라플라시안 분산(로그 스케일) + 중심부 선명도 가중
    · 해상도 10      화소 수(메가픽셀)
    · 대비 10        밝기 5~95% 폭 + 표준편차
    · 색감 10        채도 + 색다양성(Colorfulness, Hasler & Süsstrunk)
    · 노출 15        평균 밝기·하이라이트 포화
    · 사람·단체 20   얼굴 검출기(OpenCV Haar/YuNet 등)가 이 컴퓨터에 없으면 솔직히 기록하고
                     피부톤 비율·피부 영역 선명도·가운데 구도·가로 퍼짐(단체) 휴리스틱으로 가산
    · 구도 10        중심부/3분할 피사체 집중도(살리언시 무게중심)
    → 자동 선택된 사진 중 최상위 = `베스트 컷 ★`, 상위 = `구도·선명도 우수`

  ※ 어떤 파일도 지우거나 고치지 않는다. 결과는 "자동 체크 제안"이며,
     앱 화면에서 클릭 한 번으로 언제든 다시 켤 수 있다.

  사용 예
    python3 auto_select.py --folder sample/demo-media --out auto-select-report.json
    python3 auto_select.py --folder 내사진폴더 --out report.json --blur-min 30 --dup-dhash 6
"""
import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field, asdict

import cv2
import numpy as np
from PIL import Image, ImageOps

IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic"}
VID_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}

# ── 기본 기준값 (512px 축소본 기준 · 실사용 사진으로 조정 가능) ──────────────
DEFAULTS = dict(
    blur_min=30.0,        # 라플라시안 분산 < 30 → 흔들림 주의
    dark_mean=38.0,       # 평균 밝기 < 38 → 너무 어두움
    dark_mean_soft=50.0,  # (보조) 평균 < 50 이면서 p95 < 70 이어도 너무 어두움
    dark_p95=70.0,
    bright_mean=208.0,    # 평균 밝기 > 208 → 너무 밝음 · 날아감
    clip_hi=0.38,         # 250 이상 하이라이트가 38% 넘어도 날아감
    dup_dhash=6,          # dHash 해밍거리 ≤ 6
    dup_phash=12,         # pHash 해밍거리 ≤ 12 (둘 다 만족하면 같은 장면/연사)
    dup_dhash_strong=2,   # dHash 가 거의 같으면(≤2) pHash 와 무관하게 중복
    dup_phash_strong=4,   # pHash 가 거의 같으면(≤4) dHash ≤ 10 까지 중복으로 인정
    analysis_px=512,      # 분석용 축소 최대 변
    best_cut_min=68.0,    # 이 점수 이상 → `베스트 컷 ★` (상위 최대 3장)
    best_cut_max=3,
    good_cut_min=45.0,    # 이 점수 이상 → `구도·선명도 우수`
)

BADGE = {
    "duplicate": "중복 · 대표만 선택",
    "shake": "흔들림 주의",
    "dark": "너무 어두움",
    "bright": "너무 밝음 · 날아감",
    "video": "동영상",
    "best": "베스트 컷 ★",
    "good": "구도·선명도 우수",
    "selected": None,
}

# 품질 점수 가중치 (합 100)
WEIGHTS = dict(sharpness=25, resolution=10, contrast=10, color=10, exposure=15, people=20, composition=10)


# ────────────────────────────────────────────────────────────────────────────
#  지각 해시 (dHash · pHash)
# ────────────────────────────────────────────────────────────────────────────
def dhash64(gray_small):
    """9x8 그레이 → 좌우 이웃 픽셀 비교 64bit."""
    im = Image.fromarray(gray_small).resize((9, 8), Image.LANCZOS)
    a = np.asarray(im, np.int16)
    bits = (a[:, 1:] > a[:, :-1]).flatten()
    v = 0
    for b in bits:
        v = (v << 1) | int(bool(b))
    return v


def phash64(gray_small):
    """32x32 그레이 → DCT → 왼쪽 위 8x8(저주파, DC 제외) → 중앙값 이진화."""
    im = Image.fromarray(gray_small).resize((32, 32), Image.LANCZOS)
    f = np.asarray(im, np.float32)
    d = cv2.dct(f)[:8, :8].flatten()[1:]          # DC 성분 제외 63개
    med = np.median(d)
    bits = d > med
    v = 0
    for b in bits:
        v = (v << 1) | int(bool(b))
    return v


def hamming(a, b):
    return bin(a ^ b).count("1")


# ────────────────────────────────────────────────────────────────────────────
#  얼굴 검출기 가용성 점검 (정직하게 기록)
# ────────────────────────────────────────────────────────────────────────────
def detect_face_capability():
    """로컬 얼굴 검출기(Haar cascade / YuNet onnx)가 실제로 쓸 수 있는지 확인."""
    try:
        haar_dir = getattr(cv2.data, "haarcascades", "")
        if os.path.isdir(haar_dir):
            for f in os.listdir(haar_dir):
                if "frontalface" in f.lower() and f.endswith(".xml") and hasattr(cv2, "CascadeClassifier"):
                    return {"face_detector": "haar_cascade", "model": f, "available": True}
    except Exception:
        pass
    # YuNet 등 onnx 모델 파일이 번들돼 있지 않으면 사용 불가 (이 작업실 확인: 없음)
    return {
        "face_detector": "none",
        "available": False,
        "note": "로컬 얼굴 검출 모델(Haar cascade XML · YuNet ONNX 등)이 설치돼 있지 않아 "
                "얼굴 검출은 쓰지 못했습니다. 대신 피부톤 비율·피부 영역 선명도·가운데 구도·가로 퍼짐(단체) "
                "휴리스틱으로 '사람·단체 사진' 가산점을 계산했습니다.",
    }


# ────────────────────────────────────────────────────────────────────────────
#  품질 점수 (0~100)
# ────────────────────────────────────────────────────────────────────────────
def compute_quality(gray, rgb, m, reasons, cfg=None):
    """m: measure_photo 결과(dict) — 여기에 품질 하위 점수를 채워 넣는다."""
    c = dict(DEFAULTS); c.update(cfg or {})
    h, w = gray.shape
    # 1) 선명도 — 전역 라플라시안 분산(로그) + 중심부 선명도 가중
    sharp_base = float(np.clip(np.log10(m["lap_var"] + 1) / np.log10(1200.0), 0, 1))
    cy0, cy1 = int(h * 0.2), int(h * 0.8)
    cx0, cx1 = int(w * 0.2), int(w * 0.8)
    center_lap = float(cv2.Laplacian(gray[cy0:cy1, cx0:cx1], cv2.CV_64F).var())
    m["center_lap_var"] = round(center_lap, 2)
    center_ratio = center_lap / (m["lap_var"] + 1e-6)
    center_factor = float(np.clip(0.78 + 0.22 * np.clip(center_ratio, 0, 1.5), 0.6, 1.05))
    sharp = float(np.clip(sharp_base * center_factor, 0, 1))

    # 2) 해상도 — 메가픽셀
    mp = (m["width"] * m["height"]) / 1e6
    resolution = float(np.clip(np.sqrt(mp / 8.0), 0, 1))

    # 3) 대비 — 5~95% 밝기 폭 + 표준편차
    p5, p95 = np.percentile(gray, [5, 95])
    contrast = float(np.clip((p95 - p5) / 150.0, 0, 1) * 0.6 + np.clip(float(gray.std()) / 55.0, 0, 1) * 0.4)

    # 4) 색감 — 채도 + 색다양성(Colorfulness)
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    sat = float(hsv[..., 1].mean()) / 255.0
    R = rgb[..., 0].astype(np.float32); G = rgb[..., 1].astype(np.float32); B = rgb[..., 2].astype(np.float32)
    rg = R - G; yb = 0.5 * (R + G) - B
    colorful = float(np.sqrt(rg.std() ** 2 + yb.std() ** 2) + 0.3 * np.sqrt(rg.mean() ** 2 + yb.mean() ** 2))
    m["saturation"] = round(sat, 3); m["colorfulness"] = round(colorful, 1)
    color = float(np.clip(sat / 0.45, 0, 1) * 0.55 + np.clip(colorful / 70.0, 0, 1) * 0.45)

    # 5) 노출
    if "dark" in reasons or "bright" in reasons:
        exposure = 0.03
    else:
        exposure = float(np.clip(1 - abs(m["brightness"] - 122.0) / 95.0, 0, 1))
        exposure *= (1 - np.clip((m["clip_hi"] - 0.12) / 0.4, 0, 1) * 0.5)

    # 6) 사람·단체 휴리스틱 — 피부톤(YCbCr) 마스크
    ycrcb = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
    Y, Cr, Cb = ycrcb[..., 0], ycrcb[..., 1], ycrcb[..., 2]
    skin = ((Cr >= 138) & (Cr <= 173) & (Cb >= 77) & (Cb <= 127) & (Y >= 50)).astype(np.uint8)
    k3 = np.ones((3, 3), np.uint8)
    skin = cv2.morphologyEx(skin, cv2.MORPH_OPEN, k3)
    skin = cv2.morphologyEx(skin, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    skin_ratio = float(skin.mean())
    n_blobs, labels, stats, centroids = cv2.connectedComponentsWithStats(skin, connectivity=8)
    blobs = [(stats[k, cv2.CC_STAT_AREA], centroids[k]) for k in range(1, n_blobs)
             if stats[k, cv2.CC_STAT_AREA] >= 0.002 * gray.size]
    n_people_blobs = len(blobs)
    if skin_ratio > 0.004 and n_people_blobs > 0:
        xs = np.where(skin > 0)[1]
        span = float(np.percentile(xs, 95) - np.percentile(xs, 5)) / w
        cx = float(centroids[1:, 0][np.argmax(stats[1:, cv2.CC_STAT_AREA])]) / w if n_blobs > 1 else 0.5
        presence = float(np.clip(skin_ratio / 0.10, 0, 1))
        if skin_ratio > 0.45:      # 따뜻한 색 조명 사진 오탐 방지
            presence *= 0.35
        group_bonus = float(np.clip((span - 0.22) / 0.45, 0, 1))          # 가로로 퍼지면 단체 사진
        center_bonus = float(np.clip(1 - abs(cx - 0.5) * 2.2, 0, 1))      # 인물이 가운데
        # 피부 영역의 선명도 (초점이 사람에게 맞았는지)
        skin_lap = float(cv2.Laplacian(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), cv2.CV_64F)[skin > 0].var()) if skin_ratio > 0 else 0.0
        m["skin_lap_var"] = round(skin_lap, 2)
        skin_sharp = float(np.clip(np.log10(skin_lap + 1) / np.log10(300.0), 0, 1))
        m["skin_ratio"] = round(skin_ratio, 4)
        m["skin_blobs"] = int(n_people_blobs)
        m["skin_x_span"] = round(span, 3)
        people = presence * (0.45 + 0.20 * center_bonus + 0.20 * group_bonus + 0.15 * skin_sharp)
        people = float(np.clip(people, 0, 1))
    else:
        m["skin_ratio"] = round(skin_ratio, 4); m["skin_blobs"] = 0; m["skin_x_span"] = 0.0
        people = 0.0

    # 7) 구도 — 살리언시(고주파 에너지) 무게중심이 가운데/3분할에 가까운지 + 중심부 선명도
    lap_abs = np.abs(cv2.Laplacian(gray, cv2.CV_64F))
    sal = cv2.GaussianBlur(lap_abs, (0, 0), 12)
    tot = float(sal.sum()) + 1e-6
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    scx = float((sal * xx).sum() / tot) / w
    scy = float((sal * yy).sum() / tot) / h
    # 가운데(0.5) 또는 3분할점(0.333, 0.667) 중 가까운 곳
    d_center = min(abs(scx - 0.5) * 2, abs(scx - 1 / 3) * 3, abs(scx - 2 / 3) * 3)
    d_center_y = min(abs(scy - 0.5) * 2, abs(scy - 1 / 3) * 3, abs(scy - 2 / 3) * 3)
    sal_score = float(np.clip(1 - (d_center * 0.6 + d_center_y * 0.4), 0, 1))
    center_norm = float(np.clip((center_factor - 0.6) / 0.45, 0, 1))
    composition = float(np.clip(0.55 * sal_score + 0.45 * center_norm, 0, 1))
    m["saliency_centroid"] = [round(scx, 3), round(scy, 3)]

    parts = dict(sharpness=sharp, resolution=resolution, contrast=contrast, color=color,
                 exposure=exposure, people=people, composition=composition)
    score = sum(parts[k] * WEIGHTS[k] for k in WEIGHTS)
    # 불량 사진은 점수 상한 (배지·점수가 서로 모순되지 않게)
    if "dark" in reasons or "bright" in reasons:
        score = min(score, 22.0)
    if "shake" in reasons:
        score = min(score, 32.0)
    out_parts = {k: round(parts[k] * WEIGHTS[k], 1) for k in WEIGHTS}
    return round(float(score), 1), out_parts


# ────────────────────────────────────────────────────────────────────────────
#  사진 1장 측정
# ────────────────────────────────────────────────────────────────────────────
@dataclass
class Item:
    index: int
    file: str
    path: str
    type: str = "photo"                # photo | video
    selected: bool = True
    auto_selected: bool = True
    badge: str = None
    primary_reason: str = None         # duplicate | shake | dark | bright | video | best | good
    reasons: list = field(default_factory=list)
    duplicate_group: int = None
    representative: bool = False
    duplicate_of: str = None
    quality_score: float = None
    quality_parts: dict = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)


def measure_photo(path, analysis_px=512):
    with Image.open(path) as raw:
        im = ImageOps.exif_transpose(raw).convert("RGB")
    w, h = im.size
    scale = analysis_px / max(w, h)
    sw, sh = max(1, round(w * scale)), max(1, round(h * scale))
    im_s = im.resize((sw, sh), Image.LANCZOS)
    rgb = np.asarray(im_s)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    mean = float(gray.mean())
    p95 = float(np.percentile(gray, 95))
    clip_hi = float((gray >= 250).mean())
    clip_lo = float((gray <= 5).mean())
    gx = cv2.Sobel(gray, cv2.CV_64F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_64F, 0, 1, ksize=3)
    tenengrad = float((gx * gx + gy * gy).mean())

    dh = dhash64(gray)
    ph = phash64(gray)
    metrics = dict(
        width=w, height=h, orientation="portrait" if h > w * 1.05 else "landscape",
        brightness=round(mean, 1), p95=round(p95, 1),
        clip_hi=round(clip_hi, 4), clip_lo=round(clip_lo, 4),
        lap_var=round(lap_var, 2), tenengrad=round(tenengrad, 1),
        dhash=f"{dh:016x}", phash=f"{ph:016x}",
    )
    return metrics, gray, rgb, dh, ph


def probe_video(path):
    info = dict(duration=None, width=None, height=None, has_audio=False)
    try:
        p = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,width,height:stream_tags=creation_time",
             "-of", "json", path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        j = json.loads(p.stdout or "{}")
        dur = (j.get("format") or {}).get("duration")
        info["duration"] = round(float(dur), 2) if dur else None
        for s in j.get("streams") or []:
            if s.get("codec_type") == "video" and info["width"] is None:
                info["width"], info["height"] = s.get("width"), s.get("height")
            if s.get("codec_type") == "audio":
                info["has_audio"] = True
    except Exception as e:
        info["probe_error"] = str(e)
    return info


# ────────────────────────────────────────────────────────────────────────────
#  메인 분석
# ────────────────────────────────────────────────────────────────────────────
def analyze_folder(folder, cfg=None, verbose=True):
    t0 = time.time()
    c = dict(DEFAULTS)
    if cfg:
        c.update({k: v for k, v in cfg.items() if v is not None})
    face_cap = detect_face_capability()
    names = []
    for n in sorted(os.listdir(folder)):
        p = os.path.join(folder, n)
        if os.path.isfile(p) and os.path.splitext(n)[1].lower() in (IMG_EXT | VID_EXT):
            names.append(n)
    items = []
    for i, n in enumerate(names):
        p = os.path.join(folder, n)
        ext = os.path.splitext(n)[1].lower()
        it = Item(index=i, file=n, path=os.path.abspath(p))
        if ext in VID_EXT:
            it.type = "video"
            info = probe_video(p)
            it.metrics = info
            it.selected = it.auto_selected = True
            it.primary_reason = "video"
            it.badge = BADGE["video"]
            it.extra["mtime"] = os.path.getmtime(p)
        else:
            try:
                m, gray, rgb, dh, ph = measure_photo(p, int(c["analysis_px"]))
            except Exception as e:
                it.selected = it.auto_selected = False
                it.primary_reason = "unreadable"
                it.badge = "열 수 없음"
                it.reasons.append("unreadable")
                it.metrics = {"error": str(e)}
                items.append(it)
                continue
            it.metrics = m
            it.extra["mtime"] = os.path.getmtime(p)
            it.extra["_dhash"] = dh; it.extra["_phash"] = ph
            # 노출/흐림 이유 판정
            mean, p95 = m["brightness"], m["p95"]
            if mean < c["dark_mean"] or (mean < c["dark_mean_soft"] and p95 < c["dark_p95"]):
                it.reasons.append("dark")
            if mean > c["bright_mean"] or m["clip_hi"] >= c["clip_hi"]:
                it.reasons.append("bright")
            if "dark" not in it.reasons and "bright" not in it.reasons:
                # 노출이 극단이면 라플라시안 점수가 같이 떨어지므로 정상 노출 사진만 흔들림 판정
                if m["lap_var"] < c["blur_min"]:
                    it.reasons.append("shake")
            # 종합 품질 점수 (0~100)
            score, parts = compute_quality(gray, rgb, m, it.reasons, c)
            it.quality_score = score
            it.quality_parts = parts
            it.extra["quality_detail"] = parts
        items.append(it)

    # ── 중복/연사 묶기 (photos only, union-find) ──────────────────────────
    photos = [it for it in items if it.type == "photo" and "error" not in it.metrics]
    parent = {it.index: it.index for it in photos}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]; x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    pair_info = []
    for i in range(len(photos)):
        for j in range(i + 1, len(photos)):
            a, b = photos[i], photos[j]
            dh = hamming(a.extra["_dhash"], b.extra["_dhash"])
            ph = hamming(a.extra["_phash"], b.extra["_phash"])
            if ((dh <= c["dup_dhash"] and ph <= c["dup_phash"]) or dh <= c["dup_dhash_strong"]
                    or (ph <= c["dup_phash_strong"] and dh <= 10)):
                union(a.index, b.index)
                pair_info.append(dict(a=a.file, b=b.file, dhash=dh, phash=ph))

    groups = {}
    for it in photos:
        groups.setdefault(find(it.index), []).append(it)
    group_no = 0
    for root, members in groups.items():
        if len(members) < 2:
            continue
        group_no += 1
        # 대표 = 종합 품질 점수(선명도·노출 등)가 가장 높은 한 장
        members.sort(key=lambda t: (t.quality_score or 0, t.metrics.get("lap_var", 0), -t.index), reverse=True)
        rep = members[0]
        for k, it in enumerate(members):
            it.duplicate_group = group_no
            it.representative = (k == 0)
            if k > 0:
                it.duplicate_of = rep.file
                if "duplicate" not in it.reasons:
                    it.reasons.insert(0, "duplicate")

    # ── 최종 자동 선택 + 배지 (우선순위: 노출 > 흔들림 > 중복) ─────────────
    for it in items:
        if it.type == "video":
            it.selected = it.auto_selected = True
            it.badge = BADGE["video"]; it.primary_reason = "video"
            continue
        if "unreadable" in it.reasons:
            continue
        r = it.reasons
        if "dark" in r:
            it.primary_reason = "dark"
        elif "bright" in r:
            it.primary_reason = "bright"
        elif "shake" in r:
            it.primary_reason = "shake"
        elif "duplicate" in r:
            it.primary_reason = "duplicate"
        else:
            it.primary_reason = None
        it.badge = BADGE.get(it.primary_reason)
        it.auto_selected = it.primary_reason is None
        it.selected = it.auto_selected

    # ── 자동 선택된 사진에 '좋은 사진' 배지: 베스트 컷 ★ / 구도·선명도 우수 ──
    sel_photos = [it for it in items if it.type == "photo" and it.selected]
    sel_photos.sort(key=lambda t: (t.quality_score or 0, -t.index), reverse=True)
    for rank, it in enumerate(sel_photos):
        sc = it.quality_score or 0
        if sc >= c["best_cut_min"] and rank < c.get("best_cut_max", 3):
            it.primary_reason = "best"; it.badge = BADGE["best"]
            it.extra["quality_rank"] = rank + 1
        elif sc >= c["good_cut_min"]:
            it.primary_reason = "good"; it.badge = BADGE["good"]
            it.extra["quality_rank"] = rank + 1
        else:
            it.primary_reason = "selected"; it.badge = None
            it.extra["quality_rank"] = rank + 1

    # ── 요약 ───────────────────────────────────────────────────────────────
    n_total = len(items)
    n_photo = sum(1 for it in items if it.type == "photo")
    n_video = n_total - n_photo
    sel = [it for it in items if it.selected]
    sel_photo = sum(1 for it in sel if it.type == "photo")
    sel_video = len(sel) - sel_photo
    ex = {"duplicate": 0, "shake": 0, "dark": 0, "bright": 0, "unreadable": 0}
    for it in items:
        if not it.selected and it.primary_reason in ex:
            ex[it.primary_reason] += 1
    exposure = ex["dark"] + ex["bright"]
    parts = []
    if ex["duplicate"]:
        parts.append(f"중복 {ex['duplicate']}장 제외")
    if ex["shake"]:
        parts.append(f"흔들림 {ex['shake']}장 제외")
    if exposure:
        detail = []
        if ex["dark"]:
            detail.append(f"어두움 {ex['dark']}")
        if ex["bright"]:
            detail.append(f"날아감 {ex['bright']}")
        parts.append(f"노출 {exposure}장 제외(" + "·".join(detail) + ")")
    if ex["unreadable"]:
        parts.append(f"열 수 없음 {ex['unreadable']}장 제외")
    detail_txt = " · ".join(parts) if parts else "제외된 사진 없음"
    if n_video:
        head = f"전체 {n_total}개(사진 {n_photo} · 동영상 {n_video}) → 베스트 {len(sel)}개(사진 {sel_photo} · 동영상 {sel_video}) 자동 선택"
    else:
        head = f"전체 {n_total}장 → 베스트 {len(sel)}장 자동 선택"
    summary_line = f"{head} · {detail_txt}"
    best_cuts = [it.file for it in items if it.primary_reason == "best"]
    good_cuts = [it.file for it in items if it.primary_reason == "good"]

    report = {
        "tool": "auto_select.py",
        "tool_version": "2.1",
        "folder": os.path.abspath(folder),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "elapsed_sec": round(time.time() - t0, 3),
        "thresholds": {k: c[k] for k in DEFAULTS},
        "face_detection": face_cap,
        "quality_weights": WEIGHTS,
        "quality_note": "0~100점 종합 품질 점수 = 선명도25 + 해상도10 + 대비10 + 색감10 + 노출15 + 사람·단체20 + 구도10. "
                        "사람·단체 점수는 얼굴 검출기가 없을 때 피부톤·구도 휴리스틱으로 계산한 값입니다.",
        "summary": {
            "total": n_total, "photos": n_photo, "videos": n_video,
            "selected": len(sel), "selected_photos": sel_photo, "selected_videos": sel_video,
            "excluded": {"duplicate": ex["duplicate"], "shake": ex["shake"], "dark": ex["dark"],
                         "bright": ex["bright"], "exposure": exposure, "unreadable": ex["unreadable"]},
            "best_cuts": best_cuts, "good_cuts": good_cuts,
            "duplicate_groups": [
                {"group": it.duplicate_group, "representative": next(x.file for x in photos if x.duplicate_group == it.duplicate_group and x.representative)}
                for it in photos if it.duplicate_group and it.representative
            ],
            "headline": head,
            "detail": detail_txt,
            "summary_line": summary_line,
        },
        "duplicate_pairs": pair_info,
        "items": [],
    }
    for it in items:
        d = asdict(it)
        d["extra"] = {k: v for k, v in it.extra.items() if not k.startswith("_")}
        report["items"].append(d)

    if verbose:
        print("■ 자동 선별:", summary_line)
        if not face_cap["available"]:
            print("  · 얼굴 검출기 없음 → 피부톤·구도 휴리스틱으로 사람·단체 가산점 계산")
        for it in items:
            mark = "✔" if it.selected else "✘"
            badge = f"  ← {it.badge}" if it.badge else ""
            if it.type == "photo" and "lap_var" in it.metrics:
                info = f"  [품질 {it.quality_score}점 · 밝기 {it.metrics['brightness']} · 선명도 {it.metrics['lap_var']}]"
            else:
                info = ""
            print(f"  {mark} {it.index + 1:2d}. {it.file}{info}{badge}")
    return report


def main():
    ap = argparse.ArgumentParser(description="따뜻한 영상 v2 — 무작위 사진 스마트 자동 선별 + 좋은 사진 품질 점수")
    ap.add_argument("--folder", required=True, help="사진·동영상이 든 폴더")
    ap.add_argument("--out", default=None, help="결과 JSON 저장 경로")
    ap.add_argument("--blur-min", type=float, default=None)
    ap.add_argument("--dark-mean", type=float, default=None)
    ap.add_argument("--bright-mean", type=float, default=None)
    ap.add_argument("--dup-dhash", type=int, default=None)
    ap.add_argument("--dup-phash", type=int, default=None)
    ap.add_argument("--best-cut-min", type=float, default=None)
    ap.add_argument("--good-cut-min", type=float, default=None)
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    cfg = dict(blur_min=a.blur_min, dark_mean=a.dark_mean, bright_mean=a.bright_mean,
               dup_dhash=a.dup_dhash, dup_phash=a.dup_phash,
               best_cut_min=a.best_cut_min, good_cut_min=a.good_cut_min)
    rep = analyze_folder(a.folder, cfg, verbose=not a.quiet)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False, indent=2)
        print("저장:", a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
