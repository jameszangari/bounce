"""CPU video renderer for Bounce.

Renders the original cylindrical, floating Ableton-window effect to H.264 MP4
and remuxes the source audio without changes to pitch or speed.
"""
from __future__ import annotations

import contextlib
import json
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageFilter, ImageOps

W, H = 1080, 1920
FPS = 30
PANEL_W, PANEL_H = 832, 1300
# The panel is always centred in the frame; only the recording inside it moves (clip_x/clip_y).
CENTER_X, CENTER_Y = 540, 960
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
SHADOW_RGB = np.float32([8, 22, 40])
# Selfie layout: a flat window sized to the recording, with the camera window above it. The video layout is the same
# window, centred, without the camera. The full layout fills the frame with the recording: no background or camera.
SELFIE_BOX_W, SELFIE_BOX_H = 920, 1500
SELFIE_CENTER_Y = 1100
SELFIE_GAP = 26
SELFIE_ASPECTS = {"landscape": 4 / 3, "square": 1.0, "portrait": 3 / 4}
FRAME_RGB = np.float32([246, 246, 246])


def probe(source: Path) -> dict:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(source)],
        capture_output=True, text=True, check=True,
    )
    meta = json.loads(proc.stdout)
    video = next((s for s in meta["streams"] if s["codec_type"] == "video"), None)
    if not video:
        raise ValueError("File does not contain a video stream")
    width, height = int(video["width"]), int(video["height"])
    # FFmpeg auto-rotates when decoding, so crop math must use the displayed orientation.
    if rotation(video) % 180:
        width, height = height, width
    return {
        "duration": duration(source, meta, video),
        "width": width,
        "height": height,
        "has_audio": any(s["codec_type"] == "audio" for s in meta["streams"]),
    }


def rotation(video: dict) -> int:
    for side in video.get("side_data_list", []):
        if "rotation" in side:
            return round(float(side["rotation"]))
    return round(float(video.get("tags", {}).get("rotate", 0)))


def duration(source: Path, meta: dict, video: dict) -> float:
    for value in (meta["format"].get("duration"), video.get("duration")):
        if value and float(value) > 0:
            return float(value)
    # Streamed recordings (e.g. some MKV/WebM) have no header duration; use the last packet's end.
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,duration_time",
         "-of", "csv=p=0", str(source)],
        capture_output=True, text=True, check=True,
    )
    end = 0.0
    for line in proc.stdout.splitlines():
        parts = [float(x) for x in line.split(",") if x and x != "N/A"]
        if parts:
            end = max(end, sum(parts))
    if end <= 0:
        raise ValueError("Could not determine the video's duration")
    return end


def clamp(n, low, high):
    return max(low, min(high, n))


