#!/usr/bin/env python3
"""
MotoSentinel 24/7 — Agente IA híbrido para Motorola Moto G9 Play (Termux).

Funciones principales:
- Modo Fuera de Casa (/salir y /volvi):
    * Envía 1 foto automática cada hora con descripción de Gemini.
    * Escucha picos de sonido localmente; filtra ruido de calle con Gemini y,
      solo si detecta VOCES humanas, graba 30 segundos de audio y los envía a Telegram.
- Cámara en vivo bajo demanda (/vivo [minutos] / /vivo off):
    * Enciende el panel web local solo por el tiempo pedido para no gastar batería ni calentar.
- Centinela de movimiento (/centinela), Sirena + Flash (/alarma), Auto-armado Wi-Fi (/presencia),
  Monitor sísmico y Guardián térmico de batería 24/7.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
from pathlib import Path
from typing import Any

import httpx

from brain import GeminiBrain
from detectors import (
    BatteryGuardian,
    LocalAcousticDetector,
    LocalMotionDetector,
    LocalSeismicDetector,
    PresenceTracker,
)
from hardware import MotoHardware
from web_dashboard import LocalWebDashboard

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("MotoSentinel")


def load_dotenv(path: Path) -> None:
    """Cargador simple de .env sin dependencias externas."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on", "si", "sí"}


class TelegramClient:
    """Cliente asíncrono minimalista para Telegram Bot API vía httpx."""

    def __init__(self, token: str) -> None:
        self.base_url = f"https://api.telegram.org/bot{token}"
        self.file_url = f"https://api.telegram.org/file/bot{token}"
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(24.0, connect=8.0))

    async def close(self) -> None:
        await self.client.aclose()

    async def get_updates(self, offset: int | None = None, timeout: int = 15) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"timeout": timeout}
        if offset is not None:
            params["offset"] = offset
        resp = await self.client.get(f"{self.base_url}/getUpdates", params=params)
        resp.raise_for_status()
        data = resp.json()
        return data.get("result", []) if data.get("ok") else []

    async def send_message(self, chat_id: int, text: str) -> None:
        for i in range(0, len(text), 4000):
            await self.client.post(
                f"{self.base_url}/sendMessage",
                json={"chat_id": chat_id, "text": text[i : i + 4000]},
            )

    async def send_photo(self, chat_id: int, photo_path: Path, caption: str = "") -> None:
        with photo_path.open("rb") as fh:
            await self.client.post(
                f"{self.base_url}/sendPhoto",
                data={"chat_id": str(chat_id), "caption": caption[:1000]},
                files={"photo": (photo_path.name, fh, "image/jpeg")},
            )

    async def send_audio(self, chat_id: int, audio_path: Path, caption: str = "") -> None:
        with audio_path.open("rb") as fh:
            await self.client.post(
                f"{self.base_url}/sendAudio",
                data={"chat_id": str(chat_id), "caption": caption[:1000]},
                files={"audio": (audio_path.name, fh, "audio/mp4")},
            )

    async def download_file(self, file_id: str, dest: Path) -> Path | None:
        resp = await self.client.get(f"{self.base_url}/getFile", params={"file_id": file_id})
        resp.raise_for_status()
        file_path = resp.json().get("result", {}).get("file_path")
        if not file_path:
            return None
        file_resp = await self.client.get(f"{self.file_url}/{file_path}")
        file_resp.raise_for_status()
        dest.write_bytes(file_resp.content)
        return dest


