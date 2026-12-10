"""Update In2Table from the latest GitHub release.

How releases are expected to look (see README, "Publishing an update"):
  * a release whose tag is the version, e.g. ``v1.2.0`` (must be newer than ``__version__``);
  * for the Windows folder build, an attached asset ``In2Table-windows.zip`` made by build.bat.

The exe version downloads that zip, unpacks it and hands over to a small batch file that
waits for In2Table to close, copies the new files over the program folder and restarts it.
When run from source (python -m in2table / In2Table.pyw), the release's source code zip is
unpacked over the program's own files instead.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile

from . import __version__

REPO = "sigogglinite/In2Table"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
ASSET_NAME = "In2Table-windows.zip"
USER_AGENT = "In2Table-updater"
# files and folders a source install may have replaced from the release's source zip
SOURCE_ITEMS = ("in2table", "assets", "tools", "In2Table.pyw", "build.bat", "README.md")


class UpdateError(Exception):
    pass


def parse_version(text: str) -> tuple:
    nums = re.findall(r"\d+", text or "")
    return tuple(int(n) for n in nums[:4]) or (0,)


def is_newer(remote: str, local: str = __version__) -> bool:
    return parse_version(remote) > parse_version(local)


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _ssl_contexts():
    """Certificate checks to try, best first.

    1. truststore: Windows itself verifies the certificate, exactly as a browser does. This also
       works when a root certificate isn't stored locally yet (Windows fetches it on demand)
       and with antivirus or company networks that inspect HTTPS.
    2. certifi: Mozilla's list of root certificates, shipped with In2Table.
    3. Python's default (the roots currently in the Windows certificate store).
    """
    try:
        import truststore
        yield truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        pass
    try:
        import certifi
        yield ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    yield ssl.create_default_context()


def _open(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/vnd.github+json"})
    last = None
    for ctx in _ssl_contexts():
        try:
            return urllib.request.urlopen(req, timeout=timeout, context=ctx)
        except urllib.error.URLError as e:
            # only a failed certificate check is worth retrying with the next method
            if isinstance(e.reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(e):
                last = e
                continue
            raise
    raise UpdateError("GitHub's security certificate could not be verified on this computer "
                      f"({getattr(last, 'reason', last)}).\nIf your network or antivirus inspects "
                      f"secure connections, download the new version by hand from {RELEASES_PAGE}")


def latest_release() -> dict:
    """{'version', 'tag', 'notes', 'url', 'asset_url', 'asset_size', 'source_url'}."""
    try:
        with _open(API_LATEST) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError("No release has been published on GitHub yet.") from e
        if e.code == 403:
            raise UpdateError("GitHub refused the request (too many checks in an hour?). "
                              "Try again later.") from e
        raise UpdateError(f"GitHub answered with error {e.code}.") from e
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise UpdateError(f"Could not reach GitHub: {getattr(e, 'reason', e)}") from e
    asset = next((a for a in data.get("assets", []) if a.get("name", "").lower() == ASSET_NAME.lower()),
                 None)
    if asset is None:
        asset = next((a for a in data.get("assets", []) if a.get("name", "").lower().endswith(".zip")), None)
    tag = data.get("tag_name", "")
    return {"version": tag.lstrip("vV"), "tag": tag, "notes": (data.get("body") or "").strip(),
            "url": data.get("html_url") or RELEASES_PAGE,
            "asset_url": asset.get("browser_download_url") if asset else None,
            "asset_size": asset.get("size") if asset else None,
            "source_url": data.get("zipball_url")}


def download(url, dest, progress=None):
    """Download url to dest; progress(done_bytes, total_bytes or None)."""
    try:
        with _open(url, timeout=60) as r, open(dest, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0) or None
            done = 0
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise UpdateError(f"Download failed: {getattr(e, 'reason', e)}") from e


def _safe_extract(zpath, target):
    with zipfile.ZipFile(zpath) as z:
        root = os.path.realpath(target)
        for m in z.infolist():
            out = os.path.realpath(os.path.join(target, m.filename))
            if not (out == root or out.startswith(root + os.sep)):
                raise UpdateError("The downloaded archive contains unsafe paths.")
        z.extractall(target)


def _find_dir_with(top, name):
    for dirpath, _dirs, files in os.walk(top):
        if name in files or name in _dirs:
            return dirpath
    return None


def app_dir() -> str:
    if frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _writable(folder) -> bool:
    try:
        fd, p = tempfile.mkstemp(dir=folder, prefix=".in2table-write-test")
        os.close(fd)
        os.remove(p)
        return True
    except OSError:
        return False


def prepare(info: dict, progress=None) -> dict:
    """Download and unpack the update. Returns a plan for apply()."""
    target = app_dir()
    if not _writable(target):
        raise UpdateError(f"In2Table can't write to its folder:\n{target}\n\nMove the In2Table folder "
                          "somewhere you can write to (for example Documents), or download the "
                          f"new version by hand from {RELEASES_PAGE}")
    work = tempfile.mkdtemp(prefix="in2table-update-")
    zpath = os.path.join(work, "update.zip")
    if frozen():
        if not info.get("asset_url"):
            raise UpdateError(f"The latest release has no {ASSET_NAME} attached.\n"
                              f"Download it by hand from {info.get('url') or RELEASES_PAGE}")
        download(info["asset_url"], zpath, progress)
        _safe_extract(zpath, os.path.join(work, "new"))
        src = _find_dir_with(os.path.join(work, "new"), "In2Table.exe")
        if not src:
            raise UpdateError("The downloaded archive does not contain In2Table.exe.")
    else:
        if not info.get("source_url"):
            raise UpdateError("The latest release has no source code archive.")
        download(info["source_url"], zpath, progress)
        _safe_extract(zpath, os.path.join(work, "new"))
        src = _find_dir_with(os.path.join(work, "new"), "in2table")
        if not src or not os.path.isfile(os.path.join(src, "in2table", "__init__.py")):
            raise UpdateError("The downloaded archive does not contain the in2table package.")
    return {"work": work, "src": src, "target": target}


def apply(plan: dict) -> None:
    """Install a prepared update. For the exe this starts a helper that finishes the job after
    In2Table has closed (the caller must then quit); from source it copies files now."""
    src, target, work = plan["src"], plan["target"], plan["work"]
    if frozen():
        exe = os.path.join(target, os.path.basename(sys.executable))
        bat = os.path.join(work, "apply_update.bat")
        log = os.path.join(work, "update.log")
        with open(bat, "w", encoding="mbcs" if os.name == "nt" else "utf-8", newline="") as f:
            f.write(
                "@echo off\r\n"
                f'echo waiting for In2Table (PID {os.getpid()}) to close > "{log}"\r\n'
                "powershell -NoProfile -NonInteractive -Command "
                f'"Wait-Process -Id {os.getpid()} -Timeout 120 -ErrorAction SilentlyContinue; '
                'Start-Sleep -Milliseconds 500" >nul 2>nul\r\n'
                f'echo copying new files >> "{log}"\r\n'
                f'robocopy "{src}" "{target}" /E /R:5 /W:1 /NFL /NDL /NJH /NJS >> "{log}"\r\n'
                "if %ERRORLEVEL% GEQ 8 (\r\n"
                f'  msg * "In2Table update failed. Details: {log}" 2>nul\r\n'
                "  exit /b 1\r\n"
                ")\r\n"
                f'start "" "{exe}"\r\n'
                f'rmdir /s /q "{os.path.join(work, "new")}" 2>nul\r\n'
                f'del "{os.path.join(work, "update.zip")}" 2>nul\r\n')
        # CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP, and if allowed
        # CREATE_BREAKAWAY_FROM_JOB so the helper outlives In2Table
        flags = 0x08000000 | 0x00000008 | 0x00000200
        try:
            subprocess.Popen(["cmd", "/c", bat], creationflags=flags | 0x01000000, close_fds=True)
        except OSError:
            subprocess.Popen(["cmd", "/c", bat], creationflags=flags, close_fds=True)
    else:
        for item in SOURCE_ITEMS:
            s = os.path.join(src, item)
            d = os.path.join(target, item)
            if os.path.isdir(s):
                shutil.copytree(s, d, dirs_exist_ok=True)
            elif os.path.isfile(s):
                shutil.copy2(s, d)
        shutil.rmtree(work, ignore_errors=True)


def restart_source():
    """Start a fresh copy of In2Table after a source update."""
    pyw = os.path.join(app_dir(), "In2Table.pyw")
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        alt = exe[:-len("python.exe")] + "pythonw.exe"
        exe = alt if os.path.exists(alt) else exe
    args = [exe, pyw] if os.path.exists(pyw) else [exe, "-m", "in2table"]
    subprocess.Popen(args, cwd=app_dir())
