#!/usr/bin/env bash
# Instala a pagina de configuracao em https://DOMINIO/avisos/ (e troca a senha, se rodar de novo).
# Uso, como root: bash painel.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Rode com sudo."; exit 1; }
cd /opt/avisa-email
RAIZ=/var/www/jotalle/backend/public   # site que ja tem dominio e HTTPS nesta VPS

SITE=$(grep -lE "^\s*root\s+$RAIZ;" /etc/nginx/sites-enabled/* 2>/dev/null | head -1 || true)
[ -n "$SITE" ] || { echo "Nao achei o site do Jotalle no Nginx. Nada foi alterado."; exit 1; }
SITE=$(readlink -f "$SITE")
grep -qE "^\s*listen\s.*443" "$SITE" || { echo "O site esta sem HTTPS. Rode o certbot antes. Nada foi alterado."; exit 1; }

while :; do
  read -rsp "Crie a senha da pagina (minimo 10 caracteres): " S1 </dev/tty; echo
  read -rsp "Repita a senha: " S2 </dev/tty; echo
  if [ "$S1" != "$S2" ]; then echo "As senhas nao batem."; elif [ ${#S1} -lt 10 ]; then echo "Senha curta."; else break; fi
done

bash instalar.sh
printf '%s\n' "$S1" | runuser -u avisaemail -- venv/bin/python painel.py --senha
unset S1 S2
grep -q '^ATIVO=' config.env || echo 'ATIVO=nao' >> config.env

cp avisa-email-painel.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable avisa-email avisa-email-painel
systemctl restart avisa-email avisa-email-painel

cp nginx-avisos.conf /etc/nginx/snippets/avisa-email.conf
if ! grep -q 'snippets/avisa-email.conf' "$SITE"; then
  COPIA="/root/nginx-jotalle-$(date +%Y%m%d-%H%M%S).conf"
  cp "$SITE" "$COPIA"
  sed -i -E "s|^(\s*)root\s+$RAIZ;|&\n\1include snippets/avisa-email.conf;|" "$SITE"
  if ! nginx -t; then
    cp "$COPIA" "$SITE"
    echo "O Nginx recusou a mudanca. Voltei ao arquivo original."; exit 1
  fi
  echo "Copia do Nginx original: $COPIA"
fi
nginx -t -q && systemctl reload nginx
DOMINIO=$(sed -nE 's/^\s*server_name\s+([^ ;]+).*/\1/p' "$SITE" | head -1)
echo "Pronto: https://$DOMINIO/avisos/"
