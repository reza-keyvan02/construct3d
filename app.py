#!/usr/bin/env python3
"""
Construct3D Studio — Local Web UI Server (zero external web dependencies).
Launch via run_ui.bat or: python app.py
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict

import build_3d_html

if getattr(sys, "frozen", False):
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    APP_DIR = Path(sys.executable).resolve().parent
else:
    BUNDLE_DIR = Path(__file__).resolve().parent
    APP_DIR = BUNDLE_DIR

SCRIPT_DIR = APP_DIR
UI_HTML_PATH = BUNDLE_DIR / "app_ui.html"
CONFIG_PATH = APP_DIR / "config.json"
BUNDLED_CONFIG_PATH = BUNDLE_DIR / "config.json"
EXAMPLE_CONFIG_PATH = BUNDLE_DIR / "config.example.json"
TEMPLATE_PATH = BUNDLE_DIR / "template.html"
ASSETS_DIR = APP_DIR / "assets"
BUNDLED_ASSETS_DIR = BUNDLE_DIR / "assets"
OUTPUT_DIR = APP_DIR / "output"


def ensure_default_files() -> None:
    """On first run, seed editable config.json and default logo next to the app/EXE."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists():
        if BUNDLED_CONFIG_PATH.exists() and BUNDLED_CONFIG_PATH != CONFIG_PATH:
            shutil.copy2(BUNDLED_CONFIG_PATH, CONFIG_PATH)
        elif EXAMPLE_CONFIG_PATH.exists():
            shutil.copy2(EXAMPLE_CONFIG_PATH, CONFIG_PATH)
    if BUNDLED_ASSETS_DIR.exists() and BUNDLED_ASSETS_DIR != ASSETS_DIR:
        ASSETS_DIR.mkdir(parents=True, exist_ok=True)
        for item in BUNDLED_ASSETS_DIR.iterdir():
            dest = ASSETS_DIR / item.name
            if item.is_file() and not dest.exists():
                shutil.copy2(item, dest)

ALLOWED_EXTS = {".dwg", ".dxf", ".glb", ".gltf", ".obj", ".stl", ".ply", ".off", ".ifc"}

JOBS: Dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


def safe_filename(name: str) -> str:
    name = Path(name).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip()
    return name or "model"