def options_from_dict(values: dict) -> dict:
    """Clamp untrusted slider input and derive a single reusable configuration."""
    def num(name, default, low, high):
        try:
            return clamp(float(values.get(name, default)), low, high)
        except (TypeError, ValueError):
            return default

    def choice(name, allowed):
        value = values.get(name)
        return value if value in allowed else allowed[0]

    # Projects saved before the crop sliders had crop presets; their horizontal placement carries over.
    legacy_x = {"center": 50, "full": 50, "custom": num("focus", 88, 0, 100)}.get(values.get("crop"), 88)
    color = str(values.get("bgColor", ""))
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        color = "#1f3445"
    return {
        "layout": choice("layout", ("floating", "selfie", "video", "full")),
        "radius": num("radius", 0, 0, 40),
        # The recording's crop: always the panel's shape (never stretched), zoomed in and placed by clip_x/clip_y.
        "clip_zoom": num("clipZoom", 100, 100, 400) / 100,
        "clip_x": num("clipX", legacy_x, 0, 100) / 100,
        "clip_y": num("clipY", 50, 0, 100) / 100,
        "scale": num("scale", 100, 60, 125) / 100,
        "curve": num("curve", 100, 0, 180) / 100,
        "shadow": num("shadow", 65, 0, 100) / 100,
        "brightness": num("brightness", 100, 60, 145) / 100,
        "contrast": num("contrast", 100, 60, 160) / 100,
        "saturation": num("saturation", 100, 0, 200) / 100,
        "warmth": num("warmth", 0, -70, 70),
        "bg_zoom": num("bgZoom", 100, 100, 300) / 100,
        "bg_x": num("bgX", 50, 0, 100) / 100,
        "bg_y": num("bgY", 50, 0, 100) / 100,
        "bg_color": tuple(int(color[i:i + 2], 16) for i in (1, 3, 5)),
        # Camera window: width in output px, offset from its place above the panel, and sync against the recording.
        "selfie_size": num("selfieSize", 330, 160, 760),
        "selfie_x": num("selfieX", 0, -400, 400),
        "selfie_y": num("selfieY", 0, -600, 600),
        "selfie_frame": num("selfieFrame", 6, 0, 30),
        "selfie_offset": num("selfieOffset", 0, -30, 30),
        "selfie_aspect": choice("selfieAspect", tuple(SELFIE_ASPECTS)),
        # The camera clip's crop, the window's shape like the recording's.
        "selfie_zoom": num("selfieZoom", 100, 100, 400) / 100,
        "selfie_crop_x": num("selfieCropX", 50, 0, 100) / 100,
        "selfie_crop_y": num("selfieCropY", 50, 0, 100) / 100,
        # Off: no camera window, and the selfie layout centres the panel.
        "selfie_show": values.get("selfieShow", True) is not False,
        "start": num("start", 0, 0, 24 * 60 * 60),
        "duration": num("duration", 0, 0, 24 * 60 * 60),
        # Video backgrounds: the part of the clip to use, looped to fill the export.
        "bg_start": num("bgStart", 0, 0, 24 * 60 * 60),
        "bg_end": num("bgEnd", 0, 0, 24 * 60 * 60),
        "bg_speed": num("bgSpeed", 100, 25, 200) / 100,
        # Gaussian sigma in output pixels.
        "bg_blur": num("bgBlur", 0, 0, 40),
        "bg_look": {
            "brightness": num("bgBrightness", 100, 40, 150) / 100,
            "contrast": num("bgContrast", 100, 60, 160) / 100,
            "saturation": num("bgSaturation", 100, 0, 200) / 100,
            "warmth": num("bgWarmth", 0, -70, 70),
        },
    } | full_screen(values)


def full_screen(values: dict) -> dict:
    """The full layout is a flat, edge-to-edge window whatever the window settings say."""
    return {"scale": 1.0, "curve": 0.0, "shadow": 0.0, "radius": 0.0} if values.get("layout") == "full" else {}


