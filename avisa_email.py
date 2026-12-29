#!/usr/bin/env python3
"""Avisa em um grupo do WhatsApp (Evolution API) quando chega e-mail novo.

  venv/bin/python avisa_email.py --grupos   lista os grupos e seus IDs
  venv/bin/python avisa_email.py --teste    testa a caixa de e-mail e manda um aviso
  venv/bin/python avisa_email.py --ultimo   mostra na tela o aviso do ultimo e-mail
                                    filtrado e os links achados (nao envia)
  venv/bin/python avisa_email.py            fica rodando
"""
import email
import email.policy
import html
import io
import json
import logging
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from imapclient import IMAPClient

PASTA = os.path.dirname(os.path.abspath(__file__))
log = logging.getLogger("avisa-email")


def carregar_config():
    caminho = os.path.join(PASTA, "config.env")
    cfg = {}
    with open(caminho, encoding="utf-8") as f:
        for linha in f:
            linha = linha.strip()
            if linha and not linha.startswith("#") and "=" in linha:
                chave, valor = linha.split("=", 1)
                cfg[chave.strip()] = valor.strip()
    return cfg


def lista(cfg, chave):
    return [x.strip().lower() for x in cfg.get(chave, "").split(",") if x.strip()]


# ---------- WhatsApp ----------
def evolution(cfg, metodo, rota, corpo=None):
    url = "%s/%s/%s" % (cfg["EVOLUTION_URL"].rstrip("/"), rota,
                        urllib.parse.quote(cfg["EVOLUTION_INSTANCIA"]))
    if metodo == "GET":
        url += "?getParticipants=false"
    req = urllib.request.Request(
        url, method=metodo,
        data=json.dumps(corpo).encode() if corpo is not None else None,
        headers={"apikey": cfg["EVOLUTION_APIKEY"],
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        detalhe = e.read(500).decode("utf-8", "replace")
        raise RuntimeError("Evolution respondeu %s: %s" % (e.code, detalhe)) from None


def enviar(cfg, texto):
    corpo = {"number": cfg["GRUPO_ID"]}
    # sem previa: a Evolution nao abre o link de aceite para gerar miniatura
    if cfg.get("EVOLUTION_VERSAO", "2") == "1":
        corpo["textMessage"] = {"text": texto}
        corpo["options"] = {"linkPreview": False}
    else:
        corpo["text"] = texto
        corpo["linkPreview"] = False
    evolution(cfg, "POST", "message/sendText", corpo)


# ---------- E-mail ----------
def _byte(c):
    return c.encode("latin-1") if ord(c) < 256 else c.encode("cp1252")


def consertar(texto):
    """Corrige acentos quebrados: 'ApresentaÃ§Ã£o' vira 'Apresentação'."""
    def troca(m):
        try:
            return b"".join(_byte(c) for c in m.group()).decode("utf-8")
        except UnicodeError:
            return m.group()
    return re.sub("[\u00c2-\u00df][^\x00-\x7f\u00c0-\u00ff]", troca, texto)


def limpar(texto):
    return re.sub(r"\s+", " ", consertar(str(texto or ""))).strip()


def resumo(msg, tamanho=200):
    try:
        parte = msg.get_body(preferencelist=("plain", "html"))
        texto = parte.get_content() if parte else ""
        if parte and parte.get_content_type() == "text/html":
            texto = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", texto)
            texto = html.unescape(re.sub(r"(?s)<[^>]+>", " ", texto))
        texto = limpar(texto)
    except Exception:
        return ""
    return texto[:tamanho] + "..." if len(texto) > tamanho else texto


def passa_filtro(cfg, msg):
    remetentes = lista(cfg, "FILTRO_REMETENTES")
    assuntos = lista(cfg, "FILTRO_ASSUNTOS")
    de = limpar(msg["From"]).lower()
    assunto = limpar(msg["Subject"]).lower()
    if remetentes and not any(r in de for r in remetentes):
        return False
    if assuntos and not any(a in assunto for a in assuntos):
        return False
    return True


# ---------- Aviso de carga ----------
MESES = dict(jan=1, fev=2, mar=3, abr=4, mai=5, jun=6, jul=7, ago=8, set=9,
             out=10, nov=11, dez=12)
ACEITE = re.compile(r"aceit|accept|tender|respond", re.I)
IGNORAR = re.compile(r"recus|rejeit|reject|declin|unsubscribe|privac|"
                     r"\.(png|jpe?g|gif)(\?|$)", re.I)
URL = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def achar_links(msg):
    """Lista (endereco, texto do link, origem) do corpo e dos PDFs."""
    links = []
    for parte in msg.walk():
        tipo = parte.get_content_type()
        try:
            if tipo == "text/html":
                corpo = parte.get_content()
                for m in re.finditer(r"""(?is)<a\b[^>]*?href\s*=\s*["']?(https?://[^"'\s>]+)[^>]*>(.*?)</a>""", corpo):
                    rotulo = limpar(html.unescape(re.sub(r"<[^>]+>", " ", m[2])))
                    links.append((html.unescape(m[1]), rotulo, "e-mail"))
                texto = html.unescape(re.sub(r"<[^>]+>", " ", corpo))
                links += [(u.rstrip(".,;"), "", "e-mail") for u in URL.findall(texto)]
            elif tipo == "text/plain":
                links += [(u.rstrip(".,;"), "", "e-mail")
                          for u in URL.findall(parte.get_content())]
            elif tipo == "application/pdf" or (parte.get_filename() or "").lower().endswith(".pdf"):
                from pypdf import PdfReader
                for pag in PdfReader(io.BytesIO(parte.get_payload(decode=True))).pages:
                    for a in pag.get("/Annots") or []:
                        uri = (a.get_object().get("/A") or {}).get("/URI")
                        if uri and str(uri).lower().startswith("http"):
                            links.append((str(uri), "", "PDF"))
                    links += [(u.rstrip(".,;"), "", "PDF")
                              for u in URL.findall(pag.extract_text() or "")]
        except ImportError:
            log.warning("PDF nao lido: rode o instalar.sh")
        except Exception as e:
            log.warning("Nao consegui ler uma parte do e-mail: %s", e)
    vistos, unicos = set(), []
    for item in links:
        if item[0] not in vistos:
            vistos.add(item[0])
            unicos.append(item)
    return unicos


def link_aceite(links):
    bons = [l for l in links if not IGNORAR.search(l[0] + " " + l[1])]
    # primeiro pelo texto do link, depois pelo endereco; sem pista, nao chuta
    for campo in (1, 0):
        for l in bons:
            if ACEITE.search(l[campo]):
                return l[0]
    return None


def achar_prazo(texto):
    m = re.search(r"Resposta solicitada at\S*\s*(\d{1,2}) de (\w{3})\w*\.? de (\d{4}),? (\d{1,2}:\d{2})", texto, re.I)
    if m and m[2].lower() in MESES:
        return "%02d/%02d/%s %s" % (int(m[1]), MESES[m[2].lower()], m[3], m[4])
    m = re.search(r"Resposta solicitada at\S*\s*(.{5,30})", texto, re.I)
    return m[1].strip() if m else None


def aviso_carga(cfg, msg, numero):
    prazo = achar_prazo(resumo(msg, 100000))
    link = link_aceite(achar_links(msg)) or cfg.get("LINK_PORTAL")
    return "\n".join([
        "🚚 *Nova carga: %s*" % numero,
        "⏰ *Responder até:* " + (prazo or "não encontrado, veja o e-mail"),
        "✅ *Aceitar a carga:* " + (link or "link não encontrado, veja o e-mail")])


def montar_aviso(cfg, msg):
    carga = re.search(r"carga emitida\D*(\d+)", limpar(msg["Subject"]), re.I)
    if carga:
        return aviso_carga(cfg, msg, carga[1])
    linhas = ["📧 *Novo e-mail*",
              "*De:* " + (limpar(msg["From"]) or "(sem remetente)"),
              "*Assunto:* " + (limpar(msg["Subject"]) or "(sem assunto)")]
    if cfg.get("MOSTRAR_RESUMO", "sim").lower() == "sim":
        r = resumo(msg)
        if r:
            linhas += ["", r]
    return "\n".join(linhas)


def conectar(cfg):
    cx = IMAPClient(cfg["IMAP_SERVIDOR"], port=int(cfg.get("IMAP_PORTA", "993")),
                    ssl=True, ssl_context=ssl.create_default_context(), timeout=60)
    cx.login(cfg["IMAP_USUARIO"], cfg["IMAP_SENHA"])
    # somente leitura: nao marca nada como lido
    return cx, cx.select_folder(cfg.get("IMAP_PASTA", "INBOX"), readonly=True)


# ---------- Controle do que ja foi avisado ----------
ARQ_ESTADO = os.path.join(PASTA, "estado.json")


def ler_estado():
    try:
        with open(ARQ_ESTADO) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def salvar_estado(validade, uid):
    tmp = ARQ_ESTADO + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"uidvalidity": validade, "uid": uid}, f)
    os.replace(tmp, ARQ_ESTADO)


