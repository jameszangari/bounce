"""Run a local-only FastAPI UI: python server.py"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from engine import VIDEO_EXT, probe, render_video

ROOT = Path(__file__).resolve().parent
# The library is a visible folder: one folder per saved project holding its source videos (under their own names) and
# its exports side by side; imports and exports from unsaved work go to Unsaved until a project is saved.
LIBRARY = Path(os.environ.get("BOUNCE_LIBRARY", Path.home() / "Movies" / "Bounce")).expanduser()
UNSAVED = LIBRARY / "Unsaved"
# Unsaved files by id; a project's own files are listed in its PROJECT_FILE.
UNSAVED_INDEX = UNSAVED / ".files.json"
PROJECT_FILE = ".project.json"
# Uploads and renders in progress.
WORK = LIBRARY / ".work"
TRASH = Path.home() / ".Trash"
for d in (UNSAVED, WORK):
    d.mkdir(parents=True, exist_ok=True)
PORT = int(os.environ.get("BOUNCE_PORT", 8765))

app = FastAPI(title="Bounce", version="1.0")
app.state.jobs = {}
render_lock = threading.Lock()
# Guards moves between Unsaved and project folders, and the index and project files.
library_lock = threading.RLock()
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
TOKEN = re.compile(r"[0-9a-f]{32}")
GiB = 1024 ** 3
LIMITS = {"/api/video": 16 * GiB, "/api/background": 50 * 1024 ** 2, "/api/background-video": 4 * GiB}
# Unsaved imports are copies of files you still have: keep the 12 most recent for a week. Exports are never removed.
UNSAVED_KEEP = 12
UNSAVED_MAX_AGE = 7 * 24 * 3600
# "color" is a plain colour from the settings (bgColor) rather than a file.
BUILTIN_BACKGROUNDS = {"color"}
# Built-in scenes that have since been removed; projects using them open with a colour instead.
RETIRED_BACKGROUNDS = {"twilight", "midnight", "sunset"}
THUMB_MAX = 400_000


def allowed_origins():
    return {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}


@app.middleware("http")
async def local_only(request: Request, call_next):
    # Block DNS rebinding (foreign Host) and cross-site requests from other pages in the browser.
    host = request.headers.get("host", "")
    origin = request.headers.get("origin")
    if "http://" + host not in allowed_origins():
        return JSONResponse({"detail": "Forbidden host"}, status_code=403)
    if request.method not in ("GET", "HEAD") and (
        (origin is not None and origin not in allowed_origins())
        or request.headers.get("sec-fetch-site") == "cross-site"
    ):
        return JSONResponse({"detail": "Forbidden origin"}, status_code=403)
    limit = LIMITS.get(request.url.path)
    if limit and request.method == "POST":
        length = request.headers.get("content-length")
        if not length or not length.isdigit():
            return JSONResponse({"detail": "Upload size unknown"}, status_code=411)
        if int(length) > limit:
            return JSONResponse({"detail": f"File too large (limit {limit // 1024 ** 2:,} MB)"}, status_code=413)
    return await call_next(request)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def write_json(path: Path, data):
    # Write then rename, so a crash never leaves a half-written file.
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def clean_name(name: str | None, fallback: str) -> str:
    """A file or folder name from user text: no path separators, colons or control characters, no leading dot."""
    name = re.sub(r"[\x00-\x1f/\\:]", "", name or "").strip().lstrip(".").strip()[:120]
    return name or fallback


def unique(folder: Path, name: str, directory: bool = False) -> Path:
    """folder/name, or "stem 2.ext", "stem 3.ext"… if that is taken."""
    path = folder / name
    stem, ext = (name, "") if directory else (path.stem, path.suffix)
    n = 2
    while path.exists():
        path = folder / f"{stem} {n}{ext}"
        n += 1
    return path


def clone(src: Path, dest: Path):
    # An APFS clone takes no extra space until either copy changes; other volumes get a plain copy.
    if subprocess.run(["/bin/cp", "-c", str(src), str(dest)], capture_output=True).returncode != 0:
        shutil.copy2(src, dest)


def read_unsaved() -> dict[str, str]:
    index = read_json(UNSAVED_INDEX, {})
    return {k: Path(v).name for k, v in index.items() if TOKEN.fullmatch(k) and isinstance(v, str)} if isinstance(index, dict) else {}


def project_folders() -> list[tuple[Path, dict]]:
    found = []
    for folder in LIBRARY.iterdir():
        if folder.is_dir() and folder != UNSAVED and not folder.name.startswith("."):
            project = read_json(folder / PROJECT_FILE, None)
            if isinstance(project, dict) and TOKEN.fullmatch(str(project.get("id", ""))):
                found.append((folder, project))
    return found


def project_files(folder: Path, project: dict) -> dict[str, Path]:
    files = project.get("files", {})
    return {k: folder / Path(v).name for k, v in files.items()} if isinstance(files, dict) else {}


def find_source(token: str | None, extensions: set[str]) -> Path | None:
    """An imported file by id: in Unsaved, or in any project that has it."""
    if not token or not TOKEN.fullmatch(token):
        return None
    candidates = []
    if name := read_unsaved().get(token):
        candidates.append(UNSAVED / name)
    for folder, project in project_folders():
        if path := project_files(folder, project).get(token):
            candidates.append(path)
    return next((p for p in candidates if p.suffix.lower() in extensions and p.is_file()), None)


def prune():
    """Removes old unsaved imports. Files in project folders and exports are yours, so they are never removed."""
    with library_lock:
        now = time.time()
        entries = [(token, UNSAVED / name) for token, name in read_unsaved().items() if (UNSAVED / name).is_file()]
        entries.sort(key=lambda e: e[1].stat().st_mtime, reverse=True)
        keep = {}
        for index, (token, path) in enumerate(entries):
            if index < UNSAVED_KEEP and now - path.stat().st_mtime < UNSAVED_MAX_AGE:
                keep[token] = path.name
            else:
                path.unlink(missing_ok=True)
        write_json(UNSAVED_INDEX, keep)


def url_for_bg(name: str) -> Path | None:
    if name in BUILTIN_BACKGROUNDS | RETIRED_BACKGROUNDS:
        return None
    path = find_source(name, IMAGE_EXT | VIDEO_EXT)
    if path:
        return path
    raise HTTPException(status_code=404, detail="Background not found. Reupload the image.")


async def save_upload(upload: UploadFile, extensions: set[str]) -> tuple[str, Path, bool]:
    """Saves an import to Unsaved under its own name. Its id is a hash of its contents, so importing the same file
    again reuses the copy already in the library. Returns the id, the path and whether the file is new."""
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in extensions:
        raise HTTPException(400, detail=f"Unsupported format: {ext or 'unknown'}")
    tmp = WORK / f"upload-{uuid.uuid4().hex}{ext}"
    digest = hashlib.sha256()
    try:
        with tmp.open("wb") as fp:
            while data := await upload.read(1024 * 1024):
                digest.update(data)
                fp.write(data)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()
    token = digest.hexdigest()[:32]
    with library_lock:
        if existing := find_source(token, extensions):
            tmp.unlink(missing_ok=True)
            if existing.parent == UNSAVED:
                os.utime(existing)
            return token, existing, False
        path = unique(UNSAVED, clean_name(Path(upload.filename or "").stem, "Import") + ext)
        tmp.replace(path)
        index = read_unsaved()
        index[token] = path.name
        write_json(UNSAVED_INDEX, index)
    return token, path, True


def discard_upload(token: str, path: Path, new: bool):
    # A new import that turned out unreadable.
    if not new:
        return
    with library_lock:
        index = read_unsaved()
        index.pop(token, None)
        write_json(UNSAVED_INDEX, index)
        path.unlink(missing_ok=True)


@app.get("/")
def index():
    # no-cache: the app's web view checks for a new page on every launch instead of reusing an old build's.
    return FileResponse(ROOT / "index.html", media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/api/status")
def status():
    return {"status": "ready", "ffmpeg": bool(shutil.which("ffmpeg")) and bool(shutil.which("ffprobe"))}


@app.post("/api/video")
async def upload_video(file: Annotated[UploadFile, File()]):
    token, path, new = await save_upload(file, VIDEO_EXT)
    try:
        metadata = probe(path)
    except Exception as exc:
        discard_upload(token, path, new)
        raise HTTPException(status_code=400, detail=f"Could not read video: {exc}")
    prune()
    return {"id": token, **metadata}


@app.post("/api/background")
async def upload_background(file: Annotated[UploadFile, File()]):
    token, path, new = await save_upload(file, IMAGE_EXT)
    try:
        from PIL import Image
        with Image.open(path) as im:
            im.verify()
    except Exception:
        discard_upload(token, path, new)
        raise HTTPException(status_code=400, detail="Invalid background image")
    prune()
    return {"id": token, "url": f"/api/background/{token}"}


@app.post("/api/background-video")
async def upload_background_video(file: Annotated[UploadFile, File()]):
    token, path, new = await save_upload(file, VIDEO_EXT)
    try:
        metadata = probe(path)
    except Exception as exc:
        discard_upload(token, path, new)
        raise HTTPException(status_code=400, detail=f"Could not read background video: {exc}")
    prune()
    return {"id": token, "url": f"/api/background/{token}", **metadata}


@app.get("/api/background/{token}")
def get_background(token: str):
    return FileResponse(url_for_bg(token))


# Projects: a folder each, named after the project, with its sources, its exports and PROJECT_FILE.
class ProjectVideo(BaseModel):
    id: str
    name: str = ""


class ProjectBackground(BaseModel):
    id: str
    kind: str = "image"


class ProjectRequest(BaseModel):
    name: str
    video: ProjectVideo | None = None
    selfie: ProjectVideo | None = None
    background: ProjectBackground
    settings: dict = {}
    trim: dict = {}
    thumb: str = ""
    # Exports made before the first save, which move from Unsaved into the project.
    exports: list[str] = []


def find_project(project_id: str) -> tuple[Path, dict]:
    if TOKEN.fullmatch(project_id):
        for folder, project in project_folders():
            if project["id"] == project_id:
                return folder, project
    raise HTTPException(404, detail="Project not found")


def folder_name(name: str) -> str:
    base = clean_name(name, "Untitled project")
    return base + " project" if base.lower() == UNSAVED.name.lower() else base


def save_project(project_id: str, req: ProjectRequest, folder: Path | None = None, existing: dict | None = None) -> dict:
    """Writes the project, moving the files it uses into its folder: from Unsaved, or as clones from another project.
    Files it no longer uses go back to Unsaved."""
    if req.thumb and (len(req.thumb) > THUMB_MAX or not req.thumb.startswith("data:image/jpeg;base64,")):
        raise HTTPException(400, detail="Invalid thumbnail")
    name = req.name.strip()[:120] or "Untitled project"
    background = req.background if req.background.id not in BUILTIN_BACKGROUNDS else None
    media = [(m, exts, label) for m, exts, label in (
        (req.video, VIDEO_EXT, "The clip"), (req.selfie, VIDEO_EXT, "The camera clip"),
        (background, IMAGE_EXT | VIDEO_EXT, "The background")) if m]
    with library_lock:
        old = project_files(folder, existing) if folder and existing else {}
        sources = {}
        for m, exts, label in media:
            src = old.get(m.id) if m.id in old and old[m.id].is_file() else find_source(m.id, exts)
            if not src:
                raise HTTPException(404, detail=f"{label} is no longer on disk. Import it again before saving.")
            sources[m.id] = src
        base = folder_name(name)
        if folder is None:
            folder = unique(LIBRARY, base, directory=True)
            folder.mkdir()
        elif not re.fullmatch(re.escape(base) + r"( \d+)?", folder.name):
            renamed = unique(LIBRARY, base, directory=True)
            folder.rename(renamed)
            old = {k: renamed / v.name for k, v in old.items()}
            sources = {k: renamed / v.name if v.parent == folder else v for k, v in sources.items()}
            folder = renamed
        index = read_unsaved()
        files = {}
        for token, src in sources.items():
            if src.parent == folder:
                files[token] = src.name
                continue
            dest = unique(folder, src.name)
            if src.parent == UNSAVED:
                src.rename(dest)
                index.pop(token, None)
            else:
                clone(src, dest)
            files[token] = dest.name
        for token, path in old.items():
            if token not in files and path.is_file():
                dest = unique(UNSAVED, path.name)
                path.rename(dest)
                os.utime(dest)
                index[token] = dest.name
        write_json(UNSAVED_INDEX, index)
        for job_id in req.exports:
            job = app.state.jobs.get(job_id)
            if job and job.get("output") and job["output"].parent == UNSAVED and job["output"].is_file():
                dest = unique(folder, job["output"].name)
                job["output"].rename(dest)
                job["output"] = dest
        project = {
            "id": project_id, "name": name, "created": (existing or {}).get("created", time.time()), "updated": time.time(),
            "video": req.video.model_dump() if req.video else None,
            "selfie": req.selfie.model_dump() if req.selfie else None, "background": req.background.model_dump(),
            "settings": req.settings, "trim": req.trim, "thumb": req.thumb, "files": files,
        }
        write_json(folder / PROJECT_FILE, project)
    return project


@app.get("/api/projects")
def list_projects():
    projects = sorted((p for _, p in project_folders()), key=lambda s: s.get("updated", 0), reverse=True)
    return [{k: s.get(k) for k in ("id", "name", "updated", "video", "thumb")} for s in projects]


@app.post("/api/projects")
def create_project(req: ProjectRequest):
    return save_project(uuid.uuid4().hex, req)


@app.put("/api/projects/{project_id}")
def update_project(project_id: str, req: ProjectRequest):
    folder, project = find_project(project_id)
    return save_project(project_id, req, folder, project)


@app.get("/api/projects/{project_id}")
def get_project(project_id: str):
    folder, project = find_project(project_id)
    if project["background"]["id"] in RETIRED_BACKGROUNDS:
        project["background"] = {"id": "color", "kind": "color"}
    files = project_files(folder, project)
    present = lambda token: token in files and files[token].is_file()
    # Files deleted from the project folder in Finder; the page says which.
    project["missing"] = [name for name, wanted in (
        ("clip", (project.get("video") or {}).get("id")),
        ("background", project["background"]["id"] if project["background"]["id"] not in BUILTIN_BACKGROUNDS else None),
        ("camera clip", (project.get("selfie") or {}).get("id")),
    ) if wanted and not present(wanted)]
    return project


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str):
    # The folder holds your exports too, so it goes to the Trash rather than being deleted.
    with library_lock:
        folder, _ = find_project(project_id)
        TRASH.mkdir(exist_ok=True)
        shutil.move(folder, unique(TRASH, folder.name, directory=True))
    return {"deleted": project_id}


@app.get("/api/video/{token}")
def get_video(token: str):
    path = find_source(token, VIDEO_EXT)
    if not path:
        raise HTTPException(404, detail="Video not found. Import it again.")
    return FileResponse(path)


class RenderRequest(BaseModel):
    video_id: str
    background_id: str = "color"
    selfie_id: str | None = None
    settings: dict = {}
    # The text, drawn by the editor: a 1080×1920 PNG data URL.
    overlay: str | None = None
    # The export goes into this project's folder (Unsaved without one), named after `name`.
    project_id: str | None = None
    name: str = ""


def export_worker(job_id: str, inputs: dict[str, Path | None], settings: dict, overlay: bytes | None = None):
    job = app.state.jobs[job_id]
    # Only one CPU-bound encode at once; other jobs stay queued.
    with render_lock:
        job["state"] = "rendering"
        work = WORK / job_id
        work.mkdir(exist_ok=True)
        try:
            # Hard links keep the inputs readable even if saving a project moves them mid-render.
            linked = {}
            for key, path in inputs.items():
                if path:
                    linked[key] = work / f"{key}{path.suffix}"
                    try:
                        os.link(path, linked[key])
                    except OSError:
                        linked[key] = path
            text = None
            if overlay:
                text = work / "overlay.png"
                text.write_bytes(overlay)
            output = work / "export.mp4"
            render_video(linked["video"], linked.get("background"), output, settings,
                         progress=lambda p: job.update(progress=round(p * 100, 1)), selfie=linked.get("selfie"),
                         overlay=text)
            with library_lock:
                try:
                    folder = find_project(job["project"])[0] if job["project"] else UNSAVED
                except HTTPException:
                    folder = UNSAVED
                dest = unique(folder, job["name"])
                output.rename(dest)
            job.update(state="complete", progress=100.0, output=dest)
        except Exception as exc:
            job["state"] = "error"
            job["error"] = str(exc)[:800]
        finally:
            shutil.rmtree(work, ignore_errors=True)


def export_name(name: str) -> str:
    stem = re.sub(r"\.mp4$", "", clean_name(name, "Bounce export"), flags=re.IGNORECASE)
    return stem + ".mp4"


@app.post("/api/render")
def start_render(req: RenderRequest):
    video = find_source(req.video_id, VIDEO_EXT)
    if not video:
        raise HTTPException(404, detail="Video not found. Import again.")
    bg = url_for_bg(req.background_id)
    selfie = find_source(req.selfie_id, VIDEO_EXT) if req.selfie_id else None
    if req.selfie_id and not selfie:
        raise HTTPException(404, detail="Camera clip not found. Import it again.")
    overlay = None
    if req.overlay:
        try:
            overlay = base64.b64decode(req.overlay.removeprefix("data:image/png;base64,"), validate=True)
        except ValueError:
            raise HTTPException(400, detail="Could not read the text overlay")
        if not overlay.startswith(b"\x89PNG"):
            raise HTTPException(400, detail="Could not read the text overlay")
    job_id = uuid.uuid4().hex
    name = export_name(f"{clean_name(req.name, 'Bounce export')} – {time.strftime('%Y-%m-%d %H.%M')}")
    app.state.jobs[job_id] = {"id": job_id, "state": "queued", "progress": 0, "error": None, "output": None,
                              "project": req.project_id if req.project_id and TOKEN.fullmatch(req.project_id) else None, "name": name}
    thread = threading.Thread(target=export_worker, args=(job_id, {"video": video, "background": bg, "selfie": selfie}, req.settings, overlay), daemon=True)
    thread.start()
    return {"id": job_id}


def job_or_404(job_id: str) -> dict:
    job = app.state.jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Export not found")
    return job


@app.get("/api/render/{job_id}")
def get_render(job_id: str):
    job = job_or_404(job_id)
    result = {k: job[k] for k in ("id", "state", "progress", "error")}
    if job["output"]:
        # file: its name; folder: where it is, relative to the library.
        result.update(file=job["output"].name, folder=str(job["output"].parent.relative_to(LIBRARY)))
    return result


class NameRequest(BaseModel):
    name: str


@app.post("/api/render/{job_id}/name")
def rename_export(job_id: str, req: NameRequest):
    job = job_or_404(job_id)
    with library_lock:
        output = job["output"]
        if not output or not output.is_file():
            raise HTTPException(404, detail="The export is no longer on disk")
        name = export_name(req.name)
        if name != output.name:
            dest = unique(output.parent, name)
            output.rename(dest)
            job["output"] = dest
    return {"file": job["output"].name}


class RevealRequest(BaseModel):
    job_id: str | None = None
    project_id: str | None = None


@app.post("/api/reveal")
def reveal(req: RevealRequest):
    """Shows an export, a project's folder, or the library in Finder."""
    if req.job_id:
        output = job_or_404(req.job_id)["output"]
        if not output or not output.is_file():
            raise HTTPException(404, detail="The export is no longer on disk")
        subprocess.run(["/usr/bin/open", "-R", str(output)], check=False)
    else:
        folder = find_project(req.project_id)[0] if req.project_id else LIBRARY
        subprocess.run(["/usr/bin/open", str(folder)], check=False)
    return {"ok": True}


def exit_with_parent(parent: int):
    # The macOS app sets this so the server never outlives it, even after a crash.
    while os.getppid() == parent:
        time.sleep(1)
    os._exit(0)


if __name__ == "__main__":
    if parent := os.environ.get("BOUNCE_PARENT"):
        threading.Thread(target=exit_with_parent, args=(int(parent),), daemon=True).start()
    for leftover in WORK.iterdir():
        shutil.rmtree(leftover, ignore_errors=True) if leftover.is_dir() else leftover.unlink(missing_ok=True)
    prune()
    print(f"Bounce → http://127.0.0.1:{PORT}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