def cover_crop(sw: int, sh: int, aspect: float, zoom: float, fx: float, fy: float) -> tuple[int, int, int, int]:
    """The largest sw×sh region of shape `aspect` (width / height), shrunk by `zoom` and placed at fx, fy
    (0 = left/top edge, 1 = right/bottom edge). Even sizes and offsets, for FFmpeg."""
    cw = min(sw, sh * aspect) / zoom
    ch = cw / aspect
    cw, ch = max(2, int(cw) // 2 * 2), max(2, int(ch) // 2 * 2)
    return int((sw - cw) * fx) // 2 * 2, int((sh - ch) * fy) // 2 * 2, cw, ch


def crop_coords(sw: int, sh: int, opts: dict, panel: tuple[int, int]) -> tuple[int, int, int, int]:
    """The part of the sw×sh recording shown in a panel of size `panel`: the panel's shape, so it is never stretched."""
    return cover_crop(sw, sh, panel[0] / panel[1], opts["clip_zoom"], opts["clip_x"], opts["clip_y"])


def geometry(opts, source: tuple[int, int] | None = None):
    """Panel rectangle. The selfie and video layouts fit the recording's shape (source = its width, height) into a box instead."""
    if opts["layout"] == "full":
        return 0, 0, W, H
    if opts["layout"] in ("selfie", "video"):
        cw, ch = source or (16, 10)
        fit = min(SELFIE_BOX_W / cw, SELFIE_BOX_H / ch) * opts["scale"]
        pw, ph = cw * fit, ch * fit
        cy = SELFIE_CENTER_Y if opts["layout"] == "selfie" and opts["selfie_show"] else H // 2
    else:
        pw, ph, cy = PANEL_W * opts["scale"], PANEL_H * opts["scale"], CENTER_Y
    width = max(2, int(pw) // 2 * 2)
    height = max(2, int(ph) // 2 * 2)
    left = int(CENTER_X - width / 2)
    top = int(cy - height / 2)
    return left, top, width, height


def selfie_geometry(opts, panel):
    """Camera picture rectangle: centred above the panel, its frame SELFIE_GAP px clear of it, then moved by selfie_x/y."""
    left, top, width, _ = panel
    w = int(opts["selfie_size"]) // 2 * 2
    h = max(2, int(w / SELFIE_ASPECTS[opts["selfie_aspect"]]) // 2 * 2)
    frame = int(opts["selfie_frame"])
    return (int(left + width / 2 + opts["selfie_x"] - w / 2),
            int(top - SELFIE_GAP - frame - h + opts["selfie_y"]), w, h)


def rounded_alpha(width: int, height: int, radius: float) -> np.ndarray:
    """Coverage of a rounded rectangle, antialiased over one pixel."""
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    r = min(radius, width / 2, height / 2)
    qx = np.abs(xx + 0.5 - width / 2) - width / 2 + r
    qy = np.abs(yy + 0.5 - height / 2) - height / 2 + r
    sdf = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - r
    return np.clip(0.5 - sdf, 0, 1)


def warp_maps(width: int, height: int, curve: float, radius: float = 0):
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    vy = yy / max(1, height - 1) * 2 - 1
    factor = width / PANEL_W
    side = (5 + 23 * vy**2) * factor * curve
    u = (xx - side) / np.maximum(1.0, width - 1 - 2 * side) * 2 - 1
    top = 25 * factor * curve * u**2
    bottom = height - 1 - 31 * factor * curve * u**2
    v = (yy - top) / np.maximum(1.0, bottom - top)
    # Signed distance to the warped outline, with rounded corners of `radius` px; radius 0 is the plain outline.
    span = np.maximum(1.0, width - 1 - 2 * side)
    du = (1 - np.abs(u)) * span / 2
    dv = np.minimum(v, 1 - v) * (bottom - top)
    r = radius * factor
    qx, qy = r - du, r - dv
    good = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - r <= 0
    uu = np.clip(u, -1, 1)
    k = min(0.96, 0.91 * curve)
    srcu = np.arcsin(k * uu) / np.arcsin(k) if k > 0.001 else uu
    mapx = np.float32((srcu + 1) / 2 * (width - 1))
    mapy = np.float32(np.clip(v, 0, 1) * (height - 1))
    # Reflected borders keep an edge-to-edge panel fully opaque at the frame's edges.
    alpha = cv2.GaussianBlur(good.astype(np.float32), (0, 0), max(0.5, 0.9 * factor))
    shade = np.float32(np.maximum(0.77, 1.03 - (0.2 * curve) * (np.abs(uu)**2)))
    return mapx, mapy, alpha, shade


def cover_box(width: int, height: int, opts: dict) -> tuple[float, float, float, float]:
    """Cover the frame, then zoom and pan (bg_x/bg_y: 0 = left/top edge, 1 = right/bottom edge)."""
    scale = max(W / width, H / height) * opts["bg_zoom"]
    cw, ch = W / scale, H / scale
    return (width - cw) * opts["bg_x"], (height - ch) * opts["bg_y"], cw, ch


def make_background(path: Path | None, opts: dict):
    """path None: a plain colour, opts["bg_color"]."""
    if path is None:
        return finish_background(np.full((H, W, 3), opts["bg_color"], dtype=np.uint8), opts)
    with Image.open(path) as im:
        # Browsers honour EXIF orientation in the preview, so the export must too.
        im = ImageOps.exif_transpose(im).convert("RGB")
        left, top, cw, ch = cover_box(im.width, im.height, opts)
        return finish_background(np.array(im.resize((W, H), Image.Resampling.LANCZOS, box=(left, top, left + cw, top + ch))), opts)


def finish_background(frame: np.ndarray, opts: dict) -> np.ndarray:
    sigma = opts["bg_blur"]
    if sigma > 0:
        # Large blurs run on a smaller copy: same look, and 15× faster at the maximum, which matters per video frame.
        k = max(1, int(sigma / 3))
        small = cv2.resize(frame, (W // k, H // k), interpolation=cv2.INTER_AREA) if k > 1 else frame
        small = cv2.GaussianBlur(small, (0, 0), sigma / k)
        frame = cv2.resize(small, (W, H), interpolation=cv2.INTER_LINEAR) if k > 1 else small
    return apply_filters(frame, opts["bg_look"])


class BackgroundVideo:
    """Cover-cropped, filtered W×H frames of the trimmed range at bg_speed, restarting at its start when it runs out."""

    def __init__(self, path: Path, opts: dict):
        meta = probe(path)
        self.path, self.opts = path, opts
        self.start = min(opts["bg_start"], max(0.0, meta["duration"] - 0.1))
        end = min(opts["bg_end"] or meta["duration"], meta["duration"])
        self.length = end - self.start if end > self.start else meta["duration"] - self.start
        left, top, cw, ch = cover_box(meta["width"], meta["height"], opts)
        # Floor the crop so rounding never asks FFmpeg for more pixels than the source has.
        self.vf = (f"setpts=PTS/{opts['bg_speed']},fps={FPS},crop={int(cw)}:{int(ch)}:{int(left)}:{int(top)},"
                   f"scale={W}:{H}:flags=lanczos,setsar=1,format=rgb24")
        self.proc = None

    def read(self) -> np.ndarray:
        # A second empty read straight after a restart means the range decodes to nothing.
        for _ in range(2):
            if self.proc is None:
                self.proc = subprocess.Popen(
                    ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "2",
                     "-ss", str(self.start), "-t", str(self.length), "-i", str(self.path),
                     "-an", "-vf", self.vf, "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=4_194_304)
            b = self.proc.stdout.read(W * H * 3)
            if len(b) == W * H * 3:
                return finish_background(np.frombuffer(b, dtype=np.uint8).reshape(H, W, 3), self.opts)
            self.close()
        raise RuntimeError("Could not decode the background video")

    def close(self):
        if self.proc:
            self.proc.stdout.close()
            self.proc.kill()
            self.proc.wait()
            self.proc = None


class SelfieVideo:
    """The camera clip cover-cropped to the selfie window, in step with the recording (from `start`, shifted by
    selfie_offset). Before the clip starts it shows the first frame; after it ends, the last."""

    def __init__(self, path: Path, opts: dict, start: float, width: int, height: int):
        meta = probe(path)
        self.size = (width, height)
        cx, cy, cw, ch = cover_crop(meta["width"], meta["height"], width / height,
                                    opts["selfie_zoom"], opts["selfie_crop_x"], opts["selfie_crop_y"])
        t0 = start + opts["selfie_offset"]
        lead = f"tpad=start_mode=clone:start_duration={-t0}," if t0 < 0 else ""
        self.cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "2",
                    "-ss", str(max(0.0, t0)), "-i", str(path), "-an",
                    "-vf", f"fps={FPS},crop={cw}:{ch}:{cx}:{cy},scale={width}:{height}:flags=lanczos,setsar=1,{lead}format=rgb24",
                    "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
        self.proc = None
        self.done = False
        self.last = np.zeros((height, width, 3), dtype=np.uint8)

    def read(self) -> np.ndarray:
        if not self.done:
            if self.proc is None:
                self.proc = subprocess.Popen(self.cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=4_194_304)
            w, h = self.size
            b = self.proc.stdout.read(w * h * 3)
            if len(b) == w * h * 3:
                self.last = np.frombuffer(b, dtype=np.uint8).reshape(h, w, 3)
            else:
                self.done = True
                self.close()
        return self.last

    def close(self):
        if self.proc:
            self.proc.stdout.close()
            self.proc.kill()
            self.proc.wait()
            self.proc = None


def load_overlay(path: Path):
    """The text overlay: a W×H PNG drawn by the editor, cut to the part with anything on it. None if it is empty."""
    with Image.open(path) as im:
        rgba = np.asarray(im.convert("RGBA").resize((W, H)) if im.size != (W, H) else im.convert("RGBA"))
    ys, xs = np.nonzero(rgba[:, :, 3])
    if not len(ys):
        return None
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    part = rgba[y0:y1, x0:x1]
    return part[:, :, :3].astype(np.float32), part[:, :, 3].astype(np.float32) / 255, int(x0), int(y0)


def apply_shadow(background: np.ndarray, shadow: np.ndarray) -> np.ndarray:
    shadow_rgb = np.empty_like(background)
    shadow_rgb[:] = SHADOW_RGB
    return cv2.blendLinear(background, shadow_rgb, 1 - shadow, shadow)


def prepare_stage(background: np.ndarray | None, opts: dict, source: tuple[int, int] | None = None, with_selfie: bool = False):
    """Panel geometry and shadow; background is None for video backgrounds, shaded per frame instead.
    source: the recording's size, which shapes the panel in the selfie and video layouts."""
    left, top, width, height = geometry(opts, source)
    mx, my, alpha, shade = warp_maps(width, height, opts["curve"], opts["radius"])
    layer = Image.new("L", (W, H), 0)
    drop = max(4, int(18 * opts["scale"]))
    mask = Image.fromarray(np.uint8(np.clip(alpha * 255, 0, 255)), "L")
    layer.paste(mask, (left, top + drop))
    selfie = None
    if with_selfie:
        sl, st, sw, sh = selfie_geometry(opts, (left, top, width, height))
        f = int(opts["selfie_frame"])
        outer = rounded_alpha(sw + 2 * f, sh + 2 * f, opts["radius"])
        inner = np.zeros_like(outer)
        inner[f:f + sh, f:f + sw] = rounded_alpha(sw, sh, max(0, opts["radius"] - f))
        selfie = (sl - f, st - f, outer, inner, sw, sh, f)
        # The shadow layer is a max of both windows so they never darken each other twice.
        own = Image.new("L", (W, H), 0)
        own.paste(Image.fromarray(np.uint8(outer * 255), "L"), (sl - f, st - f + drop))
        layer = Image.fromarray(np.maximum(np.asarray(layer), np.asarray(own)), "L")
    shadow_mask = layer.filter(ImageFilter.GaussianBlur(31 * opts["scale"]))
    shadow = np.asarray(shadow_mask, dtype=np.float32) * (opts["shadow"] * 0.90 / 255)
    base = apply_shadow(background, shadow) if background is not None else None
    return (base, left, top, width, height, mx, my, alpha, shade, shadow, selfie)


def apply_filters(frame: np.ndarray, opts: dict) -> np.ndarray:
    """opts: the panel options, or the background's bg_look, which has the same colour keys."""
    # Color operations happen before the cylindrical remap, so edges stay smooth.
    # uint8 OpenCV routines rather than float maths: this runs on every frame, twice with a video background.
    if opts["saturation"] != 1.0:
        gray = cv2.cvtColor(cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY), cv2.COLOR_GRAY2RGB)
        frame = cv2.addWeighted(frame, opts["saturation"], gray, 1 - opts["saturation"], 0)
    if opts["contrast"] != 1 or opts["brightness"] != 1 or opts["warmth"] != 0:
        # Contrast, brightness and warmth act on each channel alone, so a lookup table covers them.
        levels = (np.arange(256, dtype=np.float32) - 127.5) * opts["contrast"] + 127.5
        levels *= opts["brightness"]
        shift = np.float32([opts["warmth"] * 0.35, 0, -opts["warmth"] * 0.35])
        lut = np.uint8(np.clip(levels[:, None] + shift, 0, 255)).reshape(256, 1, 3)
        frame = cv2.LUT(frame, lut)
    return frame


def paste(out: np.ndarray, layer, alpha: np.ndarray, left: int, top: int):
    """Blend layer (an RGB array, or one colour) onto out at left/top with alpha, clipped to the frame."""
    h, w = alpha.shape
    x0, y0, x1, y1 = max(0, left), max(0, top), min(W, left + w), min(H, top + h)
    if x0 >= x1 or y0 >= y1:
        return
    sx0, sy0 = x0 - left, y0 - top
    sx1, sy1 = sx0 + x1 - x0, sy0 + y1 - y0
    blend = alpha[sy0:sy1, sx0:sx1, None]
    target = out[y0:y1, x0:x1]
    sub = layer[sy0:sy1, sx0:sx1] if layer.ndim == 3 else layer
    target[:] = np.uint8(np.clip(sub * blend + target * (1 - blend), 0, 255))


def compose(frame: np.ndarray, stage, opts: dict, background: np.ndarray | None = None, camera: np.ndarray | None = None,
            overlay=None) -> np.ndarray:
    base, left, top, pw, ph, mx, my, alpha, shade, shadow, selfie = stage
    frame = apply_filters(frame, opts)
    warped = cv2.remap(frame, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101)
    warped = np.uint8(np.clip(warped.astype(np.float32) * shade[:, :, None] + [2, 4, 6], 0, 255))
    out = apply_shadow(background, shadow) if background is not None else base.copy()
    paste(out, warped, alpha, left, top)
    if selfie and camera is not None:
        sl, st, outer, inner, sw, sh, f = selfie
        paste(out, FRAME_RGB, outer, sl, st)
        picture = np.zeros((sh + 2 * f, sw + 2 * f, 3), dtype=np.uint8)
        picture[f:f + sh, f:f + sw] = camera
        paste(out, picture, inner, sl, st)
    if overlay:
        rgb, alpha, x, y = overlay
        paste(out, rgb, alpha, x, y)
    return out


def _check(p: subprocess.Popen, name: str):
    if p.wait() != 0:
        raise RuntimeError(f"{name} process failed; check that FFmpeg can decode the input")


def render_part(source: Path, output: Path, offset: float, length: float, stage, opts, sw, sh, progress, completed, total, bg_video=None, selfie=None,
                overlay=None):
    left, top, pw, ph = stage[1:5]
    cx, cy, cw, ch = crop_coords(sw, sh, opts, (pw, ph))
    vf = f"fps={FPS},crop={cw}:{ch}:{cx}:{cy},scale={pw}:{ph}:flags=lanczos,format=rgb24"
    dec_cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "3", "-ss", str(offset), "-i", str(source), "-t", str(length), "-an", "-vf", vf, "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
    enc_cmd = ["ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "pipe:0", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(output)]
    decoder = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=4_194_304)
    encoder = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=4_194_304)
    expected_bytes = pw * ph * 3
    count = 0
    try:
        while True:
            b = decoder.stdout.read(expected_bytes)
            if len(b) != expected_bytes:
                break
            f = np.frombuffer(b, dtype=np.uint8).reshape(ph, pw, 3)
            result = compose(f, stage, opts, bg_video.read() if bg_video else None, selfie.read() if selfie else None, overlay)
            encoder.stdin.write(result.tobytes())
            count += 1
            if count % 15 == 0:
                progress(min(0.94, (completed + count / FPS) / total * .94))
    except (BrokenPipeError, OSError) as e:
        raise RuntimeError(f"FFmpeg export pipeline failed: {e}") from e
    finally:
        decoder.stdout.close()
        encoder.stdin.close()
        _check(decoder, "Decoder")
        _check(encoder, "Encoder")
    if count == 0:
        raise RuntimeError("No frames decoded. Is the start time inside the clip?")
    return count / FPS


def render_video(source: Path, background: Path | None, output: Path, settings: dict, progress=lambda *_: None,
                 selfie: Path | None = None, overlay: Path | None = None) -> None:
    """background None: a plain colour. selfie: the camera clip for the window above the panel.
    overlay: a W×H PNG with transparency (the text), drawn over everything."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("Install FFmpeg (brew install ffmpeg) before exporting")
    meta = probe(source)
    opts = options_from_dict(settings)
    if not opts["selfie_show"] or opts["layout"] in ("video", "full"):
        selfie = None
    if opts["layout"] == "full":
        background = None
    text = load_overlay(overlay) if overlay else None
    start = min(opts["start"], meta["duration"] - 0.1)
    total = min(meta["duration"] - start, opts["duration"] if opts["duration"] > 0 else 1e12)
    if total <= 0:
        raise ValueError("The selected clip range is empty")
    bg_video = BackgroundVideo(background, opts) if background and background.suffix.lower() in VIDEO_EXT else None
    stage = prepare_stage(None if bg_video else make_background(background, opts), opts,
                          (meta["width"], meta["height"]), selfie is not None)
    camera = SelfieVideo(selfie, opts, start, *stage[10][4:6]) if selfie else None
    output.parent.mkdir(parents=True, exist_ok=True)
    # One background (and camera) reader spans every segment, so its loop stays continuous across them.
    with (tempfile.TemporaryDirectory(prefix="floating_daw_") as td,
          contextlib.closing(bg_video) if bg_video else contextlib.nullcontext(),
          contextlib.closing(camera) if camera else contextlib.nullcontext()):
        folder = Path(td)
        part_files = []
        completed = 0.0
        count_parts = math.ceil(total / 8.0)
        for i in range(count_parts):
            length = min(8.0, total - i * 8.0)
            path = folder / f"part_{i:03d}.mp4"
            processed = render_part(source, path, start + i * 8.0, length, stage, opts, meta["width"], meta["height"], progress, completed, total, bg_video, camera, text)
            part_files.append(path)
            completed += processed
            progress(min(.94, completed / total * .94))
        manifest = folder / "segments.txt"
        manifest.write_text("".join("file " + repr(str(p)) + "\n" for p in part_files))
        joined = folder / "joined.mp4"
        finished = folder / "final.mp4"
        subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(manifest), "-c", "copy", str(joined)], check=True)
        progress(.97)
        # Audio is intentionally pulled from the original recording, not a re-encode of segments.
        subprocess.run([
            "ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-i", str(joined), "-ss", str(start), "-i", str(source),
            "-map", "0:v:0", "-map", "1:a:0?", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
            "-t", str(completed), "-movflags", "+faststart", str(finished),
        ], check=True)
        # Move into place only when complete, so an existing export file always means a finished render.
        shutil.move(finished, output)
        progress(1.0)
