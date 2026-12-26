#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Adapts shot-boundary detection ideas from Breakthrough/PySceneDetect (BSD-3-Clause),
# JuneYaooo/rea-video (Apache-2.0), and workflow validation gates from
# eternityspring/reelbench-skills (Apache-2.0).

import argparse
import importlib.util
import io
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Optional

HAS_NUMPY = importlib.util.find_spec("numpy") is not None
HAS_PILLOW = importlib.util.find_spec("PIL") is not None

AV_PKT_FLAG_DISCARD = 0x0004
AV_NOPTS_VALUE = -(2**63)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
STREAM_BATCH_FRAMES = 32

HEADER_RE = re.compile(r"^#(tb|media_type|codec_id|dimensions) (\d+): (\S+)$")
DIM_STDERR_RE = re.compile(r"Stream #\d+:\d+.*Video:.*?,\s*(\d{2,5})x(\d{2,5})\b")
ROTATION_STDERR_RE = re.compile(r"rotation of\s+(-?\d+(?:\.\d+)?)\s+degrees", re.IGNORECASE)
FPS_STDERR_RE = re.compile(r"(\d+(?:\.\d+)?)\s*fps\b")
INDEXED_SHEET_RE = re.compile(r"^sheet_\d+\.jpg$")
SILENCE_START_RE = re.compile(r"silence_start:\s*(-?\d+(?:\.\d+)?)")
SILENCE_END_RE = re.compile(r"silence_end:\s*(-?\d+(?:\.\d+)?)")
LUFS_RE = re.compile(r"\bI:\s*(-?\d+(?:\.\d+)?)\s*LUFS\b")
TIMECODE_RE = re.compile(r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[,.](\d{3})")
HTML_TAG_RE = re.compile(r"<[^>]+>")

VALID_SIZES = frozenset({"ECU", "CU", "MCU", "MS", "MLS", "LS", "ELS", "INSERT"})
VALID_CAMERAS = frozenset(
    {"static", "push-in", "pull-out", "pan", "tilt", "track", "handheld", "orbit", "zoom", "whip-pan"}
)
VALID_ROLES = frozenset(
    {"hook", "establish", "action", "dialogue", "reaction", "insert", "transition", "payoff", "cta"}
)
VALID_RHYTHMS = frozenset({"accel", "steady", "hold", "turn", "peak", "release"})
VAGUE_PHRASES = ("这个镜头", "本镜头", "该镜头", "画面展示了", "氛围感", "很有张力", "代入感", "高级感")


class BreakdownError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProbeInfo:
    path: Path
    width: int
    height: int
    codec: str
    duration: float
    fps: float
    frame_times: list[float]
    has_audio: bool
    audio_start: float
    audio_end: float


@dataclass(frozen=True)
class Boundary:
    frame_idx: int
    transition: str
    score: float


@dataclass(frozen=True)
class SubtitleCue:
    start: float
    end: float
    text: str


def _resolve_executable(candidate: str) -> Optional[str]:
    found = shutil.which(candidate)
    if found:
        return str(Path(found).resolve())
    path = Path(candidate).expanduser()
    if path.is_file() and os.access(path, os.X_OK):
        return str(path.resolve())
    return None


def resolve_ffmpeg(explicit: Optional[str] = None) -> str:
    if explicit:
        resolved = _resolve_executable(explicit)
        if resolved:
            return resolved
        raise BreakdownError(f"explicit --ffmpeg executable not found or not executable: {explicit}")
    for candidate in (os.environ.get("FFMPEG_BINARY"), shutil.which("ffmpeg")):
        if candidate:
            resolved = _resolve_executable(candidate)
            if resolved:
                return resolved
    if importlib.util.find_spec("imageio_ffmpeg") is not None:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return str(Path(exe).resolve())
    raise BreakdownError("ffmpeg executable not found via --ffmpeg, FFMPEG_BINARY, PATH, or imageio_ffmpeg")


def local_file_input(path: Path) -> list[str]:
    resolved = path.expanduser().resolve(strict=True)
    if not resolved.is_file():
        raise BreakdownError(f"not a regular file: {resolved}")
    return ["-protocol_whitelist", "file", "-i", f"file:{resolved}"]


def _parse_packet_flags(fields: list[str]) -> int:
    for item in fields[6:]:
        key, _, val = item.strip().partition("=")
        if key == "F":
            return int(val, 16)
    return 0


def probe_video(ffmpeg: str, video_path: Path) -> ProbeInfo:
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-nostats",
        *local_file_input(video_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c",
        "copy",
        "-f",
        "framecrc",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()[-400:]
        raise BreakdownError(f"ffmpeg probe failed for {video_path.name}: {err}")

    stdout_text = proc.stdout.decode("utf-8", errors="replace")
    stderr_text = proc.stderr.decode("utf-8", errors="replace")

    time_bases: dict[int, Fraction] = {}
    kinds: dict[int, str] = {}
    codecs: dict[int, str] = {}
    dims: dict[int, tuple[int, int]] = {}
    video_packets: list[tuple[int, int]] = []
    audio_packets: dict[int, list[tuple[int, int]]] = {}

    for raw_line in stdout_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            match = HEADER_RE.match(line)
            if match is None:
                continue
            key, idx, val = match.group(1), int(match.group(2)), match.group(3)
            if key == "tb":
                num, _, den = val.partition("/")
                time_bases[idx] = Fraction(int(num), int(den))
            elif key == "media_type":
                kinds[idx] = val
            elif key == "codec_id":
                codecs[idx] = val
            elif key == "dimensions":
                w_str, _, h_str = val.partition("x")
                dims[idx] = (int(w_str), int(h_str))
            continue
        fields = line.split(",")
        if len(fields) < 6:
            continue
        stream_idx = int(fields[0])
        pts = int(fields[2])
        pkt_dur = max(int(fields[3]), 0)
        if pts == AV_NOPTS_VALUE or (_parse_packet_flags(fields) & AV_PKT_FLAG_DISCARD):
            continue
        kind = kinds.get(stream_idx, "video" if stream_idx == 0 else "")
        if kind == "video":
            video_packets.append((pts, pkt_dur))
        elif kind == "audio":
            audio_packets.setdefault(stream_idx, []).append((pts, pkt_dur))

    video_idx = next((idx for idx, kind in sorted(kinds.items()) if kind == "video"), 0)
    tb = time_bases.get(video_idx)
    if tb is None or not video_packets:
        raise BreakdownError(f"no decodable video packets found in {video_path.name}")

    video_packets.sort(key=lambda item: item[0])
    first_pts = video_packets[0][0]
    frame_times = [float((pts - first_pts) * tb) for pts, _ in video_packets]
    max_end_pts = max(pts + dur for pts, dur in video_packets)
    duration = float((max_end_pts - first_pts) * tb)
    if duration <= 0 and len(frame_times) > 1:
        step = (frame_times[-1] - frame_times[0]) / max(len(frame_times) - 1, 1)
        duration = frame_times[-1] + step

    width, height = dims.get(video_idx, (0, 0))
    if width <= 0 or height <= 0:
        dim_match = DIM_STDERR_RE.search(stderr_text)
        if dim_match:
            width, height = int(dim_match.group(1)), int(dim_match.group(2))
    if width <= 0 or height <= 0:
        raise BreakdownError(f"unable to determine video dimensions for {video_path.name}")

    rot_match = ROTATION_STDERR_RE.search(stderr_text)
    if rot_match and (round(abs(float(rot_match.group(1)))) % 180 == 90):
        width, height = height, width

    fps = (len(frame_times) / duration) if duration > 0 else 24.0
    if len(frame_times) <= 1:
        fps_match = FPS_STDERR_RE.search(stderr_text)
        if fps_match:
            fps = float(fps_match.group(1))

    audio_starts: list[float] = []
    audio_ends: list[float] = []
    for a_idx, pkts in audio_packets.items():
        a_tb = time_bases.get(a_idx)
        if a_tb is None or not pkts:
            continue
        a_start = max(0, min(pts for pts, _ in pkts))
        a_end = max(pts + dur for pts, dur in pkts)
        if a_end > a_start:
            audio_starts.append(float(a_start * a_tb))
            audio_ends.append(float(a_end * a_tb))

    dur_clamped = max(duration, 0.001)
    has_audio = bool(audio_ends)
    a_start_sec = round(min(dur_clamped, min(audio_starts)), 3) if audio_starts else 0.0
    a_end_sec = round(min(dur_clamped, max(audio_ends)), 3) if audio_ends else 0.0
    if a_end_sec <= a_start_sec:
        has_audio = False
        a_start_sec, a_end_sec = 0.0, 0.0

    return ProbeInfo(
        path=video_path.expanduser().resolve(),
        width=width,
        height=height,
        codec=codecs.get(video_idx, "unknown"),
        duration=round(dur_clamped, 3),
        fps=round(fps, 3),
        frame_times=frame_times,
        has_audio=has_audio,
        audio_start=a_start_sec,
        audio_end=a_end_sec,
    )


def _extract_features_streaming(
    ffmpeg: str,
    video_path: Path,
    thumb_w: int,
    thumb_h: int,
    ignore_bottom: float,
    use_numpy: bool,
) -> tuple[list[float], list[float], list[float], list[float], list[float], list[bytes]]:
    keep_ratio = max(0.2, min(1.0, 1.0 - ignore_bottom))
    vf = f"crop=iw:trunc(ih*{keep_ratio:.4f}/2)*2:0:0,scale={thumb_w}:{thumb_h}:flags=bilinear,format=rgb24"
    frame_bytes = thumb_w * thumb_h * 3
    read_size = STREAM_BATCH_FRAMES * frame_bytes

    for sync_args in (["-fps_mode", "passthrough"], ["-vsync", "0"]):
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-v",
            "error",
            *local_file_input(video_path),
            "-map",
            "0:v:0",
            "-vf",
            vf,
            *sync_args,
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ]
        content_scores: list[float] = []
        changed_ratios: list[float] = []
        motion_scores: list[float] = []
        luma_means: list[float] = []
        luma_stds: list[float] = []
        mini_flat: list[bytes] = []

        np_prev_tail: Any = None
        std_prev_rgb: Optional[bytes] = None
        std_prev_hsl: Optional[tuple[list[float], list[float], list[float]]] = None
        carry = bytearray()

        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(read_size)
                if not chunk:
                    break
                carry.extend(chunk)
                usable_frames = len(carry) // frame_bytes
                if usable_frames == 0:
                    continue
                usable_bytes = bytes(carry[: usable_frames * frame_bytes])
                del carry[: usable_frames * frame_bytes]
                if use_numpy:
                    np_prev_tail = _consume_batch_numpy(
                        usable_bytes,
                        thumb_w,
                        thumb_h,
                        np_prev_tail,
                        content_scores,
                        changed_ratios,
                        motion_scores,
                        luma_means,
                        luma_stds,
                        mini_flat,
                    )
                else:
                    std_prev_rgb, std_prev_hsl = _consume_batch_stdlib(
                        usable_bytes,
                        thumb_w,
                        thumb_h,
                        std_prev_rgb,
                        std_prev_hsl,
                        content_scores,
                        changed_ratios,
                        motion_scores,
                        luma_means,
                        luma_stds,
                        mini_flat,
                    )
            rc = proc.wait(timeout=60)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()

        if rc == 0 and content_scores:
            return content_scores, changed_ratios, motion_scores, luma_means, luma_stds, mini_flat
    raise BreakdownError(f"failed to decode RGB thumbnails for {video_path.name}")


def _consume_batch_numpy(
    raw: bytes,
    thumb_w: int,
    thumb_h: int,
    prev_tail: Any,
    content_scores: list[float],
    changed_ratios: list[float],
    motion_scores: list[float],
    luma_means: list[float],
    luma_stds: list[float],
    mini_flat: list[bytes],
) -> Any:
    import numpy as np

    frame_bytes = thumb_w * thumb_h * 3
    count = len(raw) // frame_bytes
    arr = np.frombuffer(raw[: count * frame_bytes], dtype=np.uint8).reshape(count, thumb_h, thumb_w, 3)
    rgb_batch = arr.astype(np.float32)

    luma_batch = 0.299 * rgb_batch[:, :, :, 0] + 0.587 * rgb_batch[:, :, :, 1] + 0.114 * rgb_batch[:, :, :, 2]
    luma_means.extend(float(x) for x in luma_batch.mean(axis=(1, 2)))
    luma_stds.extend(float(x) for x in luma_batch.std(axis=(1, 2)))

    bh = thumb_h // 9
    bw = thumb_w // 24
    mini_arr = np.rint(rgb_batch[:, : bh * 9, : bw * 24, :].reshape(count, 9, bh, 24, bw, 3).mean(axis=(2, 4))).astype(
        np.uint8
    )
    raw_minis = mini_arr.reshape(count, 9 * 24 * 3).tobytes()
    stride = 9 * 24 * 3
    mini_flat.extend(raw_minis[pos * stride : (pos + 1) * stride] for pos in range(count))

    if prev_tail is None:
        rgb = rgb_batch
        content_scores.append(0.0)
        changed_ratios.append(0.0)
        motion_scores.append(0.0)
    else:
        rgb = np.concatenate([prev_tail, rgb_batch], axis=0)

    if rgb.shape[0] > 1:
        r = rgb[:, :, :, 0]
        g = rgb[:, :, :, 1]
        b = rgb[:, :, :, 2]
        luma = 0.299 * r + 0.587 * g + 0.114 * b
        vmax = rgb.max(axis=3)
        vmin = rgb.min(axis=3)
        delta = vmax - vmin
        sat = np.where(vmax > 1e-3, (delta / np.maximum(vmax, 1e-3)) * 255.0, 0.0)

        hue = np.zeros_like(vmax)
        mask = delta > 1e-3
        rmask = mask & (vmax == r)
        gmask = mask & (vmax == g) & ~rmask
        bmask = mask & ~rmask & ~gmask
        hue[rmask] = ((g[rmask] - b[rmask]) / delta[rmask]) % 6.0
        hue[gmask] = ((b[gmask] - r[gmask]) / delta[gmask]) + 2.0
        hue[bmask] = ((r[bmask] - g[bmask]) / delta[bmask]) + 4.0
        hue = hue * 30.0

        dh_raw = np.abs(hue[1:] - hue[:-1])
        dh = np.minimum(dh_raw, 180.0 - dh_raw) * (255.0 / 90.0)
        sat_weight = (sat[1:] + sat[:-1]) / 510.0
        ds = np.abs(sat[1:] - sat[:-1])
        dl = np.abs(luma[1:] - luma[:-1])
        c_val = ((dh * sat_weight + ds + dl) / 3.0).mean(axis=(1, 2)) * (100.0 / 255.0)
        max_channel_diff = np.abs(rgb[1:] - rgb[:-1]).max(axis=3)
        changed = (max_channel_diff >= 24.0).mean(axis=(1, 2))
        m_val = dl.mean(axis=(1, 2)) * (100.0 / 255.0)

        content_scores.extend(float(x) for x in c_val)
        changed_ratios.extend(float(x) for x in changed)
        motion_scores.extend(float(x) for x in m_val)

    return rgb_batch[-1:].copy()


def _rgb_to_hsl_pixel(r: int, g: int, b: int) -> tuple[float, float, float]:
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    vmax = r if r >= g and r >= b else (g if g >= b else b)
    vmin = r if r <= g and r <= b else (g if g <= b else b)
    delta = vmax - vmin
    if vmax == 0 or delta == 0:
        return 0.0, 0.0, luma
    sat = (delta * 255.0) / vmax
    if vmax == r:
        h6 = ((g - b) / delta) % 6.0
    elif vmax == g:
        h6 = ((b - r) / delta) + 2.0
    else:
        h6 = ((r - g) / delta) + 4.0
    return h6 * 30.0, sat, luma


def _consume_batch_stdlib(
    raw: bytes,
    thumb_w: int,
    thumb_h: int,
    prev_rgb: Optional[bytes],
    prev_hsl: Optional[tuple[list[float], list[float], list[float]]],
    content_scores: list[float],
    changed_ratios: list[float],
    motion_scores: list[float],
    luma_means: list[float],
    luma_stds: list[float],
    mini_flat: list[bytes],
) -> tuple[Optional[bytes], Optional[tuple[list[float], list[float], list[float]]]]:
    pixels = thumb_w * thumb_h
    frame_bytes = pixels * 3
    count = len(raw) // frame_bytes

    bh = thumb_h // 9
    bw = thumb_w // 24
    block_area = float(bh * bw)

    for idx in range(count):
        chunk = raw[idx * frame_bytes : (idx + 1) * frame_bytes]
        hsl_h = [0.0] * pixels
        hsl_s = [0.0] * pixels
        hsl_l = [0.0] * pixels
        luma_sum = 0.0
        luma_sq_sum = 0.0
        mini = [0.0] * (9 * 24 * 3)

        p_offset = 0
        p_idx = 0
        for y in range(thumb_h):
            by = y // bh
            in_mini_y = by < 9
            row_base = by * 24
            for x in range(thumb_w):
                r = chunk[p_offset]
                g = chunk[p_offset + 1]
                b = chunk[p_offset + 2]
                p_offset += 3

                luma = 0.299 * r + 0.587 * g + 0.114 * b
                vmax = r if (r >= g and r >= b) else (g if g >= b else b)
                vmin = r if (r <= g and r <= b) else (g if g <= b else b)
                delta = vmax - vmin
                if vmax == 0 or delta == 0:
                    hue = 0.0
                    sat = 0.0
                else:
                    sat = (delta * 255.0) / vmax
                    if vmax == r:
                        hue = (((g - b) / delta) % 6.0) * 30.0
                    elif vmax == g:
                        hue = (((b - r) / delta) + 2.0) * 30.0
                    else:
                        hue = (((r - g) / delta) + 4.0) * 30.0

                hsl_h[p_idx] = hue
                hsl_s[p_idx] = sat
                hsl_l[p_idx] = luma
                p_idx += 1

                luma_sum += luma
                luma_sq_sum += luma * luma
                if in_mini_y:
                    bx = x // bw
                    if bx < 24:
                        m_idx = (row_base + bx) * 3
                        mini[m_idx] += r
                        mini[m_idx + 1] += g
                        mini[m_idx + 2] += b

        inv_area = 1.0 / block_area
        mini_flat.append(bytes(min(255, max(0, round(val * inv_area))) for val in mini))

        mean_l = luma_sum / pixels
        var_l = max(0.0, (luma_sq_sum / pixels) - (mean_l * mean_l))
        luma_means.append(mean_l)
        luma_stds.append(math.sqrt(var_l))

        if prev_rgb is None or prev_hsl is None:
            content_scores.append(0.0)
            changed_ratios.append(0.0)
            motion_scores.append(0.0)
        else:
            prev_h, prev_s, prev_l = prev_hsl
            c_acc = 0.0
            m_acc = 0.0
            changed_cnt = 0
            hue_scale = 255.0 / 90.0
            for p_i in range(pixels):
                dh_raw = abs(hsl_h[p_i] - prev_h[p_i])
                dh = (dh_raw if dh_raw <= 90.0 else 180.0 - dh_raw) * hue_scale
                s1 = prev_s[p_i]
                s2 = hsl_s[p_i]
                dl = abs(hsl_l[p_i] - prev_l[p_i])
                c_acc += (dh * ((s1 + s2) / 510.0) + abs(s2 - s1) + dl) / 3.0
                m_acc += dl
                b_off = p_i * 3
                if (
                    abs(chunk[b_off] - prev_rgb[b_off]) >= 24
                    or abs(chunk[b_off + 1] - prev_rgb[b_off + 1]) >= 24
                    or abs(chunk[b_off + 2] - prev_rgb[b_off + 2]) >= 24
                ):
                    changed_cnt += 1
            scale = 100.0 / (255.0 * pixels)
            content_scores.append(c_acc * scale)
            motion_scores.append(m_acc * scale)
            changed_ratios.append(changed_cnt / pixels)

        prev_rgb = chunk
        prev_hsl = (hsl_h, hsl_s, hsl_l)

    return prev_rgb, prev_hsl


def _mini_content_distance(vec_a: bytes, vec_b: bytes) -> float:
    pixels = len(vec_a) // 3
    acc = 0.0
    for i in range(pixels):
        off = i * 3
        h1, s1, l1 = _rgb_to_hsl_pixel(vec_a[off], vec_a[off + 1], vec_a[off + 2])
        h2, s2, l2 = _rgb_to_hsl_pixel(vec_b[off], vec_b[off + 1], vec_b[off + 2])
        dh_raw = abs(h2 - h1)
        dh = (dh_raw if dh_raw <= 90.0 else 180.0 - dh_raw) * (255.0 / 90.0)
        acc += (dh * ((s1 + s2) / 510.0) + abs(s2 - s1) + abs(l2 - l1)) / 3.0
    return acc * (100.0 / (255.0 * pixels))


def _reject_flash_returns(
    content_scores: list[float],
    mini_flat: list[bytes],
    fps: float,
) -> list[bool]:
    count = len(content_scores)
    suppressed = [False] * count
    lookahead = max(3, round(fps * 0.20))
    idx = 1
    while idx < count - 1:
        if content_scores[idx] >= 8.0:
            return_idx = -1
            limit = min(count - 1, idx + lookahead)
            for nxt in range(idx + 1, limit + 1):
                dist = _mini_content_distance(mini_flat[idx - 1], mini_flat[nxt])
                if dist < min(10.0, 0.42 * content_scores[idx]):
                    return_idx = nxt
                    break
            if return_idx != -1:
                for mark in range(idx, return_idx + 1):
                    suppressed[mark] = True
                idx = return_idx + 1
                continue
        idx += 1
    return suppressed


def _detect_fades(
    luma_means: list[float],
    luma_stds: list[float],
    mini_flat: list[bytes],
    fps: float,
) -> tuple[list[Boundary], list[bool]]:
    count = len(luma_means)
    flat_extreme = [((luma_means[i] < 18.0) or (luma_means[i] > 237.0)) and (luma_stds[i] < 11.0) for i in range(count)]
    runs: list[tuple[int, int]] = []
    idx = 0
    while idx < count:
        if not flat_extreme[idx]:
            idx += 1
            continue
        end = idx
        while end + 1 < count and (flat_extreme[end + 1] or (end + 2 < count and flat_extreme[end + 2])):
            end += 1
        runs.append((idx, end))
        idx = end + 1

    boundaries: list[Boundary] = []
    masked = [False] * count
    pad = max(3, round(fps * 0.35))
    for r_start, r_end in runs:
        if r_start < 2 or r_end >= count - 2:
            continue
        pre = max(0, r_start - pad)
        post = min(count - 1, r_end + pad)
        diff = _mini_content_distance(mini_flat[pre], mini_flat[post])
        if diff >= 8.0:
            cut_frame = min(count - 1, r_end + 1)
            boundaries.append(Boundary(frame_idx=cut_frame, transition="fade", score=round(diff, 2)))
            for m_i in range(pre, post + 1):
                masked[m_i] = True
    return boundaries, masked


def _detect_hard_cuts(
    content_scores: list[float],
    changed_ratios: list[float],
    suppressed: list[bool],
    fade_masked: list[bool],
    fps: float,
    adaptive_threshold: float,
) -> list[Boundary]:
    count = len(content_scores)
    radius = max(4, round(fps * 0.45))
    cuts: list[Boundary] = []
    for i in range(1, count):
        if suppressed[i] or fade_masked[i]:
            continue
        score = content_scores[i]
        if score < content_scores[i - 1]:
            continue
        if i + 1 < count and score < content_scores[i + 1]:
            continue
        if changed_ratios[i] < 0.22:
            continue
        lo = max(1, i - radius)
        hi = min(count, i + radius + 1)
        neighbors = [content_scores[j] for j in range(lo, hi) if abs(j - i) > 1 and not suppressed[j]]
        baseline = statistics.median(neighbors) if neighbors else 1.0
        ratio = score / max(baseline, 0.9)
        if (score >= 9.5 and ratio >= adaptive_threshold) or (score >= 26.0 and ratio >= 1.8):
            cuts.append(Boundary(frame_idx=i, transition="cut", score=round(score, 2)))
    return cuts


def _detect_linear_dissolves(
    content_scores: list[float],
    mini_flat: list[bytes],
    occupied_mask: list[bool],
    fps: float,
) -> list[Boundary]:
    count = len(mini_flat)
    half_span = max(4, round(fps * 0.35))
    if count < 2 * half_span + 3:
        return []

    dims = len(mini_flat[0])
    pixels = dims // 3
    candidates: list[tuple[int, float]] = []

    for i in range(half_span, count - half_span):
        if any(occupied_mask[j] for j in range(i - half_span, i + half_span + 1)):
            continue
        vec_a = mini_flat[i - half_span]
        vec_m = mini_flat[i]
        vec_b = mini_flat[i + half_span]

        abs_ba_sum = 0.0
        dot_num = 0.0
        dot_den = 0.0
        changed_px = 0
        for p_i in range(pixels):
            off = p_i * 3
            max_ch = 0.0
            for c_i in range(3):
                ba = vec_b[off + c_i] - vec_a[off + c_i]
                ma = vec_m[off + c_i] - vec_a[off + c_i]
                aba = abs(ba)
                abs_ba_sum += aba
                if aba > max_ch:
                    max_ch = aba
                dot_num += ma * ba
                dot_den += ba * ba
            if max_ch >= 24.0:
                changed_px += 1

        diff_ab = abs_ba_sum / dims
        if diff_ab < 26.0 or (changed_px / pixels) < 0.35 or dot_den <= 1e-6:
            continue
        alpha = dot_num / dot_den
        if not (0.25 <= alpha <= 0.75):
            continue

        window_scores = content_scores[i - half_span + 1 : i + half_span + 1]
        if not window_scores or (max(window_scores) * 2.55) >= 0.45 * diff_ab:
            continue

        win_mean = sum(window_scores) / len(window_scores)
        flank_means: list[float] = []
        if i - 2 * half_span >= 1:
            left_flank = content_scores[i - 2 * half_span : i - half_span]
            if left_flank:
                flank_means.append(sum(left_flank) / len(left_flank))
        if i + 2 * half_span + 1 <= count:
            right_flank = content_scores[i + half_span + 1 : i + 2 * half_span + 1]
            if right_flank:
                flank_means.append(sum(right_flank) / len(right_flank))
        if flank_means and win_mean <= 1.35 * min(flank_means):
            continue

        resid_sum = 0.0
        for d_i in range(dims):
            pred = vec_a[d_i] + alpha * (vec_b[d_i] - vec_a[d_i])
            resid_sum += abs(vec_m[d_i] - pred)
        resid = (resid_sum / dims) / diff_ab
        if resid <= 0.22:
            candidates.append((i, resid))

    dissolves: list[Boundary] = []
    idx = 0
    while idx < len(candidates):
        best_frame, best_resid = candidates[idx]
        end = idx
        while end + 1 < len(candidates) and candidates[end + 1][0] - candidates[end][0] <= half_span:
            end += 1
            if candidates[end][1] < best_resid:
                best_frame, best_resid = candidates[end]
        dissolves.append(
            Boundary(frame_idx=best_frame, transition="dissolve", score=round((1.0 - best_resid) * 30.0, 2))
        )
        idx = end + 1
    return dissolves


def _consolidate_boundaries(
    boundaries: list[Boundary],
    frame_times: list[float],
    duration: float,
    min_shot: float,
) -> list[Boundary]:
    priority = {"manual": 4, "fade": 3, "cut": 2, "dissolve": 1}
    ordered = sorted(boundaries, key=lambda b: (b.frame_idx, -priority.get(b.transition, 0), -b.score))
    kept: list[Boundary] = []
    for item in ordered:
        if item.frame_idx <= 0 or item.frame_idx >= len(frame_times):
            continue
        t_cur = frame_times[item.frame_idx]
        if t_cur < min_shot or (duration - t_cur) < min_shot:
            continue
        if not kept:
            kept.append(item)
            continue
        prev = kept[-1]
        t_prev = frame_times[prev.frame_idx]
        if (t_cur - t_prev) >= min_shot:
            kept.append(item)
        else:
            prev_rank = (priority.get(prev.transition, 0), prev.score)
            cur_rank = (priority.get(item.transition, 0), item.score)
            if cur_rank > prev_rank:
                kept[-1] = item
    return kept


def detect_shots(
    ffmpeg: str,
    probe: ProbeInfo,
    *,
    ignore_bottom: float,
    min_shot: float,
    adaptive_threshold: float,
    no_dissolve: bool,
    backend: str,
) -> tuple[list[Boundary], list[float], list[float], str]:
    use_numpy = (backend == "numpy") or (backend == "auto" and HAS_NUMPY)
    if backend == "numpy" and not HAS_NUMPY:
        raise BreakdownError("numpy requested via --backend numpy, but numpy is not installed")
    thumb_w, thumb_h = 96, 54
    backend_label = f"numpy-hsv-{thumb_w}x{thumb_h}" if use_numpy else f"stdlib-hsv-{thumb_w}x{thumb_h}"

    content_scores, changed_ratios, motion_scores, luma_means, luma_stds, mini_flat = _extract_features_streaming(
        ffmpeg, probe.path, thumb_w, thumb_h, ignore_bottom, use_numpy
    )

    decoded_count = len(content_scores)
    if decoded_count == 0:
        raise BreakdownError(f"decoded zero video frames from {probe.path.name}")

    frame_times = list(probe.frame_times[:decoded_count])
    if len(frame_times) < decoded_count:
        step = 1.0 / max(probe.fps, 1.0)
        base = frame_times[-1] if frame_times else 0.0
        missing = decoded_count - len(frame_times)
        frame_times.extend(base + extra * step for extra in range(1, missing + 1))

    suppressed = _reject_flash_returns(content_scores, mini_flat, probe.fps)
    fades, fade_masked = _detect_fades(luma_means, luma_stds, mini_flat, probe.fps)
    hard_cuts = _detect_hard_cuts(
        content_scores, changed_ratios, suppressed, fade_masked, probe.fps, adaptive_threshold
    )

    occupied = [suppressed[i] or fade_masked[i] for i in range(decoded_count)]
    pad = max(2, round(probe.fps * 0.25))
    for cut in hard_cuts:
        for j in range(max(0, cut.frame_idx - pad), min(decoded_count, cut.frame_idx + pad + 1)):
            occupied[j] = True

    dissolves = [] if no_dissolve else _detect_linear_dissolves(content_scores, mini_flat, occupied, probe.fps)
    merged = _consolidate_boundaries([*fades, *hard_cuts, *dissolves], frame_times, probe.duration, min_shot)
    return merged, frame_times, [round(val, 4) for val in motion_scores], backend_label


def analyze_audio(ffmpeg: str, probe: ProbeInfo) -> tuple[list[tuple[float, float]], Optional[float]]:
    if not probe.has_audio or probe.audio_end <= probe.audio_start:
        return [], None
    audio_floor = max(0.0, probe.audio_start)
    audio_limit = min(probe.duration, probe.audio_end)
    if audio_limit <= audio_floor:
        return [], None
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-nostats",
        "-v",
        "info",
        *local_file_input(probe.path),
        "-map",
        "0:a:0",
        "-vn",
        "-af",
        "silencedetect=n=-35dB:d=0.3,ebur128=framelog=quiet",
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
    if proc.returncode != 0:
        return [], None
    stderr_text = proc.stderr.decode("utf-8", errors="replace")

    silences: list[tuple[float, float]] = []
    cur_start: Optional[float] = None
    for line in stderr_text.splitlines():
        s_match = SILENCE_START_RE.search(line)
        if s_match:
            cur_start = min(audio_limit, max(audio_floor, float(s_match.group(1))))
            continue
        e_match = SILENCE_END_RE.search(line)
        if e_match:
            end_val = min(audio_limit, max(audio_floor, float(e_match.group(1))))
            start_val = audio_floor if cur_start is None else min(cur_start, end_val)
            if end_val > start_val:
                silences.append((start_val, end_val))
            cur_start = None
    if cur_start is not None and audio_limit > cur_start:
        silences.append((cur_start, audio_limit))

    silences.sort()
    active: list[tuple[float, float]] = []
    cursor = audio_floor
    for s_start, s_end in silences:
        if s_start > cursor + 0.02:
            active.append((round(cursor, 3), round(s_start, 3)))
        cursor = max(cursor, s_end)
    if audio_limit > cursor + 0.02:
        active.append((round(cursor, 3), round(audio_limit, 3)))

    lufs_matches = LUFS_RE.findall(stderr_text)
    integrated_lufs = round(float(lufs_matches[-1]), 2) if lufs_matches else None
    if integrated_lufs is not None and integrated_lufs <= -70.0 and not active:
        integrated_lufs = None
    return active, integrated_lufs


def _hms_to_seconds(hours: Optional[str], minutes: str, seconds: str, millis: str) -> float:
    h_val = int(hours) if hours else 0
    return h_val * 3600.0 + int(minutes) * 60.0 + int(seconds) + int(millis) / 1000.0


def parse_subtitles(subtitle_path: Path) -> list[SubtitleCue]:
    raw_text = subtitle_path.expanduser().resolve(strict=True).read_text(encoding="utf-8-sig", errors="replace")
    blocks = re.split(r"\r?\n\s*\r?\n", raw_text.strip())
    cues: list[SubtitleCue] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines or lines[0].upper().startswith("WEBVTT") or lines[0].startswith("NOTE"):
            continue
        tc_idx = next((idx for idx, ln in enumerate(lines) if TIMECODE_RE.search(ln)), -1)
        if tc_idx == -1:
            continue
        match = TIMECODE_RE.search(lines[tc_idx])
        if match is None:
            continue
        start = _hms_to_seconds(match.group(1), match.group(2), match.group(3), match.group(4))
        end = _hms_to_seconds(match.group(5), match.group(6), match.group(7), match.group(8))
        body = " ".join(HTML_TAG_RE.sub("", ln).strip() for ln in lines[tc_idx + 1 :] if ln.strip())
        if body and end > start:
            cues.append(SubtitleCue(start=round(start, 3), end=round(end, 3), text=body))
    return cues


def _shot_motion_median(frame_motion: list[float], start_frame: int, end_frame: int) -> float:
    span = frame_motion[start_frame + 1 : end_frame]
    if not span:
        return 0.0
    if len(span) >= 7:
        trim = max(1, int(len(span) * 0.15))
        trimmed = span[trim:-trim]
        if trimmed:
            span = trimmed
    return round(float(statistics.median(span)), 3)


def _motion_class(motion_median: float) -> str:
    if motion_median < 1.5:
        return "low"
    if motion_median < 6.0:
        return "medium"
    return "high"


def _overlap_ratio(start: float, end: float, spans: list[tuple[float, float]]) -> float:
    dur = end - start
    if dur <= 0:
        return 0.0
    covered = 0.0
    for s_start, s_end in spans:
        lo = max(start, s_start)
        hi = min(end, s_end)
        if hi > lo:
            covered += hi - lo
    return round(min(1.0, covered / dur), 3)


def _align_cues(start: float, end: float, cues: list[SubtitleCue]) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for cue in cues:
        overlap = min(end, cue.end) - max(start, cue.start)
        if overlap <= 0.08:
            continue
        pre = cue.start < (start - 0.12)
        post = cue.end > (end + 0.12)
        carryover = "bridge" if (pre and post) else ("j_cut" if pre else ("l_cut" if post else None))
        matched.append({"start": cue.start, "end": cue.end, "text": cue.text, "carryover": carryover})
    return matched


def build_shots_payload(
    *,
    video_meta: dict[str, Any],
    detector_meta: dict[str, Any],
    boundaries: list[Boundary],
    frame_times: list[float],
    frame_motion: list[float],
    active_spans: list[tuple[float, float]],
    cues: list[SubtitleCue],
    manual_edits: dict[str, list[float]],
    preserved_annotations: Optional[dict[tuple[int, int], dict[str, str]]] = None,
) -> dict[str, Any]:
    total_frames = len(frame_times)
    duration = float(video_meta["duration"])
    points = [Boundary(frame_idx=0, transition="start", score=0.0), *boundaries]
    shots: list[dict[str, Any]] = []

    for idx, point in enumerate(points, start=1):
        s_frame = point.frame_idx
        e_frame = points[idx].frame_idx if idx < len(points) else total_frames
        s_time = 0.0 if idx == 1 else round(frame_times[s_frame], 3)
        e_time = round(duration if idx == len(points) else frame_times[e_frame], 3)
        shot_dur = round(max(0.001, e_time - s_time), 3)
        mot = _shot_motion_median(frame_motion, s_frame, e_frame)
        subs = _align_cues(s_time, e_time, cues)
        kept = (preserved_annotations or {}).get((s_frame, e_frame), {})
        default_dialogue = " / ".join(item["text"] for item in subs) if subs else ""

        shots.append(
            {
                "id": f"S{idx:02d}",
                "index": idx,
                "start_frame": s_frame,
                "end_frame": e_frame,
                "start": s_time,
                "end": e_time,
                "duration": shot_dur,
                "transition_in": point.transition,
                "motion_median": mot,
                "motion_class": _motion_class(mot),
                "audio_active_ratio": _overlap_ratio(s_time, e_time, active_spans),
                "subtitles": subs,
                "size": kept.get("size", ""),
                "camera": kept.get("camera", ""),
                "role": kept.get("role", ""),
                "rhythm": kept.get("rhythm", ""),
                "visual": kept.get("visual", ""),
                "dialogue": kept.get("dialogue", default_dialogue),
            }
        )

    durations = sorted(item["duration"] for item in shots)
    p90_idx = min(len(durations) - 1, max(0, math.ceil(len(durations) * 0.9) - 1))
    transitions_count: dict[str, int] = {}
    for item in shots[1:]:
        tr = item["transition_in"]
        transitions_count[tr] = transitions_count.get(tr, 0) + 1

    cuts_count = max(0, len(shots) - 1)
    summary = {
        "shot_count": len(shots),
        "cuts_per_min": round((cuts_count / duration) * 60.0, 2) if duration > 0 else 0.0,
        "avg_duration": round(sum(durations) / len(durations), 3),
        "median_duration": round(float(statistics.median(durations)), 3),
        "min_duration": durations[0],
        "max_duration": durations[-1],
        "p90_duration": durations[p90_idx],
        "transitions": transitions_count,
    }
    return {
        "schema_version": "1.0",
        "video": video_meta,
        "detector": detector_meta,
        "summary": summary,
        "manual_edits": manual_edits,
        "shots": shots,
    }


def _split_png_stream(data: bytes) -> list[bytes]:
    chunks: list[bytes] = []
    idx = 0
    limit = len(data)
    while idx < limit:
        sig_pos = data.find(PNG_SIGNATURE, idx)
        if sig_pos == -1:
            break
        cursor = sig_pos + 8
        found_end = False
        while cursor + 8 <= limit:
            length = int.from_bytes(data[cursor : cursor + 4], "big")
            chunk_type = data[cursor + 4 : cursor + 8]
            next_cursor = cursor + 8 + length + 4
            if next_cursor > limit:
                break
            cursor = next_cursor
            if chunk_type == b"IEND":
                chunks.append(data[sig_pos:cursor])
                found_end = True
                break
        if not found_end:
            break
        idx = cursor
    return chunks


def _png_dimensions(png_bytes: bytes) -> Optional[tuple[int, int]]:
    if len(png_bytes) >= 24 and png_bytes.startswith(PNG_SIGNATURE) and png_bytes[12:16] == b"IHDR":
        w_val = int.from_bytes(png_bytes[16:20], "big")
        h_val = int.from_bytes(png_bytes[20:24], "big")
        if w_val > 0 and h_val > 0:
            return w_val, h_val
    return None


def _extract_png_frames_by_index(
    ffmpeg: str,
    video_path: Path,
    unique_indices: list[int],
    max_edge: int = 960,
) -> dict[int, bytes]:
    if not unique_indices:
        return {}
    result: dict[int, bytes] = {}
    batch_size = 64
    for offset in range(0, len(unique_indices), batch_size):
        batch = unique_indices[offset : offset + batch_size]
        selector = "+".join(f"eq(n\\,{idx})" for idx in batch)
        scale = f"scale='if(gte(iw,ih),min({max_edge},iw),-2)':'if(gte(iw,ih),-2,min({max_edge},ih))'"
        proc: Optional[subprocess.CompletedProcess[bytes]] = None
        for sync_args in (["-fps_mode", "passthrough"], ["-vsync", "0"]):
            cmd = [
                ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-nostats",
                "-v",
                "error",
                *local_file_input(video_path),
                "-map",
                "0:v:0",
                "-vf",
                f"select='{selector}',{scale}",
                *sync_args,
                "-f",
                "image2pipe",
                "-c:v",
                "png",
                "-",
            ]
            candidate = subprocess.run(cmd, capture_output=True, timeout=180, check=False)
            if candidate.returncode == 0 and candidate.stdout:
                proc = candidate
                break
        if proc is None:
            raise BreakdownError(f"failed extracting contact-sheet frames from {video_path.name}")
        chunks = _split_png_stream(proc.stdout)
        if len(chunks) != len(batch):
            raise BreakdownError(f"expected {len(batch)} extracted frames, got {len(chunks)}")
        for pos in range(len(batch)):
            result[batch[pos]] = chunks[pos]
    return result


def _format_mmss(seconds: float) -> str:
    mins, secs = divmod(max(0.0, seconds), 60.0)
    return f"{int(mins):02d}:{secs:05.2f}"


def _render_sheets_pillow(
    tiles: list[dict[str, Any]],
    png_map: dict[int, bytes],
    sheets_dir: Path,
    cols: int,
    rows: int,
    tile_width: int,
    aspect: float,
    video_name: str,
    mode: str,
) -> list[dict[str, Any]]:
    from PIL import Image, ImageDraw, ImageFont

    tile_height = max(60, round(tile_width / aspect))
    pad = 8
    header_h = 36
    label_h = 40
    per_sheet = cols * rows
    try:
        header_font = ImageFont.load_default(size=20)
        label_font = ImageFont.load_default(size=15)
    except TypeError:
        header_font = ImageFont.load_default()
        label_font = ImageFont.load_default()

    sheets_meta: list[dict[str, Any]] = []
    total_sheets = math.ceil(len(tiles) / per_sheet)
    for s_idx in range(total_sheets):
        chunk = tiles[s_idx * per_sheet : (s_idx + 1) * per_sheet]
        used_rows = math.ceil(len(chunk) / cols)
        canvas_w = cols * tile_width + pad * (cols + 1)
        canvas_h = header_h + used_rows * (tile_height + label_h) + pad * (used_rows + 1)
        sheet = Image.new("RGB", (canvas_w, canvas_h), (24, 24, 24))
        draw = ImageDraw.Draw(sheet)
        draw.text(
            (pad, 8),
            f"{video_name}  |  mode={mode}  |  sheet {s_idx + 1}/{total_sheets}",
            fill=(240, 240, 240),
            font=header_font,
        )

        entries: list[dict[str, Any]] = []
        for pos, tile in enumerate(chunk):
            r_i, c_i = divmod(pos, cols)
            left = pad + c_i * (tile_width + pad)
            top = header_h + pad + r_i * (tile_height + label_h + pad)
            img = Image.open(io.BytesIO(png_map[tile["frame"]])).convert("RGB")
            sheet.paste(img.resize((tile_width, tile_height), Image.Resampling.LANCZOS), (left, top))

            line1 = f"{tile['label']}  @{_format_mmss(tile['time'])}  ({tile['duration']:.2f}s)"
            aud_pct = round(float(tile["audio_ratio"]) * 100)
            line2 = f"{tile['transition'].upper()}  M:{tile['motion']:.2f}  AUD:{aud_pct}%"
            draw.text((left, top + tile_height + 3), line1, fill=(240, 240, 240), font=label_font)
            draw.text((left, top + tile_height + 21), line2, fill=(130, 205, 255), font=label_font)

            entries.append(
                {
                    "row": r_i,
                    "col": c_i,
                    "shot_id": tile["shot_id"],
                    "phase": tile["phase"],
                    "frame": tile["frame"],
                    "time": tile["time"],
                    "box": [left, top, left + tile_width, top + tile_height],
                }
            )

        out_file = sheets_dir / f"sheet_{s_idx + 1:02d}.jpg"
        sheet.save(out_file, format="JPEG", quality=85)
        sheets_meta.append({"file": out_file.name, "path": str(out_file), "tiles": entries})
    return sheets_meta


def _render_sheets_ffmpeg(
    ffmpeg: str,
    tiles: list[dict[str, Any]],
    png_map: dict[int, bytes],
    sheets_dir: Path,
    cols: int,
    rows: int,
    tile_width: int,
    aspect: float,
) -> list[dict[str, Any]]:
    tile_height = max(60, (round(tile_width / aspect) // 2) * 2)
    even_width = (tile_width // 2) * 2
    pad = 8
    per_sheet = cols * rows
    total_sheets = math.ceil(len(tiles) / per_sheet)
    sheets_meta: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="shot_tiles_") as tmp_str:
        tmp_dir = Path(tmp_str)
        for s_idx in range(total_sheets):
            chunk = tiles[s_idx * per_sheet : (s_idx + 1) * per_sheet]
            used_rows = math.ceil(len(chunk) / cols)
            seq_dir = tmp_dir / f"s_{s_idx:02d}"
            seq_dir.mkdir(parents=True, exist_ok=True)
            entries: list[dict[str, Any]] = []
            for pos, tile in enumerate(chunk):
                (seq_dir / f"tile_{pos + 1:03d}.png").write_bytes(png_map[tile["frame"]])
                r_i, c_i = divmod(pos, cols)
                cell_w = even_width + pad
                cell_h = tile_height + pad
                left = c_i * cell_w + pad // 2
                top = r_i * cell_h + pad // 2
                entries.append(
                    {
                        "row": r_i,
                        "col": c_i,
                        "shot_id": tile["shot_id"],
                        "phase": tile["phase"],
                        "frame": tile["frame"],
                        "time": tile["time"],
                        "box": [left, top, left + even_width, top + tile_height],
                    }
                )
            out_file = sheets_dir / f"sheet_{s_idx + 1:02d}.jpg"
            vf = (
                f"scale={even_width}:{tile_height},"
                f"pad={even_width + pad}:{tile_height + pad}:{pad // 2}:{pad // 2}:color=0x181818,"
                f"tile={cols}x{used_rows}:color=0x181818"
            )
            cmd = [
                ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-nostats",
                "-v",
                "error",
                "-y",
                "-start_number",
                "1",
                "-i",
                str(seq_dir / "tile_%03d.png"),
                "-vf",
                vf,
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(out_file),
            ]
            proc = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
            if proc.returncode != 0 or not out_file.is_file():
                raise BreakdownError(f"ffmpeg tile rendering failed for {out_file.name}")
            sheets_meta.append({"file": out_file.name, "path": str(out_file), "tiles": entries})
    return sheets_meta


def cmd_analyze(args: argparse.Namespace) -> int:
    ffmpeg = resolve_ffmpeg(args.ffmpeg)
    video_path = Path(args.video).expanduser().resolve(strict=True)
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    probe = probe_video(ffmpeg, video_path)
    boundaries, frame_times, frame_motion, backend_label = detect_shots(
        ffmpeg,
        probe,
        ignore_bottom=args.ignore_bottom,
        min_shot=args.min_shot,
        adaptive_threshold=args.adaptive_threshold,
        no_dissolve=args.no_dissolve,
        backend=args.backend,
    )
    active_spans, integrated_lufs = analyze_audio(ffmpeg, probe)
    cues = parse_subtitles(Path(args.srt)) if args.srt else []

    video_meta = {
        "path": str(probe.path),
        "filename": probe.path.name,
        "width": probe.width,
        "height": probe.height,
        "codec": probe.codec,
        "duration": probe.duration,
        "fps": probe.fps,
        "frame_count": len(frame_times),
        "has_audio": probe.has_audio,
        "audio_start": probe.audio_start,
        "audio_end": probe.audio_end,
        "integrated_lufs": integrated_lufs,
    }
    detector_meta = {
        "backend": backend_label,
        "ignore_bottom": args.ignore_bottom,
        "min_shot": args.min_shot,
        "adaptive_threshold": args.adaptive_threshold,
        "dissolve_enabled": not args.no_dissolve,
    }
    payload = build_shots_payload(
        video_meta=video_meta,
        detector_meta=detector_meta,
        boundaries=boundaries,
        frame_times=frame_times,
        frame_motion=frame_motion,
        active_spans=active_spans,
        cues=cues,
        manual_edits={"splits": [], "merges": []},
    )

    shots_file = out_dir / "shots.json"
    track_file = out_dir / "track.json"
    shots_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    track_payload = {
        "frame_times": [round(t, 4) for t in frame_times],
        "frame_motion": frame_motion,
        "active_spans": [list(span) for span in active_spans],
        "cues": [{"start": c.start, "end": c.end, "text": c.text} for c in cues],
    }
    track_file.write_text(json.dumps(track_payload, ensure_ascii=False) + "\n", encoding="utf-8")

    print(
        json.dumps(
            {
                "shots_json": str(shots_file),
                "track_json": str(track_file),
                "backend": backend_label,
                "video": video_meta,
                "summary": payload["summary"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_sheets(args: argparse.Namespace) -> int:
    shots_path = Path(args.shots_json).expanduser().resolve(strict=True)
    payload = json.loads(shots_path.read_text(encoding="utf-8"))
    video_path = Path(args.video or payload["video"]["path"]).expanduser().resolve(strict=True)
    ffmpeg = resolve_ffmpeg(args.ffmpeg)

    use_pillow = (args.renderer == "pillow") or (args.renderer == "auto" and HAS_PILLOW)
    if args.renderer == "pillow" and not HAS_PILLOW:
        raise BreakdownError("Pillow requested via --renderer pillow, but PIL is not installed")

    grid_match = re.fullmatch(r"(\d+)x(\d+)", args.grid.strip().lower())
    if grid_match is None:
        raise BreakdownError(f"invalid --grid {args.grid!r}, expected COLSxROWS such as 4x4")
    cols, rows = int(grid_match.group(1)), int(grid_match.group(2))
    if cols < 1 or rows < 1:
        raise BreakdownError("--grid columns and rows must be >= 1")
    if args.mode == "ab" and cols % 2 != 0:
        cols += 1

    track_path = shots_path.parent / "track.json"
    frame_times: list[float] = []
    if track_path.is_file():
        frame_times = json.loads(track_path.read_text(encoding="utf-8")).get("frame_times", [])

    tiles: list[dict[str, Any]] = []
    for shot in payload["shots"]:
        s_frame = int(shot["start_frame"])
        e_frame = max(s_frame + 1, int(shot["end_frame"]))
        span = e_frame - s_frame
        if args.mode == "mid":
            picks = [("MID", s_frame + (span - 1) // 2)]
        else:
            f_a = s_frame + min(span - 1, max(0, int((span - 1) * 0.15)))
            f_b = s_frame + min(span - 1, max(0, int((span - 1) * 0.85)))
            picks = [("A", f_a), ("B", f_b)]
        for phase, f_idx in picks:
            t_sec = (
                round(float(frame_times[f_idx]), 3)
                if f_idx < len(frame_times)
                else round(float(shot["start"]) + ((f_idx - s_frame) / max(span, 1)) * float(shot["duration"]), 3)
            )
            label = shot["id"] if args.mode == "mid" else f"{shot['id']}·{phase}"
            tiles.append(
                {
                    "shot_id": shot["id"],
                    "phase": phase,
                    "label": label,
                    "frame": f_idx,
                    "time": t_sec,
                    "duration": float(shot["duration"]),
                    "transition": shot["transition_in"],
                    "motion": float(shot["motion_median"]),
                    "audio_ratio": float(shot["audio_active_ratio"]),
                }
            )

    unique_indices = sorted({item["frame"] for item in tiles})
    png_map = _extract_png_frames_by_index(ffmpeg, video_path, unique_indices)

    sheets_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else (shots_path.parent / "sheets")
    sheets_dir.mkdir(parents=True, exist_ok=True)
    index_file = sheets_dir / "index.json"
    prev_indexed_files: set[str] = set()
    if index_file.is_file():
        try:
            old_index = json.loads(index_file.read_text(encoding="utf-8"))
            for item in old_index.get("sheets", []):
                fname = str(item.get("file", ""))
                if INDEXED_SHEET_RE.fullmatch(fname):
                    prev_indexed_files.add(fname)
        except (OSError, ValueError, TypeError):
            prev_indexed_files = set()

    first_dims = _png_dimensions(png_map[unique_indices[0]]) if unique_indices else None
    if first_dims is not None:
        aspect = float(first_dims[0]) / max(1.0, float(first_dims[1]))
    else:
        aspect = float(payload["video"]["width"]) / max(1.0, float(payload["video"]["height"]))

    renderer_used = "pillow" if use_pillow else "ffmpeg-tile"
    if use_pillow:
        sheets_meta = _render_sheets_pillow(
            tiles, png_map, sheets_dir, cols, rows, args.tile_width, aspect, video_path.name, args.mode
        )
    else:
        sheets_meta = _render_sheets_ffmpeg(ffmpeg, tiles, png_map, sheets_dir, cols, rows, args.tile_width, aspect)

    current_files = {item["file"] for item in sheets_meta}
    for stale_name in prev_indexed_files - current_files:
        stale_path = sheets_dir / stale_name
        if stale_path.is_file():
            stale_path.unlink()

    index_payload = {
        "mode": args.mode,
        "renderer": renderer_used,
        "grid": f"{cols}x{rows}",
        "sheet_count": len(sheets_meta),
        "sheets": sheets_meta,
    }
    index_file.write_text(json.dumps(index_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"index_json": str(index_file), **index_payload}, ensure_ascii=False, indent=2))
    return 0


def cmd_recut(args: argparse.Namespace) -> int:
    shots_path = Path(args.shots_json).expanduser().resolve(strict=True)
    payload = json.loads(shots_path.read_text(encoding="utf-8"))
    track_path = shots_path.parent / "track.json"
    if not track_path.is_file():
        raise BreakdownError(f"missing sibling track.json next to {shots_path}")
    track = json.loads(track_path.read_text(encoding="utf-8"))

    frame_times = [float(t) for t in track["frame_times"]]
    if len(frame_times) < 2:
        raise BreakdownError("cannot recut a video with fewer than 2 frames")
    duration = float(payload["video"]["duration"])
    frame_motion = [float(m) for m in track["frame_motion"]]
    active_spans = [(float(s[0]), float(s[1])) for s in track.get("active_spans", [])]
    cues = [SubtitleCue(start=float(c["start"]), end=float(c["end"]), text=c["text"]) for c in track.get("cues", [])]

    preserved: dict[tuple[int, int], dict[str, str]] = {}
    existing: dict[int, Boundary] = {}
    for shot in payload["shots"]:
        key = (int(shot["start_frame"]), int(shot["end_frame"]))
        preserved[key] = {
            field: str(shot.get(field, "")) for field in ("size", "camera", "role", "rhythm", "visual", "dialogue")
        }
        if shot["index"] > 1:
            f_idx = int(shot["start_frame"])
            existing[f_idx] = Boundary(frame_idx=f_idx, transition=str(shot["transition_in"]), score=100.0)

    if not math.isfinite(args.tolerance) or args.tolerance < 0.0:
        raise BreakdownError(f"--tolerance must be a non-negative finite number, got {args.tolerance}")
    manual_edits = payload.get("manual_edits") or {"splits": [], "merges": []}
    for merge_t in args.merge or []:
        if not math.isfinite(merge_t):
            raise BreakdownError(f"--merge timestamp must be finite, got {merge_t}")
        if not existing:
            continue
        closest_idx = min(existing, key=lambda idx: abs(frame_times[idx] - merge_t))
        if abs(frame_times[closest_idx] - merge_t) <= args.tolerance:
            del existing[closest_idx]
            manual_edits.setdefault("merges", []).append(round(merge_t, 3))
        else:
            raise BreakdownError(
                f"no existing boundary within {args.tolerance}s of --merge {merge_t} "
                f"(nearest is {frame_times[closest_idx]:.3f}s)"
            )

    for split_t in args.split or []:
        if not math.isfinite(split_t) or split_t <= 0.0 or split_t >= duration:
            raise BreakdownError(f"--split {split_t} must be finite and lie strictly inside (0, {duration:.3f})")
        nearest_idx = min(range(1, len(frame_times)), key=lambda idx: abs(frame_times[idx] - split_t))
        if any(abs(nearest_idx - idx) < 2 for idx in existing):
            continue
        existing[nearest_idx] = Boundary(frame_idx=nearest_idx, transition="manual", score=100.0)
        manual_edits.setdefault("splits", []).append(round(frame_times[nearest_idx], 3))

    updated_boundaries = [existing[idx] for idx in sorted(existing)]
    updated = build_shots_payload(
        video_meta=payload["video"],
        detector_meta=payload["detector"],
        boundaries=updated_boundaries,
        frame_times=frame_times,
        frame_motion=frame_motion,
        active_spans=active_spans,
        cues=cues,
        manual_edits=manual_edits,
        preserved_annotations=preserved,
    )
    shots_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {"shots_json": str(shots_path), "summary": updated["summary"], "manual_edits": manual_edits},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_frame(args: argparse.Namespace) -> int:
    ffmpeg = resolve_ffmpeg(args.ffmpeg)
    video_path = Path(args.video).expanduser().resolve(strict=True)
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    timestamps = [float(part.strip()) for part in args.at.split(",") if part.strip()]
    if not timestamps:
        raise BreakdownError("--at requires at least one timestamp in seconds")

    extracted: list[dict[str, Any]] = []
    for ts in timestamps:
        if not math.isfinite(ts) or ts < 0.0:
            raise BreakdownError(f"--at timestamp must be finite and >= 0, got {ts}")
        out_file = out_dir / f"frame_{ts:08.3f}s.jpg"
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_frame_", suffix=".jpg", dir=str(out_dir))
        os.close(fd)
        tmp_file = Path(tmp_name)
        try:
            cmd = [
                ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-nostats",
                "-v",
                "error",
                "-y",
                "-ss",
                f"{ts:.3f}",
                *local_file_input(video_path),
                "-map",
                "0:v:0",
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(tmp_file),
            ]
            proc = subprocess.run(cmd, capture_output=True, timeout=60, check=False)
            if proc.returncode != 0 or not tmp_file.is_file() or tmp_file.stat().st_size == 0:
                raise BreakdownError(f"failed extracting frame at {ts:.3f}s (out of range or decode error)")
            os.replace(tmp_file, out_file)
        finally:
            if tmp_file.is_file():
                tmp_file.unlink()
        extracted.append({"time": round(ts, 3), "path": str(out_file)})

    print(json.dumps({"frames": extracted}, ensure_ascii=False, indent=2))
    return 0


def _strict_int(raw: Any, name: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{name} must be an integer, got {raw!r}")
    return raw


def _strict_float(raw: Any, name: str) -> float:
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"{name} must be a finite number")
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"{name} must be finite, got {raw!r}")
    return val


def cmd_validate(args: argparse.Namespace) -> int:
    shots_path = Path(args.shots_json).expanduser().resolve(strict=True)
    payload = json.loads(shots_path.read_text(encoding="utf-8"))
    shots = payload.get("shots")
    if not isinstance(shots, list) or not shots:
        raise BreakdownError("shots.json contains no shots")

    errors: list[str] = []
    warnings: list[str] = []
    video_info = payload.get("video")
    if not isinstance(video_info, dict):
        errors.append("video: missing video metadata object")
        total_frames = 0
        total_duration = 0.0
    else:
        try:
            total_frames = _strict_int(video_info.get("frame_count", 0), "video.frame_count")
            total_duration = _strict_float(video_info.get("duration", 0.0), "video.duration")
        except (ValueError, TypeError, OverflowError) as exc:
            errors.append(f"video: invalid metadata ({exc})")
            total_frames = 0
            total_duration = 0.0

    prev_end_frame = 0
    prev_end_time = 0.0
    for idx, shot in enumerate(shots, start=1):
        if not isinstance(shot, dict):
            errors.append(f"S{idx:02d}: shot entry must be an object")
            continue
        sid = str(shot.get("id", f"S{idx:02d}"))
        try:
            sf = _strict_int(shot.get("start_frame"), "start_frame")
            ef = _strict_int(shot.get("end_frame"), "end_frame")
            st = _strict_float(shot.get("start"), "start")
            et = _strict_float(shot.get("end"), "end")
            dur = _strict_float(shot.get("duration"), "duration")
            motion = _strict_float(shot.get("motion_median", 0.0), "motion_median")
        except (ValueError, TypeError, OverflowError) as exc:
            errors.append(f"{sid}: invalid numeric field in shot record ({exc})")
            continue

        if idx == 1 and sf != 0:
            errors.append(f"{sid}: start_frame must be 0, got {sf}")
        if idx > 1 and sf != prev_end_frame:
            errors.append(f"{sid}: start_frame {sf} does not match previous end_frame {prev_end_frame}")
        if ef <= sf:
            errors.append(f"{sid}: end_frame {ef} must exceed start_frame {sf}")
        if st < 0.0:
            errors.append(f"{sid}: start time {st} must be >= 0")
        if et <= st:
            errors.append(f"{sid}: end time {et} must exceed start time {st}")
        if dur <= 0.0:
            errors.append(f"{sid}: duration {dur} must be > 0")
        if abs(st - prev_end_time) > 0.02 and idx > 1:
            errors.append(f"{sid}: start time {st} discontinuous with previous end {prev_end_time}")
        if abs((et - st) - dur) > 0.02:
            errors.append(f"{sid}: duration {dur} does not match end - start ({et - st:.3f})")

        prev_end_frame = ef
        prev_end_time = et

        size = str(shot.get("size", "")).strip()
        camera = str(shot.get("camera", "")).strip()
        role = str(shot.get("role", "")).strip()
        rhythm = str(shot.get("rhythm", "")).strip()
        visual = str(shot.get("visual", "")).strip()

        if size not in VALID_SIZES:
            errors.append(f"{sid}: invalid or empty size {size!r}; expected one of {sorted(VALID_SIZES)}")
        if camera not in VALID_CAMERAS:
            errors.append(f"{sid}: invalid or empty camera {camera!r}; expected one of {sorted(VALID_CAMERAS)}")
        if role not in VALID_ROLES:
            errors.append(f"{sid}: invalid or empty role {role!r}; expected one of {sorted(VALID_ROLES)}")
        if rhythm not in VALID_RHYTHMS:
            errors.append(f"{sid}: invalid or empty rhythm {rhythm!r}; expected one of {sorted(VALID_RHYTHMS)}")
        if len(visual) < 8:
            errors.append(f"{sid}: visual description must be concrete (>= 8 chars), got {visual!r}")
        errors.extend(
            f"{sid}: visual contains vague filler phrase {phrase!r}" for phrase in VAGUE_PHRASES if phrase in visual
        )

        if camera in {"track", "orbit"} and motion < 1.2:
            errors.append(f"{sid}: camera={camera!r} contradicts low motion_median={motion:.2f} (< 1.20)")
        elif camera in {"track", "orbit"} and motion < 1.5:
            warnings.append(
                f"{sid}: camera={camera!r} has borderline motion_median={motion:.2f} (< 1.50); verify parallax"
            )
        elif camera == "whip-pan" and motion < 4.0:
            errors.append(f"{sid}: camera='whip-pan' contradicts motion_median={motion:.2f} (< 4.00)")
        elif camera == "whip-pan" and motion < 6.0:
            warnings.append(f"{sid}: camera='whip-pan' has moderate motion_median={motion:.2f} (< 6.00); verify blur")
        elif camera in {"pan", "tilt"} and motion < 0.45:
            errors.append(f"{sid}: camera={camera!r} contradicts near-frozen motion_median={motion:.2f} (< 0.45)")
        elif camera in {"pan", "tilt", "push-in", "pull-out"} and motion < 1.5:
            warnings.append(
                f"{sid}: camera={camera!r} has low motion_median={motion:.2f}; verify A/B composition shift"
            )

    if total_frames > 0 and prev_end_frame != total_frames:
        errors.append(f"final end_frame {prev_end_frame} does not match video frame_count {total_frames}")
    if total_duration > 0 and abs(prev_end_time - total_duration) > 0.05:
        errors.append(f"final end time {prev_end_time} does not match video duration {total_duration}")

    report = {
        "valid": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["valid"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="shot_breakdown.py", description="Deterministic video shot breakdown CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_an = sub.add_parser("analyze", help="Detect shot boundaries, motion, audio spans, and align subtitles")
    p_an.add_argument("video", help="Path to local reference video")
    p_an.add_argument("-o", "--out-dir", required=True, help="Output directory for shots.json and track.json")
    p_an.add_argument("--srt", help="Optional .srt or .vtt subtitle file")
    p_an.add_argument("--ignore-bottom", type=float, default=0.20, help="Bottom fraction cropped during cut scoring")
    p_an.add_argument("--min-shot", type=float, default=0.35, help="Minimum shot duration in seconds")
    p_an.add_argument("--adaptive-threshold", type=float, default=3.0, help="Adaptive peak-to-median threshold")
    p_an.add_argument("--no-dissolve", action="store_true", help="Disable linear cross-dissolve pass")
    p_an.add_argument("--backend", choices=("auto", "numpy", "stdlib"), default="auto")
    p_an.add_argument("--ffmpeg", help="Explicit path to ffmpeg executable")
    p_an.set_defaults(func=cmd_analyze)

    p_sh = sub.add_parser("sheets", help="Render labeled contact sheets from shots.json")
    p_sh.add_argument("shots_json", help="Path to shots.json")
    p_sh.add_argument("--video", help="Override video path")
    p_sh.add_argument("-o", "--out-dir", help="Output directory for sheet JPEGs (default: <shots_dir>/sheets)")
    p_sh.add_argument("--mode", choices=("ab", "mid"), default="ab")
    p_sh.add_argument("--grid", default="4x4", help="Grid layout COLSxROWS (default: 4x4)")
    p_sh.add_argument("--tile-width", type=int, default=360)
    p_sh.add_argument("--renderer", choices=("auto", "pillow", "ffmpeg"), default="auto")
    p_sh.add_argument("--ffmpeg", help="Explicit path to ffmpeg executable")
    p_sh.set_defaults(func=cmd_sheets)

    p_rc = sub.add_parser("recut", help="Split or merge shot boundaries deterministically")
    p_rc.add_argument("shots_json", help="Path to shots.json")
    p_rc.add_argument("--split", type=float, nargs="*", default=[], help="Timestamps in seconds to split")
    p_rc.add_argument("--merge", type=float, nargs="*", default=[], help="Timestamps in seconds to merge")
    p_rc.add_argument("--tolerance", type=float, default=0.35, help="Max distance in seconds for --merge matching")
    p_rc.set_defaults(func=cmd_recut)

    p_fr = sub.add_parser("frame", help="Extract full-resolution frames at explicit timestamps")
    p_fr.add_argument("video", help="Path to local video")
    p_fr.add_argument("--at", required=True, help="Comma-separated timestamps in seconds, e.g. 12.4,12.8")
    p_fr.add_argument("-o", "--out-dir", required=True, help="Directory for extracted frame JPEGs")
    p_fr.add_argument("--ffmpeg", help="Explicit path to ffmpeg executable")
    p_fr.set_defaults(func=cmd_frame)

    p_va = sub.add_parser("validate", help="Validate shots.json annotations and motion reconciliation")
    p_va.add_argument("shots_json", help="Path to shots.json")
    p_va.set_defaults(func=cmd_validate)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except BreakdownError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
