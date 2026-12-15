"""
Cerebro IA multimodal usando la API REST de Google Gemini vía httpx
(cero dependencias pesadas de C/Rust para instalar sin errores en Termux).

Soporta:
- Chat con memoria corta
- Visión por cámara (analizar fotos del Moto G9 Play)
- Audio nativo (notas de voz de Telegram o vigilancia acústica del micrófono)
- Function Calling (linterna, cámara, parlante, sirena disuasiva, centinela, presencia, oído 24/7, recordatorios)
"""

from __future__ import annotations

import base64
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

SYSTEM_INSTRUCTION = (
    "Eres MotoSentinel, un agente de IA 24/7 que vive físicamente dentro de un celular "
    "Motorola Moto G9 Play reciclado. Eres útil, directo, ingenioso y hablas en español. "
    "Tienes acceso real a los sensores y periféricos del teléfono mediante herramientas: "
    "cámara trasera de 48 MP, flash/linterna, parlante (TTS), micrófono, acelerómetro, "
    "sensor de luz, estado de batería/temperatura, modo centinela de cámara, sirena + flash disuasivo, "
    "vigilancia acústica 24/7, auto-armado por presencia Wi-Fi y recordatorios. "
    "Cuando el usuario pida una acción física o activar/desactivar modos de vigilancia, "
    "usa siempre la herramienta correspondiente."
)

TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "take_photo_and_analyze",
        "description": "Toma una foto con la cámara del Moto G9 Play, la envía al usuario y responde qué se ve.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "question": {
                    "type": "STRING",
                    "description": "Qué buscar o describir en la foto (ej. 'describe qué ves').",
                },
                "use_flash": {
                    "type": "BOOLEAN",
                    "description": "Si debe encender brevemente el flash antes de tomar la foto.",
                },
            },
            "required": ["question"],
        },
    },
    {
        "name": "set_torch",
        "description": "Enciende o apaga la linterna (flash LED) del Moto G9 Play.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "on": {"type": "BOOLEAN", "description": "true para encender, false para apagar."}
            },
            "required": ["on"],
        },
    },
    {
        "name": "speak_aloud",
        "description": "Dice un mensaje en voz alta usando el parlante del Moto G9 Play.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "text": {"type": "STRING", "description": "Texto a decir en voz alta."}
            },
            "required": ["text"],
        },
    },
    {
        "name": "trigger_alarm",
        "description": "Dispara ahora mismo la sirena hablada + flash estroboscópico disuasivo.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "message": {
                    "type": "STRING",
                    "description": "Mensaje disuasivo opcional a decir en voz alta.",
                }
            },
        },
    },
    {
        "name": "toggle_deterrent",
        "description": "Activa o desactiva la sirena + flash automáticos cuando el centinela detecta una persona.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "enabled": {"type": "BOOLEAN", "description": "true para activar, false para desactivar."}
            },
            "required": ["enabled"],
        },
    },
    {
        "name": "toggle_sentinel",
        "description": "Activa o desactiva el modo centinela de cámara con detección local de movimiento.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "enabled": {"type": "BOOLEAN", "description": "true para activar, false para desactivar."}
            },
            "required": ["enabled"],
        },
    },
    {
        "name": "toggle_acoustic_monitor",
        "description": "Activa o desactiva la vigilancia acústica 24/7 (detecta ruidos fuertes, golpes, ladridos o alarmas).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "enabled": {"type": "BOOLEAN", "description": "true para activar, false para desactivar."}
            },
            "required": ["enabled"],
        },
    },
    {
        "name": "configure_presence",
        "description": "Activa/desactiva el auto-armado por presencia Wi-Fi y opcionalmente cambia la IP del celular principal.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "enabled": {"type": "BOOLEAN", "description": "true para activar, false para desactivar."},
                "target_ip": {"type": "STRING", "description": "IP local opcional del celular principal (ej. 192.168.1.45)."},
            },
            "required": ["enabled"],
        },
    },
    {
        "name": "get_device_status",
        "description": "Lee batería, temperatura, acelerómetro, luz ambiental, IP del panel web y estado de los modos 24/7.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "set_away_mode",
        "description": (
            "Activa o desactiva el Modo Fuera de Casa: cuando está activo envía 1 foto cada hora, "
            "filtra ruidos de calle y si detecta VOCES humanas graba 30 segundos de audio y los envía por Telegram."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "enabled": {"type": "BOOLEAN", "description": "true al salir de casa, false al regresar."}
            },
            "required": ["enabled"],
        },
    },
    {
        "name": "start_live_camera",
        "description": "Enciende temporalmente la cámara en vivo (panel web) por unos minutos o la apaga.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "enabled": {"type": "BOOLEAN", "description": "true para encender, false para apagar."},
                "minutes": {"type": "NUMBER", "description": "Minutos activa antes de apagarse sola (por defecto 5)."},
            },
            "required": ["enabled"],
        },
    },
    {
        "name": "enter_rest_mode",
        "description": (
            "Pone el Moto G9 Play en modo descanso: desactiva fotos horarias, centinela, detector de voces, "
            "alarma disuasiva, presencia, linterna y cámara en vivo, quedando en espera silenciosa."
        ),
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "schedule_reminder",
        "description": "Programa un recordatorio que avisará por Telegram y por voz en el parlante.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "minutes": {"type": "NUMBER", "description": "Minutos hasta el recordatorio."},
                "message": {"type": "STRING", "description": "Texto del recordatorio."},
            },
            "required": ["minutes", "message"],
        },
    },
]

