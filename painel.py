#!/usr/bin/env python3
"""Pagina de configuracao do aviso de carga. Escuta so em 127.0.0.1; o Nginx publica em /avisos/.

  venv/bin/python painel.py --senha   define a senha de acesso (le da entrada padrao)
"""
import hmac
import json
import os
import secrets
import sys
import time

from flask import Flask, redirect, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

import avisa_email as av

ARQ_PAINEL = os.path.join(av.PASTA, "painel.json")
SEGREDOS = ["IMAP_SENHA", "EVOLUTION_APIKEY"]
CAMPOS = ["IMAP_SERVIDOR", "IMAP_PORTA", "IMAP_USUARIO", "IMAP_PASTA", "EVOLUTION_URL",
          "EVOLUTION_INSTANCIA", "EVOLUTION_VERSAO", "GRUPO_ID", "FILTRO_REMETENTES",
          "FILTRO_ASSUNTOS", "LINK_PORTAL"]
MAX_ERROS, JANELA = 6, 900
erros = {}

app = Flask(__name__, template_folder=av.PASTA, static_folder=None)


def ler_painel():
    try:
        with open(ARQ_PAINEL) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def logado():
    # trocar a senha derruba as sessoes abertas
    return session.get("ok") and session["ok"] == ler_painel().get("versao")


@app.before_request
def csrf():
    if request.method == "POST" and not hmac.compare_digest(
            session.get("csrf", "") or "-", request.form.get("csrf", "")):
        return redirect("/avisos/")


@app.after_request
def cabecalhos(r):
    r.headers["Cache-Control"] = "no-store"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "same-origin"
    r.headers["X-Robots-Tag"] = "noindex"
    r.headers["Content-Security-Policy"] = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'"
    return r


@app.errorhandler(404)
@app.errorhandler(405)
def voltar(_):
    # recarregar a pagina depois de um botao cai aqui
    return redirect("/avisos/")


def pagina(**extra):
    session.setdefault("csrf", secrets.token_urlsafe(24))
    return render_template("painel.html", csrf=session["csrf"], **extra)


@app.post("/avisos/entrar")
def entrar():
    ip = request.headers.get("X-Real-IP", request.remote_addr)
    agora = time.time()
    for k in [k for k, v in erros.items() if v[-1] < agora - JANELA]:
        del erros[k]
    if len(erros.get(ip, [])) >= MAX_ERROS:
        return pagina(erro="Muitas tentativas. Espere 15 minutos."), 429
    p = ler_painel()
    if p and check_password_hash(p["senha"], request.form.get("senha", "")):
        erros.pop(ip, None)
        session.clear()
        session["ok"] = p["versao"]
        return redirect("/avisos/")
    erros.setdefault(ip, []).append(agora)
    return pagina(erro="Senha incorreta."), 401


@app.post("/avisos/sair")
def sair():
    session.clear()
    return redirect("/avisos/")


def situacao(cfg):
    try:
        with open(av.ARQ_STATUS, encoding="utf-8") as f:
            s = json.load(f)
    except (FileNotFoundError, ValueError):
        s = {"situacao": "parado", "detalhe": "", "hora": 0}
    # erro espera ate 5 min entre tentativas; ligado e desligado se renovam a cada 30 s
    if time.time() - s["hora"] > 420:
        s = {"situacao": "parado", "detalhe": "O serviço não está respondendo na VPS."}
    return s


@app.get("/avisos/")
def inicio():
    if not logado():
        return pagina()
    return tela()


def estado_whatsapp(cfg):
    if any(not cfg.get(k) for k in av.OBRIGATORIOS[3:6]):
        return "sem_dados", ""
    try:
        return ("conectado" if av.whatsapp_estado(cfg) == "open" else "desconectado"), ""
    except Exception as e:
        return "erro", str(e)


MAX_QR = 24  # a pagina se renova a cada 10 s: cerca de 4 minutos


@app.get("/avisos/qr")
def qr():
    if not logado():
        return redirect("/avisos/")
    vezes = session.get("qr", 0)
    if not vezes:  # so comeca pelo botao da pagina
        return redirect("/avisos/")
    if vezes > MAX_QR:
        session.pop("qr")
        return tela(erro="O tempo do QR Code acabou. Toque em Conectar WhatsApp para gerar outro.")
    session["qr"] = vezes + 1
    try:
        estado, imagem = av.whatsapp_qr(av.carregar_config())
    except Exception as e:
        session.pop("qr")
        return tela(erro="Não consegui gerar o QR Code: %s" % e)
    if estado == "open":
        session.pop("qr")
        return tela(ok="WhatsApp conectado. Agora toque em Buscar grupos e escolha o grupo.")
    return pagina(qr=True, imagem=imagem)


def tela(**extra):
    cfg = av.carregar_config()
    zap, zap_erro = estado_whatsapp(cfg)
    grupos = extra.pop("grupos", [])
    if grupos and cfg.get("GRUPO_ID") and cfg["GRUPO_ID"] not in [g[0] for g in grupos]:
        grupos = [(cfg["GRUPO_ID"], "grupo atual")] + grupos
    digitado = extra.pop("digitado", {})
    return pagina(cfg={k: digitado.get(k, cfg.get(k, "")) for k in CAMPOS}, tem={k: bool(cfg.get(k)) for k in SEGREDOS},
                  ativo=cfg.get("ATIVO", "sim") == "sim", st=situacao(cfg), zap=zap, zap_erro=zap_erro, grupos=grupos, **extra)