def processar_novos(cfg, cx, validade, ultimo):
    uids = sorted(u for u in cx.search(["UID", "%d:*" % (ultimo + 1)]) if u > ultimo)
    for uid in uids:
        dados = cx.fetch([uid], ["BODY.PEEK[]<0.10000000>"]).get(uid, {})
        bruto = next((v for k, v in dados.items() if k.startswith(b"BODY[")), None)
        if bruto:
            msg = email.message_from_bytes(bruto, policy=email.policy.default)
            if passa_filtro(cfg, msg):
                enviar(cfg, montar_aviso(cfg, msg))
                log.info("Aviso enviado (e-mail %s)", uid)
        # so avanca depois do envio: se falhar, tenta de novo
        ultimo = uid
        salvar_estado(validade, ultimo)
    return ultimo


def vigiar(cfg):
    cx, info = conectar(cfg)
    try:
        validade = info[b"UIDVALIDITY"]
        estado = ler_estado()
        if estado and estado["uidvalidity"] == validade:
            ultimo = estado["uid"]
        else:
            ultimo = max(cx.search(["ALL"]), default=0)  # ignora os antigos
            salvar_estado(validade, ultimo)
        tem_idle = cx.has_capability("IDLE")
        log.info("Conectado. Modo: %s", "instantaneo" if tem_idle else "a cada 20s")
        while True:
            ultimo = processar_novos(cfg, cx, validade, ultimo)
            if tem_idle:
                cx.idle()
                cx.idle_check(timeout=120)
                cx.idle_done()
            else:
                time.sleep(20)
                cx.noop()
    finally:
        try:
            cx.shutdown()
        except Exception:
            pass


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    cfg = carregar_config()
    if "--grupos" in sys.argv:
        for g in evolution(cfg, "GET", "group/fetchAllGroups"):
            print(g.get("id"), "-", g.get("subject"))
        return
    if "--ultimo" in sys.argv:
        cx, _ = conectar(cfg)
        for uid in sorted(cx.search(["ALL"]), reverse=True)[:300]:
            d = cx.fetch([uid], ["BODY.PEEK[HEADER]"])[uid][b"BODY[HEADER]"]
            if passa_filtro(cfg, email.message_from_bytes(d, policy=email.policy.default)):
                d = cx.fetch([uid], ["BODY.PEEK[]"])[uid][b"BODY[]"]
                msg = email.message_from_bytes(d, policy=email.policy.default)
                print(montar_aviso(cfg, msg))
                print("\nLinks achados:")
                for endereco, rotulo, origem in achar_links(msg):
                    print("- [%s] %s %s" % (origem, rotulo, endereco))
                break
        else:
            print("Nenhum e-mail passou no filtro (ultimos 300).")
        cx.logout()
        return
    if "--teste" in sys.argv:
        cx, _ = conectar(cfg)
        cx.logout()
        print("E-mail: OK")
        enviar(cfg, "✅ Teste: os avisos de e-mail vão chegar neste grupo.")
        print("WhatsApp: OK")
        return
    espera = 5
    while True:
        inicio = time.time()
        try:
            vigiar(cfg)
        except Exception as e:
            if time.time() - inicio > 300:
                espera = 5
            log.error("Falha: %s. Tentando de novo em %ss", e, espera)
            time.sleep(espera)
            espera = min(espera * 2, 300)


if __name__ == "__main__":
    main()
