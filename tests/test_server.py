import base64
import importlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def load_server(tmp_path, monkeypatch):
    monkeypatch.setenv('BOUNCE_LIBRARY', str(tmp_path / 'library'))
    import server
    server = importlib.reload(server)
    monkeypatch.setattr(server, 'TRASH', tmp_path / 'trash')
    return server


def client(server):
    from fastapi.testclient import TestClient
    return TestClient(server.app, base_url='http://127.0.0.1:8765')


def png(color='red'):
    from PIL import Image
    data = io.BytesIO()
    Image.new('RGB', (8, 8), color).save(data, 'PNG')
    return data.getvalue()


def upload_image(c, name, color='red'):
    r = c.post('/api/background', files={'file': (name, png(color), 'image/png')})
    assert r.status_code == 200, r.text
    return r.json()['id']


def project_body(name, bg_id, **extra):
    return {'name': name, 'background': {'id': bg_id, 'kind': 'image'}, **extra}


def test_imports_keep_their_name_and_are_not_duplicated(tmp_path, monkeypatch):
    server = load_server(tmp_path, monkeypatch)
    c = client(server)
    first = upload_image(c, 'Sky.png')
    again = upload_image(c, 'Sky copy.png')
    assert first == again
    assert sorted(p.name for p in server.UNSAVED.iterdir() if p.is_file() and p.suffix == '.png') == ['Sky.png']


def test_saving_moves_files_into_a_project_folder(tmp_path, monkeypatch):
    server = load_server(tmp_path, monkeypatch)
    c = client(server)
    bg = upload_image(c, 'Sky.png')
    project = c.post('/api/projects', json=project_body('Beat Tape', bg)).json()
    folder = server.LIBRARY / 'Beat Tape'
    assert (folder / 'Sky.png').is_file() and not (server.UNSAVED / 'Sky.png').exists()
    assert c.get(f'/api/background/{bg}').status_code == 200

    # Renaming the project renames its folder.
    c.put(f"/api/projects/{project['id']}", json=project_body('Beat Tape 2026', bg))
    folder = server.LIBRARY / 'Beat Tape 2026'
    assert (folder / 'Sky.png').is_file() and not (server.LIBRARY / 'Beat Tape').exists()

    # A replaced file goes back to Unsaved.
    other = upload_image(c, 'Sea.png', 'blue')
    c.put(f"/api/projects/{project['id']}", json=project_body('Beat Tape 2026', other))
    assert (folder / 'Sea.png').is_file() and not (folder / 'Sky.png').exists()
    assert (server.UNSAVED / 'Sky.png').is_file()

    # Save As copies the files into a second folder; both projects open.
    copy = c.post('/api/projects', json=project_body('Beat Tape 2026', other)).json()
    assert (server.LIBRARY / 'Beat Tape 2026 2' / 'Sea.png').is_file() and (folder / 'Sea.png').is_file()
    assert c.get(f"/api/projects/{copy['id']}").json()['missing'] == []

    # Deleting moves the folder to the Trash.
    c.delete(f"/api/projects/{project['id']}")
    assert not folder.exists() and (tmp_path / 'trash' / 'Beat Tape 2026' / 'Sea.png').is_file()
    assert [p['id'] for p in c.get('/api/projects').json()] == [copy['id']]


def test_missing_files_are_reported(tmp_path, monkeypatch):
    server = load_server(tmp_path, monkeypatch)
    c = client(server)
    bg = upload_image(c, 'Sky.png')
    project = c.post('/api/projects', json=project_body('Demo', bg)).json()
    (server.LIBRARY / 'Demo' / 'Sky.png').unlink()
    assert c.get(f"/api/projects/{project['id']}").json()['missing'] == ['background']


def test_prune_only_touches_old_unsaved_imports(tmp_path, monkeypatch):
    server = load_server(tmp_path, monkeypatch)
    c = client(server)
    kept = upload_image(c, 'Kept.png')
    c.post('/api/projects', json=project_body('Demo', kept))
    dropped = upload_image(c, 'Old.png', 'blue')
    old = time.time() - 30 * 24 * 3600
    for path in (server.UNSAVED / 'Old.png', server.LIBRARY / 'Demo' / 'Kept.png'):
        os.utime(path, (old, old))
    server.prune()
    assert not (server.UNSAVED / 'Old.png').exists() and dropped not in server.read_unsaved()
    assert (server.LIBRARY / 'Demo' / 'Kept.png').is_file()


def test_project_ids_are_validated(tmp_path, monkeypatch):
    server = load_server(tmp_path, monkeypatch)
    with pytest.raises(server.HTTPException):
        server.find_project('../../etc/passwd')


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='needs FFmpeg')
def test_export_lands_in_the_project_and_can_be_renamed(tmp_path, monkeypatch):
    server = load_server(tmp_path, monkeypatch)
    c = client(server)
    clip = tmp_path / 'Session.mp4'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=30:duration=1',
                    '-pix_fmt', 'yuv420p', str(clip)], check=True)
    video = c.post('/api/video', files={'file': ('Session.mp4', clip.read_bytes(), 'video/mp4')}).json()['id']
    assert c.post('/api/render', json={'video_id': video, 'overlay': 'data:image/png;base64,bm90IGEgcG5n'}).status_code == 400
    buf = io.BytesIO()
    Image.new('RGBA', (1080, 1920), (255, 255, 255, 0)).save(buf, 'PNG')
    overlay = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
    job = c.post('/api/render', json={'video_id': video, 'name': 'Session', 'overlay': overlay,
                                      'settings': {'layout': 'full'}}).json()['id']
    for _ in range(600):
        state = c.get(f'/api/render/{job}').json()
        if state['state'] in ('complete', 'error'):
            break
        time.sleep(0.1)
    assert state['state'] == 'complete', state
    assert state['folder'] == 'Unsaved' and state['file'].startswith('Session – ')
    # The first save moves the export into the project.
    c.post('/api/projects', json={'name': 'Demo', 'video': {'id': video, 'name': 'Session.mp4'},
                                  'background': {'id': 'color', 'kind': 'color'}, 'exports': [job]})
    assert c.get(f'/api/render/{job}').json()['folder'] == 'Demo'
    assert c.post(f'/api/render/{job}/name', json={'name': 'Final cut'}).json()['file'] == 'Final cut.mp4'
    assert (server.LIBRARY / 'Demo' / 'Final cut.mp4').is_file() and (server.LIBRARY / 'Demo' / 'Session.mp4').is_file()
