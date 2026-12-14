"""
Detectores locales (híbridos) que corren en el Snapdragon 662 sin gastar API.
Solo disparan llamadas a Gemini cuando ocurre un evento real.
"""

from __future__ import annotations

import array
import math
import shutil
import subprocess
from pathlib import Path

try:
    from PIL import Image, ImageChops, ImageStat

    HAS_PIL = True
except ImportError:
    HAS_PIL = False


class LocalMotionDetector:
    """Detecta movimiento comparando dos fotos localmente en baja resolución."""

    def __init__(self, threshold: float = 18.0) -> None:
        self.threshold = threshold
        self._last_thumb: "Image.Image | None" = None
        self._last_size: int | None = None

    def check_motion(self, image_path: Path) -> tuple[bool, float]:
        """
        Devuelve (hay_movimiento, puntaje).
        Usa Pillow en 160x120 escala de grises (toma <15ms en Snapdragon 662).
        Si Pillow no está instalado, usa un fallback por variación de tamaño de archivo.
        """
        if not image_path.exists():
            return False, 0.0

        if HAS_PIL:
            try:
                with Image.open(image_path) as img:
                    thumb = img.convert("L").resize((160, 120))
                if self._last_thumb is None:
                    self._last_thumb = thumb
                    return False, 0.0

                diff = ImageChops.difference(self._last_thumb, thumb)
                stat = ImageStat.Stat(diff)
                score = float(stat.mean[0])
                self._last_thumb = thumb
                return score >= self.threshold, round(score, 2)
            except Exception:  # noqa: BLE001
                return False, 0.0

        size = image_path.stat().st_size
        if self._last_size is None:
            self._last_size = size
            return False, 0.0
        pct_diff = abs(size - self._last_size) / max(self._last_size, 1) * 100.0
        self._last_size = size
        return pct_diff >= self.threshold, round(pct_diff, 2)


class LocalAcousticDetector:
    """Detecta picos de ruido fuerte (golpes, ladridos, alarmas, vidrios) localmente."""

    def __init__(self, threshold_db: float = -22.0) -> None:
        self.threshold_db = threshold_db
        self._has_ffmpeg = shutil.which("ffmpeg") is not None

    @staticmethod
    def compute_rms_dbfs(pcm_s16le: bytes) -> float:
        """Calcula el nivel RMS en dBFS (-96 a 0 dB) de audio PCM 16-bit signed."""
        if len(pcm_s16le) < 2:
            return -96.0
        samples = array.array("h")
        samples.frombytes(pcm_s16le[: len(pcm_s16le) - (len(pcm_s16le) % 2)])
        if not samples:
            return -96.0
        mean_sq = sum(s * s for s in samples) / len(samples)
        rms = math.sqrt(mean_sq)
        if rms <= 0.5:
            return -96.0
        return round(20.0 * math.log10(rms / 32768.0), 2)

    def check_audio(self, audio_path: Path) -> tuple[bool, float]:
        """
        Analiza el clip localmente usando ffmpeg -> PCM 16-bit.
        Devuelve (hay_ruido_fuerte, nivel_dbfs).
        """
        if not audio_path.exists():
            return False, -96.0

        if not self._has_ffmpeg:
            return False, -96.0

        try:
            proc = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    str(audio_path),
                    "-f",
                    "s16le",
                    "-ac",
                    "1",
                    "-ar",
                    "8000",
                    "-",
                ],
                capture_output=True,
                timeout=12,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout:
                return False, -96.0
            db = self.compute_rms_dbfs(proc.stdout)
            return db >= self.threshold_db, db
        except Exception:  # noqa: BLE001
            return False, -96.0


class PresenceTracker:
    """
    Rastrea si tu celular principal está en casa (por ping Wi-Fi).
    Evita falsos disparos exigiendo N fallos seguidos antes de marcar 'fuera de casa'.
    """

    def __init__(self, miss_threshold: int = 3) -> None:
        self.miss_threshold = max(1, miss_threshold)
        self.is_home: bool | None = None
        self._misses = 0

    def update(self, reachable: bool) -> str | None:
        """
        Devuelve:
          - 'left' si acabas de salir de casa (auto-armar)
          - 'arrived' si acabas de llegar a casa (auto-desarmar)
          - None si no hubo cambio de estado
        """
        if reachable:
            self._misses = 0
            if self.is_home is False:
                self.is_home = True
                return "arrived"
            self.is_home = True
            return None

        self._misses += 1
        if self.is_home is None:
            if self._misses >= self.miss_threshold:
                self.is_home = False
                return "left"
            return None

        if self.is_home is True and self._misses >= self.miss_threshold:
            self.is_home = False
            return "left"

        return None


class LocalSeismicDetector:
    """Detecta picos de vibración / sismo usando la magnitud del acelerómetro."""

    GRAVITY = 9.81

    def __init__(self, threshold_ms2: float = 1.8) -> None:
        self.threshold_ms2 = threshold_ms2
        self._baseline: float | None = None

    def check_sample(self, xyz: tuple[float, float, float]) -> tuple[bool, float]:
        """
        Calcula la desviación respecto a la gravedad/línea base local.
        Devuelve (alerta_vibracion, delta_ms2).
        """
        x, y, z = xyz
        magnitude = math.sqrt(x * x + y * y + z * z)
        if self._baseline is None:
            self._baseline = magnitude
            return False, 0.0

        delta = abs(magnitude - self._baseline)
        self._baseline = 0.95 * self._baseline + 0.05 * magnitude
        return delta >= self.threshold_ms2, round(delta, 3)


class BatteryGuardian:
    """Vigila temperatura y carga 24/7 para evitar que la batería se hinche."""

    def __init__(
        self,
        max_temp_c: float = 42.0,
        high_pct: int = 85,
        low_pct: int = 20,
    ) -> None:
        self.max_temp_c = max_temp_c
        self.high_pct = high_pct
        self.low_pct = low_pct
        self._last_alert_key: str | None = None

    def evaluate(self, status: dict) -> str | None:
        """Devuelve un mensaje de alerta si hay riesgo térmico o de carga."""
        if "error" in status:
            return None

        temp = float(status.get("temperature", 0.0))
        pct = int(status.get("percentage", 50))
        charging = status.get("status") == "CHARGING"

        if temp >= self.max_temp_c:
            key = "overheat"
            if self._last_alert_key != key:
                self._last_alert_key = key
                return (
                    f"⚠️ ALERTA TÉRMICA: La batería del Moto G9 Play llegó a {temp:.1f} °C "
                    f"(batería {pct}%). Considera desconectar el cargador o pausar la cámara."
                )
            return None

        if charging and pct >= self.high_pct:
            key = "high_charge"
            if self._last_alert_key != key:
                self._last_alert_key = key
                return (
                    f"🔋 Batería al {pct}% cargando ({temp:.1f} °C). "
                    "Tip: desconecta el cargador (o apaga el enchufe inteligente) para cuidar la batería."
                )
            return None

        if not charging and pct <= self.low_pct:
            key = "low_charge"
            if self._last_alert_key != key:
                self._last_alert_key = key
                return f"🪫 Batería baja ({pct}%). Conecta el cargador del Moto G9 Play."
            return None

        self._last_alert_key = None
        return None
