from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shutil
import subprocess

import numpy as np
import pytest
from engine import (options_from_dict, crop_coords, geometry, selfie_geometry, warp_maps, probe, rotation, duration,
                    make_background, BackgroundVideo, SelfieVideo, load_overlay, prepare_stage, compose, W, H)
from PIL import Image

def test_settings_clamp():
    opts = options_from_dict({'curve':999, 'scale':12, 'brightness':'wrong','clipZoom':9999})
    assert opts['curve'] == 1.8
    assert opts['scale'] == .6
    assert opts['brightness'] == 1.0
    assert opts['clip_zoom'] == 4

def test_crop_keeps_the_panel_shape():
    opts = options_from_dict({})
    x,y,w,h = crop_coords(1920,1080,opts,(832,1300))
    assert h == 1080 and abs(w/h - 832/1300) < .01
    assert x > 0 and x+w <= 1920
    opts.update(clip_zoom=2, clip_x=1, clip_y=1)
    x,y,w,h = crop_coords(1920,1080,opts,(832,1300))
    assert h == 540 and x+w == 1920 and y+h == 1080
    # A panel of the recording's own shape shows all of it.
    assert crop_coords(1920,1080,options_from_dict({}),(920,516))[2:] == (1920,1076)

def test_old_crop_presets_carry_over():
    assert options_from_dict({'crop':'center'})['clip_x'] == .5
    assert options_from_dict({'crop':'custom','focus':20})['clip_x'] == .2
    assert options_from_dict({'crop':'right'})['clip_x'] == .88

def test_geometry():
    opts=options_from_dict({})
    assert geometry(opts)==(124,310,832,1300)

def test_rotation_metadata():
    assert rotation({'side_data_list': [{'rotation': -90}]}) == -90
    assert rotation({'tags': {'rotate': '180'}}) == 180
    assert rotation({}) == 0

def test_duration_prefers_container_then_stream():
    assert duration(Path('unused'), {'format': {'duration': '12.5'}}, {}) == 12.5
    assert duration(Path('unused'), {'format': {}}, {'duration': '3.0'}) == 3.0

def test_background_position(tmp_path):
    # Left half red, right half blue, wider than 9:16 so it can pan horizontally.
    img = Image.new('RGB', (400, 300), (255, 0, 0))
    img.paste((0, 0, 255), (200, 0, 400, 300))
    path = tmp_path / 'bg.png'
    img.save(path)
    left = make_background(path, options_from_dict({'bgX': 0}))
    right = make_background(path, options_from_dict({'bgX': 100}))
    centre = make_background(path, options_from_dict({}))
    assert left.shape == (H, W, 3)
    assert left[H // 2, W - 5, 0] > 200 and right[H // 2, 5, 2] > 200
    assert centre[H // 2, 5, 0] > 200 and centre[H // 2, W - 5, 2] > 200
    zoomed = make_background(path, options_from_dict({'bgZoom': 300, 'bgX': 100}))
    assert zoomed[H // 2, 5, 2] > 200

@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='needs FFmpeg')
def test_background_video_loops_trimmed_range(tmp_path):
    path = tmp_path / 'bg.mp4'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=30:duration=2',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True)
    reader = BackgroundVideo(path, options_from_dict({'bgStart': 0.5, 'bgEnd': 1.0}))
    try:
        frames = [reader.read().copy() for _ in range(16)]
    finally:
        reader.close()
    assert frames[0].shape == (H, W, 3)
    # A 0.5 s range at 30 fps is 15 frames, then it starts over.
    assert np.array_equal(frames[0], frames[15])
    assert not np.array_equal(frames[0], frames[14])


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='needs FFmpeg')
def test_background_video_speed_shortens_loop(tmp_path):
    path = tmp_path / 'bg.mp4'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=30:duration=2',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True)
    reader = BackgroundVideo(path, options_from_dict({'bgStart': 0.5, 'bgEnd': 1.5, 'bgSpeed': 200}))
    try:
        frames = [reader.read().copy() for _ in range(16)]
    finally:
        reader.close()
    # A 1 s range played at 2× lasts 15 output frames.
    assert np.array_equal(frames[0], frames[15])


def test_background_blur_and_look(tmp_path):
    img = Image.new('RGB', (1080, 1920), (40, 40, 40))
    img.paste((220, 220, 220), (540, 0, 1080, 1920))
    path = tmp_path / 'bg.png'
    img.save(path)
    sharp = make_background(path, options_from_dict({}))
    blurred = make_background(path, options_from_dict({'bgBlur': 20}))
    assert abs(int(sharp[960, 545, 0]) - int(sharp[960, 535, 0])) > 150
    assert abs(int(blurred[960, 545, 0]) - int(blurred[960, 535, 0])) < 40
    dim = make_background(path, options_from_dict({'bgBrightness': 50}))
    assert dim[960, 900, 0] < sharp[960, 900, 0] * 0.6
    grey = make_background(path, options_from_dict({'bgWarmth': 50}))
    assert grey[960, 900, 0] > grey[960, 900, 2]


def test_selfie_layout_fits_recording_and_places_camera_above():
    opts = options_from_dict({'layout': 'selfie', 'crop': 'full'})
    left, top, width, height = geometry(opts, (1920, 1080))
    assert width == 920 and height == 516
    sl, st, sw, sh = selfie_geometry(opts, (left, top, width, height))
    assert (sw, sh) == (330, 246)
    assert sl + sw / 2 == left + width / 2
    assert st + sh + opts['selfie_frame'] + 26 == top


def test_camera_off_centres_panel():
    opts = options_from_dict({'layout': 'selfie', 'crop': 'full', 'selfieShow': False})
    left, top, width, height = geometry(opts, (1920, 1080))
    assert top + height / 2 == 960


def test_color_background():
    frame = make_background(None, options_from_dict({'bgColor': '#102030'}))
    assert tuple(frame[100, 100]) == (0x10, 0x20, 0x30)
    assert options_from_dict({'bgColor': 'red'})['bg_color'] == (0x1f, 0x34, 0x45)


def test_rounded_corners_clear_panel_corner():
    square = warp_maps(200, 100, 0)[2]
    rounded = warp_maps(200, 100, 0, radius=40)[2]
    assert square[1, 1] > 0.5 and rounded[1, 1] < 0.01
    assert rounded[50, 100] > 0.99


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='needs FFmpeg')
def test_video_layout_centres_the_selfie_window():
    selfie = geometry(options_from_dict({'layout': 'selfie', 'crop': 'full', 'selfieShow': False}), (1920, 1080))
    for show in (True, False):
        left, top, width, height = geometry(options_from_dict({'layout': 'video', 'crop': 'full', 'selfieShow': show}), (1920, 1080))
        assert (left, top, width, height) == selfie and top + height / 2 == 960


