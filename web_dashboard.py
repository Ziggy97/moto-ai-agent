"""
Panel Web Local + Túnel Público HTTPS temporal (Cloudflare Quick Tunnel).
- Protegido con token secreto único por sesión (?key=...) + cookie HttpOnly.
- Optimizado para datos móviles 4G/5G: comprime cada frame a 640px (~25 KB, 150x más rápido)
  y encadena frames en cuanto cargan.
- Modo Turbo 30 FPS opcional: si configuras LIVE_VIDEO_SOURCE_URL (ej. http://127.0.0.1:8081/video
  desde una app ligera de cámara MJPEG), hace proxy directo del video fluido por el mismo túnel HTTPS.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import secrets
import shutil
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs

import httpx

try:
    from PIL import Image

    HAS_PIL = True
except ImportError:
    HAS_PIL = False

if TYPE_CHECKING:
    from agent import MotoSentinelAgent

log = logging.getLogger("MotoSentinel.Web")

TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")

DASHBOARD_HTML = """<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>MotoSentinel 24/7 — Cámara en Vivo</title>
<style>
  :root { color-scheme: dark; --bg:#0d1117; --card:#161b22; --border:#30363d; --accent:#2f81f7; --ok:#2ea043; --danger:#f85149; }
  body { margin:0; font-family:system-ui,-apple-system,sans-serif; background:var(--bg); color:#e6edf3; padding:14px; max-width:860px; margin-inline:auto; }
  h1 { font-size:1.25rem; margin:0 0 12px; display:flex; align-items:center; justify-content:space-between; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:8px; margin-bottom:12px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:12px; }
  .label { font-size:.75rem; color:#8b949e; text-transform:uppercase; letter-spacing:.04em; }
  .val { font-size:1.15rem; font-weight:700; margin-top:4px; }
  .cam { width:100%; border-radius:10px; border:1px solid var(--border); background:#000; min-height:220px; object-fit:contain; display:block; }
  .actions { display:flex; flex-wrap:wrap; gap:8px; margin-top:12px; }
  button { background:#21262d; color:#e6edf3; border:1px solid var(--border); border-radius:8px; padding:9px 13px; cursor:pointer; font-weight:600; font-size:.88rem; }
  button:hover { border-color:var(--accent); }
  button.on { background:var(--ok); border-color:var(--ok); color:#fff; }
  button.danger { background:var(--danger); border-color:var(--danger); color:#fff; }
  .small { font-size:.82rem; color:#8b949e; margin-top:8px; }
</style>
</head>
<body>
  <h1>🤖 MotoSentinel En Vivo <span id="modeBadge" class="label"></span></h1>

  <div class="grid">
    <div class="card"><div class="label">Batería</div><div id="batt" class="val">--</div></div>
    <div class="card"><div class="label">Temperatura</div><div id="temp" class="val">--</div></div>
    <div class="card"><div class="label">Modo Fuera</div><div id="away" class="val">--</div></div>
    <div class="card"><div class="label">Último Evento</div><div id="evt" class="val" style="font-size:.9rem">Sin alertas</div></div>
  </div>

  <div class="card">
    <img id="cam" class="cam" alt="Cámara Moto G9 Play" />
    <div class="actions">
      <button onclick="refreshCam(true)">📸 Tomar foto</button>
      <button id="btnAuto" class="on" onclick="toggleAuto()">🔄 Auto-vivo: ON</button>
      <button id="btnSent" onclick="act('sentinel')">👁️ Centinela</button>
      <button id="btnDet" onclick="act('deterrent')">🚨 Disuasivo</button>
      <button id="btnAc" onclick="act('acoustic')">🎙️ Voces 30s</button>
      <button onclick="act('torch_on')">🔦 Flash ON</button>
      <button onclick="act('torch_off')">🔦 Flash OFF</button>
      <button class="danger" onclick="act('alarm_now')">📢 Probar Sirena</button>
    </div>
    <div id="msg" class="small">Modo rápido (~25 KB/frame) cifrado por HTTPS.</div>
  </div>

<script>
const keyParam = new URLSearchParams(location.search).get('key') || '';
const qs = keyParam ? ('key=' + encodeURIComponent(keyParam)) : '';
const camEl = document.getElementById('cam');
let autoLive = true;
let turboStream = false;
let pendingTimer = null;

function nextFrame() {
  if (!autoLive || turboStream) return;
  const extra = qs ? '&' + qs : '';
  camEl.src = '/snapshot.jpg?fresh=1&fast=1&t=' + Date.now() + extra;
}

camEl.onload = () => {
  if (autoLive && !turboStream) {
    clearTimeout(pendingTimer);
    pendingTimer = setTimeout(nextFrame, 350);
  }
};
camEl.onerror = () => {
  if (autoLive && !turboStream) {
    clearTimeout(pendingTimer);
    pendingTimer = setTimeout(nextFrame, 1500);
  }
};

function refreshCam(fresh=true) {
  if (turboStream) {
    camEl.src = '/stream.mjpg' + (qs ? '?' + qs : '');
    return;
  }
  const extra = qs ? '&' + qs : '';
  camEl.src = '/snapshot.jpg?fresh=' + (fresh ? '1' : '0') + '&fast=1&t=' + Date.now() + extra;
}

function toggleAuto() {
  const btn = document.getElementById('btnAuto');
  autoLive = !autoLive;
  if (!autoLive) {
    clearTimeout(pendingTimer);
    btn.textContent = '🔄 Auto-vivo: OFF';
    btn.className = '';
  } else {
    btn.textContent = '🔄 Auto-vivo: ON';
    btn.className = 'on';
    nextFrame();
  }
}

async function loadStatus() {
  try {
    const r = await fetch('/api/status' + (qs ? '?' + qs : ''));
    if (!r.ok) return;
    const d = await r.json();
    const b = d.battery || {};
    document.getElementById('batt').textContent = (b.percentage ?? '--') + '% ' + (b.status === 'CHARGING' ? '⚡' : '');
    document.getElementById('temp').textContent = (b.temperature ?? '--') + ' °C';
    document.getElementById('away').textContent = d.away_mode ? 'ACTIVO 🔒' : 'Inactivo';
    document.getElementById('evt').textContent = d.last_event || 'Sin alertas';
    document.getElementById('btnSent').className = d.sentinel_camera ? 'on' : '';
    document.getElementById('btnDet').className = d.deterrent_enabled ? 'on' : '';
    document.getElementById('btnAc').className = d.acoustic_monitor ? 'on' : '';
    if (d.turbo_stream && !turboStream) {
      turboStream = true;
      document.getElementById('modeBadge').textContent = 'TURBO MJPEG';
      document.getElementById('msg').textContent = 'Stream MJPEG fluido en tiempo real activo.';
      camEl.src = '/stream.mjpg' + (qs ? '?' + qs : '');
    } else if (!turboStream && !camEl.src) {
      document.getElementById('modeBadge').textContent = 'RÁPIDO 4G';
      nextFrame();
    }
  } catch (e) { console.error(e); }
}

async function act(name) {
  document.getElementById('msg').textContent = 'Ejecutando ' + name + '...';
  const r = await fetch('/api/action/' + name + (qs ? '?' + qs : ''), { method: 'POST' });
  const d = await r.json();
  document.getElementById('msg').textContent = d.message || 'Listo';
  loadStatus();
}

loadStatus();
setInterval(loadStatus, 5000);
</script>
</body>
</html>
"""


def compress_jpeg_fast(image_path: Path, max_width: int = 640, quality: int = 55) -> bytes:
    """Reduce fotos de 4 MB a ~25 KB para transmisión rápida por datos móviles."""
    raw = image_path.read_bytes()
    if not HAS_PIL:
        return raw
    try:
        with Image.open(io.BytesIO(raw)) as img:
            rgb = img.convert("RGB")
            if rgb.width > max_width:
                ratio = max_width / float(rgb.width)
                rgb = rgb.resize((max_width, max(1, int(rgb.height * ratio))))
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=quality, optimize=True)
            return buf.getvalue()
    except Exception:  # noqa: BLE001
        return raw


class LocalWebDashboard:
    """Servidor HTTP asíncrono + Cloudflare Quick Tunnel + compresión rápida / proxy MJPEG."""

    def __init__(self, agent: "MotoSentinelAgent", host: str = "0.0.0.0", port: int = 8080) -> None:
        self.agent = agent
        self.host = host
        self.port = port
        self._server: asyncio.AbstractServer | None = None
        self._tunnel_proc: asyncio.subprocess.Process | None = None
        self.access_token: str = secrets.token_urlsafe(16)
        self.public_url: str | None = None
        self._cam_lock = asyncio.Lock()

    async def start(self, with_public_tunnel: bool = True) -> str | None:
        self.access_token = secrets.token_urlsafe(16)
        if not self._server:
            self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
            log.info("Panel web local activo en http://%s:%d", self.agent.hw.get_local_ip(), self.port)

        if with_public_tunnel:
            self.public_url = await self._start_cloudflared_tunnel()
        return self.public_url

    async def stop(self) -> None:
        await self._stop_tunnel()
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _start_cloudflared_tunnel(self) -> str | None:
        await self._stop_tunnel()
        if shutil.which("cloudflared") is None:
            log.warning("cloudflared no está instalado (ejecuta: pkg install -y cloudflared)")
            return None

        try:
            proc = await asyncio.create_subprocess_exec(
                "cloudflared",
                "tunnel",
                "--url",
                f"http://127.0.0.1:{self.port}",
                "--no-autoupdate",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            self._tunnel_proc = proc
            assert proc.stdout is not None

            deadline = asyncio.get_running_loop().time() + 18.0
            while asyncio.get_running_loop().time() < deadline:
                remaining = max(0.5, deadline - asyncio.get_running_loop().time())
                try:
                    line_bytes = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
                except asyncio.TimeoutError:
                    break
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="ignore")
                match = TRYCLOUDFLARE_RE.search(line)
                if match:
                    url = f"{match.group(0)}/?key={self.access_token}"
                    log.info("Túnel HTTPS público activo: %s", match.group(0))
                    asyncio.create_task(self._drain_tunnel_output(proc))
                    return url
        except Exception as exc:  # noqa: BLE001
            log.warning("Error iniciando cloudflared: %s", exc)
        return None

    @staticmethod
    async def _drain_tunnel_output(proc: asyncio.subprocess.Process) -> None:
        try:
            if proc.stdout:
                while await proc.stdout.readline():
                    pass
        except Exception:  # noqa: BLE001
            pass

    async def _stop_tunnel(self) -> None:
        self.public_url = None
        if self._tunnel_proc:
            try:
                self._tunnel_proc.terminate()
                await asyncio.wait_for(self._tunnel_proc.wait(), timeout=3.0)
            except Exception:  # noqa: BLE001
                try:
                    self._tunnel_proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            self._tunnel_proc = None

    @staticmethod
    async def _send_response(
        writer: asyncio.StreamWriter,
        status: str,
        content_type: str,
        body: bytes,
        extra_headers: str = "",
    ) -> None:
        headers = (
            f"HTTP/1.1 {status}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\n"
            f"{extra_headers}"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(headers + body)
        await writer.drain()

    def _is_authorized(self, query: str, cookie_header: str) -> bool:
        params = parse_qs(query)
        key_q = (params.get("key") or [""])[0]
        if key_q and secrets.compare_digest(key_q, self.access_token):
            return True
        for chunk in cookie_header.split(";"):
            k, _, v = chunk.strip().partition("=")
            if k == "ms_key" and secrets.compare_digest(v, self.access_token):
                return True
        return False

    async def _proxy_mjpeg_stream(self, writer: asyncio.StreamWriter, source_url: str) -> None:
        """Hace proxy en tiempo real de un stream MJPEG local (ej. IP Webcam / IP_Cam en puerto 8081)."""
        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream("GET", source_url) as resp:
                ctype = resp.headers.get("content-type", "multipart/x-mixed-replace; boundary=frame")
                header = (
                    "HTTP/1.1 200 OK\r\n"
                    f"Content-Type: {ctype}\r\n"
                    "Cache-Control: no-store\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                writer.write(header)
                await writer.drain()
                async for chunk in resp.aiter_bytes(chunk_size=16384):
                    if writer.is_closing():
                        break
                    writer.write(chunk)
                    await writer.drain()

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not raw:
                return
            parts = raw.decode("utf-8", errors="ignore").strip().split()
            if len(parts) < 2:
                return
            method, full_path = parts[0], parts[1]

            cookie_header = ""
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=3.0)
                if not line or line in (b"\r\n", b"\n"):
                    break
                decoded = line.decode("utf-8", errors="ignore")
                if decoded.lower().startswith("cookie:"):
                    cookie_header = decoded.split(":", 1)[1].strip()

            path, _, query = full_path.partition("?")

            if not self._is_authorized(query, cookie_header):
                await self._send_response(
                    writer,
                    "403 Forbidden",
                    "text/plain; charset=utf-8",
                    b"Acceso denegado. Abre el enlace privado desde tu Telegram (/vivo).",
                )
                return

            set_cookie = f"Set-Cookie: ms_key={self.access_token}; Path=/; HttpOnly; SameSite=Lax\r\n"

            if method == "GET" and path == "/":
                await self._send_response(
                    writer,
                    "200 OK",
                    "text/html; charset=utf-8",
                    DASHBOARD_HTML.encode("utf-8"),
                    extra_headers=set_cookie,
                )
                return

            if method == "GET" and path == "/api/status":
                status = await self.agent.get_public_status()
                status["turbo_stream"] = bool(self.agent.live_video_source_url)
                body = json.dumps(status, ensure_ascii=False).encode("utf-8")
                await self._send_response(writer, "200 OK", "application/json; charset=utf-8", body)
                return

            if method == "GET" and path == "/stream.mjpg" and self.agent.live_video_source_url:
                await self._proxy_mjpeg_stream(writer, self.agent.live_video_source_url)
                return

            if method == "GET" and path == "/snapshot.jpg":
                fresh = "fresh=1" in query
                fast = "fast=1" in query
                photo: Path | None = self.agent.latest_photo
                if fresh or not photo or not photo.exists():
                    async with self._cam_lock:
                        photo = await asyncio.to_thread(
                            self.agent.hw.take_photo, "web_snapshot.jpg", None, False
                        )
                        if photo:
                            self.agent.latest_photo = photo
                if photo and photo.exists():
                    img_bytes = (
                        await asyncio.to_thread(compress_jpeg_fast, photo)
                        if fast
                        else photo.read_bytes()
                    )
                    await self._send_response(writer, "200 OK", "image/jpeg", img_bytes)
                else:
                    await self._send_response(writer, "404 Not Found", "text/plain", b"No snapshot")
                return

            if method == "POST" and path.startswith("/api/action/"):
                action = path[len("/api/action/") :]
                msg = await self.agent.handle_web_action(action)
                body = json.dumps({"ok": True, "message": msg}, ensure_ascii=False).encode("utf-8")
                await self._send_response(writer, "200 OK", "application/json; charset=utf-8", body)
                return

            await self._send_response(writer, "404 Not Found", "text/plain", b"Not Found")
        except Exception as exc:  # noqa: BLE001
            log.debug("Web client error: %s", exc)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