ToolHandler = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


class GeminiBrain:
    """Cliente asíncrono ligero para Gemini con memoria y herramientas."""

    def __init__(self, api_key: str, model: str = "gemini-3.5-flash-lite") -> None:
        self.api_key = api_key
        self.model = model
        self.history: deque[dict[str, Any]] = deque(maxlen=16)
        self.client = httpx.AsyncClient(timeout=45.0)

    @property
    def _endpoint(self) -> str:
        return (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent"
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        resp = await self.client.post(
            self._endpoint,
            headers={"x-goog-api-key": self.api_key},
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _extract_parts(data: dict[str, Any]) -> list[dict[str, Any]]:
        candidates = data.get("candidates") or []
        if not candidates:
            return []
        return candidates[0].get("content", {}).get("parts", [])

    async def chat(
        self,
        user_text: str,
        tool_handler: ToolHandler | None = None,
        audio_path: Path | None = None,
        audio_mime: str = "audio/mp4",
    ) -> str:
        """Envía texto (y opcionalmente audio) a Gemini y ejecuta herramientas si las solicita."""
        parts: list[dict[str, Any]] = []
        if audio_path and audio_path.exists():
            b64 = base64.b64encode(audio_path.read_bytes()).decode("ascii")
            parts.append({"inline_data": {"mime_type": audio_mime, "data": b64}})
        if user_text:
            parts.append({"text": user_text})

        self.history.append({"role": "user", "parts": parts})
        history_len_before = len(self.history) - 1

        payload: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
            "contents": list(self.history),
            "tools": [{"function_declarations": TOOL_DECLARATIONS}],
        }

        try:
            data = await self._post(payload)
            model_parts = self._extract_parts(data)

            for _ in range(3):
                func_calls = [p["functionCall"] for p in model_parts if "functionCall" in p]
                if not func_calls or tool_handler is None:
                    break

                self.history.append({"role": "model", "parts": model_parts})
                response_parts: list[dict[str, Any]] = []
                for call in func_calls:
                    name = call["name"]
                    args = call.get("args") or {}
                    result = await tool_handler(name, args)
                    response_parts.append(
                        {
                            "functionResponse": {
                                "name": name,
                                "response": result,
                            }
                        }
                    )
                self.history.append({"role": "user", "parts": response_parts})
                payload["contents"] = list(self.history)
                data = await self._post(payload)
                model_parts = self._extract_parts(data)
        except Exception:
            while len(self.history) > history_len_before:
                self.history.pop()
            raise

        reply = "\n".join(p["text"] for p in model_parts if "text" in p).strip()
        if not reply:
            reply = "Listo."
        self.history.append({"role": "model", "parts": [{"text": reply}]})
        return reply

    async def analyze_image(self, image_path: Path, prompt: str) -> str:
        """Analiza una foto tomada por el Moto G9 Play sin contaminar el historial."""
        b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
        payload = {
            "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                        {"text": prompt},
                    ],
                }
            ],
        }
        data = await self._post(payload)
        parts = self._extract_parts(data)
        return "\n".join(p["text"] for p in parts if "text" in p).strip() or "No pude describir la imagen."

    async def analyze_audio(
        self, audio_path: Path, prompt: str, mime_type: str = "audio/mp4"
    ) -> str:
        """Analiza un clip de audio capturado por la vigilancia acústica sin contaminar el historial."""
        b64 = base64.b64encode(audio_path.read_bytes()).decode("ascii")
        payload = {
            "system_instruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inline_data": {"mime_type": mime_type, "data": b64}},
                        {"text": prompt},
                    ],
                }
            ],
        }
        data = await self._post(payload)
        parts = self._extract_parts(data)
        return "\n".join(p["text"] for p in parts if "text" in p).strip() or "No pude identificar el sonido."