def validar(novos):
    for k in ("EVOLUTION_URL", "LINK_PORTAL"):
        if novos[k] and not novos[k].lower().startswith(("http://", "https://")):
            return "O endereço precisa começar com https:// (%s)." % ("Evolution" if k == "EVOLUTION_URL" else "portal")
    if not novos["IMAP_PORTA"].isdigit():
        return "A porta do e-mail precisa ser um número, normalmente 993."
    if novos["GRUPO_ID"] and not novos["GRUPO_ID"].endswith("@g.us"):
        return "O ID do grupo termina em @g.us. Use o botão Buscar grupos."
    if not novos["FILTRO_REMETENTES"] and not novos["FILTRO_ASSUNTOS"]:
        return "Preencha o remetente ou o assunto, senão todos os e-mails vão para o grupo."


@app.post("/avisos/salvar")
def salvar():
    if not logado():
        return redirect("/avisos/")
    novos = {k: request.form.get(k, "").strip() for k in CAMPOS}
    # pagina aberta antes do whatsapp.sh vem com estes campos vazios: nao apaga o que ja foi salvo
    salvo = av.carregar_config()
    for k in ("EVOLUTION_URL", "EVOLUTION_INSTANCIA"):
        novos[k] = novos[k] or salvo.get(k, "")
    erro = validar(novos)
    if erro:
        return tela(erro=erro + " Nada foi salvo ainda.", digitado=novos)
    novos.update({k: request.form[k] for k in SEGREDOS if request.form.get(k, "").strip()})
    acao = request.form.get("acao", "salvar")
    if acao in ("ligar", "desligar"):
        novos["ATIVO"] = "sim" if acao == "ligar" else "nao"
    atual = av.carregar_config()
    if any(atual.get(k, "") != v.strip() for k, v in novos.items()):
        av.salvar_config(novos)
    cfg = av.carregar_config()

    def falta(chaves):
        vazios = [k for k in chaves if not cfg.get(k)]
        return "Falta preencher: " + ", ".join(vazios) if vazios else None

    email_ok = av.OBRIGATORIOS[:3]
    evolution_ok = av.OBRIGATORIOS[3:6]
    try:
        if acao == "email":
            if falta(email_ok):
                return tela(erro=falta(email_ok))
            aviso, links = av.ultima_carga(cfg)
            if not aviso:
                return tela(ok="A conexão com o e-mail funcionou, mas nenhum dos últimos 300 e-mails passou no filtro.")
            return tela(ok="E-mail funcionando. Este é o aviso da última carga (não foi enviado):", aviso=aviso, links=links)
        if acao == "grupos":
            if falta(evolution_ok):
                return tela(erro=falta(evolution_ok))
            grupos = sorted(av.listar_grupos(cfg), key=lambda g: g[1].lower())
            if not grupos:
                return tela(erro="A Evolution respondeu, mas o número conectado não está em nenhum grupo.")
            return tela(ok="%d grupo(s) encontrado(s). Escolha na lista e salve." % len(grupos), grupos=grupos)
        if acao == "conectar":
            if falta(evolution_ok):
                return tela(erro=falta(evolution_ok))
            session["qr"] = 1
            return redirect("/avisos/qr")
        if acao == "whatsapp":
            if falta(evolution_ok + ["GRUPO_ID"]):
                return tela(erro=falta(evolution_ok + ["GRUPO_ID"]))
            av.enviar(cfg, av.TESTE)
            return tela(ok="Mensagem de teste enviada. Confira no grupo.")
        if acao == "ligar" and falta(av.OBRIGATORIOS):
            av.salvar_config({"ATIVO": "nao"})
            return tela(erro=falta(av.OBRIGATORIOS))
    except Exception as e:
        return tela(erro="Salvo, mas o teste falhou: %s" % e)
    if acao in ("ligar", "desligar"):
        time.sleep(4)  # tempo do servico reagir, para a tela ja mostrar a situacao nova
    return tela(ok={"ligar": "Salvo. O aviso foi ligado.", "desligar": "O aviso foi desligado."}.get(acao, "Configuração salva."))


def main():
    if "--senha" in sys.argv:
        senha = sys.stdin.readline().rstrip("\r\n")
        if len(senha) < 10:
            sys.exit("A senha precisa ter pelo menos 10 caracteres.")
        p = ler_painel()
        p.update(senha=generate_password_hash(senha), versao=secrets.token_hex(8))
        p.setdefault("chave", secrets.token_hex(32))
        av.gravar(ARQ_PAINEL, json.dumps(p))
        return
    p = ler_painel()
    if not p:
        sys.exit("Defina a senha com: bash painel.sh")
    app.config.update(SECRET_KEY=p["chave"], SESSION_COOKIE_NAME="avisos", SESSION_COOKIE_PATH="/avisos/",
                      SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Strict", MAX_CONTENT_LENGTH=64 * 1024)
    from waitress import serve
    serve(app, host="127.0.0.1", port=8765, threads=4)


if __name__ == "__main__":
    main()
