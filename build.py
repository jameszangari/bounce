"""Build Bounce.app: python3 build.py [--install]

--install quits the installed app if it is running, replaces it, and reopens it.

The app bundles this folder's web app in a native window (WebKit) that also runs the local server. On first launch it
creates a Python environment in ~/Library/Application Support/Bounce and
needs Python 3.12+ (Homebrew or Anaconda) and Homebrew ffmpeg.
"""
import argparse
import plistlib
import shutil
import subprocess
import time
from pathlib import Path


HERE = Path(__file__).resolve().parent
NAME = 'Bounce'
BUNDLE_ID = 'local.jameszangari.Bounce'
APP_FILES = ['server.py', 'engine.py', 'index.html', 'requirements.txt', 'README.md']
VERSION = (HERE / 'VERSION').read_text().strip()
# Updater.swift checks this repository's releases and installs only builds signed by this team.
UPDATES = {'UpdateRepository': 'jameszangari/bounce', 'UpdateTeamID': 'WNZ8H4UHQE'}


def run(*arguments):
    return subprocess.check_output([str(argument) for argument in arguments], stderr=subprocess.STDOUT).decode()


def running(app: Path) -> bool:
    return subprocess.run(['/usr/bin/pgrep', '-f', str(app / 'Contents/MacOS/Bounce')], capture_output=True).returncode == 0


def quit_app(app: Path) -> bool:
    """Quits the installed app if it is running, so it can be replaced; returns whether it was."""
    if not running(app):
        return False
    subprocess.run(['/usr/bin/osascript', '-e', f'tell application id "{BUNDLE_ID}" to quit'], capture_output=True)
    for _ in range(50):
        if not running(app):
            return True
        time.sleep(0.2)
    raise RuntimeError(f'Quit {NAME} and run the install again')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--install', action='store_true', help='also copy the app into ~/Applications')
    arguments = parser.parse_args()
    build = HERE / 'build'
    build.mkdir(exist_ok=True)
    app = build / f'{NAME}.app'
    if app.exists():
        shutil.rmtree(app)
    resources = app / 'Contents/Resources'
    executable = app / 'Contents/MacOS'
    resources.mkdir(parents=True)
    executable.mkdir(parents=True)
    run('/usr/bin/xcrun', 'swiftc', '-swift-version', '5', '-O', '-target', 'arm64-apple-macos14.0', '-framework', 'AppKit', HERE / 'main.swift', HERE / 'Updater.swift', '-o', executable / 'Bounce')
    source = resources / 'app'
    source.mkdir()
    for filename in APP_FILES:
        shutil.copy2(HERE / filename, source / filename)
    iconset = build / 'Bounce.iconset'
    iconset.mkdir(exist_ok=True)
    run('/usr/bin/xcrun', 'swiftc', '-framework', 'AppKit', HERE / 'Icon.swift', '-o', build / 'make-icon')
    run(build / 'make-icon', build / 'icon.png')
    for size in [16, 32, 128, 256, 512]:
        for retina in [False, True]:
            pixels = size * (2 if retina else 1)
            name = f'icon_{size}x{size}' + ('@2x' if retina else '') + '.png'
            run('/usr/bin/sips', '-z', pixels, pixels, build / 'icon.png', '--out', iconset / name)
    run('/usr/bin/iconutil', '-c', 'icns', iconset, '-o', resources / 'Bounce.icns')
    info = {'CFBundleName': NAME, 'CFBundleDisplayName': NAME, 'CFBundleIdentifier': BUNDLE_ID, 'CFBundleVersion': VERSION, 'CFBundleShortVersionString': VERSION, 'CFBundleExecutable': 'Bounce', 'CFBundlePackageType': 'APPL', 'CFBundleIconFile': 'Bounce', 'LSMinimumSystemVersion': '14.0', 'NSHighResolutionCapable': True, 'NSPrincipalClass': 'NSApplication', 'NSHumanReadableCopyright': 'Local video utility. Requires Homebrew Python and FFmpeg.', **UPDATES}
    with (app / 'Contents/Info.plist').open('wb') as stream:
        plistlib.dump(info, stream)
    run('/usr/bin/codesign', '--force', '--deep', '--sign', '-', app)
    run('/usr/bin/codesign', '--verify', '--deep', '--strict', app)
    # The repo keeps the latest build next to the source.
    committed = HERE / f'{NAME}.app'
    if committed.exists():
        shutil.rmtree(committed)
    run('/usr/bin/ditto', app, committed)
    print('Built:', committed, flush=True)
    if arguments.install:
        destination = Path.home() / f'Applications/{NAME}.app'
        destination.parent.mkdir(exist_ok=True)
        was_running = quit_app(destination)
        if destination.exists():
            existing_info = plistlib.loads((destination / 'Contents/Info.plist').read_bytes())
            if existing_info.get('CFBundleIdentifier') != BUNDLE_ID:
                raise RuntimeError('An unrelated app occupies the installation path')
            shutil.rmtree(destination)
        run('/usr/bin/ditto', app, destination)
        run('/usr/bin/codesign', '--verify', '--deep', '--strict', destination)
        print('Installed:', destination, flush=True)
        if was_running:
            run('/usr/bin/open', destination)
            print('Reopened', NAME, flush=True)


if __name__ == '__main__':
    main()
