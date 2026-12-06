#!/usr/bin/env python3
"""save-your-music: local page that turns YouTube or Spotify links into MP3.

Usage: python3 server.py   (then open http://localhost:8765)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(ROOT, "scripts", "yt_mp3.sh")
SPOTIFY_SCRIPT = os.path.join(ROOT, "scripts", "spotify_mp3.py")
INDEX = os.path.join(ROOT, "static", "index.html")
PORT = int(os.environ.get("PORT", "8765"))
SPOTIFY_HOSTS = {"open.spotify.com", "spotify.link"}
ALLOWED_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be",
} | SPOTIFY_HOSTS
TIMEOUT = 30 * 60  # long mixes take several minutes to convert

# The server may start without the terminal's PATH; yt-dlp and ffmpeg live in Homebrew.
ENV = dict(os.environ, PATH="/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", ""))


def valid_link(url, hosts=ALLOWED_HOSTS):
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and (parsed.hostname or "").lower() in hosts


def last_error(result, fallback):
    lines = [l for l in (result.stderr + result.stdout).replace("\r", "\n").splitlines()
             if l.strip() and not l.startswith("[download]")]
    return lines[-1] if lines else fallback


class Handler(BaseHTTPRequestHandler):
    def local_request(self):
        # Only this machine is served, even if another page tries to call this server.
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("localhost", "127.0.0.1")

    def send_json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.local_request() or self.path.split("?")[0] != "/":
            self.send_error(404)
            return
        with open(INDEX, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_url(self):
        """The "url" field of the JSON body, or None after answering with an error."""
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            self.send_json(415, {"error": "Expected JSON."})
            return None
        try:
            length = int(self.headers.get("Content-Length") or 0)
            return str(json.loads(self.rfile.read(length)).get("url", "")).strip()
        except (ValueError, AttributeError):
            self.send_json(400, {"error": "Invalid request."})
            return None

    def do_POST(self):
        if not self.local_request() or self.path not in ("/api/download", "/api/spotify-tracks"):
            self.send_error(404)
            return
        url = self.read_url()
        if url is None:
            return
        if self.path == "/api/spotify-tracks":
            self.spotify_tracks(url)
        else:
            self.download(url)

    def spotify_tracks(self, url):
        """Lists the tracks of a Spotify track, album or playlist link; the page
        then downloads them one by one through /api/download."""
        if not valid_link(url, SPOTIFY_HOSTS):
            self.send_json(400, {"error": "Not a Spotify link."})
            return
        try:
            result = subprocess.run([sys.executable, SPOTIFY_SCRIPT, "--json", url], capture_output=True,
                                    text=True, env=ENV, timeout=120)
        except subprocess.TimeoutExpired:
            self.send_json(504, {"error": "Spotify took too long to answer."})
            return
        try:
            data = json.loads(result.stdout) if result.returncode == 0 else None
        except ValueError:
            data = None
        if not data or not data.get("tracks"):
            self.send_json(502, {"error": last_error(result, "Could not read the Spotify link.")
                                 if result.returncode != 0 else "The Spotify link has no tracks."})
            return
        self.send_json(200, data)

    def download(self, url):
        if not valid_link(url):
            self.send_json(400, {"error": "Not a YouTube or Spotify link."})
            return

        tmp = tempfile.mkdtemp(prefix="save-your-music-")
        try:
            try:
                result = subprocess.run([SCRIPT, url, tmp], capture_output=True, text=True,
                                        env=ENV, timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                self.send_json(504, {"error": "The download took too long and was cancelled."})
                return
            files = [f for f in os.listdir(tmp) if f.endswith(".mp3")]
            if result.returncode != 0 or not files:
                message = last_error(result, "Could not download.")
                # The script suggests command-line options that don't exist on the page.
                if " Use --list" in message:
                    message = message.split(" Use --list")[0] + " Only single tracks can be downloaded here."
                self.send_json(502, {"error": message})
                return
            path = os.path.join(tmp, files[0])
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(os.path.getsize(path)))
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % files[0])
            self.end_headers()
            with open(path, "rb") as f:
                shutil.copyfileobj(f, self.wfile)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the tab was closed mid-download
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def log_message(self, fmt, *args):
        print("%s  %s" % (self.log_date_time_string(), fmt % args), flush=True)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print("save-your-music at http://localhost:%d  (Ctrl+C to stop)" % PORT, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
