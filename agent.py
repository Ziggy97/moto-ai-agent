#!/usr/bin/env python3
"""
MotoSentinel 24/7 — Agente IA híbrido para Motorola Moto G9 Play (Termux).

Combina en un solo servicio ligero:
1. Bot de Telegram con IA conversacional y Function Calling.
2. Centinela de cámara híbrido (detección local de movimiento -> análisis visual con Gemini).
3. Asistente de voz manos libres (escucha por micrófono -> responde por parlante).
4. Monitor sísmico / de vibraciones y guardián térmico de batería 24/7.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from brain import GeminiBrain
from detectors import BatteryGuardian, LocalMotionDetector, LocalSeismicDetector
from hardware import MotoHardware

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
        # Divide mensajes largos de más de 4000 caracteres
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
        )
        self.brain = GeminiBrain(
            api_key=gemini_key,
            model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        )
        self.tg = TelegramClient(tg_token)

        self.sentinel_enabled = env_bool("ENABLE_SENTINEL_CAMERA", False)
        self.sentinel_interval = float(os.getenv("SENTINEL_INTERVAL_SEC", "15"))
        self.seismic_enabled = env_bool("ENABLE_SEISMIC_MONITOR", True)
        self.battery_guard_enabled = env_bool("ENABLE_BATTERY_GUARD", True)

        self.motion_detector = LocalMotionDetector(
            threshold=float(os.getenv("MOTION_THRESHOLD", "18.0"))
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
        self._last_seismic_alert = 0.0
        self._background_tasks: set[asyncio.Task[Any]] = set()

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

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

        if name == "get_device_status":
            batt = await asyncio.to_thread(self.hw.get_battery_status)
            sensors = await asyncio.to_thread(self.hw.read_sensors)
            return {
                "battery": batt,
                "sensors": sensors,
                "sentinel_camera": self.sentinel_enabled,
                "seismic_monitor": self.seismic_enabled,
                "simulated_hw": self.hw.simulated,
            }

        if name == "toggle_sentinel":
            self.sentinel_enabled = bool(args.get("enabled", False))
            return {"ok": True, "sentinel_camera": self.sentinel_enabled}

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
        await self.tg.send_message(self.owner_id, f"⏰ Recordatorio: {message}")
        await asyncio.to_thread(self.hw.vibrate, 500)
        await asyncio.to_thread(self.hw.speak, f"Recordatorio: {message}")

    async def _handle_command(self, text: str) -> str | None:
        cmd = text.split()[0].lower()
        if cmd in {"/start", "/help", "/ayuda"}:
            return (
                "🤖 MotoSentinel 24/7 activo en tu Moto G9 Play.\n\n"
                "Puedes hablarme en lenguaje natural (texto o nota de voz) o usar comandos rápidos:\n"
                "• /foto — Toma una foto y la analiza con IA\n"
                "• /centinela on|off — Activa o desactiva vigilancia por movimiento\n"
                "• /escuchar [seg] — Escucha por el micrófono del Moto y responde por el parlante\n"
                "• /hablar <texto> — Dice algo en voz alta por el parlante\n"
                "• /linterna on|off — Enciende o apaga el flash LED\n"
                "• /estado — Batería, temperatura y sensores"
            )

        if cmd == "/foto":
            res = await self.handle_tool_call(
                "take_photo_and_analyze",
                {"question": "Describe en detalle qué ves en esta foto."},
            )
            return None if res.get("ok") else f"Error: {res.get('error')}"

        if cmd == "/centinela":
            parts = text.split()
            if len(parts) >= 2:
                self.sentinel_enabled = parts[1].lower() in {"on", "1", "si", "sí", "true"}
            else:
                self.sentinel_enabled = not self.sentinel_enabled
            estado = "ACTIVADO 👁️" if self.sentinel_enabled else "DESACTIVADO"
            return f"Modo centinela de cámara: {estado}"

        if cmd == "/linterna":
            parts = text.split()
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
            parts = text.split()
            secs = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 6
            secs = max(2, min(secs, 20))
            await self.tg.send_message(self.owner_id, f"🎙️ Escuchando {secs}s por el micrófono...")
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
        """Bucle híbrido: compara frames localmente y solo llama a Gemini si hay movimiento."""
        while self.running:
            try:
                if self.sentinel_enabled:
                    photo = await asyncio.to_thread(self.hw.take_photo, "sentinel_latest.jpg")
                    if photo:
                        moved, score = await asyncio.to_thread(
                            self.motion_detector.check_motion, photo
                        )
                        if moved:
                            log.info("Movimiento detectado localmente (score=%.2f)", score)
                            desc = await self.brain.analyze_image(
                                photo,
                                "Se detectó movimiento en la cámara de seguridad. "
                                "Describe brevemente qué o quién aparece y si parece relevante.",
                            )
                            await self.tg.send_photo(
                                self.owner_id,
                                photo,
                                caption=f"🚨 Movimiento (nivel {score}): {desc}",
                            )
                await asyncio.sleep(self.sentinel_interval)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Error en sentinel_camera_loop: %s", exc)
                await asyncio.sleep(10)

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
                            await self.tg.send_message(
                                self.owner_id,
                                f"🌋 Vibración fuerte detectada en el Moto G9 Play (Δ={delta} m/s²).",
                            )

                if self.battery_guard_enabled and tick % 30 == 0:
                    batt = await asyncio.to_thread(self.hw.get_battery_status)
                    warning = self.battery_guardian.evaluate(batt)
                    if warning:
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
        log.info("MotoSentinel 24/7 iniciado (hardware simulado=%s)", self.hw.simulated)
        try:
            await self.tg.send_message(
                self.owner_id,
                "🟢 MotoSentinel 24/7 en línea desde tu Moto G9 Play. Escribe /ayuda para ver comandos.",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("No se pudo enviar saludo inicial a Telegram: %s", exc)

        tasks = [
            asyncio.create_task(self.telegram_loop()),
            asyncio.create_task(self.sentinel_camera_loop()),
            asyncio.create_task(self.sensors_and_battery_loop()),
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            self.running = False
            for t in tasks:
                t.cancel()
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
