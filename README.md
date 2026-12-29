# Aviso de carga: e-mail -> WhatsApp

Vigia uma caixa IMAP e avisa em um grupo do WhatsApp (Evolution API) quando chega e-mail de carga, com número, prazo e link do portal. Independente do sistema de fotos (branch `main`).

```bash
sudo git clone -b avisa-email --single-branch https://github.com/pablogalindo159/jotalle /opt/avisa-email
sudo bash /opt/avisa-email/instalar.sh
sudo nano /opt/avisa-email/config.env
cd /opt/avisa-email
sudo -u avisaemail venv/bin/python avisa_email.py --grupos   # ID do grupo
sudo -u avisaemail venv/bin/python avisa_email.py --teste    # e-mail + mensagem no grupo
sudo -u avisaemail venv/bin/python avisa_email.py --ultimo   # mostra o aviso sem enviar
sudo systemctl enable --now avisa-email
```

Atualizar: `sudo -u avisaemail git -C /opt/avisa-email pull && sudo systemctl restart avisa-email`

O `config.env` tem senhas e não vai para o Git.
