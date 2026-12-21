#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""내장 BGM 테스트음 — 저작권 걱정 없는 '잔잔한 패드·피아노' 신스 (0원, 자체 합성)
   - 48kHz 16bit stereo WAV, 40초(72bpm · 4코드 × 3바퀴, 이어 붙여도 자연스러움)
   - F장조 따뜻한 진행: Fmaj7 – C/E – Dm7 – B♭maj7
   - 구성: 부드러운 패드 + 일렉트릭 피아노 아르페지오 + 낮은 베이스 + 반짝임 + 잔향
   ※ 실제 앱에서는 이런 자체 합성/자체 연주 음원 6곡을 내장할 계획(유료 API·외부 음원 없음).
"""
import os, sys, numpy as np, wave

SR = 48000
BPM = 72.0
BEAT = 60.0 / BPM            # 0.8333 s
CHORD_BEATS = 4
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sample", "bgm")
os.makedirs(OUT, exist_ok=True)


def midi(n):
    return 440.0 * 2 ** ((n - 69) / 12.0)


# F장조 진행: (패드 화음 MIDI, 베이스 MIDI, 아르페지오 순서)
CHORDS = [
    ([41, 48, 57, 60, 64], 29, [53, 60, 64, 60, 69, 64, 60, 64]),   # Fmaj7
    ([40, 48, 55, 60, 64], 28, [52, 60, 64, 60, 67, 64, 60, 64]),   # C/E
    ([38, 45, 53, 57, 60], 38, [50, 57, 60, 57, 65, 60, 57, 60]),   # Dm7
    ([34, 41, 50, 53, 57], 34, [46, 53, 57, 53, 62, 57, 53, 57]),   # B♭maj7
]

CYCLE = CHORD_BEATS * BEAT * len(CHORDS)     # 13.333 s
N_CYCLES = 3
DUR = CYCLE * N_CYCLES                        # 40.0 s
N = int(round(DUR * SR))


def env_ar(t, dur, a, r):
    e = np.ones_like(t)
    e[t < a] = 0.5 - 0.5 * np.cos(np.pi * t[t < a] / a)
    e[t > dur - r] = 0.5 + 0.5 * np.cos(np.pi * np.clip((t[t > dur - r] - (dur - r)) / r, 0, 1))
    return e


def render():
    L = np.zeros(N + SR * 4, np.float32)
    R = np.zeros_like(L)
    rng = np.random.default_rng(1225)

    # ── 1) 패드 (화음마다 4박 + 앞뒤 겹침 1.2초) ───────────────────────
    for ci in range(N_CYCLES * len(CHORDS)):
        notes, bass, _ = CHORDS[ci % len(CHORDS)]
        t0 = ci * CHORD_BEATS * BEAT - 0.5
        dur = CHORD_BEATS * BEAT + 1.6
        n = int(dur * SR)
        tt = np.arange(n, dtype=np.float32) / SR
        e = env_ar(tt, dur, 1.1, 1.5)
        chunkL = np.zeros(n, np.float32); chunkR = np.zeros(n, np.float32)
        for k, m in enumerate(notes):
            f = midi(m)
            amp = (0.20 if k == 0 else 0.12) * (1.0 if m < 60 else 0.72)
            for det, pan in ((-0.0011, 0.35), (0.0011, 0.65)):
                ph = rng.uniform(0, 2 * np.pi)
                w = (np.sin(2 * np.pi * f * (1 + det) * tt + ph)
                     + 0.22 * np.sin(2 * np.pi * 2 * f * (1 + det) * tt + ph * 1.3)
                     + 0.06 * np.sin(2 * np.pi * 3 * f * (1 + det) * tt + ph * 0.7))
                chunkL += w * amp * (1 - pan)
                chunkR += w * amp * pan
        lfo = 0.9 + 0.1 * np.sin(2 * np.pi * 0.08 * tt + ci)
        i0 = int(max(0, t0) * SR); i1 = i0 + n
        L[i0:i1] += chunkL * e * lfo
        R[i0:i1] += chunkR * e * lfo

        # ── 2) 베이스 (화음 첫 박·셋째 박) ─────────────────────────────
        for b in (0, 2):
            fb = midi(bass)
            tb = ci * CHORD_BEATS * BEAT + b * BEAT
            if tb < 0: continue
            nb = int(1.9 * SR); t = np.arange(nb, dtype=np.float32) / SR
            w = np.sin(2 * np.pi * fb * t) + 0.28 * np.sin(2 * np.pi * 2 * fb * t) + 0.06 * np.sin(2 * np.pi * 3 * fb * t)
            env = np.minimum(t / 0.03, 1.0) * np.exp(-t / 1.05)
            ib = int(tb * SR); L[ib:ib + nb] += w * env * 0.22; R[ib:ib + nb] += w * env * 0.22

        # ── 3) 전기피아노 아르페지오 (8분음표) ─────────────────────────
        _, _, arp = CHORDS[ci % len(CHORDS)]
        for step, m in enumerate(arp):
            # 두 번째 바퀴는 살짝 다르게(꾸밈음) — 단조로움 방지
            if (ci // 4) % 2 == 1 and step in (3, 7):
                m = m + (7 if m < 66 else -5)
            t0n = ci * CHORD_BEATS * BEAT + step * BEAT / 2 + (0.012 if step % 2 else 0)
            f = midi(m)
            nd = int(2.2 * SR); t = np.arange(nd, dtype=np.float32) / SR
            w = (np.sin(2 * np.pi * f * t) + 0.34 * np.sin(2 * np.pi * 2 * f * t) * np.exp(-t / 0.35)
                 + 0.11 * np.sin(2 * np.pi * 3 * f * t) * np.exp(-t / 0.18)
                 + 0.05 * np.sin(2 * np.pi * 4.02 * f * t) * np.exp(-t / 0.08))
            env = np.minimum(t / 0.006, 1.0) * np.exp(-t / 0.75)
            vel = (0.15 if step % 4 == 0 else 0.10) * rng.uniform(0.88, 1.08)
            pan = 0.42 + 0.16 * np.sin(step * 1.1 + ci)
            i0n = int(t0n * SR)
            L[i0n:i0n + nd] += w * env * vel * (1 - pan)
            R[i0n:i0n + nd] += w * env * vel * pan

        # ── 4) 반짝임 (가끔 높은 음) ───────────────────────────────────
        if (ci % 3) == 1:
            m = [84, 81, 88, 86, 79, 84][ci % 6]
            f = midi(m); nd = int(1.8 * SR); t = np.arange(nd, dtype=np.float32) / SR
            w = np.sin(2 * np.pi * f * t) + 0.18 * np.sin(2 * np.pi * 2 * f * t)
            env = np.minimum(t / 0.004, 1.0) * np.exp(-t / 0.55)
            i0n = int((ci * CHORD_BEATS * BEAT + 2.5 * BEAT) * SR)
            L[i0n:i0n + nd] += w * env * 0.045; R[i0n:i0n + nd] += w * env * 0.055

    L = L[:N]; R = R[:N]

    # ── 5) 옅은 잔향 (지수 감쇠 노이즈 IR) ─────────────────────────────
    ir_len = int(2.4 * SR); t = np.arange(ir_len, dtype=np.float32) / SR
    ir = rng.standard_normal(ir_len).astype(np.float32) * np.exp(-t / 0.75)
    # 저역을 부드럽게 (간단한 이동평균으로 고역 억제)
    k = 24
    ir = np.convolve(ir, np.ones(k, np.float32) / k, mode="same")
    ir /= np.sqrt(np.sum(ir ** 2))
    nfft = 1 << int(np.ceil(np.log2(N + ir_len)))
    def conv(x):
        y = np.fft.irfft(np.fft.rfft(x, nfft) * np.fft.rfft(ir, nfft), nfft)[:N]
        return y.astype(np.float32)
    wetL = conv(L); wetR = conv(R)
    L = L + 0.26 * wetL; R = R + 0.26 * wetR

    # ── 6) 스테레오 폭 살짝, 클릭 방지 페이드, 정규화 ──────────────────
    mid = (L + R) * 0.5; side = (L - R) * 0.5 * 1.12
    L = mid + side; R = mid - side
    fade = int(0.06 * SR)
    for ch in (L, R):
        ch[:fade] *= np.linspace(0, 1, fade, dtype=np.float32)
        ch[-fade:] *= np.linspace(1, 0, fade, dtype=np.float32)
    peak = max(np.abs(L).max(), np.abs(R).max())
    L *= 0.86 / peak; R *= 0.86 / peak
    rms = np.sqrt(np.mean(L ** 2 + R ** 2) / 2)
    print(f"duration={DUR:.2f}s peak={0.86:.2f} rms={20*np.log10(rms):.1f} dBFS")
    return L, R


if __name__ == "__main__":
    L, R = render()
    path = os.path.join(OUT, "warm_pad_piano_72bpm.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
        inter = np.empty(len(L) * 2, np.float32); inter[0::2] = L; inter[1::2] = R
        w.writeframes((np.clip(inter, -1, 1) * 32767).astype("<i2").tobytes())
    print("saved", path, os.path.getsize(path), "bytes")
