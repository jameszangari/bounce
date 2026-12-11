# Bounce

Bounce is a local, browser-based video editor for the curved, floating Ableton/TikTok effect made for **Back to Back × Cookout**. No account or online service required. Your video files are processed on your Mac.

![Bounce editor](docs/app_screenshot.png)

## Install

Download the latest `Bounce-…-mac-arm64.zip` from [Releases](../../releases/latest), unzip it, and move **Bounce.app** to your Applications folder. It needs a Mac with Apple silicon and macOS 14 or later, and it is signed and notarized, so it opens without warnings.

Bounce checks for a new version when it opens and every six hours. When one is out it asks first, then downloads it, replaces itself and reopens. **Check for Updates…** in the **Bounce** menu checks right away.

## Run it on macOS

### The app

1. Install **Bounce.app** (see **Install** above).
2. Open it. Python, FFmpeg and everything else it needs are inside the app, so there is nothing to install and it works offline from the first launch.
3. The editor opens in the app's own window. Closing the window keeps your session (and any running export); click the Dock icon to bring it back as you left it. Quitting stops the editor. Exports are saved into the project's folder (see **Your files** below). The **File** menu saves and opens projects, exports (⌘E) and shows the project's folder in Finder (⇧⌘E); the app menu can also open the editor in a browser and show the log (`~/Library/Logs/Bounce.log`).
4. Import an Ableton screen recording, adjust the floating-window look, choose or upload a background, and click **Export MP4**.

