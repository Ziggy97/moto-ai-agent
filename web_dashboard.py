"""
Panel Web Local + Túnel Público HTTPS temporal (Cloudflare Quick Tunnel).
- Protegido con token secreto único por sesión (?key=...) + cookie HttpOnly.
- Al activar /vivo desde Telegram, genera un link HTTPS accesible con datos móviles
  desde cualquier lugar del mundo, y al apagar /vivo destruye el túnel.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import shutil
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs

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
  <h1>🤖 MotoSentinel En Vivo</h1>

  <div class="grid">
    <div class="card"><div class="label">Batería</div><div id="batt" class="val">--</div></div>
    <div class="card"><div class="label">Temperatura</div><div id="temp" class="val">--</div></div>
    <div class="card"><div class="label">Modo Fuera</div><div id="away" class="val">--</div></div>
    <div class="card"><div class="label">Último Evento</div><div id="evt" class="val" style="font-size:.9rem">Sin alertas</div></div>
  </div>

  <div class="card">
    <img id="cam" class="cam" src="/snapshot.jpg?fresh=1" alt="Cámara Moto G9 Play" />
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
    <div id="msg" class="small">Conexión segura cifrada (auto-refresco cada 3.5s).</div>
  </div>

<script>
const keyParam = new URLSearchParams(location.search).get('key') || '';
const qs = keyParam ? ('key=' + encodeURIComponent(keyParam)) : '';
let autoTimer = null;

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
  } catch (e) { console.error(e); }
}

function refreshCam(fresh=true) {
  const extra = qs ? '&' + qs : '';
  document.getElementById('cam').src = '/snapshot.jpg?fresh=' + (fresh ? '1' : '0') + '&t=' + Date.now() + extra;
}

function toggleAuto() {
  const btn = document.getElementById('btnAuto');
  if (autoTimer) {
    clearInterval(autoTimer); autoTimer = null;
    btn.textContent = '🔄 Auto-vivo: OFF'; btn.className = '';
  } else {
    refreshCam(true);
    autoTimer = setInterval(() => refreshCam(true), 3500);
    btn.textContent = '🔄 Auto-vivo: ON'; btn.className = 'on';
  }
}

async function act(name) {
  document.getElementById('msg').textContent = 'Ejecutando ' + name + '...';
  const r = await fetch('/api/action/' + name + (qs ? '?' + qs : ''), { method: 'POST' });
  const d = await r.json();
  document.getElementById('msg').textContent = d.message || 'Listo';
  loadStatus();
}

loadStatus();
autoTimer = setInterval(() => refreshCam(true), 3500);
setInterval(loadStatus, 5000);
</script>
</body>
</html>
"""


class LocalWebDashboard:
    """Servidor HTTP asíncrono + Cloudflare Quick Tunnel opcional con token de sesión."""

    def __init__(self, agent: "MotoSentinelAgent", host: str = "0.0.0.0", port: int = 8080) -> None:
        self.agent = agent
        self.host = host
        self.port = port
        self._server: asyncio.AbstractServer | None = None
        self._tunnel_proc: asyncio.subprocess.Process | None = None
        self.access_token: str = secrets.token_urlsafe(16)
        self.public_url: str | None = None

    async def start(self, with_public_tunnel: bool = True) -> str | None:
        """Inicia el servidor local y (si cloudflared está instalado) abre un túnel HTTPS público."""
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
                    # Drena stdout en segundo plano para que no se llene el buffer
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
                body = json.dumps(status, ensure_ascii=False).encode("utf-8")
                await self._send_response(writer, "200 OK", "application/json; charset=utf-8", body)
                return

            if method == "GET" and path == "/snapshot.jpg":
                fresh = "fresh=1" in query
                photo: Path | None = self.agent.latest_photo
                if fresh or not photo or not photo.exists():
                    photo = await asyncio.to_thread(self.agent.hw.take_photo, "web_snapshot.jpg")
                    if photo:
                        self.agent.latest_photo = photo
                if photo and photo.exists():
                    await self._send_response(writer, "200 OK", "image/jpeg", photo.read_bytes())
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
