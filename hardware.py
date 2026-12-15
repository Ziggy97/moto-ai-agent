"""
Interfaz de hardware para Motorola Moto G9 Play usando Termux:API.
Incluye modo simulación automático si se ejecuta fuera de Android/Termux
(útil para pruebas en PC).
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

try:
    from PIL import Image, ImageEnhance, ImageOps, ImageStat

    HAS_PIL = True
except ImportError:
    HAS_PIL = False


def is_termux_available() -> bool:
    """Devuelve True si los binarios de Termux:API están disponibles."""
    return shutil.which("termux-battery-status") is not None


class MotoHardware:
    """Controla cámara, micrófono, parlante, linterna y sensores vía Termux:API."""

    def __init__(
        self,
        tts_language: str = "es",
        camera_id: str = "0",
        auto_flash_at_night: bool = True,
        auto_flash_lux_threshold: float = 15.0,
    ) -> None:
        self.tts_language = tts_language
        self.camera_id = str(camera_id)
        self.auto_flash_at_night = auto_flash_at_night
        self.auto_flash_lux_threshold = auto_flash_lux_threshold
        self.simulated = not is_termux_available()
        self.tmp_dir = Path(tempfile.gettempdir()) / "moto_ai_agent"
        self.tmp_dir.mkdir(parents=True, exist_ok=True)

    def _run(self, cmd: list[str], timeout: int = 20) -> tuple[bool, str]:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            if proc.returncode == 0:
                return True, proc.stdout.strip()
            return False, (proc.stderr or proc.stdout).strip()
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    def acquire_wake_lock(self) -> bool:
        """Evita que Android suspenda el CPU cuando la pantalla está apagada."""
        if self.simulated:
            return True
        ok, _ = self._run(["termux-wake-lock"], timeout=5)
        return ok

    def release_wake_lock(self) -> bool:
        if self.simulated:
            return True
        ok, _ = self._run(["termux-wake-unlock"], timeout=5)
        return ok

    def get_local_ip(self) -> str:
        """Devuelve la IP local Wi-Fi del Moto G9 Play."""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                return str(s.getsockname()[0])
        except OSError:
            return "127.0.0.1"

    def get_battery_status(self) -> dict[str, Any]:
        """Lee porcentaje, temperatura, estado de carga y salud de la batería."""
        if self.simulated:
            return {
                "percentage": 78,
                "temperature": 31.4,
                "status": "CHARGING",
                "plugged": "PLUGGED_AC",
                "health": "GOOD",
                "simulated": True,
            }
        ok, out = self._run(["termux-battery-status"], timeout=10)
        if not ok or not out:
            return {"error": out or "No se pudo leer la batería"}
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return {"error": f"Salida inválida: {out}"}

    def read_light_lux(self) -> float | None:
        """Lee el sensor físico de luz ambiental en lux (None si no está disponible)."""
        if self.simulated:
            return None
        ok, out = self._run(["termux-sensor", "-s", "light", "-n", "1"], timeout=5)
        if not ok or not out:
            return None
        try:
            data = json.loads(out)
            for payload in data.values():
                vals = payload.get("values")
                if isinstance(vals, list) and vals:
                    return float(vals[0])
        except Exception:  # noqa: BLE001
            return None
        return None

    def is_dark(self, hour_override: int | None = None, lux_override: float | None = None) -> bool:
        """
        Determina si el ambiente está oscuro / es de noche:
        1) Primero consulta el sensor físico de luz (< auto_flash_lux_threshold lux).
        2) Si no responde, usa la hora local (19:00 a 05:59).
        """
        lux = lux_override if lux_override is not None else self.read_light_lux()
        if lux is not None:
            return lux < self.auto_flash_lux_threshold
        hour = hour_override if hour_override is not None else time.localtime().tm_hour
        return hour >= 19 or hour < 6

    @staticmethod
    def enhance_photo(image_path: Path) -> None:
        """
        Corrige fotos oscuras o subexpuestas de termux-camera-photo:
        aplica auto-contraste, realce de brillo adaptativo y nitidez en calidad 92.
        """
        if not HAS_PIL or not image_path.exists():
            return
        try:
            with Image.open(image_path) as raw:
                img = ImageOps.exif_transpose(raw).convert("RGB")
                mean_luma = float(ImageStat.Stat(img.convert("L")).mean[0])
                if mean_luma < 90.0:
                    img = ImageOps.autocontrast(img, cutoff=1)
                    boost = 2.1 if mean_luma < 35.0 else (1.65 if mean_luma < 60.0 else 1.3)
                    img = ImageEnhance.Brightness(img).enhance(boost)
                    img = ImageEnhance.Contrast(img).enhance(1.15)
                img = ImageEnhance.Sharpness(img).enhance(1.25)
                img.save(image_path, format="JPEG", quality=92, optimize=True)
        except Exception:  # noqa: BLE001
            pass

    def take_photo(
        self,
        filename: str | None = None,
        camera_id: str | None = None,
        auto_flash: bool | None = None,
        enhance: bool = True,
    ) -> Path | None:
        """Toma una foto con la cámara trasera (0) o frontal (1), con mejora nocturna automática."""
        cam = str(camera_id if camera_id is not None else self.camera_id)
        target = self.tmp_dir / (filename or f"photo_{int(time.time())}.jpg")
        if target.exists():
            target.unlink()

        use_auto_flash = self.auto_flash_at_night if auto_flash is None else auto_flash
        flashed = False
        if use_auto_flash and cam == "0" and self.is_dark():
            self.set_torch(True)
            flashed = True
            if not self.simulated:
                time.sleep(0.35)

        try:
            if self.simulated:
                target.write_bytes(
                    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
                )
                return target

            ok, _ = self._run(["termux-camera-photo", "-c", cam, str(target)], timeout=25)
            if ok and target.exists() and target.stat().st_size > 0:
                if enhance:
                    self.enhance_photo(target)
                return target
            return None
        finally:
            if flashed:
                self.set_torch(False)

    def set_torch(self, on: bool) -> bool:
        """Enciende o apaga el flash LED trasero."""
        if self.simulated:
            return True
        ok, _ = self._run(["termux-torch", "on" if on else "off"], timeout=5)
        return ok

    def set_max_volume(self) -> bool:
        """Sube el volumen multimedia al máximo para alertas y megáfono."""
        if self.simulated:
            return True
        ok, _ = self._run(["termux-volume", "music", "15"], timeout=5)
        return ok

    def play_audio_file(self, audio_path: Path) -> bool:
        """
        Reproduce una nota de voz de Telegram (OGG/M4A/MP3) por el parlante del Moto G9 Play
        a volumen máximo usando ffmpeg -> MP3 + termux-media-player.
        """
        if not audio_path.exists():
            return False
        if self.simulated:
            return True

        self.set_max_volume()
        play_target = audio_path
        if audio_path.suffix.lower() != ".mp3" and shutil.which("ffmpeg"):
            mp3_path = self.tmp_dir / f"megaphone_{int(time.time())}.mp3"
            ok_conv, _ = self._run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(audio_path), "-b:a", "128k", str(mp3_path)],
                timeout=20,
            )
            if ok_conv and mp3_path.exists() and mp3_path.stat().st_size > 0:
                play_target = mp3_path

        self._run(["termux-media-player", "stop"], timeout=5)
        ok, _ = self._run(["termux-media-player", "play", str(play_target)], timeout=10)
        return ok

    def vibrate(self, duration_ms: int = 300) -> bool:
        if self.simulated:
            return True
        ok, _ = self._run(["termux-vibrate", "-d", str(duration_ms), "-f"], timeout=5)
        return ok

    def speak(self, text: str) -> bool:
        """Habla en voz alta por el parlante del Moto G9 Play."""
        clean_text = text.replace("\n", " ").strip()[:600]
        if not clean_text:
            return False
        if self.simulated:
            return True
        self.set_max_volume()
        ok, _ = self._run(
            ["termux-tts-speak", "-l", self.tts_language, clean_text],
            timeout=30,
        )
        return ok

    def trigger_deterrent(
        self,
        message: str = "Atención. Movimiento detectado. Grabación de seguridad en curso.",
        flashes: int = 6,
    ) -> bool:
        """Activa sirena hablada + estroboscópico con el flash LED + vibración."""
        self.vibrate(600)
        # Dispara el aviso hablado en paralelo al parpadeo si no es simulado
        if not self.simulated:
            try:
                subprocess.Popen(
                    ["termux-tts-speak", "-l", self.tts_language, message[:400]],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                pass

        for _ in range(max(1, min(flashes, 12))):
            self.set_torch(True)
            time.sleep(0.18 if not self.simulated else 0.01)
            self.set_torch(False)
            time.sleep(0.15 if not self.simulated else 0.01)

        if self.simulated:
            self.speak(message)
        return True

    def record_audio(self, seconds: int = 6, filename: str | None = None) -> Path | None:
        """Graba audio del micrófono en formato M4A (AAC)."""
        target = self.tmp_dir / (filename or f"audio_{int(time.time())}.m4a")
        if target.exists():
            target.unlink()

        if self.simulated:
            target.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
            return target

        self._run(["termux-microphone-record", "-q"], timeout=5)
        ok, _ = self._run(
            [
                "termux-microphone-record",
                "-f",
                str(target),
                "-l",
                str(seconds),
                "-e",
                "aac",
                "-r",
                "16000",
                "-c",
                "1",
            ],
            timeout=10,
        )
        if not ok:
            return None

        time.sleep(seconds + 1.2)
        self._run(["termux-microphone-record", "-q"], timeout=5)
        if target.exists() and target.stat().st_size > 0:
            return target
        return None

    def ping_host(self, ip: str, timeout_sec: int = 2) -> bool:
        """Verifica si un dispositivo (ej. tu celular principal) responde en la red Wi-Fi."""
        ip = ip.strip()
        if not ip:
            return False
        if self.simulated:
            return True
        ok, _ = self._run(["ping", "-c", "1", "-W", str(timeout_sec), ip], timeout=timeout_sec + 3)
        return ok

    def read_sensors(self, sensor_keywords: list[str] | None = None) -> dict[str, Any]:
        """Lee sensores físicos (acelerómetro, luz ambiental, proximidad)."""
        if self.simulated:
            return {
                "accelerometer": [0.05, 0.02, 9.81],
                "light": [145.0],
                "simulated": True,
            }

        keywords = sensor_keywords or ["accelerometer", "light"]
        results: dict[str, Any] = {}
        for kw in keywords:
            ok, out = self._run(["termux-sensor", "-s", kw, "-n", "1"], timeout=10)
            if ok and out:
                try:
                    data = json.loads(out)
                    for name, payload in data.items():
                        results[name] = payload.get("values", payload)
                except json.JSONDecodeError:
                    results[kw] = out
        return results

    def read_accelerometer_sample(self) -> tuple[float, float, float] | None:
        """Lee una muestra rápida (x, y, z) del acelerómetro en m/s²."""
        if self.simulated:
            return (0.01, 0.02, 9.81)
        ok, out = self._run(["termux-sensor", "-s", "accelerometer", "-n", "1"], timeout=6)
        if not ok or not out:
            return None
        try:
            data = json.loads(out)
            for payload in data.values():
                vals = payload.get("values")
                if isinstance(vals, list) and len(vals) >= 3:
                    return (float(vals[0]), float(vals[1]), float(vals[2]))
        except Exception:  # noqa: BLE001
            return None
        return None

    def upload_to_gdrive(self, file_path: Path, remote_base: str, subfolder: str = "") -> tuple[bool, str]:
        """
        Sube un archivo en segundo plano a Google Drive usando rclone.
        remote_base ejemplo: 'gdrive:MotoSentinel'
        Organiza automáticamente por fecha: gdrive:MotoSentinel/YYYY-MM-DD/<subfolder>/
        """
        remote_base = remote_base.strip().rstrip("/")
        if not remote_base or not file_path.exists():
            return False, "Sin remoto configurado o archivo inexistente"

        date_folder = time.strftime("%Y-%m-%d")
        dest = f"{remote_base}/{date_folder}"
        if subfolder:
            dest = f"{dest}/{subfolder.strip('/')}"

        if self.simulated:
            return True, f"{dest}/{file_path.name} (simulado)"

        if shutil.which("rclone") is None:
            return False, "rclone no está instalado (pkg install -y rclone)"

        ok, out = self._run(["rclone", "copy", str(file_path), dest], timeout=90)
        if ok:
            return True, f"{dest}/{file_path.name}"
        return False, out or "Error al subir con rclone"

    def cleanup_temp(self, max_age_sec: int = 3600) -> None:
        """Elimina fotos/audios temporales antiguos para no llenar los 64 GB."""
        now = time.time()
        for item in self.tmp_dir.glob("*"):
            try:
                if item.is_file() and (now - item.stat().st_mtime) > max_age_sec:
                    item.unlink()
            except OSError:
                pass
