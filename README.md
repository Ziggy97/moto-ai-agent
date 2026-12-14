# 🤖 MotoSentinel 24/7 — Agente IA Híbrido para Moto G9 Play

Convierte tu viejo **Motorola Moto G9 Play** (incluso con pantalla rota) en un **Agente de IA 24/7** con:
- 💬 **Chat inteligente por Telegram** (texto y notas de voz) con control real del hardware por lenguaje natural.
- 👁️ **Centinela de cámara híbrido**: detecta movimiento **localmente** en el Snapdragon 662 sin gastar API, y solo cuando algo se mueve le envía la foto a Gemini para describirlo y avisarte.
- 🎙️ **Asistente de voz manos libres**: escucha por el micrófono del Moto G9 Play y responde hablando por el parlante.
- 🌋 **Monitor sísmico / vibraciones** (acelerómetro local) + **Guardián térmico de batería** (alerta si supera 42 °C o llega al 85% cargando).

---

## Fase 1: Toma el control del Moto G9 Play sin sufrir con la pantalla rota

Como tu pantalla se ve parcialmente y el táctil funciona por zonas, solo necesitas configurarlo **una vez**:

1. **Conecta un mouse USB** al Moto G9 Play (con un adaptador USB-C OTG barato) **o** usa las zonas que responden del táctil.
2. Activa **Opciones de desarrollador**:
   - *Ajustes → Acerca del teléfono →* toca 7 veces **Número de compilación**.
   - *Ajustes → Sistema → Opciones para desarrolladores →* activa **Depuración por USB**.
3. En tu PC, instala **`scrcpy`** ([github.com/Genymobile/scrcpy](https://github.com/Genymobile/scrcpy)) y conecta el celular por cable USB:
   ```bash
   scrcpy --turn-screen-off
   ```
   ¡Listo! Ya ves y controlas tu Moto G9 Play completo desde el monitor de tu PC con tu teclado y mouse.

---

## Fase 2: Instala Termux (desde F-Droid, NO Google Play)

> ⚠️ **Importante:** La versión de Termux en Google Play está abandonada. Instala las 3 apps desde **F-Droid**:

1. Descarga e instala estas 3 apps en el Moto G9 Play (puedes bajar los APKs en tu PC e instalarlos con `adb install archivo.apk`):
   - **Termux** ([f-droid.org/packages/com.termux](https://f-droid.org/packages/com.termux/))
   - **Termux:API** ([f-droid.org/packages/com.termux.api](https://f-droid.org/packages/com.termux.api/))
   - **Termux:Boot** ([f-droid.org/packages/com.termux.boot](https://f-droid.org/packages/com.termux.boot/))
2. En Android, entra a *Ajustes → Aplicaciones → Termux:API → Permisos* y concede **Cámara**, **Micrófono** y **Ubicación**.
3. En *Ajustes → Batería → Optimización de batería*, pon **Termux** y **Termux:API** en **Sin restricciones** (para que Android no mate el agente en segundo plano).
4. Abre **Termux:Boot** una sola vez y ciérralo (necesario para que Android le permita autoarrancar).

---

## Fase 3: Consigue tus 2 claves gratuitas (toma 2 minutos)

1. **Google Gemini API Key (gratis):**
   - Entra a [aistudio.google.com/apikey](https://aistudio.google.com/apikey) y crea una API Key.
2. **Bot de Telegram + tu ID:**
   - En Telegram busca a **`@BotFather`**, envía `/newbot`, ponle nombre y copia el **Token**.
   - Busca a **`@userinfobot`**, envía `/start` y copia tu **Id** numérico (así nadie más podrá controlar tu celular).

---

## Fase 4: Instala y arranca MotoSentinel 24/7

Copia esta carpeta `moto-ai-agent` al celular (por `adb push moto-ai-agent /sdcard/Download/` o por SSH) y en **Termux** ejecuta:

```bash
termux-setup-storage
cp -r /sdcard/Download/moto-ai-agent ~/moto-ai-agent
cd ~/moto-ai-agent
bash install_termux.sh
```

Edita tus claves:
```bash
nano ~/moto-ai-agent/.env
```

Inícialo en modo prueba:
```bash
python agent.py
```

Si te llega el mensaje **`🟢 MotoSentinel 24/7 en línea`** en Telegram, ya puedes dejarlo corriendo en segundo plano 24/7:
```bash
bash ~/.termux/boot/start-motosentinel.sh
```

---

## Comandos y ejemplos de uso

Puedes escribirle o mandarle **notas de voz** en Telegram como si fuera una persona:
- *"Toma una foto con flash y dime si dejé la ventana abierta"*
- *"Prende la linterna"* / *"Apaga la linterna"*
- *"Di en voz alta que ya está listo el café"*
- *"Recuérdame en 20 minutos sacar la ropa"*
- *"¿Cómo está la batería y la temperatura?"*
- *"Activa el modo centinela"*

O comandos rápidos: `/foto`, `/centinela on`, `/escuchar 8`, `/hablar Hola`, `/linterna on`, `/estado`, `/ayuda`.

---

## Tip de seguridad para uso 24/7
No dejes el celular cargando al 100% permanentemente durante meses para evitar que la batería se hinche. El **Guardián de Batería** integrado te avisará automáticamente por Telegram cuando llegue al **85%** o si la temperatura sube de **42 °C**. Lo ideal es conectarlo a un enchufe inteligente temporizado (ej. cargar 2 horas al día).
