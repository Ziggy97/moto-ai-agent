"""Pruebas unitarias para MotoSentinel 24/7 (sin requerir Android ni claves reales)."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from detectors import BatteryGuardian, LocalMotionDetector, LocalSeismicDetector
from hardware import MotoHardware


class TestDetectors(unittest.TestCase):
    def test_seismic_detector_triggers_on_spike(self) -> None:
        det = LocalSeismicDetector(threshold_ms2=1.5)
        # Línea base en reposo (~9.81 m/s²)
        alert, _ = det.check_sample((0.0, 0.0, 9.81))
        self.assertFalse(alert)
        alert, _ = det.check_sample((0.05, -0.02, 9.82))
        self.assertFalse(alert)
        # Sacudida fuerte
        alert, delta = det.check_sample((3.5, 2.0, 12.2))
        self.assertTrue(alert)
        self.assertGreaterEqual(delta, 1.5)

    def test_battery_guardian_alerts(self) -> None:
        guard = BatteryGuardian(max_temp_c=42.0, high_pct=85, low_pct=20)
        self.assertIsNone(guard.evaluate({"percentage": 50, "temperature": 30.0, "status": "DISCHARGING"}))
        # Sobrecalentamiento
        msg = guard.evaluate({"percentage": 60, "temperature": 43.5, "status": "CHARGING"})
        self.assertIsNotNone(msg)
        self.assertIn("43.5", msg)
        # No repite la misma alerta inmediatamente
        self.assertIsNone(guard.evaluate({"percentage": 61, "temperature": 43.6, "status": "CHARGING"}))
        # Vuelve a normal y luego alerta de batería baja
        self.assertIsNone(guard.evaluate({"percentage": 50, "temperature": 31.0, "status": "DISCHARGING"}))
        low_msg = guard.evaluate({"percentage": 18, "temperature": 30.0, "status": "DISCHARGING"})
        self.assertIsNotNone(low_msg)
        self.assertIn("18%", low_msg)

    def test_motion_detector_fallback_or_pil(self) -> None:
        det = LocalMotionDetector(threshold=10.0)
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "a.jpg"
            p2 = Path(td) / "b.jpg"
            try:
                from PIL import Image

                Image.new("RGB", (64, 64), (0, 0, 0)).save(p1)
                Image.new("RGB", (64, 64), (255, 255, 255)).save(p2)
            except ImportError:
                p1.write_bytes(b"a" * 100)
                p2.write_bytes(b"b" * 300)

            moved1, _ = det.check_motion(p1)
            self.assertFalse(moved1)
            moved2, score = det.check_motion(p2)
            self.assertTrue(moved2)
            self.assertGreaterEqual(score, 10.0)


class TestHardwareAndAgent(unittest.TestCase):
    def test_simulated_hardware(self) -> None:
        hw = MotoHardware()
        self.assertTrue(hw.simulated)
        batt = hw.get_battery_status()
        self.assertIn("percentage", batt)
        photo = hw.take_photo("test.jpg")
        self.assertIsNotNone(photo)
        self.assertTrue(photo.exists())
        self.assertTrue(hw.set_torch(True))
        self.assertTrue(hw.speak("Hola"))

    def test_agent_tool_calls(self) -> None:
        os.environ["GEMINI_API_KEY"] = "test_key"
        os.environ["TELEGRAM_BOT_TOKEN"] = "123:test_token"
        os.environ["ALLOWED_TELEGRAM_USER_ID"] = "999999"

        from agent import MotoSentinelAgent

        agent = MotoSentinelAgent()
        agent.tg.send_photo = AsyncMock()
        agent.tg.send_message = AsyncMock()
        agent.brain.analyze_image = AsyncMock(return_value="Veo un escritorio ordenado.")

        async def run_checks() -> None:
            res_torch = await agent.handle_tool_call("set_torch", {"on": True})
            self.assertTrue(res_torch["ok"])
            self.assertEqual(res_torch["torch"], "on")

            res_photo = await agent.handle_tool_call("take_photo_and_analyze", {"question": "¿Qué hay?"})
            self.assertTrue(res_photo["ok"])
            self.assertIn("escritorio", res_photo["description"])
            agent.tg.send_photo.assert_awaited_once()

            res_status = await agent.handle_tool_call("get_device_status", {})
            self.assertIn("battery", res_status)
            self.assertIn("sensors", res_status)

            await agent.brain.close()
            await agent.tg.close()

        asyncio.run(run_checks())


if __name__ == "__main__":
    unittest.main()
