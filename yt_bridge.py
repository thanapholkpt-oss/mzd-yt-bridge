"""
MZD YouTube Bridge Server (Prototype)
-------------------------------------
ตัวกลางสำหรับรับคำสั่งจากแอป CASDK บนจอ Mazda MZD Connect
แล้วใช้ yt-dlp ค้นหาและดึง Direct MP4 Stream URL (H.264/AAC <= 480p/720p)
ส่งกลับให้จอ Mazda เล่นผ่าน GStreamer (gplay / gst-launch) หรือทดสอบบน Simulator

การใช้งาน:
  pip install yt-dlp
  python yt_bridge.py
"""

import http.server
import json
import os
import shutil
import socketserver
import subprocess
import time
import urllib.request
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("PORT", "8088"))
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HAS_YTDLP = shutil.which("yt-dlp") is not None


def find_deno():
    found = shutil.which("deno")
    if found:
        return found
    winget_root = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    if os.path.isdir(winget_root):
        for entry in os.listdir(winget_root):
            if entry.startswith("DenoLand.Deno"):
                cand = os.path.join(winget_root, entry, "deno.exe")
                if os.path.isfile(cand):
                    return cand
    return None


DENO_PATH = find_deno()


COOKIES_BROWSER = os.environ.get("YTDLP_COOKIES_BROWSER", "")
DEFAULT_COOKIES_TXT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cookies.txt")
COOKIES_FILE = os.environ.get("YTDLP_COOKIES_FILE", DEFAULT_COOKIES_TXT)


def ytdlp_base_args():
    args = ["yt-dlp", "-4"]
    if DENO_PATH:
        args += ["--js-runtimes", f"deno:{DENO_PATH}", "--remote-components", "ejs:github"]
    if COOKIES_FILE and os.path.isfile(COOKIES_FILE):
        args += ["--cookies", COOKIES_FILE]
    elif COOKIES_BROWSER:
        args += ["--cookies-from-browser", COOKIES_BROWSER]
    return args

# ข้อมูลจำลองสำหรับทดสอบเมื่อยังไม่ได้ติดตั้ง yt-dlp
DEMO_VIDEOS = [
    {
        "id": "dQw4w9WgXcQ",
        "title": "[DEMO] Big Buck Bunny (Sample MP4 - ทดสอบเล่นวิดีโอ)",
        "channel": "Demo Channel",
        "duration": "0:10",
        "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/mqdefault.jpg",
        "demo_stream": "https://www.w3schools.com/html/mov_bbb.mp4",
    },
    {
        "id": "demo_mazda_1",
        "title": "[DEMO] Mazda MZD Connect UI Test Video",
        "channel": "MZD Lab",
        "duration": "0:10",
        "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/mqdefault.jpg",
        "demo_stream": "https://www.w3schools.com/html/mov_bbb.mp4",
    },
]


