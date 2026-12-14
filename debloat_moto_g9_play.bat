@echo off
REM ======================================================================
REM Limpieza segura (Debloat) para Motorola Moto G9 Play via ADB
REM - Elimina redes sociales y bloatware que consumen RAM/bateria/calor
REM - MANTIENE intactos: Termux, Termux:API, Termux:Boot, Voz TTS y Android
REM - 100%% reversible (usa pm uninstall --user 0, no requiere root)
REM ======================================================================

echo Verificando conexion ADB...
adb devices
echo.
echo Eliminando apps innecesarias (si alguna no existe, simplemente la salta)...

for %%P in (
    com.facebook.katana
    com.facebook.system
    com.facebook.appmanager
    com.facebook.services
    com.instagram.android
    com.spotify.music
    com.brave.browser
    com.google.android.youtube
    com.google.android.apps.youtube.music
    com.google.android.videos
    com.google.android.apps.tachyon
    com.google.android.apps.meetings
    com.google.android.gm
    com.google.android.apps.docs
    com.google.android.apps.photos
    com.google.android.apps.maps
    com.google.android.apps.wellbeing
    com.google.android.apps.podcasts
    com.google.android.apps.books
    com.google.android.calendar
    com.google.android.keep
    com.motorola.moto
    com.motorola.help
    com.motorola.genie
    com.motorola.gamemode
    com.motorola.fmplayer
    com.motorola.demo
    com.motorola.ccc.notification
    com.motorola.brapps
) do (
    echo [Limpiando] %%P
    adb shell pm uninstall --user 0 %%P 2>nul
)

echo.
echo Optimizando rendimiento (desactivando animaciones y brillo al minimo)...
adb shell settings put global window_animation_scale 0
adb shell settings put global transition_animation_scale 0
adb shell settings put global animator_duration_scale 0
adb shell settings put system screen_brightness 10

echo.
echo Reconfirmando permisos y sin ahorro de bateria para Termux...
adb shell dumpsys deviceidle whitelist +com.termux
adb shell dumpsys deviceidle whitelist +com.termux.api
adb shell dumpsys deviceidle whitelist +com.termux.boot

echo.
echo ======================================================================
echo LISTO! Tu Moto G9 Play quedo limpio y optimizado para MotoSentinel 24/7.
echo ======================================================================
pause