def test_selfie_video_offset_and_hold(tmp_path):
    path = tmp_path / 'cam.mp4'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=640x480:rate=30:duration=1',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True)
    # Camera starts 0.5 s into the recording: the first 15 frames hold its first frame.
    reader = SelfieVideo(path, options_from_dict({'selfieOffset': -0.5}), 0, 320, 240)
    try:
        frames = [reader.read().copy() for _ in range(60)]
    finally:
        reader.close()
    assert frames[0].shape == (240, 320, 3)
    assert np.array_equal(frames[0], frames[14]) and not np.array_equal(frames[15], frames[30])
    # After the clip ends, its last frame stays.
    assert np.array_equal(frames[50], frames[59])


def test_full_layout_fills_the_frame_flat():
    opts = options_from_dict({'layout': 'full', 'curve': 150, 'shadow': 90, 'radius': 30, 'scale': 70})
    assert (opts['curve'], opts['shadow'], opts['radius'], opts['scale']) == (0, 0, 0, 1)
    assert geometry(opts, (1920, 1080)) == (0, 0, W, H)
    x, y, w, h = crop_coords(1920, 1080, opts, (W, H))
    assert h == 1080 and abs(w / h - 9 / 16) < .01
    # Edge to edge: no background shows at the frame's edges.
    stage = prepare_stage(np.zeros((H, W, 3), np.uint8), opts, (1920, 1080))
    out = compose(np.full((H, W, 3), 200, np.uint8), stage, opts)
    assert out[0, 0].min() > 190 and out[H - 1, W - 1].min() > 190


def test_text_overlay_is_cut_to_its_contents_and_drawn_on_top(tmp_path):
    pic = np.zeros((H, W, 4), np.uint8)
    pic[100:150, 200:400] = (255, 0, 0, 255)
    path = tmp_path / 'text.png'
    Image.fromarray(pic, 'RGBA').save(path)
    rgb, alpha, x, y = load_overlay(path)
    assert (x, y, rgb.shape[:2]) == (200, 100, (50, 200))
    opts = options_from_dict({'layout': 'full'})
    stage = prepare_stage(np.zeros((H, W, 3), np.uint8), opts, (1920, 1080))
    out = compose(np.full((H, W, 3), 90, np.uint8), stage, opts, overlay=(rgb, alpha, x, y))
    assert tuple(out[120, 300]) == (255, 0, 0) and out[120, 450].max() < 120
    empty = tmp_path / 'empty.png'
    Image.new('RGBA', (W, H)).save(empty)
    assert load_overlay(empty) is None
