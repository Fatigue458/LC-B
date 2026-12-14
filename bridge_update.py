"""Updates for LegendaryCard - Bridge from its GitHub page (standard library only).

At every start the app asks GitHub for the newest full release (test releases are skipped). A newer one is downloaded in the
background and checked against the size and SHA-256 that GitHub lists for it. It is put in place when the app closes, or
at once when the "restart" button is clicked - never by itself while someone is driving. Settings are not touched.
Nothing about the user is sent: it is one plain request to GitHub's public API.

Putting it in place: Windows lets a running exe be renamed, so  app.exe -> app.exe.old  and  app.exe.new -> app.exe.
If that fails half way the old exe is put back. The .old file is deleted by the next start, so it stays if that fails.
"""

import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = "Fatigue458/LC-B"                                       # "owner/name" on GitHub; empty = no updates
ASSET = "LegendaryCard-Bridge.exe"              # the file of a release that replaces the app
API = "https://api.github.com"
SCHEME = "https"
HOSTS = ("api.github.com", "github.com", ".githubusercontent.com")     # downloads are forwarded to the last one
MAX_BYTES = 120 * 1024 * 1024
MIN_BYTES = 1024 * 1024
TIMEOUT_S = 20


class UpdateError(Exception):
    """Why an update could not be fetched or put in place."""


def version_key(text):
    """(1, 6, 0, 1) for "v1.6.0"; a test version such as "1.6.0 test" is older than 1.6.0. None if unreadable."""
    m = re.fullmatch(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:([ -]).*)?", str(text).strip())
    return (int(m[1]), int(m[2]), int(m[3]), 0 if m[4] else 1) if m else None


def allowed(url):
    """True for an address of GitHub itself."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == SCHEME and any(host == h or (h[0] == "." and host.endswith(h)) for h in HOSTS)


class _GitHubOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed(newurl):
            raise UpdateError("the download was sent to another site")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url):
    """Open a GitHub address."""
    if not allowed(url):
        raise UpdateError("not a GitHub address")
    opener = urllib.request.build_opener(
        _GitHubOnly, urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    return opener.open(urllib.request.Request(url, headers={
        "User-Agent": "LegendaryCard-Bridge", "Accept": "application/vnd.github+json, application/octet-stream"}),
        timeout=TIMEOUT_S)


def newest(repo):
    """(version, download address, size, sha256) of the newest full release; None if there is none."""
    try:
        with fetch("%s/repos/%s/releases/latest" % (API, repo)) as reply:
            data = json.loads(reply.read(2 * 1024 * 1024))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    version = str(data.get("tag_name") or "").lstrip("v")
    if version_key(version) is None or data.get("draft") or data.get("prerelease"):
        return None
    for asset in data.get("assets") or ():
        if asset.get("name") == ASSET:
            kind, _, digest = str(asset.get("digest") or "").partition(":")
            size = int(asset.get("size") or 0)
            if kind != "sha256" or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise UpdateError("the release has no checksum")
            if not MIN_BYTES <= size <= MAX_BYTES:
                raise UpdateError("the file has an unlikely size")
            return version, asset["browser_download_url"], size, digest
    raise UpdateError("the release has no %s" % ASSET)


def download(url, size, digest, target, stopped=lambda: False):
    """Download to target; it only gets that name once size and checksum fit."""
    part = Path(str(target) + ".part")
    sha, got = hashlib.sha256(), 0
    try:
        with fetch(url) as reply, open(part, "wb") as out:
            while True:
                if stopped():
                    raise UpdateError("stopped")
                block = reply.read(256 * 1024)
                if not block:
                    break
                got += len(block)
                if got > size:
                    break
                sha.update(block)
                out.write(block)
        if got != size or sha.hexdigest() != digest:
            raise UpdateError("the download is damaged")
        with open(part, "rb") as f:
            if f.read(2) != b"MZ":
                raise UpdateError("the download is not a program")
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


class Updater:
    """Looks for a newer version in the background. Read .text for the user and .ready (a version or "")."""

    def __init__(self, current, exe=None, repo=None):
        """exe: the program file to replace (None = running from source: nothing to replace)."""
        self.current, self.exe, self.repo = current, Path(exe) if exe else None, REPO if repo is None else repo
        self.ready, self.text, self.digest = "", "", ""
        self.stopping = threading.Event()
        self.thread = None
        if self.exe:
            self.new, self.old = Path(str(self.exe) + ".new"), Path(str(self.exe) + ".old")

    def start(self, enabled=True):
        """Clean up after an earlier update and look for a new one (in the background)."""
        if self.exe is None:
            return
        for left in (self.old, self.new, Path(str(self.new) + ".part")):
            try:
                left.unlink(missing_ok=True)
            except OSError:
                pass                                # the old program may still be closing: next time
        if not self.repo or not enabled:
            return
        self.thread = threading.Thread(target=self._run, name="update", daemon=True)
        self.thread.start()

    def _run(self):
        try:
            found = newest(self.repo)
            mine = version_key(self.current)
            if found is None or mine is None or version_key(found[0]) <= mine:
                self.text = "Version %s is up to date." % self.current
                print(self.text)
                return
            version, url, size, digest = found
            print("Version %s is available - downloading it (%.0f MB)." % (version, size / 1e6))
            self.text = "Downloading version %s..." % version
            download(url, size, digest, self.new, self.stopping.is_set)
            self.digest, self.ready = digest, version
            self.text = "Version %s is ready. It starts the next time you open the app." % version
            print(self.text)
        except Exception as exc:                    # no internet, GitHub busy, folder not writable...: just go on
            if not self.stopping.is_set():
                self.text = "Could not check for updates (%s)." % (getattr(exc, "reason", None) or exc)
                print(self.text)

    def stop(self):
        """The app is closing: give up a running download."""
        self.stopping.set()
        if self.thread is not None:
            self.thread.join(2.0)

    def install(self):
        """Put the downloaded version in place (the running program keeps running). True if it is there now."""
        if not self.ready:
            return False
        try:
            if hashlib.sha256(self.new.read_bytes()).hexdigest() != self.digest:
                raise UpdateError("the download was changed")
            self.old.unlink(missing_ok=True)
            os.rename(self.exe, self.old)
            try:
                os.rename(self.new, self.exe)
            except OSError:
                os.rename(self.old, self.exe)
                raise
        except (OSError, UpdateError) as exc:
            print("Could not install the update: %s" % exc)
            return False
        finally:
            self.ready = ""
        return True

    def restart(self):
        """Start the program again (after install, as the very last thing)."""
        # nothing that points into this program's own unpacked folder: it is deleted when this program ends
        env = {k: v for k, v in os.environ.items() if not k.startswith("_PYI") and k not in ("_MEIPASS2", "PYSDL2_DLL_PATH")}
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"  # the new program must unpack its own files
        subprocess.Popen([str(self.exe)] + sys.argv[1:], env=env, cwd=str(self.exe.parent), close_fds=True)
