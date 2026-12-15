"""Pruebas unitarias para MotoSentinel 24/7 Nivel 1 (sin requerir Android ni claves reales)."""

from __future__ import annotations

import array
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import httpx

from detectors import (
    BatteryGuardian,
    LocalAcousticDetector,
    LocalMotionDetector,
    LocalSeismicDetector,
    PresenceTracker,
)
from hardware import MotoHardware


class TestDetectors(unittest.TestCase):
    def test_seismic_detector_triggers_on_spike(self) -> None:
        det = LocalSeismicDetector(threshold_ms2=1.5)
        alert, _ = det.check_sample((0.0, 0.0, 9.81))
        self.assertFalse(alert)
        alert, _ = det.check_sample((0.05, -0.02, 9.82))
        self.assertFalse(alert)
        alert, delta = det.check_sample((3.5, 2.0, 12.2))
        self.assertTrue(alert)
        self.assertGreaterEqual(delta, 1.5)

    def test_acoustic_rms_dbfs(self) -> None:
        silence = array.array("h", [0] * 1000).tobytes()
        loud = array.array("h", [12000, -12000] * 500).tobytes()
        db_silence = LocalAcousticDetector.compute_rms_dbfs(silence)
        db_loud = LocalAcousticDetector.compute_rms_dbfs(loud)
        self.assertLess(db_silence, -80.0)
        self.assertGreater(db_loud, -12.0)

    def test_presence_tracker_transitions(self) -> None:
        tr = PresenceTracker(miss_threshold=3)
        self.assertIsNone(tr.update(True))
        self.assertTrue(tr.is_home)
        self.assertIsNone(tr.update(False))
        self.assertIsNone(tr.update(False))
        self.assertEqual(tr.update(False), "left")
        self.assertFalse(tr.is_home)
        self.assertEqual(tr.update(True), "arrived")
        self.assertTrue(tr.is_home)

    def test_battery_guardian_alerts(self) -> None:
        guard = BatteryGuardian(max_temp_c=42.0, high_pct=85, low_pct=20)
        self.assertIsNone(guard.evaluate({"percentage": 50, "temperature": 30.0, "status": "DISCHARGING"}))
        msg = guard.evaluate({"percentage": 60, "temperature": 43.5, "status": "CHARGING"})
        self.assertIsNotNone(msg)
        self.assertIn("43.5", msg)
        self.assertIsNone(guard.evaluate({"percentage": 61, "temperature": 43.6, "status": "CHARGING"}))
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


class TestHardwareAgentAndDashboard(unittest.TestCase):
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
        self.assertTrue(hw.trigger_deterrent("Alerta de prueba", flashes=2))
        self.assertTrue(hw.is_dark(lux_override=5.0))
        self.assertFalse(hw.is_dark(lux_override=120.0))
        self.assertTrue(hw.is_dark(hour_override=22))
        self.assertFalse(hw.is_dark(hour_override=14))

    def test_agent_level1_tools_and_web_dashboard(self) -> None:
        os.environ["GEMINI_API_KEY"] = "test_key"
        os.environ["TELEGRAM_BOT_TOKEN"] = "123:test_token"
        os.environ["ALLOWED_TELEGRAM_USER_ID"] = "999999"
        os.environ["WEB_DASHBOARD_PORT"] = "18089"

        from agent import MotoSentinelAgent

        agent = MotoSentinelAgent()
        agent.tg.send_photo = AsyncMock()
        agent.tg.send_message = AsyncMock()
        agent.brain.analyze_image = AsyncMock(return_value="[PERSONA] Veo a alguien entrando.")

        async def run_checks() -> None:
            # 1. Herramientas Nivel 1
            res_det = await agent.handle_tool_call("toggle_deterrent", {"enabled": True})
            self.assertTrue(res_det["deterrent_enabled"])

            res_ac = await agent.handle_tool_call("toggle_acoustic_monitor", {"enabled": True})
            self.assertTrue(res_ac["acoustic_monitor"])

            res_pres = await agent.handle_tool_call(
                "configure_presence", {"enabled": True, "target_ip": "192.168.1.50"}
            )
            self.assertTrue(res_pres["presence_enabled"])
            self.assertEqual(res_pres["presence_target_ip"], "192.168.1.50")

            res_alarm = await agent.handle_tool_call("trigger_alarm", {"message": "Prueba"})
            self.assertTrue(res_alarm["ok"])

            # Modo Fuera de Casa (/salir y /volvi)
            res_away_on = await agent.handle_tool_call("set_away_mode", {"enabled": True})
            self.assertTrue(res_away_on["away_mode"])
            self.assertTrue(agent.acoustic_enabled)
            await asyncio.sleep(0.05)

            res_away_off = await agent.handle_tool_call("set_away_mode", {"enabled": False})
            self.assertFalse(res_away_off["away_mode"])
            self.assertFalse(agent.acoustic_enabled)

            # 2. Cámara en vivo bajo demanda (/vivo) con token de seguridad
            res_live = await agent.handle_tool_call(
                "start_live_camera", {"enabled": True, "minutes": 5}
            )
            self.assertTrue(res_live["live_camera"])
            token = agent.web.access_token
            async with httpx.AsyncClient() as client:
                # Sin token debe rechazar con 403
                r_denied = await client.get("http://127.0.0.1:18089/")
                self.assertEqual(r_denied.status_code, 403)

                # Con token debe permitir acceso
                r_html = await client.get(f"http://127.0.0.1:18089/?key={token}")
                self.assertEqual(r_html.status_code, 200)
                self.assertIn("MotoSentinel", r_html.text)

                r_status = await client.get(f"http://127.0.0.1:18089/api/status?key={token}")
                self.assertEqual(r_status.status_code, 200)
                data = r_status.json()
                self.assertTrue(data["deterrent_enabled"])

                r_act = await client.post(f"http://127.0.0.1:18089/api/action/sentinel?key={token}")
                self.assertEqual(r_act.status_code, 200)
                self.assertTrue(agent.sentinel_enabled)

            res_live_off = await agent.handle_tool_call("start_live_camera", {"enabled": False})
            self.assertFalse(res_live_off["live_camera"])

            # 3. Modo descanso (/descansar)
            res_rest = await agent.handle_tool_call("enter_rest_mode", {})
            self.assertTrue(res_rest["resting"])
            self.assertFalse(agent.away_mode)
            self.assertFalse(agent.sentinel_enabled)
            self.assertFalse(agent.acoustic_enabled)
            self.assertFalse(agent.deterrent_enabled)
            await agent.brain.close()
            await agent.tg.close()

        asyncio.run(run_checks())


if __name__ == "__main__":
    unittest.main()