To build it, set up the build environment once (needs [uv](https://docs.astral.sh/uv/) and `brew install ffmpeg`, which the build bundles):

```bash
uv venv --managed-python --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

The managed Python is intentional: the build copies its base installation into the app, so don't make the environment from a large Anaconda installation. Rebuild after changing the source with `bun run build` (or `.venv/bin/python build.py`); `bun run build:install` also replaces the copy in `~/Applications`, quitting and reopening it if it is running. The build updates the `.app` in this folder.

### Without the app

Requires Python 3.12+ and FFmpeg: `brew install python ffmpeg`. Double-click **`launch.command`**. Packages install into a local `.venv` on first run and again only when `requirements.txt` changes. The editor opens at **http://127.0.0.1:8765**. You can alternatively run:

```bash
cd bounce
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python server.py
```

**Supported inputs:** MP4, MOV, WebM, M4V, MKV video; JPEG, PNG, WebP or any of those video formats as background. If the file plays in FFmpeg but not in the browser preview, try MP4/H.264 input. The renderer will still work with FFmpeg-compatible files.

## Features

- Import your Ableton screen recording. Preview and seek while retaining source audio.
- Start from a **scene preset**: **Floating** (the curved window on dark slate, the default), **Selfie cam** (a flat window with rounded corners sized to your recording, a camera window above it, on yellow) **Video only** (the Selfie cam window, centred, with no camera) or **Full screen** (the recording fills the whole 9:16 frame: no window, background or camera; drag or use the crop sliders to choose the part shown). A preset sets the layout, every setting and a colour background; your clips and text stay. **Reset** goes back to the current preset. The editor shows only the settings the scene uses.
- Add **text** like TikTok's: **＋ Add text** under **Text**, type in its box (Return for a new line; long lines wrap), and pick a font (Classic, Typewriter, Hand, Serif), a style (Plain, Outline, Box, Shaded), a colour and a size. Drag it in the preview to place it (it snaps to the centre lines); double-click it to edit. Text is burned into the export exactly as previewed and stays on screen for the whole video. Add as many as you like; × removes one.
- Add a **camera clip** (for example a Photo Booth or phone recording) to show yourself in a small window above the DAW. Choose its shape (4:3, square or 3:4), size, position and frame width, and use **Sync** to line it up with the recording if they started at different times. It plays muted; the audio still comes from the recording. Before and after the camera clip, its first or last frame stays on screen. Turn **Show** off in **Camera window** to hide the camera and centre the recording.
- Use the filmstrip under the recording's **Clip range** to export only part of it: drag either edge to set the start or end, or drag the window to move it. Or click the start or end time under it and type one (`83.5`, `1:23.5` or `1:02:03`), then press Return; the background video's range works the same way. The preview plays just that part, and the camera clip stays in sync.
- The recording's window is always centred. Drag on it in the preview to move the recording inside it; it snaps to its edges and centre. Drag the camera window to move it, or around the windows to move the background. The sliders show where they ended up.
- Change the window's size, curvature, shadow and corner rounding under **Window**. Under **Color**, one-tap quick looks (Original, Cinematic, Punchy, Clean) set the recording's colour; **Adjust** has brightness, contrast, saturation and warmth.
- The background is an **Image**, a **Video** or a solid **Color**. Click Image or Video to upload one (it fills 9:16 automatically); the tile then shows it and switches back to it later without another upload, and clicking the active tile replaces it. Click Color to pick a colour. Zoom and reposition it with the Position sliders or by dragging the preview.
- Video backgrounds play without sound and loop to the length of your recording. Use the filmstrip under **Clip range** to choose the part to use: drag either edge to set the start or end (the preview shows that frame), or drag the window to move it. The range can't be longer than your recording. **Speed** (0.25–2×) slows down or speeds up the background.
- Click **×** on the Image or Video tile to remove that background; if it was showing, the background goes back to the colour.
- **Adjust background** holds its position and its look (blur, brightness, contrast, saturation and warmth), separate from the window's colour.
- Crop the recording and the camera clip with **Crop zoom**, **Crop horizontal** and **Crop vertical**. The crop always has the window's shape, so nothing is stretched: in Floating it fills the tall window (toward the right by default, for Ableton's arrangement); in Selfie cam and Video only the window takes the recording's shape, so zoom crops in. Background images and videos already work this way with **Zoom** and position.
- Save your work as a **project** with **File › Save** (⌘S) in the Mac app's menu bar, or from the project name at the top of the editor. A project keeps the clip, background, both ranges and every setting. Once saved, changes save automatically. **File › Open Project…** (⌘O) reopens it any time, even after restarting the app; **Save As…** (⇧⌘S) makes a copy and **New Project** (⌘N) starts fresh. Deleting a project moves its folder to the Trash. Quitting asks first if there are unsaved changes or an export is still running; closing the window loses nothing, since the app keeps the editor open until you quit.
- Export a **1080×1920, 30fps, H.264 MP4** with original audio, into the project's folder next to its videos, named after the project and the time; rename it in the export dialog or click **Show in Finder**. The audio is copied from the video timeline and encoded to AAC at 192 kbps; no changes to tempo or pitch.

## Notes

- The preview is drawn with WebGL using the export's maths (crop, curve, shadow, blur and colour), so it closely matches the final render; edges can differ by a pixel. It needs a browser with WebGL (Safari, Chrome and the Mac app all have it).
- Export is CPU-intensive, especially for 4K and long recordings (roughly real time for 1080p). It processes short segments to limit memory usage. Keep the app (or terminal) open until export completes.
- **Your files** live in `~/Movies/Bounce/`, one folder per project, named after it:

  ```
  Bounce/
    Beat Tape Vol 2/
      recording.mov        imports keep their own names
      facecam.mov
      Beat Tape Vol 2 – 2026-11-30 21.41.mp4    exports sit next to the videos
    Unsaved/               imports and exports from work you haven't saved yet
  ```

  Importing makes a copy (the same file is only copied once). Saving a project moves its files from `Unsaved` into its folder, along with exports made before the first save, and renaming the project renames the folder. Unsaved imports are removed after a week (at most 12 are kept); files in project folders and all exports are only removed by you. Each folder's hidden `.project.json` holds the settings, so keep a project's files in its folder. Earlier versions kept everything in `~/.floating-daw-studio/`; the app moves it into the library on first launch.
- Upload limits: 16 GB per video, 4 GB per background video, 50 MB per background image.
- The server only answers requests addressed to `127.0.0.1`/`localhost` from its own page, so other websites open in your browser cannot use it.
- No artwork is bundled; backgrounds are your own files or a solid colour.
- All network operations are local to `127.0.0.1`; the application does **not** send your videos to a remote service.

## Developer test

```bash
python -m pytest tests -q
```

## Current limitations

The `.app` is a launcher for a **local web app**, and is not a CapCut template. Playback preview depends on your browser's codecs (Safari/Chrome recommended). There's no direct TikTok posting integration.
