"""Local Color Match Dashboard server (Tahap 1 & Tahap 2 Multi-Node + Skin Mask).

Wraps Lumonopolis/lut-match (MIT) and engine.node_decomposer on Python stdlib.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import mimetypes
import re
import socket
import sys
import threading
import time
import urllib.parse
import webbrowser
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PIL import Image, UnidentifiedImageError

from engine.node_decomposer import NodeMatchConfig, run_multinode_match
from lut_match import (
    ColoristTrim,
    apply_lut,
    inspect_lut,
    load_image,
    save_cube,
    save_image,
    solve_lut,
)
from lut_match.color import SUPPORTED_IDTS

DASHBOARD_DIR = Path(__file__).resolve().parent
SAMPLES_DIR = PROJECT_ROOT / "vendor" / "lut-match" / "web" / "public" / "samples"
OUTPUT_DIR = PROJECT_ROOT / "stage1_output"
UPLOADS_DIR = OUTPUT_DIR / "uploads"
RUNS_DIR = OUTPUT_DIR / "dashboard_runs"
MULTINODE_DIR = PROJECT_ROOT / "stage2_output" / "dashboard_runs"
LUT_MATCH_EXE = PROJECT_ROOT / ".venv" / "Scripts" / "lut-match.exe"
VENV_PYTHON = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"

ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
MAX_UPLOAD_BYTES = 30 * 1024 * 1024  # 30 MB

UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
RUNS_DIR.mkdir(parents=True, exist_ok=True)
MULTINODE_DIR.mkdir(parents=True, exist_ok=True)

_IMAGE_CACHE: dict[str, object] = {}
_CACHE_LOCK = threading.Lock()


def _safe_filename(name: str) -> str:
    clean = Path(name).name
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", clean).strip("._")
    return clean or f"file_{int(time.time())}"


def _resolve_asset(kind: str, name: str) -> Path:
    safe_name = Path(name).name
    if safe_name != name or ".." in name or "/" in name or "\\" in name:
        raise ValueError(f"Invalid filename: {name!r}")
    base_map = {
        "sample": SAMPLES_DIR,
        "upload": UPLOADS_DIR,
        "run": RUNS_DIR,
        "multinode": MULTINODE_DIR,
    }
    base = base_map.get(kind)
    if base is None:
        raise ValueError(f"Unknown asset kind: {kind!r}")
    target = (base / safe_name).resolve()
    if not target.is_relative_to(base.resolve()) or not target.is_file():
        raise FileNotFoundError(f"Asset not found: {kind}/{safe_name}")
    return target


def _load_image_cached(path: Path):
    key = f"{path}:{path.stat().st_mtime_ns}"
    with _CACHE_LOCK:
        cached = _IMAGE_CACHE.get(key)
        if cached is not None:
            return cached
    img = load_image(path)
    with _CACHE_LOCK:
        if len(_IMAGE_CACHE) > 24:
            _IMAGE_CACHE.clear()
        _IMAGE_CACHE[key] = img
    return img


def _infer_idt(filename: str) -> str:
    lower = filename.lower()
    if "slog3" in lower:
        return "slog3"
    if "clog3" in lower:
        return "clog3"
    if "clog2" in lower:
        return "clog2"
    if "logc4" in lower:
        return "logc4"
    if "logc3" in lower:
        return "logc3"
    if "vlog" in lower:
        return "vlog"
    if "apple" in lower and "log" in lower:
        return "apple-log"
    if "redlog" in lower:
        return "redlog3g10"
    if "davinci" in lower or "dwg" in lower:
        return "davinci-intermediate"
    return "srgb"


def _list_catalog() -> dict:
    sources = []
    refs = []
    if SAMPLES_DIR.is_dir():
        for p in sorted(SAMPLES_DIR.iterdir()):
            if not p.is_file() or p.suffix.lower() not in ALLOWED_IMAGE_EXTS:
                continue
            item = {
                "kind": "sample",
                "name": p.name,
                "label": p.stem.replace("src-", "").replace("ref-", "").replace("-", " ").title(),
                "suggested_idt": _infer_idt(p.name),
                "url": f"/api/image?kind=sample&name={urllib.parse.quote(p.name)}",
            }
            if p.name.startswith("src-"):
                sources.append(item)
            elif p.name.startswith("ref-"):
                refs.append(item)
            else:
                sources.append(item)

    uploads = []
    if UPLOADS_DIR.is_dir():
        for p in sorted(UPLOADS_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if not p.is_file() or p.suffix.lower() not in ALLOWED_IMAGE_EXTS:
                continue
            uploads.append(
                {
                    "kind": "upload",
                    "name": p.name,
                    "label": p.stem,
                    "suggested_idt": _infer_idt(p.name),
                    "url": f"/api/image?kind=upload&name={urllib.parse.quote(p.name)}",
                }
            )

    return {
        "sources": sources,
        "references": refs,
        "uploads": uploads,
        "idts": list(SUPPORTED_IDTS),
        "project_root": str(PROJECT_ROOT),
        "runs_dir": str(RUNS_DIR),
        "multinode_dir": str(MULTINODE_DIR),
    }


def _build_cli_command(src_path: Path, ref_path: Path, cube_path: Path, params: dict) -> str:
    exe = f'& "{LUT_MATCH_EXE}"' if LUT_MATCH_EXE.exists() else "lut-match"
    parts = [
        f"{exe} fit",
        f'--src "{src_path}"',
        f'--ref "{ref_path}"',
        f"--idt {params['idt']}",
        f"--size {params['size']}",
        f"--strength {params['strength']:.2f}",
        f"--skin-protect {params['skin_protect']:.2f}",
        f"--smoothness {params['smoothness']:.2f}",
        f"--mode {params['mode']}",
    ]
    if abs(params["exposure"]) > 1e-4:
        parts.append(f"--exposure {params['exposure']:.2f}")
    if abs(params["contrast"]) > 1e-4:
        parts.append(f"--contrast {params['contrast']:.2f}")
    if abs(params["temp"]) > 1e-4:
        parts.append(f"--temp {params['temp']:.2f}")
    if abs(params["tint"]) > 1e-4:
        parts.append(f"--tint {params['tint']:.2f}")
    if abs(params["saturation"] - 1.0) > 1e-4:
        parts.append(f"--saturation {params['saturation']:.2f}")
    parts.append(f'--title "{params["title"]}"')
    parts.append(f'-o "{cube_path}"')
    return " ".join(parts)


def _build_multinode_cli(src_path: Path, ref_path: Path, out_dir: Path, cfg: NodeMatchConfig) -> str:
    py = f'& "{VENV_PYTHON}"' if VENV_PYTHON.exists() else "python"
    return " ".join(
        [
            f"{py} -m engine.node_decomposer",
            f'--src "{src_path}"',
            f'--ref "{ref_path}"',
            f'--out-dir "{out_dir}"',
            f"--idt {cfg.idt}",
            f"--mode {cfg.mode}",
            f"--size {cfg.size}",
            f"--strength {cfg.strength:.2f}",
            f"--tone-strength {cfg.tone_strength:.2f}",
            f"--color-strength {cfg.color_strength:.2f}",
            f"--skin-strength {cfg.skin_strength:.2f}",
            f"--skin-protect-global {cfg.skin_protect_global:.2f}",
            f'--title-prefix "{cfg.title_prefix}"',
        ]
    )


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "ResolveColorMatchDashboard/0.2"

    def log_message(self, format: str, *args) -> None:
        return

    def _send_json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, path: Path, as_attachment: bool = False) -> None:
        data = path.read_bytes()
        ctype, _ = mimetypes.guess_type(path.name)
        if path.suffix.lower() == ".cube":
            ctype = "text/plain; charset=utf-8"
        elif path.suffix.lower() == ".zip":
            ctype = "application/zip"
        elif not ctype:
            ctype = "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if as_attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_UPLOAD_BYTES * 2:
            raise ValueError("Invalid or oversized request body")
        body = self.rfile.read(length)
        return json.loads(body.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path in ("/", "/index.html"):
                self._send_file(DASHBOARD_DIR / "index.html")
                return

            if path == "/api/samples":
                self._send_json(_list_catalog())
                return

            if path == "/api/image":
                kind = qs.get("kind", [""])[0]
                name = qs.get("name", [""])[0]
                asset = _resolve_asset(kind, name)
                self._send_file(asset)
                return

            if path.startswith("/api/download/"):
                name = urllib.parse.unquote(path[len("/api/download/") :])
                kind = qs.get("kind", ["run"])[0]
                asset = _resolve_asset(kind, name)
                self._send_file(asset, as_attachment=True)
                return

            self._send_json({"error": f"Not found: {path}"}, status=404)
        except FileNotFoundError as exc:
            self._send_json({"error": str(exc)}, status=404)
        except Exception as exc:
            self._send_json({"error": str(exc)}, status=400)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            if path == "/api/upload":
                body = self._read_json_body()
                role = body.get("role", "src")
                if role not in ("src", "ref"):
                    raise ValueError("role must be 'src' or 'ref'")
                filename = _safe_filename(str(body.get("filename", "image.png")))
                data_url = str(body.get("dataUrl", ""))
                if "," not in data_url:
                    raise ValueError("Invalid dataUrl format")
                _, b64_part = data_url.split(",", 1)
                raw = base64.b64decode(b64_part)
                if len(raw) > MAX_UPLOAD_BYTES:
                    raise ValueError("File exceeds 30 MB limit")

                try:
                    with Image.open(io.BytesIO(raw)) as im:
                        rgb = im.convert("RGB")
                        w, h = rgb.size
                        stem = Path(filename).stem
                        out_name = f"{role}_{stem}_{int(time.time())}.png"
                        out_path = UPLOADS_DIR / out_name
                        rgb.save(out_path, format="PNG")
                except UnidentifiedImageError as exc:
                    raise ValueError(f"Unsupported image file: {exc}") from exc

                self._send_json(
                    {
                        "kind": "upload",
                        "name": out_name,
                        "label": stem,
                        "width": w,
                        "height": h,
                        "suggested_idt": _infer_idt(filename),
                        "url": f"/api/image?kind=upload&name={urllib.parse.quote(out_name)}",
                    }
                )
                return

            if path == "/api/match":
                body = self._read_json_body()
                src_spec = body.get("src") or {}
                ref_spec = body.get("ref") or {}
                src_path = _resolve_asset(str(src_spec.get("kind", "")), str(src_spec.get("name", "")))
                ref_path = _resolve_asset(str(ref_spec.get("kind", "")), str(ref_spec.get("name", "")))

                idt = str(body.get("idt", "srgb"))
                if idt not in SUPPORTED_IDTS:
                    raise ValueError(f"Unsupported IDT: {idt}")
                mode = str(body.get("mode", "balanced"))
                if mode not in ("balanced", "creative"):
                    raise ValueError(f"Unsupported mode: {mode}")
                size = int(body.get("size", 33))
                if size not in (17, 33, 65):
                    raise ValueError("size must be 17, 33, or 65")

                strength = max(0.0, min(1.0, float(body.get("strength", 0.85))))
                skin_protect = max(0.0, min(1.0, float(body.get("skin_protect", 0.60))))
                smoothness = max(0.0, min(1.0, float(body.get("smoothness", 0.35))))
                exposure = max(-1.0, min(1.0, float(body.get("exposure", 0.0))))
                contrast = max(-0.5, min(0.5, float(body.get("contrast", 0.0))))
                temp = max(-1.0, min(1.0, float(body.get("temp", 0.0))))
                tint = max(-1.0, min(1.0, float(body.get("tint", 0.0))))
                saturation = max(0.0, min(2.0, float(body.get("saturation", 1.0))))

                raw_title = str(body.get("title") or "").strip()
                default_title = f"{src_path.stem}_to_{ref_path.stem}"
                title = re.sub(r"[^A-Za-z0-9._ -]+", "_", raw_title or default_title).strip()[:64] or "lut-match"

                t0 = time.perf_counter()
                src_img = _load_image_cached(src_path)
                ref_img = _load_image_cached(ref_path)

                trim = ColoristTrim(
                    exposure=exposure,
                    contrast=contrast,
                    temp=temp,
                    tint=tint,
                    saturation=saturation,
                )
                lut = solve_lut(
                    src_rgb=src_img,
                    ref_rgbs=[ref_img],
                    size=size,
                    strength=strength,
                    skin_protect=skin_protect,
                    smoothness=smoothness,
                    idt=idt,
                    mode=mode,
                    trim=trim,
                )

                slug = _safe_filename(f"{title}_{idt}_{size}")
                cube_name = f"{slug}.cube"
                preview_name = f"{slug}_preview.jpg"
                cube_path = RUNS_DIR / cube_name
                preview_path = RUNS_DIR / preview_name

                save_cube(lut, cube_path, title=title)
                metrics = {"size": size, **inspect_lut(lut)}
                graded = apply_lut(src_img, lut)
                save_image(graded, preview_path)
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

                params = {
                    "idt": idt,
                    "mode": mode,
                    "size": size,
                    "strength": strength,
                    "skin_protect": skin_protect,
                    "smoothness": smoothness,
                    "exposure": exposure,
                    "contrast": contrast,
                    "temp": temp,
                    "tint": tint,
                    "saturation": saturation,
                    "title": title,
                }
                cli_command = _build_cli_command(src_path, ref_path, cube_path, params)
                ts = int(time.time() * 1000)

                self._send_json(
                    {
                        "ok": True,
                        "pipeline": "single_lut",
                        "cube_name": cube_name,
                        "cube_path": str(cube_path),
                        "download_url": f"/api/download/{urllib.parse.quote(cube_name)}?kind=run&t={ts}",
                        "preview_url": f"/api/image?kind=run&name={urllib.parse.quote(preview_name)}&t={ts}",
                        "source_url": f"/api/image?kind={src_spec['kind']}&name={urllib.parse.quote(src_path.name)}",
                        "ref_url": f"/api/image?kind={ref_spec['kind']}&name={urllib.parse.quote(ref_path.name)}",
                        "elapsed_ms": elapsed_ms,
                        "data_rows": size ** 3,
                        "metrics": metrics,
                        "params": params,
                        "cli_command": cli_command,
                    }
                )
                return

            if path == "/api/match-multinode":
                body = self._read_json_body()
                src_spec = body.get("src") or {}
                ref_spec = body.get("ref") or {}
                src_path = _resolve_asset(str(src_spec.get("kind", "")), str(src_spec.get("name", "")))
                ref_path = _resolve_asset(str(ref_spec.get("kind", "")), str(ref_spec.get("name", "")))

                raw_title = str(body.get("title") or "").strip()
                default_title = f"{src_path.stem}_to_{ref_path.stem}"
                prefix = _safe_filename(raw_title or default_title)[:48] or "ColorMatch"

                cfg = NodeMatchConfig(
                    idt=str(body.get("idt", "srgb")),
                    mode=str(body.get("mode", "balanced")),
                    size=int(body.get("size", 33)),
                    strength=max(0.0, min(1.0, float(body.get("strength", 0.85)))),
                    tone_strength=max(0.0, min(1.0, float(body.get("tone_strength", 0.85)))),
                    color_strength=max(0.0, min(1.0, float(body.get("color_strength", 0.85)))),
                    skin_strength=max(0.0, min(1.0, float(body.get("skin_strength", 0.80)))),
                    skin_protect_global=max(0.0, min(1.0, float(body.get("skin_protect", 0.85)))),
                    smoothness=max(0.0, min(1.0, float(body.get("smoothness", 0.35)))),
                    exposure=max(-1.0, min(1.0, float(body.get("exposure", 0.0)))),
                    contrast=max(-0.5, min(0.5, float(body.get("contrast", 0.0)))),
                    temp=max(-1.0, min(1.0, float(body.get("temp", 0.0)))),
                    tint=max(-1.0, min(1.0, float(body.get("tint", 0.0)))),
                    saturation=max(0.0, min(2.0, float(body.get("saturation", 1.0)))),
                    title_prefix=prefix,
                    save_previews=True,
                )

                manifest = run_multinode_match(src_path, ref_path, MULTINODE_DIR, cfg)

                # Package bundle ZIP (3 .cube LUTs + manifest.json)
                bundle_name = f"{prefix}_ResolveNodeBundle.zip"
                bundle_path = MULTINODE_DIR / bundle_name
                nodes = manifest["nodes"]
                with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for key in ("TONE_CONTRAST", "GLOBAL_COLOR", "SKIN_MATCH"):
                        lut_p = Path(nodes[key]["lut_path"])
                        zf.write(lut_p, arcname=lut_p.name)
                    m_p = Path(manifest["manifest_path"])
                    zf.write(m_p, arcname=m_p.name)

                ts = int(time.time() * 1000)
                preview_urls = {
                    k: f"/api/image?kind=multinode&name={urllib.parse.quote(fname)}&t={ts}"
                    for k, fname in manifest["previews"].items()
                }
                lut_downloads = {
                    key: f"/api/download/{urllib.parse.quote(nodes[key]['lut_name'])}?kind=multinode&t={ts}"
                    for key in ("TONE_CONTRAST", "GLOBAL_COLOR", "SKIN_MATCH")
                }

                self._send_json(
                    {
                        "ok": True,
                        "pipeline": "multinode",
                        "elapsed_ms": manifest["elapsed_ms"],
                        "bundle_name": bundle_name,
                        "bundle_download_url": f"/api/download/{urllib.parse.quote(bundle_name)}?kind=multinode&t={ts}",
                        "lut_downloads": lut_downloads,
                        "preview_urls": preview_urls,
                        "source_url": f"/api/image?kind={src_spec['kind']}&name={urllib.parse.quote(src_path.name)}",
                        "ref_url": f"/api/image?kind={ref_spec['kind']}&name={urllib.parse.quote(ref_path.name)}",
                        "nodes": nodes,
                        "cli_command": _build_multinode_cli(src_path, ref_path, MULTINODE_DIR, cfg),
                        "out_dir": str(MULTINODE_DIR),
                    }
                )
                return

            self._send_json({"error": f"Not found: {path}"}, status=404)
        except Exception as exc:
            self._send_json({"error": str(exc)}, status=400)


def _find_free_port(preferred: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if sock.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def main() -> None:
    parser = argparse.ArgumentParser(description="Resolve Color Match Local Dashboard")
    parser.add_argument("--port", type=int, default=8765, help="Local port (default 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    args = parser.parse_args()

    port = _find_free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    httpd = ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)
    print(f"Resolve Color Match Dashboard running at {url}", flush=True)
    print(f"Project root: {PROJECT_ROOT}", flush=True)
    print(f"Multi-Node output folder: {MULTINODE_DIR}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down dashboard...", flush=True)
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
