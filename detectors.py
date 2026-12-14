"""
Detectores locales (híbridos) que corren en el Snapdragon 662 sin gastar API.
Solo disparan llamadas a Gemini cuando ocurre un evento real.
"""

from __future__ import annotations

import math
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

        # Fallback sin Pillow: cambio porcentual del tamaño JPEG
        size = image_path.stat().st_size
        if self._last_size is None:
            self._last_size = size
            return False, 0.0
        pct_diff = abs(size - self._last_size) / max(self._last_size, 1) * 100.0
        self._last_size = size
        return pct_diff >= self.threshold, round(pct_diff, 2)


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
        # Ajuste muy suave de la línea base para compensar deriva térmica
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