def load_config() -> dict:
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    if EXAMPLE_CONFIG_PATH.exists():
        return json.loads(EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
    return {
        "title": "مدل سه‌بعدی سازه",
        "logo_path": "",
        "show_brand_card": True,
        "brand": {"name": "", "credential": "", "subtitle": "", "bullets": [], "phone_display": "", "phone_href": ""},
        "partner": {"enabled": False, "name": "", "subtitle": "", "phone_display": "", "phone_href": ""},
        "viewer": {"init_yaw": 34.0, "init_pitch": 22.0, "edge_angle_deg": 28.0, "z_up_to_y_up": True},
        "layer_overrides": {},
    }


def save_config(cfg: dict) -> dict:
    # Handle uploaded logo data URI if provided
    logo_data = cfg.pop("logo_data_uri", None)
    clear_logo = cfg.pop("clear_logo", False)

    if clear_logo:
        cfg["logo_path"] = ""
    elif isinstance(logo_data, str) and logo_data.startswith("data:image/"):
        m = re.match(r"^data:image/([a-zA-Z0-9+.-]+);base64,(.+)$", logo_data, re.DOTALL)
        if m:
            subtype = m.group(1).lower()
            ext = "png" if "png" in subtype else ("webp" if "webp" in subtype else "jpg")
            ASSETS_DIR.mkdir(parents=True, exist_ok=True)
            logo_file = ASSETS_DIR / f"custom_logo.{ext}"
            logo_file.write_bytes(base64.b64decode(m.group(2)))
            cfg["logo_path"] = f"assets/{logo_file.name}"

    # Normalize tel: links from phone_display
    for section in ("brand", "partner"):
        sec = cfg.get(section)
        if isinstance(sec, dict):
            phone = str(sec.get("phone_display", "")).strip()
            digits = re.sub(r"[^0-9+]", "", phone)
            sec["phone_href"] = f"tel:{digits}" if digits else ""

    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


def get_logo_data_uri(cfg: dict) -> str:
    rel = cfg.get("logo_path", "")
    if not rel:
        return ""
    p = Path(rel)
    if not p.is_absolute():
        p = SCRIPT_DIR / p
    if not p.exists():
        return ""
    ext = p.suffix.lower().lstrip(".")
    mime = "image/png" if ext == "png" else ("image/webp" if ext == "webp" else "image/jpeg")
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def list_outputs() -> list:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    items = []
    for p in sorted(OUTPUT_DIR.glob("*.html"), key=lambda x: x.stat().st_mtime, reverse=True):
        st = p.stat()
        items.append({
            "name": p.name,
            "size_mb": round(st.st_size / (1024 * 1024), 2),
            "mtime": int(st.st_mtime),
        })
    return items


def run_conversion_job(job_id: str, temp_input: Path, orig_name: str, opts: dict) -> None:
    def progress_cb(pct: int, msg: str) -> None:
        with JOBS_LOCK:
            if job_id in JOBS:
                JOBS[job_id]["pct"] = pct
                JOBS[job_id]["message"] = msg

    try:
        stem = Path(safe_filename(orig_name)).stem
        out_name = f"{stem}.html"
        out_path = OUTPUT_DIR / out_name
        cfg = load_config()

        # Apply live UI overrides without failing if not explicitly saved first
        if isinstance(opts.get("config"), dict):
            cfg = save_config(opts["config"])

        no_brand = bool(opts.get("no_brand", False))
        part_info = bool(opts.get("part_info", False))
        raw_colors = bool(opts.get("raw_colors", False))
        title = str(opts.get("title", "")).strip() or None
        edge_angle = opts.get("edge_angle")
        edge_angle_val = float(edge_angle) if edge_angle not in (None, "") else None

        res = build_3d_html.build_viewer(
            input_path=temp_input,
            output_path=out_path,
            config_path=CONFIG_PATH,
            template_path=TEMPLATE_PATH,
            title_override=title,
            edge_angle_override=edge_angle_val,
            raw_colors=raw_colors,
            no_brand=no_brand,
            collect_part_info=part_info,
            cfg_override=cfg,
            progress_cb=progress_cb,
        )
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "done"
            JOBS[job_id]["pct"] = 100
            JOBS[job_id]["message"] = "فایل سه‌بعدی با موفقیت ساخته شد!"
            JOBS[job_id]["result"] = res
    except Exception as exc:
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "error"
            JOBS[job_id]["error"] = str(exc)
            JOBS[job_id]["message"] = f"خطا: {exc}"
    finally:
        try:
            if temp_input.exists():
                temp_input.unlink()
            if temp_input.parent.exists():
                temp_input.parent.rmdir()
        except Exception:
            pass


class StudioHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        # Keep console output tidy
        pass

    def _send_json(self, data: dict, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, download: bool = False) -> None:
        if not path.exists() or not path.is_file():
            self._send_json({"error": "File not found"}, status=404)
            return
        data = path.read_bytes()
        ctype, _ = mimetypes.guess_type(str(path))
        ctype = ctype or "application/octet-stream"
        if path.suffix.lower() == ".html":
            ctype = "text/html; charset=utf-8"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if download:
            encoded = urllib.parse.quote(path.name)
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{encoded}")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            self._send_file(UI_HTML_PATH)
            return

        if path == "/api/config":
            cfg = load_config()
            self._send_json({
                "config": cfg,
                "logo_data_uri": get_logo_data_uri(cfg),
                "outputs": list_outputs(),
            })
            return

        if path == "/api/outputs":
            self._send_json({"outputs": list_outputs()})
            return

        if path.startswith("/api/job/"):
            job_id = path[len("/api/job/"):]
            with JOBS_LOCK:
                job = JOBS.get(job_id)
            if not job:
                self._send_json({"error": "Job not found"}, status=404)
                return
            self._send_json(job)
            return

        if path.startswith("/preview/"):
            fname = safe_filename(urllib.parse.unquote(path[len("/preview/"):]))
            self._send_file(OUTPUT_DIR / fname, download=False)
            return

        if path.startswith("/download/"):
            fname = safe_filename(urllib.parse.unquote(path[len("/download/"):]))
            self._send_file(OUTPUT_DIR / fname, download=True)
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        content_len = int(self.headers.get("Content-Length", "0"))

        if path == "/api/config":
            try:
                raw = self.rfile.read(content_len)
                payload = json.loads(raw.decode("utf-8"))
                saved = save_config(payload)
                self._send_json({"ok": True, "config": saved, "logo_data_uri": get_logo_data_uri(saved)})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            return

        if path == "/api/convert":
            try:
                orig_name = urllib.parse.unquote(self.headers.get("X-File-Name", "model.dwg"))
                ext = Path(orig_name).suffix.lower()
                if ext not in ALLOWED_EXTS:
                    self._send_json(
                        {"ok": False, "error": f"فرمت {ext} پشتیبانی نمی‌شود. فرمت‌های مجاز: {', '.join(sorted(ALLOWED_EXTS))}"},
                        status=400,
                    )
                    return

                opts_b64 = self.headers.get("X-Options-B64", "")
                opts = json.loads(base64.b64decode(opts_b64).decode("utf-8")) if opts_b64 else {}

                if content_len <= 0:
                    self._send_json({"ok": False, "error": "فایل خالی است."}, status=400)
                    return

                # Stream upload directly to disk in chunks so large DWG/GLB files use minimal RAM
                tmp_dir = Path(tempfile.mkdtemp(prefix="c3d_upload_"))
                temp_file = tmp_dir / safe_filename(orig_name)
                remaining = content_len
                with open(temp_file, "wb") as out_f:
                    while remaining > 0:
                        chunk = self.rfile.read(min(1024 * 1024, remaining))
                        if not chunk:
                            break
                        out_f.write(chunk)
                        remaining -= len(chunk)

                job_id = uuid.uuid4().hex[:12]
                with JOBS_LOCK:
                    JOBS[job_id] = {
                        "id": job_id,
                        "status": "running",
                        "pct": 5,
                        "message": "فایل دریافت شد، شروع پردازش...",
                        "result": None,
                        "error": None,
                    }

                t = threading.Thread(target=run_conversion_job, args=(job_id, temp_file, orig_name, opts), daemon=True)
                t.start()
                self._send_json({"ok": True, "job_id": job_id})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=500)
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path.startswith("/api/output/"):
            fname = safe_filename(urllib.parse.unquote(path[len("/api/output/"):]))
            target = OUTPUT_DIR / fname
            if target.exists() and target.suffix.lower() == ".html":
                target.unlink()
                self._send_json({"ok": True, "outputs": list_outputs()})
                return
            self._send_json({"ok": False, "error": "File not found"}, status=404)
            return
        self._send_json({"error": "Not found"}, status=404)


def find_free_port(preferred: int = 8088) -> int:
    for port in (preferred, *range(preferred + 1, preferred + 30)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Construct3D Studio Web UI")
    parser.add_argument("--port", type=int, default=8088, help="Local port (default: 8088)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    args = parser.parse_args()

    ensure_default_files()
    port = find_free_port(args.port)
    server = ThreadingHTTPServer(("127.0.0.1", port), StudioHandler)
    url = f"http://127.0.0.1:{port}"
    print("=" * 56)
    print(f"  Construct3D Studio is running at: {url}")
    print(f"  Output folder: {OUTPUT_DIR}")
    print("  Close this window (or press Ctrl+C) to stop.")
    print("=" * 56)

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Construct3D Studio...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
