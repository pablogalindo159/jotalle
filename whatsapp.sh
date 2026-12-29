#!/usr/bin/env bash
# Instala a Evolution API (Docker) para o aviso de cargas e ja preenche o config.env.
# Uso, como root: bash whatsapp.sh. Pode rodar de novo: mantem as chaves e a conexao.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Rode com sudo."; exit 1; }
AVISO=/opt/avisa-email
EVO=/opt/avisa-evolution
cd "$AVISO"

if ! docker compose version >/dev/null 2>&1; then
  apt-get update -qq
  apt-get install -y docker.io docker-compose-v2
fi
systemctl enable --now docker

mkdir -p "$EVO"; chmod 700 "$EVO"
cp evolution/compose.yaml "$EVO/compose.yaml"
if [ ! -f "$EVO/.env" ]; then
  if ss -ltnH 'sport = :8088' | grep -q .; then echo "A porta 8088 ja esta em uso. Nada foi instalado."; exit 1; fi
  (umask 077; printf 'CHAVE=%s\nSENHA_BANCO=%s\n' "$(openssl rand -hex 24)" "$(openssl rand -hex 24)" > "$EVO/.env")
fi
cd "$EVO"
echo "Baixando a Evolution (pode levar alguns minutos)..."
docker compose pull -q
docker compose up -d

echo -n "Esperando a Evolution iniciar"
for i in $(seq 1 60); do
  if curl -s -o /dev/null -m 10 http://127.0.0.1:8088/instance/fetchInstances; then OK=1; break; fi
  echo -n .; sleep 3
done
echo
if [ -z "${OK:-}" ]; then
  echo "A Evolution nao respondeu. Ultimas linhas do registro:"
  docker compose logs --tail 25 api; exit 1
fi

cd "$AVISO"
sed -n 's/^CHAVE=//p' "$EVO/.env" | runuser -u avisaemail -- venv/bin/python -c '
import sys, avisa_email as av
av.salvar_config({"EVOLUTION_URL": "http://127.0.0.1:8088", "EVOLUTION_INSTANCIA": "cargas",
                  "EVOLUTION_VERSAO": "2", "EVOLUTION_APIKEY": sys.stdin.readline()})'
systemctl restart avisa-email-painel
echo "Pronto. Abra a pagina de avisos e toque em Conectar WhatsApp."
