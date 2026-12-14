"""Tests for bridge_update.py with a pretend GitHub on this PC:  python test_update.py"""
import hashlib
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import bridge_update as bu

GOOD = b"MZ" + os.urandom(2 * 1024 * 1024)
state = {}


class Pretend(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/repos/"):
            if state.get("missing"):
                return self.send_error(404)
            body = json.dumps(state["release"]).encode()
        elif self.path == "/away":
            self.send_response(302)
            self.send_header("Location", "http://example.com/evil.exe")
            return self.end_headers()
        elif self.path == "/forward":
            self.send_response(302)
            self.send_header("Location", "/file")
            return self.end_headers()
        else:
            body = state["file"]
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Pretend)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % server.server_port
    bu.API, bu.SCHEME, real_hosts = base, "http", bu.HOSTS
    bu.HOSTS = ("127.0.0.1",)
    folder = Path(tempfile.mkdtemp())
    failed = []

    def check(name, ok):
        print("  %s  %s" % ("ok  " if ok else "FAIL", name))
        if not ok:
            failed.append(name)

    def run(current="1.5.2", tag="v1.6.0", path="/forward", file=GOOD, digest=None, size=None, enabled=True, **release):
        for f in folder.iterdir():
            f.unlink()
        exe = folder / "app.exe"
        exe.write_bytes(b"old")
        state.clear()
        state["file"] = file
        sha = "sha256:" + hashlib.sha256(GOOD).hexdigest() if digest is None else digest
        state["release"] = dict({"tag_name": tag, "assets": [
            {"name": bu.ASSET, "size": size or len(GOOD), "digest": sha, "browser_download_url": base + path}]}, **release)
        state["missing"] = release.get("missing")
        up = bu.Updater(current, exe, "someone/app")
        up.start(enabled)
        if up.thread:
            up.thread.join(20)
        return up, exe

    up, exe = run()
    check("a newer version is downloaded, the app is not touched yet", up.ready == "1.6.0" and exe.read_bytes() == b"old")
    check("installing swaps the files and keeps the old one", up.install() and exe.read_bytes() == GOOD
          and up.old.read_bytes() == b"old")
    bu.Updater("1.6.0", exe, "").start()
    check("the next start deletes the old one", sorted(f.name for f in folder.iterdir()) == ["app.exe"])
    check("the test version gets the full one", run("1.6.0 test")[0].ready == "1.6.0")
    for name, kw in (("same version", dict(current="1.6.0")), ("older release", dict(tag="v1.5.1")),
                     ("test release", dict(prerelease=True)), ("no release yet", dict(missing=True)),
                     ("unreadable version", dict(tag="nightly")), ("damaged download", dict(file=GOOD[:-1] + b"x")),
                     ("cut-off download", dict(file=GOOD[:1000])), ("too long download", dict(file=GOOD + b"more")),
                     ("no checksum", dict(digest="")), ("sent to another site", dict(path="/away")),
                     ("switched off", dict(enabled=False)), ("no such file in the release", dict(assets=[]))):
        up, exe = run(**kw)
        check("%s: nothing is installed (%s)" % (name, up.text or "-"), not up.ready and not up.install()
              and exe.read_bytes() == b"old" and len(list(folder.iterdir())) == 1)
    up, exe = run()
    up.new.write_bytes(b"MZ changed")
    check("a file changed after the download is refused", not up.install() and exe.read_bytes() == b"old")
    server.shutdown()
    server.server_close()
    up, exe = run()
    check("no internet: nothing happens (%s)" % up.text[:60], not up.ready)
    bu.SCHEME, bu.HOSTS = "https", real_hosts
    started = []
    popen, bu.subprocess.Popen = bu.subprocess.Popen, lambda args, env, **k: started.append(env)
    os.environ["PYSDL2_DLL_PATH"] = os.environ["_PYI_TEST"] = "folder of the old program"
    bu.Updater("1.6.1", exe, "").restart()
    bu.subprocess.Popen = popen
    del os.environ["PYSDL2_DLL_PATH"], os.environ["_PYI_TEST"]
    check("the restarted app gets nothing from the old program's folder", started and "old program" not in "".join(started[0].values()))
    check("only GitHub over https", bu.allowed("https://api.github.com/x") and bu.allowed("https://a.githubusercontent.com/")
          and not any(map(bu.allowed, ("http://github.com/x", "https://github.com.evil.com/", "https://evilgithubusercontent.com/",
                                       "https://example.com/", "file:///c:/x"))))
    for f in folder.iterdir():
        f.unlink()
    folder.rmdir()
    print("ALL UPDATE TESTS PASSED" if not failed else "FAILED: %s" % failed)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