class MotoSentinelAgent:
    """Orquestador principal 24/7."""

    def __init__(self) -> None:
        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        allowed_id = os.getenv("ALLOWED_TELEGRAM_USER_ID", "").strip()

        if not gemini_key or not tg_token or not allowed_id:
            raise RuntimeError(
                "Faltan variables en .env: GEMINI_API_KEY, TELEGRAM_BOT_TOKEN y ALLOWED_TELEGRAM_USER_ID"
            )

        self.owner_id = int(allowed_id)
        self.hw = MotoHardware(
            tts_language=os.getenv("TTS_LANGUAGE", "es"),
            camera_id=os.getenv("CAMERA_ID", "0"),
            auto_flash_at_night=env_bool("AUTO_FLASH_AT_NIGHT", True),
            auto_flash_lux_threshold=float(os.getenv("AUTO_FLASH_LUX_THRESHOLD", "15.0")),
        )
        self.brain = GeminiBrain(
            api_key=gemini_key,
            model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        )
        self.tg = TelegramClient(tg_token)

        # Modo Fuera de Casa (/salir y /volvi)
        self.away_mode = env_bool("ENABLE_AWAY_MODE", False)
        self.away_photo_interval_sec = float(os.getenv("AWAY_PHOTO_INTERVAL_MIN", "60")) * 60.0
        self.away_voice_record_sec = int(os.getenv("AWAY_VOICE_RECORD_SEC", "30"))
        self._last_hourly_photo = 0.0

        # Modos 24/7 individuales
        self.sentinel_enabled = env_bool("ENABLE_SENTINEL_CAMERA", False)
        self.sentinel_interval = float(os.getenv("SENTINEL_INTERVAL_SEC", "15"))
        self.deterrent_enabled = env_bool("ENABLE_DETERRENT", False)
        self.deterrent_message = os.getenv(
            "DETERRENT_MESSAGE",
            "Atención. Movimiento detectado. Grabación de seguridad en curso.",
        )

        self.acoustic_enabled = env_bool("ENABLE_ACOUSTIC_MONITOR", False)
        self.acoustic_clip_sec = int(os.getenv("ACOUSTIC_CLIP_SEC", "4"))

        self.presence_enabled = env_bool("ENABLE_PRESENCE_AUTO_ARM", False)
        self.presence_target_ip = os.getenv("PRESENCE_TARGET_IP", "").strip()
        self.presence_interval_sec = float(os.getenv("PRESENCE_CHECK_INTERVAL_SEC", "60"))

        self.seismic_enabled = env_bool("ENABLE_SEISMIC_MONITOR", True)
        self.battery_guard_enabled = env_bool("ENABLE_BATTERY_GUARD", True)

        # Cámara en vivo / Panel web (puede ser bajo demanda con /vivo o siempre activo)
        self.web_enabled = env_bool("ENABLE_WEB_DASHBOARD", False)
        self.web_port = int(os.getenv("WEB_DASHBOARD_PORT", "8080"))
        self.live_video_source_url = os.getenv("LIVE_VIDEO_SOURCE_URL", "").strip()
        self.gdrive_remote = os.getenv("GDRIVE_REMOTE", "").strip()
        self.web_running = False
        self._live_cam_task: asyncio.Task[Any] | None = None

        # Detectores locales
        self.motion_detector = LocalMotionDetector(
            threshold=float(os.getenv("MOTION_THRESHOLD", "18.0"))
        )
        self.acoustic_detector = LocalAcousticDetector(
            threshold_db=float(os.getenv("ACOUSTIC_THRESHOLD_DB", "-24.0"))
        )
        self.presence_tracker = PresenceTracker(
            miss_threshold=int(os.getenv("PRESENCE_MISS_THRESHOLD", "3"))
        )
        self.seismic_detector = LocalSeismicDetector(
            threshold_ms2=float(os.getenv("SEISMIC_THRESHOLD_G", "1.8"))
        )
        self.battery_guardian = BatteryGuardian(
            max_temp_c=float(os.getenv("BATTERY_MAX_TEMP_C", "42.0")),
            high_pct=int(os.getenv("BATTERY_HIGH_ALERT_PCT", "85")),
            low_pct=int(os.getenv("BATTERY_LOW_ALERT_PCT", "20")),
        )

        self.running = True
        self.latest_photo: Path | None = None
        self.last_event: str = "Sin alertas"
        self._last_seismic_alert = 0.0
        self._last_acoustic_alert = 0.0
        self._megaphone_armed = False
        self._mic_lock = asyncio.Lock()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self.web = LocalWebDashboard(self, port=self.web_port)

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def _backup_to_drive(self, file_path: Path, subfolder: str) -> None:
        """Sube en segundo plano una foto o grabación a Google Drive si GDRIVE_REMOTE está configurado."""
        if not self.gdrive_remote or not file_path.exists():
            return

        async def _upload() -> None:
            ok, info = await asyncio.to_thread(
                self.hw.upload_to_gdrive, file_path, self.gdrive_remote, subfolder
            )
            if ok:
                log.info("Subido a Drive: %s", info)
            else:
                log.warning("Fallo subida a Drive (%s): %s", file_path.name, info)

        self._spawn(_upload())

    def _record_event(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.last_event = f"[{stamp}] {text[:80]}"

    async def enter_rest_mode(self) -> str:
        """Desactiva todos los modos activos y deja el Moto G9 Play en reposo silencioso."""
        self.away_mode = False
        self.sentinel_enabled = False
        self.acoustic_enabled = False
        self.deterrent_enabled = False
        self.presence_enabled = False
        self._megaphone_armed = False
        await asyncio.to_thread(self.hw.set_torch, False)
        if self.web_running:
            await self.set_live_camera(False)
        self._record_event("Modo descanso activado")
        return (
            "😴 Modo descanso activado.\n"
            "Desactivé fotos horarias, centinela, detector de voces, alarma disuasiva, "
            "cámara en vivo y linterna. Quedo en espera silenciosa hasta que me vuelvas a activar (ej. /salir)."
        )

    async def set_away_mode(self, enabled: bool) -> str:
        """Activa o desactiva el Modo Fuera de Casa completo."""
        self.away_mode = enabled
        self.acoustic_enabled = enabled
        if enabled:
            self._last_hourly_photo = time.time()
            self._record_event("Modo Fuera de Casa ACTIVADO")
            # Envía una foto inicial de confirmación al salir
            self._spawn(self._send_hourly_photo(initial=True))
            mins = int(self.away_photo_interval_sec // 60)
            return (
                "🏠🔒 Modo Fuera de Casa ACTIVADO.\n"
                f"• Foto automática cada {mins} min (enviando foto inicial ahora...)\n"
                f"• Filtro de VOCES humanas activo: si detecta voces (ignorando ruido de calle), "
                f"grabará {self.away_voice_record_sec}s de audio y te lo enviará.\n"
                "• Usa /vivo cuando quieras ver la cámara en vivo.\n"
                "• Cuando regreses, escribe /volvi."
            )

        self.sentinel_enabled = False
        self._record_event("Modo Fuera de Casa DESACTIVADO")
        return "🏠🔓 ¡Bienvenido de vuelta! Modo Fuera de Casa DESACTIVADO (fotos por hora y detector de voces apagados)."

    async def set_live_camera(self, enabled: bool, minutes: float = 5.0) -> str:
        """Enciende el panel web + túnel HTTPS (datos móviles) por N minutos o lo apaga."""
        if self._live_cam_task and not self._live_cam_task.done():
            self._live_cam_task.cancel()
            self._live_cam_task = None

        if not enabled:
            if self.web_running:
                await self.web.stop()
                self.web_running = False
            self._record_event("Cámara en vivo apagada")
            return "📹 Cámara en vivo y túnel HTTPS apagados."

        public_url = await self.web.start(with_public_tunnel=True)
        self.web_running = True

        mins = max(1.0, min(float(minutes), 60.0))
        ip = self.hw.get_local_ip()
        local_url = f"http://{ip}:{self.web_port}/?key={self.web.access_token}"
        self._record_event(f"Cámara en vivo activa ({int(mins)} min)")

        async def _auto_stop() -> None:
            try:
                await asyncio.sleep(mins * 60.0)
                if self.web_running and not self.web_enabled:
                    await self.web.stop()
                    self.web_running = False
                    await self.tg.send_message(
                        self.owner_id,
                        f"📹 Cámara en vivo y túnel HTTPS cerrados automáticamente tras {int(mins)} min.",
                    )
            except asyncio.CancelledError:
                pass

        if not self.web_enabled:
            self._live_cam_task = asyncio.create_task(_auto_stop())

        if public_url:
            return (
                f"📹 Cámara en vivo ACTIVADA por {int(mins)} min (cifrada con clave única):\n\n"
                f"📱 Desde afuera (datos móviles 4G/5G):\n{public_url}\n\n"
                f"🏠 Desde tu Wi-Fi local:\n{local_url}\n\n"
                "(Se apaga sola al terminar o con /vivo off)"
            )

        return (
            f"📹 Cámara en vivo ACTIVADA por {int(mins)} min:\n"
            f"🏠 Wi-Fi local: {local_url}\n"
            "⚠️ No pude abrir el túnel para datos móviles (instala `pkg install -y cloudflared` en Termux)."
        )

    async def _send_hourly_photo(self, initial: bool = False) -> None:
        stamp = time.strftime("%H%M%S")
        photo = await asyncio.to_thread(self.hw.take_photo, f"hourly_{stamp}.jpg")
        if not photo:
            await self.tg.send_message(self.owner_id, "⚠️ No pude tomar la foto programada.")
            return
        self.latest_photo = photo
        self._backup_to_drive(photo, "fotos")
        desc = await self.brain.analyze_image(
            photo,
            "Reporte periódico de seguridad del hogar. Describe brevemente en 1-2 frases si todo se ve normal.",
        )
        tag = "📸 Foto inicial (Modo Fuera de Casa)" if initial else "🕒 Reporte horario"
        self._record_event(f"{tag}: {desc}")
        await self.tg.send_photo(self.owner_id, photo, caption=f"{tag}: {desc}")

    async def get_public_status(self) -> dict[str, Any]:
        batt = await asyncio.to_thread(self.hw.get_battery_status)
        return {
            "battery": batt,
            "local_ip": self.hw.get_local_ip(),
            "web_url": f"http://{self.hw.get_local_ip()}:{self.web_port}" if self.web_running else None,
            "away_mode": self.away_mode,
            "sentinel_camera": self.sentinel_enabled,
            "deterrent_enabled": self.deterrent_enabled,
            "acoustic_monitor": self.acoustic_enabled,
            "presence_enabled": self.presence_enabled,
            "presence_target_ip": self.presence_target_ip,
            "presence_home": self.presence_tracker.is_home,
            "seismic_monitor": self.seismic_enabled,
            "last_event": self.last_event,
            "simulated_hw": self.hw.simulated,
        }

    async def handle_web_action(self, action: str) -> str:
        """Ejecuta acciones rápidas desde el panel web local."""
        if action == "sentinel":
            self.sentinel_enabled = not self.sentinel_enabled
            return f"Centinela {'ACTIVADO' if self.sentinel_enabled else 'DESACTIVADO'}"
        if action == "deterrent":
            self.deterrent_enabled = not self.deterrent_enabled
            return f"Alarma disuasiva {'ACTIVADA' if self.deterrent_enabled else 'DESACTIVADA'}"
        if action == "acoustic":
            self.acoustic_enabled = not self.acoustic_enabled
            return f"Vigilancia acústica {'ACTIVADA' if self.acoustic_enabled else 'DESACTIVADA'}"
        if action == "torch_on":
            await asyncio.to_thread(self.hw.set_torch, True)
            return "Linterna encendida"
        if action == "torch_off":
            await asyncio.to_thread(self.hw.set_torch, False)
            return "Linterna apagada"
        if action == "alarm_now":
            self._record_event("Sirena activada desde panel web")
            await asyncio.to_thread(self.hw.trigger_deterrent, self.deterrent_message)
            return "Sirena + flash ejecutados"
        return f"Acción desconocida: {action}"

    async def handle_tool_call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Ejecuta acciones físicas en el Moto G9 Play solicitadas por Gemini."""
        log.info("Ejecutando herramienta: %s(%s)", name, args)

        if name == "set_away_mode":
            enabled = bool(args.get("enabled", True))
            msg = await self.set_away_mode(enabled)
            return {"ok": True, "away_mode": self.away_mode, "message": msg}

        if name == "enter_rest_mode":
            msg = await self.enter_rest_mode()
            return {"ok": True, "resting": True, "message": msg}

        if name == "start_live_camera":
            enabled = bool(args.get("enabled", True))
            minutes = float(args.get("minutes", 5.0))
            msg = await self.set_live_camera(enabled, minutes=minutes)
            return {"ok": True, "live_camera": self.web_running, "message": msg}

        if name == "take_photo_and_analyze":
            question = args.get("question", "Describe brevemente qué ves en esta foto.")
            use_flash = bool(args.get("use_flash", False))
            if use_flash:
                await asyncio.to_thread(self.hw.set_torch, True)
                await asyncio.sleep(0.4)
            photo = await asyncio.to_thread(
                self.hw.take_photo, None, None, False if use_flash else None
            )
            if use_flash:
                await asyncio.to_thread(self.hw.set_torch, False)
            if not photo:
                return {"ok": False, "error": "No se pudo capturar la foto."}
            self.latest_photo = photo
            self._backup_to_drive(photo, "fotos")
            description = await self.brain.analyze_image(photo, question)
            await self.tg.send_photo(self.owner_id, photo, caption=description)
            return {"ok": True, "description": description}

        if name == "set_torch":
            on = bool(args.get("on", False))
            ok = await asyncio.to_thread(self.hw.set_torch, on)
            return {"ok": ok, "torch": "on" if on else "off"}

        if name == "speak_aloud":
            text = str(args.get("text", "")).strip()
            ok = await asyncio.to_thread(self.hw.speak, text)
            return {"ok": ok, "spoken": text}

        if name == "trigger_alarm":
            msg = str(args.get("message") or self.deterrent_message)
            self._record_event("Sirena disuasiva disparada")
            ok = await asyncio.to_thread(self.hw.trigger_deterrent, msg)
            return {"ok": ok, "message": msg}

        if name == "toggle_deterrent":
            self.deterrent_enabled = bool(args.get("enabled", False))
            return {"ok": True, "deterrent_enabled": self.deterrent_enabled}

        if name == "toggle_sentinel":
            self.sentinel_enabled = bool(args.get("enabled", False))
            return {"ok": True, "sentinel_camera": self.sentinel_enabled}

        if name == "toggle_acoustic_monitor":
            self.acoustic_enabled = bool(args.get("enabled", False))
            return {"ok": True, "acoustic_monitor": self.acoustic_enabled}

        if name == "configure_presence":
            self.presence_enabled = bool(args.get("enabled", False))
            if args.get("target_ip"):
                self.presence_target_ip = str(args["target_ip"]).strip()
            return {
                "ok": True,
                "presence_enabled": self.presence_enabled,
                "presence_target_ip": self.presence_target_ip,
            }

        if name == "get_device_status":
            status = await self.get_public_status()
            status["sensors"] = await asyncio.to_thread(self.hw.read_sensors)
            return status

        if name == "schedule_reminder":
            minutes = max(0.1, float(args.get("minutes", 1)))
            message = str(args.get("message", "Recordatorio"))
            self._spawn(self._run_reminder(minutes * 60.0, message))
            return {"ok": True, "minutes": minutes, "message": message}

        return {"ok": False, "error": f"Herramienta desconocida: {name}"}

    async def _run_reminder(self, delay_sec: float, message: str) -> None:
        await asyncio.sleep(delay_sec)
        if not self.running:
            return
        self._record_event(f"Recordatorio: {message}")
        await self.tg.send_message(self.owner_id, f"⏰ Recordatorio: {message}")
        await asyncio.to_thread(self.hw.vibrate, 500)
        await asyncio.to_thread(self.hw.speak, f"Recordatorio: {message}")

    async def _handle_command(self, text: str, msg: dict[str, Any] | None = None) -> str | None:
        parts = text.split()
        cmd = parts[0].lower()

        if cmd in {"/start", "/help", "/ayuda"}:
            return (
                "🤖 MotoSentinel 24/7 activo en tu Moto G9 Play.\n\n"
                "🏠 MODO FUERA DE CASA:\n"
                "• /salir — Foto cada hora + filtro de VOCES (graba 30s) + respaldo en Drive\n"
                "• /volvi — Desactiva modo fuera de casa al regresar\n"
                "• /descansar — Apaga TODO (centinela, voces, cámara en vivo y linterna)\n"
                "• /vivo [min|off] — Cámara en vivo por datos móviles (ej. /vivo 5)\n"
                "• /megafono — Manda tu siguiente nota de voz directo al parlante del Moto (volumen máx.)\n\n"
                "🛠️ Otros comandos:\n"
                "• /foto — Toma una foto con mejora nocturna y la analiza\n"
                "• /hablar <texto> — Dice un texto en voz alta por el parlante\n"
                "• /centinela on|off — Detección de movimiento por cámara\n"
                "• /alarma on|off|probar — Sirena hablada + flash LED\n"
                "• /oido on|off — Solo detector de voces humanas\n"
                "• /linterna on|off — Flash LED\n"
                "• /estado — Batería, temperatura y sensores"
            )

        if cmd in {"/salir", "/mevoy", "/armar"}:
            return await self.set_away_mode(True)

        if cmd in {"/volvi", "/regrese", "/desarmar"}:
            return await self.set_away_mode(False)

        if cmd in {"/descansar", "/dormir", "/pausa", "/apagar"}:
            return await self.enter_rest_mode()

        if cmd in {"/megafono", "/voz", "/intercom", "/altavoz"}:
            replied_voice = ((msg or {}).get("reply_to_message") or {}).get("voice")
            if replied_voice:
                dest = self.hw.tmp_dir / f"megaphone_in_{int(time.time())}.ogg"
                downloaded = await self.tg.download_file(replied_voice["file_id"], dest)
                if downloaded:
                    ok = await asyncio.to_thread(self.hw.play_audio_file, downloaded)
                    self._record_event("Megáfono reproducido")
                    return (
                        "📢🔊 Reproduciendo tu mensaje de voz al máximo por el parlante del Moto G9 Play."
                        if ok
                        else "⚠️ No pude reproducir el audio por el parlante."
                    )
            self._megaphone_armed = True
            return (
                "📢 Megáfono listo: envía ahora tu **nota de voz** y se reproducirá "
                "al volumen máximo por el parlante del Moto G9 Play."
            )

        if cmd in {"/vivo", "/panel"}:
            if len(parts) >= 2 and parts[1].lower() in {"off", "0", "no", "apagar"}:
                return await self.set_live_camera(False)
            mins = float(parts[1]) if len(parts) >= 2 and parts[1].replace(".", "", 1).isdigit() else 5.0
            return await self.set_live_camera(True, minutes=mins)

        if cmd == "/foto":
            res = await self.handle_tool_call(
                "take_photo_and_analyze",
                {"question": "Describe en detalle qué ves en esta foto."},
            )
            return None if res.get("ok") else f"Error: {res.get('error')}"

        if cmd == "/centinela":
            if len(parts) >= 2:
                self.sentinel_enabled = parts[1].lower() in {"on", "1", "si", "sí", "true"}
            else:
                self.sentinel_enabled = not self.sentinel_enabled
            return f"👁️ Modo centinela de cámara: {'ACTIVADO' if self.sentinel_enabled else 'DESACTIVADO'}"

        if cmd == "/alarma":
            arg = parts[1].lower() if len(parts) >= 2 else ""
            if arg in {"probar", "test", "ahora", "ya"}:
                await self.handle_tool_call("trigger_alarm", {})
                return "🚨 Sirena hablada + flash estroboscópico ejecutados."
            if arg in {"on", "1", "si", "sí", "true"}:
                self.deterrent_enabled = True
            elif arg in {"off", "0", "no", "false"}:
                self.deterrent_enabled = False
            else:
                self.deterrent_enabled = not self.deterrent_enabled
            return (
                f"🚨 Alarma disuasiva automática: {'ACTIVADA' if self.deterrent_enabled else 'DESACTIVADA'}\n"
                "(Usa /alarma probar para dispararla ahora mismo)"
            )

        if cmd == "/oido":
            if len(parts) >= 2:
                self.acoustic_enabled = parts[1].lower() in {"on", "1", "si", "sí", "true"}
            else:
                self.acoustic_enabled = not self.acoustic_enabled
            return f"🎙️ Detector de VOCES (graba {self.away_voice_record_sec}s): {'ACTIVADO' if self.acoustic_enabled else 'DESACTIVADO'}"

        if cmd == "/presencia":
            if len(parts) >= 2:
                arg = parts[1].lower()
                if arg in {"on", "1", "si", "sí", "true"}:
                    self.presence_enabled = True
                elif arg in {"off", "0", "no", "false"}:
                    self.presence_enabled = False
                else:
                    self.presence_target_ip = parts[1].strip()
                    self.presence_enabled = True
            else:
                self.presence_enabled = not self.presence_enabled
            ip_txt = self.presence_target_ip or "(sin IP — usa /presencia 192.168.1.XX)"
            return (
                f"🏠 Auto-armado por presencia Wi-Fi: {'ACTIVADO' if self.presence_enabled else 'DESACTIVADO'}\n"
                f"IP monitoreada: {ip_txt}"
            )

        if cmd == "/linterna":
            on = len(parts) < 2 or parts[1].lower() in {"on", "1", "si", "sí", "true"}
            await asyncio.to_thread(self.hw.set_torch, on)
            return f"🔦 Linterna {'encendida' if on else 'apagada'}."

        if cmd == "/hablar":
            msg_text = text[len("/hablar") :].strip()
            if not msg_text:
                return "Uso: /hablar Hola desde el Moto G9 Play"
            await asyncio.to_thread(self.hw.speak, msg_text)
            return f"🔊 Dije en voz alta: {msg_text}"

        if cmd == "/escuchar":
            secs = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 6
            secs = max(2, min(secs, 30))
            await self.tg.send_message(self.owner_id, f"🎙️ Escuchando {secs}s por el micrófono...")
            async with self._mic_lock:
                audio = await asyncio.to_thread(self.hw.record_audio, secs)
            if not audio:
                return "No pude grabar audio del micrófono."
            reply = await self.brain.chat(
                "Escucha este audio del micrófono del teléfono y responde de forma natural y breve.",
                tool_handler=self.handle_tool_call,
                audio_path=audio,
                audio_mime="audio/mp4",
            )
            await asyncio.to_thread(self.hw.speak, reply)
            return f"🎙️➡️🔊 {reply}"

        if cmd == "/estado":
            st = await self.handle_tool_call("get_device_status", {})
            return f"📊 Estado del Moto G9 Play:\n{json.dumps(st, indent=2, ensure_ascii=False)}"

        return None

    async def telegram_loop(self) -> None:
        """Escucha mensajes de texto y notas de voz del usuario autorizado."""
        offset: int | None = None
        while self.running:
            try:
                updates = await self.tg.get_updates(offset=offset, timeout=15)
                for upd in updates:
                    offset = upd["update_id"] + 1
                    msg = upd.get("message") or {}
                    chat_id = msg.get("chat", {}).get("id")
                    if chat_id != self.owner_id:
                        continue

                    text = (msg.get("text") or "").strip()
                    voice = msg.get("voice")

                    if voice:
                        dest = self.hw.tmp_dir / f"tg_voice_{int(time.time())}.ogg"
                        downloaded = await self.tg.download_file(voice["file_id"], dest)
                        if downloaded:
                            if self._megaphone_armed:
                                self._megaphone_armed = False
                                ok = await asyncio.to_thread(self.hw.play_audio_file, downloaded)
                                self._record_event("Megáfono reproducido")
                                await self.tg.send_message(
                                    chat_id,
                                    "📢🔊 Tu mensaje de voz sonó al máximo por el parlante del Moto G9 Play."
                                    if ok
                                    else "⚠️ No pude reproducir tu nota de voz.",
                                )
                            else:
                                reply = await self.brain.chat(
                                    "El usuario envió esta nota de voz por Telegram. Responde o ejecuta lo que pide.",
                                    tool_handler=self.handle_tool_call,
                                    audio_path=downloaded,
                                    audio_mime="audio/ogg",
                                )
                                await self.tg.send_message(chat_id, reply)
                        continue

                    if not text:
                        continue

                    if text.startswith("/"):
                        cmd_reply = await self._handle_command(text, msg=msg)
                        if cmd_reply:
                            await self.tg.send_message(chat_id, cmd_reply)
                    else:
                        reply = await self.brain.chat(text, tool_handler=self.handle_tool_call)
                        await self.tg.send_message(chat_id, reply)

            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Error en telegram_loop: %s", exc)
                await asyncio.sleep(5)

    async def hourly_photo_loop(self) -> None:
        """Cuando away_mode está activo, envía 1 foto cada hora a Telegram."""
        while self.running:
            try:
                if self.away_mode:
                    now = time.time()
                    if (now - self._last_hourly_photo) >= self.away_photo_interval_sec:
                        self._last_hourly_photo = now
                        await self._send_hourly_photo(initial=False)
                await asyncio.sleep(15.0)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Error en hourly_photo_loop: %s", exc)
                await asyncio.sleep(15.0)

    async def sentinel_camera_loop(self) -> None:
        """Bucle híbrido: movimiento local -> Gemini -> sirena/flash si hay persona."""
        while self.running:
            try:
                if self.sentinel_enabled:
                    photo = await asyncio.to_thread(self.hw.take_photo, "sentinel_latest.jpg")
                    if photo:
                        self.latest_photo = photo
                        moved, score = await asyncio.to_thread(
                            self.motion_detector.check_motion, photo
                        )
                        if moved:
                            log.info("Movimiento detectado localmente (score=%.2f)", score)
                            alert_copy = self.hw.tmp_dir / f"motion_{time.strftime('%H%M%S')}.jpg"
                            alert_copy.write_bytes(photo.read_bytes())
                            self._backup_to_drive(alert_copy, "alertas")
                            desc = await self.brain.analyze_image(
                                photo,
                                "Se detectó movimiento en la cámara de seguridad. "
                                "Si ves una persona humana, empieza tu respuesta exactamente con [PERSONA]. "
                                "Luego describe brevemente qué o quién aparece.",
                            )
                            has_person = "[PERSONA]" in desc.upper()
                            self._record_event(f"Movimiento: {desc}")

                            if has_person and self.deterrent_enabled:
                                log.info("Persona detectada con disuasivo activo -> disparando sirena")
                                self._spawn(
                                    asyncio.to_thread(
                                        self.hw.trigger_deterrent, self.deterrent_message
                                    )
                                )
                                prefix = f"🚨 PERSONA DETECTADA + SIRENA (nivel {score}): "
                            else:
                                prefix = f"🚨 Movimiento (nivel {score}): "

                            await self.tg.send_photo(
                                self.owner_id,
                                photo,
                                caption=f"{prefix}{desc}",
                            )
                await asyncio.sleep(self.sentinel_interval)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Error en sentinel_camera_loop: %s", exc)
                await asyncio.sleep(10)

    async def acoustic_monitor_loop(self) -> None:
        """
        Filtro inteligente de VOCES humanas (ignora ruido de calle):
        1) Graba 4s localmente y mide decibelios con ffmpeg (0 costo API).
        2) Si supera el umbral, pregunta a Gemini si hay VOCES humanas cercanas ([VOZ] vs [RUIDO]).
        3) Solo si es [VOZ], graba 30 segundos completos y los envía + resumen a Telegram (y Google Drive).
        """
        while self.running:
            try:
                if self.acoustic_enabled:
                    async with self._mic_lock:
                        clip = await asyncio.to_thread(
                            self.hw.record_audio,
                            self.acoustic_clip_sec,
                            "acoustic_probe.m4a",
                        )
                    if clip:
                        loud, db = await asyncio.to_thread(
                            self.acoustic_detector.check_audio, clip
                        )
                        now = time.time()
                        if loud and (now - self._last_acoustic_alert) > 45:
                            log.info("Pico de sonido (%.1f dBFS) -> verificando si son voces...", db)
                            verdict = await self.brain.analyze_audio(
                                clip,
                                "Analiza este audio corto de seguridad del hogar. "
                                "Ignora ruido de calle, autos, bocinas, viento, lluvia o televisión lejana. "
                                "Si escuchas VOCES HUMANAS claras hablando cerca del micrófono (dentro de la casa), "
                                "empieza tu respuesta EXACTAMENTE con [VOZ]. "
                                "En cualquier otro caso empieza con [RUIDO].",
                            )
                            if "[VOZ]" in verdict.upper():
                                self._last_acoustic_alert = time.time()
                                log.info("¡VOCES detectadas! Grabando %ds...", self.away_voice_record_sec)
                                await self.tg.send_message(
                                    self.owner_id,
                                    f"🗣️ ¡Voces detectadas ({db} dBFS)! Grabando {self.away_voice_record_sec} segundos de audio...",
                                )
                                async with self._mic_lock:
                                    long_clip = await asyncio.to_thread(
                                        self.hw.record_audio,
                                        self.away_voice_record_sec,
                                        f"voice_alert_{time.strftime('%H%M%S')}.m4a",
                                    )
                                if long_clip:
                                    self._backup_to_drive(long_clip, "audios")
                                    summary = await self.brain.analyze_audio(
                                        long_clip,
                                        "Resume brevemente qué voces se escuchan y qué dicen en esta grabación de 30 segundos.",
                                    )
                                    self._record_event(f"Voces grabadas: {summary}")
                                    await self.tg.send_audio(
                                        self.owner_id,
                                        long_clip,
                                        caption=f"🎙️ Grabación {self.away_voice_record_sec}s por detección de voces:\n{summary}",
                                    )
                            else:
                                log.info("Ruido ambiente ignorado (%.1f dBFS): %s", db, verdict[:60])
                await asyncio.sleep(3.0)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Error en acoustic_monitor_loop: %s", exc)
                await asyncio.sleep(10)

    async def presence_loop(self) -> None:
        """Auto-arma el Modo Fuera de Casa cuando sales del Wi-Fi y lo desarma al volver."""
        while self.running:
            try:
                if self.presence_enabled and self.presence_target_ip:
                    reachable = await asyncio.to_thread(
                        self.hw.ping_host, self.presence_target_ip, 2
                    )
                    transition = self.presence_tracker.update(reachable)
                    if transition == "left":
                        msg = await self.set_away_mode(True)
                        await self.tg.send_message(self.owner_id, f"📡 (Auto por Wi-Fi)\n{msg}")
                    elif transition == "arrived":
                        msg = await self.set_away_mode(False)
                        await self.tg.send_message(self.owner_id, f"📡 (Auto por Wi-Fi)\n{msg}")
                await asyncio.sleep(self.presence_interval_sec)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Error en presence_loop: %s", exc)
                await asyncio.sleep(15)

    async def sensors_and_battery_loop(self) -> None:
        """Vigila vibraciones/sismos y temperatura de batería sin gastar API."""
        tick = 0
        while self.running:
            try:
                if self.seismic_enabled:
                    sample = await asyncio.to_thread(self.hw.read_accelerometer_sample)
                    if sample:
                        alert, delta = self.seismic_detector.check_sample(sample)
                        now = time.time()
                        if alert and (now - self._last_seismic_alert) > 30:
                            self._last_seismic_alert = now
                            self._record_event(f"Vibración Δ={delta} m/s²")
                            await self.tg.send_message(
                                self.owner_id,
                                f"🌋 Vibración fuerte detectada en el Moto G9 Play (Δ={delta} m/s²).",
                            )

                if self.battery_guard_enabled and tick % 30 == 0:
                    batt = await asyncio.to_thread(self.hw.get_battery_status)
                    warning = self.battery_guardian.evaluate(batt)
                    if warning:
                        self._record_event(warning)
                        await self.tg.send_message(self.owner_id, warning)
                    await asyncio.to_thread(self.hw.cleanup_temp)

                if tick % 150 == 0:
                    await asyncio.to_thread(self.hw.acquire_wake_lock)

                tick += 1
                await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Error en sensors_and_battery_loop: %s", exc)
                await asyncio.sleep(5)

    async def run(self) -> None:
        self.hw.acquire_wake_lock()
        log.info("MotoSentinel 24/7 iniciado (hardware simulado=%s)", self.hw.simulated)

        if self.web_enabled:
            try:
                await self.web.start()
                self.web_running = True
            except OSError as exc:
                log.warning("No se pudo iniciar el panel web en puerto %d: %s", self.web_port, exc)

        try:
            await self.tg.send_message(
                self.owner_id,
                "🟢 MotoSentinel 24/7 listo en tu Moto G9 Play.\n"
                "• Escribe /salir al irte de casa (foto cada hora + detector de voces 30s)\n"
                "• Escribe /vivo para encender la cámara en vivo\n"
                "• Escribe /volvi al regresar\n"
                "• Escribe /ayuda para ver todo.",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("No se pudo enviar saludo inicial a Telegram: %s", exc)

        tasks = [
            asyncio.create_task(self.telegram_loop()),
            asyncio.create_task(self.hourly_photo_loop()),
            asyncio.create_task(self.sentinel_camera_loop()),
            asyncio.create_task(self.acoustic_monitor_loop()),
            asyncio.create_task(self.presence_loop()),
            asyncio.create_task(self.sensors_and_battery_loop()),
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            self.running = False
            for t in tasks:
                t.cancel()
            if self.web_running:
                await self.web.stop()
                self.web_running = False
            await self.brain.close()
            await self.tg.close()
            self.hw.release_wake_lock()


def main() -> None:
    base_dir = Path(__file__).resolve().parent
    load_dotenv(base_dir / ".env")
    agent = MotoSentinelAgent()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, lambda: setattr(agent, "running", False))
        except NotImplementedError:
            pass

    try:
        loop.run_until_complete(agent.run())
    except KeyboardInterrupt:
        pass
    finally:
        loop.close()


if __name__ == "__main__":
    main()
