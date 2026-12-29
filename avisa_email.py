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


ARQ_CONFIG = os.path.join(PASTA, "config.env")
ARQ_STATUS = os.path.join(PASTA, "status.json")
OBRIGATORIOS = ["IMAP_SERVIDOR", "IMAP_USUARIO", "IMAP_SENHA", "EVOLUTION_URL",
                "EVOLUTION_INSTANCIA", "EVOLUTION_APIKEY", "GRUPO_ID"]


def gravar(caminho, texto):
    """Troca o arquivo de uma vez, legivel so pelo dono."""
    fd = os.open(caminho + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(texto)
    os.replace(caminho + ".tmp", caminho)


def salvar_config(novos):
    """Atualiza as chaves no config.env, mantendo comentarios e ordem."""
    novos = {k: re.sub(r"[\r\n]+", " ", v).strip() for k, v in novos.items()}
    with open(ARQ_CONFIG, encoding="utf-8") as f:
        linhas = f.read().splitlines()
    for i, linha in enumerate(linhas):
        chave = linha.split("=", 1)[0].strip()
        if "=" in linha and chave in novos:
            linhas[i] = "%s=%s" % (chave, novos.pop(chave))
    linhas += ["%s=%s" % kv for kv in novos.items()]
    gravar(ARQ_CONFIG, "\n".join(linhas) + "\n")


def versao_config():
    return os.stat(ARQ_CONFIG).st_mtime_ns


def marcar(situacao, detalhe=""):
    """Situacao mostrada na pagina de configuracao."""
    gravar(ARQ_STATUS, json.dumps({"situacao": situacao, "detalhe": detalhe, "hora": time.time()}))


def carregar_config():
    cfg = {}
    with open(ARQ_CONFIG, encoding="utf-8") as f:
        for linha in f:
            linha = linha.strip()
            if linha and not linha.startswith("#") and "=" in linha:
                chave, valor = linha.split("=", 1)
                cfg[chave.strip()] = valor.strip()
    return cfg


def lista(cfg, chave):
    return [x.strip().lower() for x in cfg.get(chave, "").split(",") if x.strip()]


# ---------- WhatsApp ----------
class ErroEvolution(RuntimeError):
    def __init__(self, codigo, detalhe):
        super().__init__("Evolution respondeu %s: %s" % (codigo, detalhe))
        self.codigo = codigo


def evolution(cfg, metodo, rota, corpo=None, com_instancia=True, consulta=""):
    url = "%s/%s" % (cfg["EVOLUTION_URL"].rstrip("/"), rota)
    if com_instancia:
        url += "/" + urllib.parse.quote(cfg["EVOLUTION_INSTANCIA"], safe="")
    url += consulta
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
        raise ErroEvolution(e.code, detalhe) from None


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


def whatsapp_estado(cfg):
    """open = conectado; connecting; close; None = instancia ainda nao criada."""
    try:
        r = evolution(cfg, "GET", "instance/connectionState")
    except ErroEvolution as e:
        if e.codigo == 404:
            return None
        raise
    return ((r or {}).get("instance") or {}).get("state")


def whatsapp_qr(cfg):
    """Cria a instancia se preciso e devolve (estado, imagem do QR em data URI ou None)."""
    estado = whatsapp_estado(cfg)
    if estado == "open":
        return estado, None
    if estado is None:
        r = evolution(cfg, "POST", "instance/create", {
            "instanceName": cfg["EVOLUTION_INSTANCIA"], "integration": "WHATSAPP-BAILEYS",
            "qrcode": True}, com_instancia=False)
        r = r.get("qrcode") or {}
    else:
        r = evolution(cfg, "GET", "instance/connect") or {}
    img = r.get("base64") or ""
    return estado, img if img.startswith("data:image/png;base64,") else None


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


def salvar_estado(cfg, validade, uid):
    gravar(ARQ_ESTADO, json.dumps({"caixa": caixa(cfg), "uidvalidity": validade, "uid": uid}))


def caixa(cfg):
    return "%s|%s|%s" % (cfg["IMAP_SERVIDOR"], cfg["IMAP_USUARIO"], cfg.get("IMAP_PASTA"))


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
        salvar_estado(cfg, validade, ultimo)
    return ultimo


def vigiar(cfg, versao):
    """Fica na caixa ate dar erro ou a configuracao mudar."""
    cx, info = conectar(cfg)
    try:
        validade = info[b"UIDVALIDITY"]
        estado = ler_estado()
        if estado and estado["uidvalidity"] == validade and estado.get("caixa") == caixa(cfg):
            ultimo = estado["uid"]
        else:
            ultimo = max(cx.search(["ALL"]), default=0)  # ignora os antigos
            salvar_estado(cfg, validade, ultimo)
        tem_idle = cx.has_capability("IDLE")
        log.info("Conectado. Modo: %s", "instantaneo" if tem_idle else "a cada 20s")
        while versao_config() == versao:
            ultimo = processar_novos(cfg, cx, validade, ultimo)
            marcar("ligado")
            if tem_idle:
                cx.idle()
                fim = time.time() + 30
                # espera curta para reagir logo se a configuracao mudar
                while time.time() < fim and versao_config() == versao:
                    if cx.idle_check(timeout=2):
                        break
                cx.idle_done()
            else:
                time.sleep(20)
                cx.noop()
    finally:
        try:
            cx.shutdown()
        except Exception:
            pass


def ultima_carga(cfg):
    """Aviso e links do e-mail mais recente que passa no filtro, sem enviar."""
    cx, _ = conectar(cfg)
    try:
        uids = sorted(cx.search(["ALL"]), reverse=True)[:300]
        for i in range(0, len(uids), 50):
            cabecalhos = cx.fetch(uids[i:i + 50], ["BODY.PEEK[HEADER]"])
            for uid in uids[i:i + 50]:
                d = cabecalhos.get(uid, {}).get(b"BODY[HEADER]", b"")
                if passa_filtro(cfg, email.message_from_bytes(d, policy=email.policy.default)):
                    d = cx.fetch([uid], ["BODY.PEEK[]"])[uid][b"BODY[]"]
                    msg = email.message_from_bytes(d, policy=email.policy.default)
                    return montar_aviso(cfg, msg), achar_links(msg)
        return None, []
    finally:
        cx.logout()


def listar_grupos(cfg):
    return [(g.get("id"), g.get("subject") or "") for g in evolution(cfg, "GET", "group/fetchAllGroups", consulta="?getParticipants=false") or []]


def rodar():
    espera = 5
    while True:
        versao = versao_config()
        cfg = carregar_config()
        faltam = [k for k in OBRIGATORIOS if not cfg.get(k)]
        inicio = time.time()
        if cfg.get("ATIVO", "sim") != "sim":
            # o que chegar enquanto estiver desligado nao vira aviso depois
            if os.path.exists(ARQ_ESTADO):
                os.remove(ARQ_ESTADO)
            marcar("desligado")
            pausa = 30
        elif faltam:
            marcar("erro", "Falta preencher: " + ", ".join(faltam))
            pausa = 30
        else:
            try:
                vigiar(cfg, versao)
                espera = 5
                continue
            except Exception as e:
                if time.time() - inicio > 300:
                    espera = 5
                log.error("Falha: %s. Tentando de novo em %ss", e, espera)
                marcar("erro", str(e))
                pausa, espera = espera, min(espera * 2, 300)
        fim = time.time() + pausa
        while time.time() < fim and versao_config() == versao:
            time.sleep(1)
        if versao_config() != versao:
            espera = 5


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if "--grupos" in sys.argv:
        for g in listar_grupos(carregar_config()):
            print("%s - %s" % g)
    elif "--ultimo" in sys.argv:
        aviso, links = ultima_carga(carregar_config())
        print(aviso or "Nenhum e-mail passou no filtro (ultimos 300).")
        if aviso:
            print("\nLinks achados:")
            for endereco, rotulo, origem in links:
                print("- [%s] %s %s" % (origem, rotulo, endereco))
    elif "--teste" in sys.argv:
        cfg = carregar_config()
        conectar(cfg)[0].logout()
        print("E-mail: OK")
        enviar(cfg, TESTE)
        print("WhatsApp: OK")
    else:
        rodar()


TESTE = "✅ Teste: os avisos de carga vão chegar neste grupo."

if __name__ == "__main__":
    main()
