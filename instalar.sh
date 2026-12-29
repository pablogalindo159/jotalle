#!/usr/bin/env bash
# Uso, como root, depois de clonar em /opt/avisa-email: bash instalar.sh
# Pode rodar de novo sem perder o config.env. Nao inicia o servico.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Rode com sudo."; exit 1; }
cd "$(dirname "$(readlink -f "$0")")"
[ "$PWD" = /opt/avisa-email ] || { echo "Clone em /opt/avisa-email."; exit 1; }

apt-get update -qq
apt-get install -y python3-venv
[ -x venv/bin/python ] || python3 -m venv venv
venv/bin/pip install -q -r requirements.txt
id avisaemail >/dev/null 2>&1 || useradd --system --no-create-home avisaemail
[ -f config.env ] || cp config.env.exemplo config.env
chown -R avisaemail: .
chmod 600 config.env
cp avisa-email.service /etc/systemd/system/
systemctl daemon-reload
echo "Instalado. Agora preencha: sudo nano /opt/avisa-email/config.env"
