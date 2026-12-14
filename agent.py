#!/usr/bin/env python3
"""
MotoSentinel 24/7 — Agente IA híbrido Nivel 1 para Motorola Moto G9 Play (Termux).

Combina en un solo servicio ligero:
1. Bot de Telegram con IA conversacional (texto + notas de voz) y Function Calling.
2. Centinela de cámara híbrido (movimiento local -> análisis visual con Gemini).
3. Sirena hablada + flash estroboscópico disuasivo (manual o automático ante personas).
4. Auto-armado por presencia Wi-Fi (arma al salir, desarma al llegar).
5. Vigilancia acústica 24/7 (decibelios locales con ffmpeg -> análisis de audio con Gemini).
6. Monitor sísmico / de vibraciones y guardián térmico de batería 24/7.
7. Panel web local en vivo (http://<IP>:8080) para cámara, estado y controles.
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
        self.client = httpx.AsyncClient(timeout=40.0)

    async def close(self) -> None:
        await self.client.aclose()

    async def get_updates(self, offset: int | None = None, timeout: int = 25) -> list[dict[str, Any]]:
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
    """Orquestador principal 24/7 con todas las funciones del Nivel 1."""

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
        )
        self.brain = GeminiBrain(
            api_key=gemini_key,
            model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        )
        self.tg = TelegramClient(tg_token)

        # Modos 24/7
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

        self.web_enabled = env_bool("ENABLE_WEB_DASHBOARD", True)
        self.web_port = int(os.getenv("WEB_DASHBOARD_PORT", "8080"))

        # Detectores locales
        self.motion_detector = LocalMotionDetector(
            threshold=float(os.getenv("MOTION_THRESHOLD", "18.0"))
        )
        self.acoustic_detector = LocalAcousticDetector(
            threshold_db=float(os.getenv("ACOUSTIC_THRESHOLD_DB", "-22.0"))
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
        self._mic_lock = asyncio.Lock()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self.web = LocalWebDashboard(self, port=self.web_port) if self.web_enabled else None

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    def _record_event(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.last_event = f"[{stamp}] {text[:80]}"

    async def get_public_status(self) -> dict[str, Any]:
        batt = await asyncio.to_thread(self.hw.get_battery_status)
        return {
            "battery": batt,
            "local_ip": self.hw.get_local_ip(),
            "web_url": f"http://{self.hw.get_local_ip()}:{self.web_port}" if self.web_enabled else None,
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

        if name == "take_photo_and_analyze":
            question = args.get("question", "Describe brevemente qué ves en esta foto.")
            use_flash = bool(args.get("use_flash", False))
            if use_flash:
                await asyncio.to_thread(self.hw.set_torch, True)
                await asyncio.sleep(0.4)
            photo = await asyncio.to_thread(self.hw.take_photo)
            if use_flash:
                await asyncio.to_thread(self.hw.set_torch, False)
            if not photo:
                return {"ok": False, "error": "No se pudo capturar la foto."}
            self.latest_photo = photo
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

    async def _handle_command(self, text: str) -> str | None:
        parts = text.split()
        cmd = parts[0].lower()

        if cmd in {"/start", "/help", "/ayuda"}:
            return (
                "🤖 MotoSentinel 24/7 (Nivel 1 Completo) activo en tu Moto G9 Play.\n\n"
                "Puedes hablarme normal (texto o nota de voz) o usar comandos:\n"
                "• /foto — Toma una foto y la analiza con IA\n"
                "• /centinela on|off — Vigilancia por movimiento local\n"
                "• /alarma on|off|probar — Sirena hablada + flash disuasivo\n"
                "• /oido on|off — Vigilancia acústica 24/7 (golpes, ladridos, alarmas)\n"
                "• /presencia <IP>|on|off — Auto-armado Wi-Fi al salir de casa\n"
                "• /escuchar [seg] — Escucha por el micrófono y responde por parlante\n"
                "• /hablar <texto> — Dice algo en voz alta por el parlante\n"
                "• /linterna on|off — Flash LED\n"
                "• /panel — URL del panel web en vivo\n"
                "• /estado — Batería, temperatura y sensores"
            )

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
                f"🚨 Alarma disuasiva automática (cuando el centinela ve una persona): "
                f"{'ACTIVADA' if self.deterrent_enabled else 'DESACTIVADA'}\n"
                "(Usa /alarma probar para dispararla ahora mismo)"
            )

        if cmd == "/oido":
            if len(parts) >= 2:
                self.acoustic_enabled = parts[1].lower() in {"on", "1", "si", "sí", "true"}
            else:
                self.acoustic_enabled = not self.acoustic_enabled
            return f"🎙️ Vigilancia acústica 24/7: {'ACTIVADA' if self.acoustic_enabled else 'DESACTIVADA'}"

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

        if cmd == "/panel":
            ip = self.hw.get_local_ip()
            if not self.web_enabled:
                return "El panel web está desactivado en .env (ENABLE_WEB_DASHBOARD=false)."
            return f"🌐 Panel web en vivo (desde tu Wi-Fi):\nhttp://{ip}:{self.web_port}"

        if cmd == "/linterna":
            on = len(parts) < 2 or parts[1].lower() in {"on", "1", "si", "sí", "true"}
            await asyncio.to_thread(self.hw.set_torch, on)
            return f"🔦 Linterna {'encendida' if on else 'apagada'}."

        if cmd == "/hablar":
            msg = text[len("/hablar") :].strip()
            if not msg:
                return "Uso: /hablar Hola desde el Moto G9 Play"
            await asyncio.to_thread(self.hw.speak, msg)
            return f"🔊 Dije en voz alta: {msg}"

        if cmd == "/escuchar":
            secs = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 6
            secs = max(2, min(secs, 20))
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
                updates = await self.tg.get_updates(offset=offset, timeout=25)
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
                        cmd_reply = await self._handle_command(text)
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
        """Vigilancia acústica híbrida: mide dBFS localmente y solo llama a Gemini ante ruidos fuertes."""
        while self.running:
            try:
                if self.acoustic_enabled:
                    async with self._mic_lock:
                        clip = await asyncio.to_thread(
                            self.hw.record_audio,
                            self.acoustic_clip_sec,
                            "acoustic_latest.m4a",
                        )
                    if clip:
                        loud, db = await asyncio.to_thread(
                            self.acoustic_detector.check_audio, clip
                        )
                        now = time.time()
                        if loud and (now - self._last_acoustic_alert) > 20:
                            self._last_acoustic_alert = now
                            log.info("Ruido fuerte detectado localmente (%.1f dBFS)", db)
                            analysis = await self.brain.analyze_audio(
                                clip,
                                "Se detectó un pico de sonido fuerte en casa. "
                                "Identifica brevemente qué sonido es (golpe en puerta, ladrido, "
                                "rotura de vidrio, alarma, voz o ruido normal) y si parece una alerta.",
                            )
                            self._record_event(f"Audio ({db} dB): {analysis}")
                            await self.tg.send_audio(
                                self.owner_id,
                                clip,
                                caption=f"🔊 Ruido fuerte ({db} dBFS): {analysis}",
                            )
                await asyncio.sleep(3.0)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Error en acoustic_monitor_loop: %s", exc)
                await asyncio.sleep(10)

    async def presence_loop(self) -> None:
        """Auto-arma el centinela cuando tu celular principal sale del Wi-Fi y lo desarma al volver."""
        while self.running:
            try:
                if self.presence_enabled and self.presence_target_ip:
                    reachable = await asyncio.to_thread(
                        self.hw.ping_host, self.presence_target_ip, 2
                    )
                    transition = self.presence_tracker.update(reachable)
                    if transition == "left":
                        self.sentinel_enabled = True
                        self._record_event("Auto-armado (saliste de casa)")
                        await self.tg.send_message(
                            self.owner_id,
                            "🏠 Detecté que saliste de casa (Wi-Fi). "
                            "Modo Centinela ACTIVADO automáticamente 👁️.",
                        )
                    elif transition == "arrived":
                        self.sentinel_enabled = False
                        self._record_event("Auto-desarmado (llegaste a casa)")
                        await self.tg.send_message(
                            self.owner_id,
                            "🏠 ¡Bienvenido de vuelta! Modo Centinela DESACTIVADO automáticamente.",
                        )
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

                tick += 1
                await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Error en sensors_and_battery_loop: %s", exc)
                await asyncio.sleep(5)

    async def run(self) -> None:
        self.hw.acquire_wake_lock()
        log.info("MotoSentinel 24/7 Nivel 1 iniciado (hardware simulado=%s)", self.hw.simulated)

        if self.web:
            try:
                await self.web.start()
            except OSError as exc:
                log.warning("No se pudo iniciar el panel web en puerto %d: %s", self.web_port, exc)

        ip = self.hw.get_local_ip()
        panel_line = f"\n🌐 Panel en vivo (Wi-Fi): http://{ip}:{self.web_port}" if self.web_enabled else ""
        try:
            await self.tg.send_message(
                self.owner_id,
                f"🟢 MotoSentinel 24/7 (Nivel 1) en línea desde tu Moto G9 Play.{panel_line}\n"
                "Escribe /ayuda para ver todos los comandos.",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("No se pudo enviar saludo inicial a Telegram: %s", exc)

        tasks = [
            asyncio.create_task(self.telegram_loop()),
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
            if self.web:
                await self.web.stop()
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
