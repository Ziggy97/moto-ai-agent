"""
Panel Web Local ligero (cero dependencias externas, asyncio puro).
Accesible desde cualquier navegador en tu Wi-Fi (o vía Tailscale) en:
    http://<IP_DEL_MOTO>:8080
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent import MotoSentinelAgent

log = logging.getLogger("MotoSentinel.Web")

DASHBOARD_HTML = """<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>MotoSentinel 24/7 — Panel en Vivo</title>
<style>
  :root { color-scheme: dark; --bg:#0d1117; --card:#161b22; --border:#30363d; --accent:#2f81f7; --ok:#2ea043; --warn:#d29922; --danger:#f85149; }
  body { margin:0; font-family:system-ui,-apple-system,sans-serif; background:var(--bg); color:#e6edf3; padding:16px; max-width:860px; margin-inline:auto; }
  h1 { font-size:1.35rem; margin:0 0 12px; display:flex; align-items:center; justify-content:space-between; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:10px; margin-bottom:14px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:12px; }
  .label { font-size:.78rem; color:#8b949e; text-transform:uppercase; letter-spacing:.04em; }
  .val { font-size:1.25rem; font-weight:700; margin-top:4px; }
  .cam { width:100%; border-radius:10px; border:1px solid var(--border); background:#000; min-height:220px; object-fit:contain; display:block; }
  .actions { display:flex; flex-wrap:wrap; gap:8px; margin-top:12px; }
  button { background:#21262d; color:#e6edf3; border:1px solid var(--border); border-radius:8px; padding:9px 13px; cursor:pointer; font-weight:600; font-size:.9rem; }
  button:hover { border-color:var(--accent); }
  button.on { background:var(--ok); border-color:var(--ok); color:#fff; }
  button.danger { background:var(--danger); border-color:var(--danger); color:#fff; }
  .small { font-size:.82rem; color:#8b949e; margin-top:8px; }
</style>
</head>
<body>
  <h1>🤖 MotoSentinel 24/7 <span id="ip" class="label"></span></h1>

  <div class="grid">
    <div class="card"><div class="label">Batería</div><div id="batt" class="val">--</div></div>
    <div class="card"><div class="label">Temperatura</div><div id="temp" class="val">--</div></div>
    <div class="card"><div class="label">Presencia Wi-Fi</div><div id="pres" class="val">--</div></div>
    <div class="card"><div class="label">Último Evento</div><div id="evt" class="val" style="font-size:.95rem">Sin alertas</div></div>
  </div>

  <div class="card">
    <img id="cam" class="cam" src="/snapshot.jpg" alt="Cámara Moto G9 Play" />
    <div class="actions">
      <button onclick="refreshCam(true)">📸 Tomar foto</button>
      <button id="btnAuto" onclick="toggleAuto()">🔄 Auto-vivo: OFF</button>
      <button id="btnSent" onclick="act('sentinel')">👁️ Centinela</button>
      <button id="btnDet" onclick="act('deterrent')">🚨 Disuasivo</button>
      <button id="btnAc" onclick="act('acoustic')">🎙️ Oído 24/7</button>
      <button onclick="act('torch_on')">🔦 Flash ON</button>
      <button onclick="act('torch_off')">🔦 Flash OFF</button>
      <button class="danger" onclick="act('alarm_now')">📢 Probar Sirena</button>
    </div>
    <div id="msg" class="small">Panel local en tu red Wi-Fi.</div>
  </div>

<script>
let autoTimer = null;
async function loadStatus() {
  try {
    const r = await fetch('/api/status');
    const d = await r.json();
    const b = d.battery || {};
    document.getElementById('batt').textContent = (b.percentage ?? '--') + '% ' + (b.status === 'CHARGING' ? '⚡' : '');
    document.getElementById('temp').textContent = (b.temperature ?? '--') + ' °C';
    document.getElementById('pres').textContent = d.presence_enabled ? (d.presence_home === false ? 'Fuera (Armado)' : 'En casa') : 'Desactivado';
    document.getElementById('evt').textContent = d.last_event || 'Sin alertas';
    document.getElementById('btnSent').className = d.sentinel_camera ? 'on' : '';
    document.getElementById('btnDet').className = d.deterrent_enabled ? 'on' : '';
    document.getElementById('btnAc').className = d.acoustic_monitor ? 'on' : '';
  } catch (e) { console.error(e); }
}
function refreshCam(fresh=false) {
  document.getElementById('cam').src = '/snapshot.jpg?fresh=' + (fresh ? '1' : '0') + '&t=' + Date.now();
}
function toggleAuto() {
  const btn = document.getElementById('btnAuto');
  if (autoTimer) {
    clearInterval(autoTimer); autoTimer = null;
    btn.textContent = '🔄 Auto-vivo: OFF'; btn.className = '';
  } else {
    refreshCam(true);
    autoTimer = setInterval(() => refreshCam(true), 4000);
    btn.textContent = '🔄 Auto-vivo: ON'; btn.className = 'on';
  }
}
async function act(name) {
  document.getElementById('msg').textContent = 'Ejecutando ' + name + '...';
  const r = await fetch('/api/action/' + name, { method: 'POST' });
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


class LocalWebDashboard:
    """Servidor HTTP asíncrono minimalista para ver cámara y controles en LAN."""

    def __init__(self, agent: "MotoSentinelAgent", host: str = "0.0.0.0", port: int = 8080) -> None:
        self.agent = agent
        self.host = host
        self.port = port
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
        log.info("Panel web local activo en http://%s:%d", self.agent.hw.get_local_ip(), self.port)

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    @staticmethod
    async def _send_response(
        writer: asyncio.StreamWriter,
        status: str,
        content_type: str,
        body: bytes,
    ) -> None:
        headers = (
            f"HTTP/1.1 {status}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(headers + body)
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
            # Consumir headers
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=3.0)
                if not line or line in (b"\r\n", b"\n"):
                    break

            path, _, query = full_path.partition("?")

            if method == "GET" and path == "/":
                await self._send_response(
                    writer, "200 OK", "text/html; charset=utf-8", DASHBOARD_HTML.encode("utf-8")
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
