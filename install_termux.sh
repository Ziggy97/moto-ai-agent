#!/data/data/com.termux/files/usr/bin/bash
# Instalador automático de MotoSentinel 24/7 (Nivel 1) para Motorola Moto G9 Play (Termux)
set -e

echo "=== 1. Actualizando paquetes de Termux ==="
pkg update -y && pkg upgrade -y -o Dpkg::Options::="--force-confnew"

echo "=== 2. Instalando Python, Pillow, ffmpeg, cloudflared, rclone, Termux:API, OpenSSH y tmux ==="
pkg install -y python python-pillow ffmpeg cloudflared rclone termux-api openssh tmux

echo "=== 3. Instalando httpx (cliente ligero sin compilación C/Rust) ==="
pip install --upgrade pip httpx

echo "=== 4. Preparando archivo .env ==="
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ ! -f "$SCRIPT_DIR/.env" ]; then
    cp "$SCRIPT_DIR/config.example.env" "$SCRIPT_DIR/.env"
    echo "Se creó $SCRIPT_DIR/.env — edítalo con tus claves antes de iniciar."
fi

echo "=== 5. Configurando arranque automático 24/7 (Termux:Boot) ==="
mkdir -p "$HOME/.termux/boot"
cat > "$HOME/.termux/boot/start-motosentinel.sh" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
termux-wake-lock
sshd
sleep 10
tmux new-session -d -s motosentinel "cd $SCRIPT_DIR && python agent.py >> $SCRIPT_DIR/agent.log 2>&1"
EOF
chmod +x "$HOME/.termux/boot/start-motosentinel.sh"

echo ""
echo "✅ Instalación completa."
echo "Próximos pasos:"
echo "  1) Edita tus claves: nano $SCRIPT_DIR/.env"
echo "  2) Abre Termux:Boot una vez para habilitar el autoarranque."
echo "  3) Prueba manual: cd $SCRIPT_DIR && python agent.py"
echo "  4) Modo 24/7 en segundo plano: bash $HOME/.termux/boot/start-motosentinel.sh"