def run_ytdlp_search(query: str, limit: int = 20):
    if not HAS_YTDLP:
        return [
            v for v in DEMO_VIDEOS if not query or query.lower() in v["title"].lower()
        ] or DEMO_VIDEOS

    cmd = [
        "yt-dlp",
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
        f"ytsearch{limit}:{query}",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    results = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
            dur = item.get("duration")
            if isinstance(dur, (int, float)):
                mins, secs = divmod(int(dur), 60)
                dur_str = f"{mins}:{secs:02d}"
            else:
                dur_str = "--:--"
            vid = item.get("id", "")
            results.append(
                {
                    "id": vid,
                    "title": item.get("title", "Untitled"),
                    "channel": item.get("channel") or item.get("uploader") or "",
                    "duration": dur_str,
                    "thumbnail": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg" if vid else "",
                }
            )
        except json.JSONDecodeError:
            continue
    return results


STREAM_CACHE = {}  # video_id -> {"ts": float, "url": str, "headers": dict}
CACHE_TTL = 600  # 10 นาที


def run_ytdlp_stream(video_id: str):
    if not HAS_YTDLP or video_id.startswith("demo_"):
        return {
            "id": video_id,
            "stream_url": "https://www.w3schools.com/html/mov_bbb.mp4",
            "http_headers": {"User-Agent": "Mozilla/5.0"},
            "format": "mp4 (demo)",
            "gstreamer_cmd": 'gplay "https://www.w3schools.com/html/mov_bbb.mp4"',
        }

    cached = STREAM_CACHE.get(video_id)
    if cached and (time.time() - cached["ts"]) < CACHE_TTL:
        return {
            "id": video_id,
            "stream_url": cached["url"],
            "http_headers": cached["headers"],
            "format": "mp4 <= 480p",
            "gstreamer_cmd": f'gplay "{cached["url"]}"',
        }

    # เลือก MP4 (H.264 + AAC, itag 18 = 360p progressive) พร้อมดึง http_headers ที่ตรงกับ client
    cmd = ytdlp_base_args() + [
        "-f",
        "18/best[ext=mp4][height<=480]/best[ext=mp4]/best",
        "-j",
        "--no-warnings",
        f"https://www.youtube.com/watch?v={video_id}",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    raw = proc.stdout.strip().splitlines()[0] if proc.stdout.strip() else ""
    if not raw:
        raise RuntimeError(proc.stderr.strip() or "ไม่พบลิงก์สตรีม MP4")
    meta = json.loads(raw)
    url = meta.get("url") or ""
    headers = meta.get("http_headers") or {"User-Agent": "Mozilla/5.0"}
    if not url:
        raise RuntimeError("ไม่พบ URL ของสตรีม MP4")

    STREAM_CACHE[video_id] = {"ts": time.time(), "url": url, "headers": headers}
    return {
        "id": video_id,
        "stream_url": url,
        "http_headers": headers,
        "format": "mp4 <= 480p",
        "gstreamer_cmd": f'gplay "{url}"',
    }


class BridgeHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def _send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        if parsed.path == "/":
            self.path = "/simulator.html"
            return super().do_GET()

        if parsed.path == "/api/status":
            return self._send_json(
                {
                    "ok": True,
                    "yt_dlp_installed": HAS_YTDLP,
                    "mode": "live" if HAS_YTDLP else "demo",
                }
            )

        if parsed.path == "/api/search":
            q = (qs.get("q") or ["เพลงฮิต 2026"])[0].strip()
            try:
                limit = int((qs.get("limit") or ["20"])[0])
                limit = max(1, min(limit, 30))
            except ValueError:
                limit = 20
            try:
                items = run_ytdlp_search(q, limit=limit)
                return self._send_json({"ok": True, "query": q, "items": items})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, status=500)

        if parsed.path == "/api/related":
            title = (qs.get("title") or [""])[0].strip()
            channel = (qs.get("channel") or [""])[0].strip()
            exclude_id = (qs.get("exclude") or [""])[0].strip()
            # สร้างคำค้นหาเพลงแนวเดียวกันจากชื่อช่องและคีย์เวิร์ดของคลิป
            short_title = " ".join(title.split()[:4])
            rel_query = f"{channel} {short_title} mix".strip() or "เพลงฮิต mix"
            try:
                items = run_ytdlp_search(rel_query, limit=12)
                items = [it for it in items if it.get("id") != exclude_id][:10]
                return self._send_json({"ok": True, "query": rel_query, "items": items})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, status=500)

        if parsed.path == "/api/stream":
            vid = (qs.get("id") or [""])[0].strip()
            if not vid:
                return self._send_json({"ok": False, "error": "Missing id"}, status=400)
            try:
                info = run_ytdlp_stream(vid)
                # ส่ง local proxy URL ให้ทั้ง Browser และ MZD GStreamer เล่นผ่าน HTTP ได้โดยไม่ติด 403/TLS
                proxy_url = f"/api/play?id={vid}"
                return self._send_json(
                    {
                        "ok": True,
                        **info,
                        "proxy_url": proxy_url,
                        "gstreamer_cmd": f'gplay "http://<BRIDGE_IP>:{PORT}{proxy_url}"',
                    }
                )
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, status=500)

        if parsed.path == "/api/play":
            vid = (qs.get("id") or [""])[0].strip()
            if not vid:
                self.send_error(400, "Missing id")
                return
            try:
                info = run_ytdlp_stream(vid)
                stream_url = info["stream_url"]
                req_headers = dict(info.get("http_headers") or {"User-Agent": "Mozilla/5.0"})
                range_hdr = self.headers.get("Range")
                if range_hdr:
                    req_headers["Range"] = range_hdr
                req = urllib.request.Request(stream_url, headers=req_headers)
                with urllib.request.urlopen(req, timeout=20) as resp:
                    self.send_response(resp.status)
                    for h in ("Content-Type", "Content-Length", "Content-Range"):
                        val = resp.headers.get(h)
                        if val:
                            self.send_header(h, val)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                            break
                return
            except Exception:
                STREAM_CACHE.pop(vid, None)

            # Fallback: ถ้า urllib โดน 403 ให้สตรีมตรงผ่าน yt-dlp -o -
            if HAS_YTDLP and not vid.startswith("demo_"):
                cmd = ytdlp_base_args() + [
                    "-f",
                    "18/best[ext=mp4][height<=480]/best[ext=mp4]/best",
                    "--no-warnings",
                    "-q",
                    "-o",
                    "-",
                    f"https://www.youtube.com/watch?v={vid}",
                ]
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                try:
                    first_chunk = proc.stdout.read(65536)
                    if not first_chunk:
                        err = proc.stderr.read().decode("utf-8", errors="replace").strip()
                        self.send_error(502, f"yt-dlp fallback failed: {err}")
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    self.wfile.write(first_chunk)
                    while True:
                        chunk = proc.stdout.read(65536)
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                            break
                finally:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                return
            self.send_error(502, "Stream unavailable")
            return

        return super().do_GET()


if __name__ == "__main__":
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    mode_text = "LIVE (yt-dlp)" if HAS_YTDLP else "DEMO (ยังไม่ได้ติดตั้ง yt-dlp)"
    with socketserver.ThreadingTCPServer(("0.0.0.0", PORT), BridgeHandler) as httpd:
        print(f"MZD YouTube Bridge [{mode_text}]", flush=True)
        print(f"Simulator: http://localhost:{PORT}", flush=True)
        httpd.serve_forever()
