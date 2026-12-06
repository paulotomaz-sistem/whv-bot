"""
Koala Alerta - monitora a página oficial de status dos países (visto 462)
e avisa no Telegram quando um país passa para OPEN.

Comandos:
  /start            ajuda
  /pais Brasil      acompanhar um país (português ou inglês)
  /status           status dos países que você acompanha
  /lista            todos os países, organizados por status
  /id               mostra seu ID e o ID do chat
  /parar            cancelar os alertas deste chat
"""
import os, json, time, threading, html, unicodedata
from datetime import datetime, timezone, timedelta
import requests
from bs4 import BeautifulSoup

URL = "https://immi.homeaffairs.gov.au/what-we-do/whm-program/status-of-country-caps"
IMMI = "https://online.immi.gov.au/ola/app"
TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
API = f"https://api.telegram.org/bot{TOKEN}"
INTERVALO = int(os.getenv("INTERVALO", "60"))
DATA_DIR = os.getenv("DATA_DIR", ".")
F_ESTADO = os.path.join(DATA_DIR, "estado.json")     # {pais: status}
F_CAPS = os.path.join(DATA_DIR, "caps.json")         # {pais: cota anual}
F_ASSIN = os.path.join(DATA_DIR, "assinantes.json")  # {chat_id: [paises]}
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; WHVWatcher/1.0)"}

# Acesso: IDs permitidos separados por vírgula. Vazio = aberto a todos.
ALLOWED_CHATS = {x.strip() for x in os.getenv("ALLOWED_CHATS", "").split(",") if x.strip()}
ALLOWED_USERS = {x.strip() for x in os.getenv("ALLOWED_USERS", "").split(",") if x.strip()}

ADMINS = {x.strip() for x in os.getenv("ADMINS", "").split(",") if x.strip()}
GRUPO_ID = os.getenv("GRUPO_ID", "").strip()   # grupo pago (o bot precisa ser admin para remover quem expirou)
F_PEND = os.path.join(DATA_DIR, "pendentes.json")   # {user_id: nome} pedidos de entrada aguardando
F_ACESSOS = os.path.join(DATA_DIR, "acessos.json")  # {user_id: {"ate": "YYYY-MM-DD"|None, "nome": str}}

# MODO=vip (padrão): bot fechado, com aprovação e validade.
# MODO=gratis: aberto a todos, limitado, e divulga o VIP.
MODO = os.getenv("MODO", "vip").strip().lower()
GRATIS = MODO == "gratis"
LIMITE_PAISES = int(os.getenv("LIMITE_PAISES", "1"))   # países por pessoa no grátis
PROMO_MIN = int(os.getenv("PROMO_MIN", "10"))          # intervalo da divulgação do VIP (minutos)
VIP_LINK = os.getenv("VIP_LINK", "").strip()           # ex.: https://t.me/koalavip_bot
CONTATO = os.getenv("CONTATO", "").strip()             # ex.: https://t.me/seuusuario
PIX_CHAVE = os.getenv("PIX_CHAVE", "").strip()         # chave Pix mostrada no VIP
PIX_NOME = os.getenv("PIX_NOME", "").strip()           # nome do recebedor (opcional)
DOCS_DIR = os.getenv("DOCS_DIR", "docs")               # pasta com os documentos enviados ao VIP
F_PAG = os.path.join(DATA_DIR, "pagamentos.json")      # {user_id: nome} comprovantes aguardando
F_USERS = os.path.join(DATA_DIR, "usuarios.json")      # {chat_id: nome} quem iniciou o bot (grátis)

lock = threading.Lock()
os.makedirs(DATA_DIR, exist_ok=True)

STATUS_PT = {"open": "Aberto", "paused": "Pausado", "closed": "Fechado", "ballot": "Sorteio (ballot)"}
EMOJI = {"open": "🟢", "paused": "🟠", "closed": "🔴", "ballot": "🎟️"}
ORDEM = ["open", "paused", "ballot", "closed"]

PT = {  # inglês -> português
    "Austria": "Áustria", "Brazil": "Brasil", "Czechia": "Tchéquia", "Ecuador": "Equador",
    "Greece": "Grécia", "Hungary": "Hungria", "Luxembourg": "Luxemburgo", "Malaysia": "Malásia",
    "Mongolia": "Mongólia", "Papua New Guinea": "Papua-Nova Guiné", "Philippines": "Filipinas",
    "Poland": "Polônia", "Slovak Republic": "Eslováquia", "Slovenia": "Eslovênia", "Spain": "Espanha",
    "Switzerland": "Suíça", "Thailand": "Tailândia", "Türkiye": "Turquia", "Indonesia": "Indonésia",
    "India": "Índia", "Vietnam": "Vietnã", "Singapore": "Singapura",
}
EN = {v.lower(): k for k, v in PT.items()}


def nome(p): return PT.get(p, p)
def esc(t): return html.escape(str(t))
def hora():
    return datetime.now(timezone(timedelta(hours=-3))).strftime("%d/%m %H:%M")


def limpar(t): return t.replace("\u200b", "").replace("\xa0", " ").strip()


def normalizar(s):
    s = s.lower()
    if "ballot" in s: return "ballot"
    for k in ("open", "paused", "closed"):
        if k in s: return k
    return s or "desconhecido"


def parse_tabela(page):
    status, caps = {}, {}
    for tr in BeautifulSoup(page, "html.parser").select("table tr"):
        c = [limpar(td.get_text(" ")) for td in tr.find_all(["td", "th"])]
        if len(c) >= 2 and c[0] and c[0].lower() != "partner country":
            status[c[0]] = normalizar(c[1])
            if len(c) >= 3:
                caps[c[0]] = c[2].replace(" ", "")
    return status, caps


def buscar():
    try:
        r = requests.get(URL, headers=HEADERS, timeout=20)
        r.raise_for_status()
        st, caps = parse_tabela(r.text)
        return (st, caps) if st else (None, None)
    except requests.RequestException as e:
        print("Falha ao ler a página:", e)
        return None, None


def ler(f):
    try:
        with open(f, encoding="utf-8") as fh: return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError): return {}


def gravar(f, d):
    with lock, open(f, "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False, indent=2)


def enviar(chat_id, msg):
    try:
        requests.post(f"{API}/sendMessage", timeout=15, json={
            "chat_id": chat_id, "text": msg, "parse_mode": "HTML",
            "disable_web_page_preview": True})
    except requests.RequestException as e:
        print("Erro Telegram:", e)


# ---------- mensagens ----------
def bloco_pais(p, st, cap):
    e = EMOJI.get(st, "⚪")
    linhas = [f"{e} <b>{esc(nome(p))}</b>", f"Status: {STATUS_PT.get(st, esc(st))}"]
    if cap:
        linhas.append(f"Cota anual: {esc(cap)} vistos")
    if st == "open":
        linhas.append("Vagas: ✅ <b>abertas, dá para aplicar agora</b>")
    elif st == "paused":
        linhas.append("Vagas: ⏸️ sem vagas no momento (pausado)")
    elif st == "closed":
        linhas.append("Vagas: ❌ esgotadas neste ano")
    elif st == "ballot":
        linhas.append("Vagas: 🎟️ só por sorteio (ballot)")
    return "\n".join(linhas)


NOTA = "<i>O governo informa a cota anual e se há vagas abertas, mas não divulga quantas restam.</i>"


def msg_lista(estado, caps):
    if not estado: return "Ainda sem dados. Tente de novo em 1 minuto."
    grupos = {k: [] for k in ORDEM}
    for p, s in estado.items():
        grupos.setdefault(s, []).append(nome(p))
    out = [f"🐨 <b>Status do visto 462</b>\n🕒 {hora()} (Brasília)"]
    for s in ORDEM:
        if grupos.get(s):
            out.append(f"{EMOJI[s]} <b>{STATUS_PT[s]} ({len(grupos[s])})</b>\n" + ", ".join(sorted(grupos[s])))
    out.append(NOTA)
    return "\n\n".join(out)


def msg_status(ps, estado, caps):
    if not ps: return "Você não acompanha nenhum país.\nUse: /pais Brasil"
    blocos = [bloco_pais(p, estado.get(p, "?"), caps.get(p)) for p in ps]
    return "🐨 <b>Seus países</b>\n🕒 " + hora() + " (Brasília)\n\n" + "\n\n".join(blocos) + "\n\n" + NOTA


def msg_abriu(p, antigo, cap):
    return (f"🚨🚨 <b>{esc(nome(p).upper())}: INSCRIÇÕES ABERTAS!</b> 🚨🚨\n\n"
            f"🟢 Status: Aberto (antes: {STATUS_PT.get(antigo, esc(antigo))})\n"
            + (f"🎟️ Cota anual: {esc(cap)} vistos\n" if cap else "")
            + f"🕒 {hora()} (Brasília)\n\n"
            f"👉 <b>Entre no ImmiAccount AGORA</b>\n{IMMI}")


def msg_mudou(p, antigo, novo):
    return (f"ℹ️ <b>{esc(nome(p))}</b> mudou de status\n"
            f"{EMOJI.get(antigo,'')} {STATUS_PT.get(antigo, esc(antigo))}  ➜  "
            f"{EMOJI.get(novo,'')} {STATUS_PT.get(novo, esc(novo))}\n🕒 {hora()} (Brasília)")


AJUDA = ("🐨 <b>Koala Alerta</b>\nEu aviso quando o visto 462 (Work and Holiday) abre para o seu país.\n\n"
         "/pais Brasil – acompanhar um país\n/status – ver seus países\n"
         "/lista – todos os países\n/id – seu ID e o do chat\n/parar – cancelar alertas")


# ---------- lógica ----------
def hoje():
    return datetime.now(timezone(timedelta(hours=-3))).date()


def acesso_ativo(user, acessos=None):
    a = (acessos if acessos is not None else ler(F_ACESSOS)).get(user)
    if not a: return False
    return a.get("ate") is None or a["ate"] >= hoje().isoformat()


def autorizado(chat, user):
    if GRATIS: return True
    acessos = ler(F_ACESSOS)
    if not (ALLOWED_CHATS or ALLOWED_USERS or ADMINS or acessos):
        return True  # nada configurado: bot aberto
    return (user in ADMINS or user in ALLOWED_USERS or chat in ALLOWED_CHATS
            or acesso_ativo(user, acessos))


def liberar(uid, dias, nome_=""):
    """Libera (ou renova) o acesso de uid por N dias. Retorna a data de vencimento."""
    acessos = ler(F_ACESSOS)
    base = hoje()
    atual = acessos.get(uid, {}).get("ate")
    if atual and atual >= base.isoformat():
        base = datetime.fromisoformat(atual).date()  # renova a partir do vencimento
    ate = (base + timedelta(days=dias)).isoformat()
    acessos[uid] = {"ate": ate, "nome": nome_ or acessos.get(uid, {}).get("nome", ""), "avisado": False}
    gravar(F_ACESSOS, acessos)
    return ate


def pedido_entrada(r):
    """Alguém pediu para entrar no grupo pelo link com aprovação."""
    chat = str(r.get("chat", {}).get("id", ""))
    if not GRUPO_ID or chat != GRUPO_ID: return
    u = r.get("from", {})
    uid = str(u.get("id", ""))
    nome_ = " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or uid
    arroba = f"@{u['username']}" if u.get("username") else "sem @"
    if uid in ADMINS or uid in ALLOWED_USERS or acesso_ativo(uid):
        api("approveChatJoinRequest", chat_id=GRUPO_ID, user_id=int(uid))
        enviar(uid, "✅ Você já tem acesso. Bem-vindo ao grupo!")
        return
    pend = ler(F_PEND); pend[uid] = nome_; gravar(F_PEND, pend)
    kb = teclado([[btn("✅ 30 dias", f"ap:{uid}:30"), btn("✅ 6 meses", f"ap:{uid}:180")],
                  [btn("✅ 1 ano", f"ap:{uid}:365"), btn("❌ Recusar", f"rc:{uid}")]])
    txt = (f"🙋 <b>Pedido para entrar no grupo</b>\n{esc(nome_)} ({esc(arroba)})\n"
           f"ID: <code>{uid}</code>")
    for a in ADMINS:
        enviar_menu(a, txt, kb)


def admin_cmd(cmd, arg, chat, user):
    """Comandos só para ADMINS. Retorna True se tratou."""
    if cmd not in ("/liberar", "/remover", "/acessos"): return False
    if user not in ADMINS:
        enviar(chat, "⛔ Só administradores."); return True
    acessos = ler(F_ACESSOS)
    partes = arg.replace("@" + BOT_USER, "").split()
    if cmd == "/acessos":
        if not acessos:
            enviar(chat, "Nenhum acesso liberado ainda."); return True
        linhas = []
        for uid, a in sorted(acessos.items(), key=lambda x: x[1].get("ate") or "9"):
            ate = a.get("ate")
            marca = "🟢" if acesso_ativo(uid, acessos) else "🔴"
            linhas.append(f"{marca} <code>{uid}</code> {esc(a.get('nome',''))} – até {ate or 'sem limite'}")
        enviar(chat, "👥 <b>Acessos</b>\n" + "\n".join(linhas)); return True
    if not partes or not partes[0].lstrip("-").isdigit():
        enviar(chat, "Use:\n/liberar ID [dias]  (padrão 30)\n/remover ID"); return True
    uid = partes[0]
    if cmd == "/liberar":
        dias = int(partes[1]) if len(partes) > 1 and partes[1].isdigit() else 30
        ate = liberar(uid, dias)
        enviar(chat, f"✅ Acesso de <code>{uid}</code> liberado até <b>{ate}</b>.")
        enviar(uid, f"✅ Seu acesso ao Koala Alerta está ativo até <b>{ate}</b>.\nMande /start para abrir o menu.")
    else:
        acessos.pop(uid, None); gravar(F_ACESSOS, acessos)
        ass = ler(F_ASSIN); ass.pop(uid, None); gravar(F_ASSIN, ass)
        enviar(chat, f"🛑 Acesso de <code>{uid}</code> removido.")
        tirar_do_grupo(uid)
    return True


def tirar_do_grupo(uid):
    if not GRUPO_ID: return
    api("banChatMember", chat_id=GRUPO_ID, user_id=int(uid))
    api("unbanChatMember", chat_id=GRUPO_ID, user_id=int(uid), only_if_banned=True)


def vigiar_acessos():
    """Avisa 3 dias antes do vencimento e remove quem expirou."""
    while True:
        try:
            acessos = ler(F_ACESSOS)
            mudou = False
            for uid, a in list(acessos.items()):
                ate = a.get("ate")
                if not ate: continue
                dias = (datetime.fromisoformat(ate).date() - hoje()).days
                if dias < 0:
                    acessos.pop(uid); mudou = True
                    ass = ler(F_ASSIN); ass.pop(uid, None); gravar(F_ASSIN, ass)
                    enviar(uid, "⌛ Seu acesso ao Koala Alerta expirou. Para renovar, fale com o administrador.")
                    tirar_do_grupo(uid)
                elif dias <= 3 and not a.get("avisado"):
                    a["avisado"] = True; mudou = True
                    enviar(uid, f"⏰ Seu acesso vence em {dias} dia(s) ({ate}). Fale com o administrador para renovar.")
            if mudou: gravar(F_ACESSOS, acessos)
        except Exception as e:
            print("vigiar_acessos:", e)
        time.sleep(3600)


def achar_pais(texto, conhecidos):
    n = texto.strip().lower()
    n = EN.get(n, n).lower()
    for p in conhecidos:
        if p.lower() == n: return p
    return None


# ---------- menu com botões (individual: cada pessoa vê só o seu) ----------
BOT_USER = os.getenv("BOT_USERNAME", "koalaalerta_whv_bot")
POR_PAGINA = 10


def api(metodo, **dados):
    try:
        return requests.post(f"{API}/{metodo}", json=dados, timeout=15).json()
    except Exception as e:
        print(metodo, "erro:", e)
        return {}


def teclado(linhas):
    return {"inline_keyboard": linhas}


def btn(texto, dado=None, url=None):
    return {"text": texto, "url": url} if url else {"text": texto, "callback_data": dado}


def enviar_menu(chat, msg, kb):
    api("sendMessage", chat_id=chat, text=msg, parse_mode="HTML",
        disable_web_page_preview=True, reply_markup=kb)


def editar(chat, mid, msg, kb):
    r = api("editMessageText", chat_id=chat, message_id=mid, text=msg, parse_mode="HTML",
            disable_web_page_preview=True, reply_markup=kb)
    if not r.get("ok") and "not modified" not in str(r):
        enviar_menu(chat, msg, kb)


MENU_TXT = "🐨 <b>Koala Alerta</b>\nAvisos do visto 462 (Work and Holiday).\nEscolha uma opção:"
MENU_KB = teclado([
    [btn("🔔 Acompanhar país", "pl:0"), btn("⭐ Meus países", "my")],
    [btn("📋 Status geral", "all"), btn("🛑 Parar alertas", "stop")],
])
VOLTAR = [btn("🏠 Menu", "m")]

PROMO_TXT = ("💎 <b>Koala VIP</b>\n"
             "Alertas de todos os países, grupo VIP e os documentos e o passo a passo "
             "do cadastro enviados no seu privado.\n\n"
             "💰 <b>Planos</b>\n"
             "• R$ 15 – 30 dias\n• R$ 80 – 6 meses\n• R$ 150 – 1 ano\n\n"
             "Toque abaixo para assinar.")
LIMITE_TXT = (f"🔒 No plano grátis você acompanha {LIMITE_PAISES} país.\n\n" + PROMO_TXT)


def kb_promo():
    linhas = []
    if VIP_LINK: linhas.append([btn("💎 Assinar o VIP", url=VIP_LINK)])
    if CONTATO: linhas.append([btn("💬 Falar com o admin", url=CONTATO)])
    return teclado(linhas)


if GRATIS and VIP_LINK:
    MENU_KB["inline_keyboard"].append([btn("💎 Quero o VIP", url=VIP_LINK)])


def promover():
    """Grátis: manda a divulgação do VIP no privado de quem iniciou o bot."""
    while True:
        time.sleep(PROMO_MIN * 60)
        try:
            users = ler(F_USERS)
            mudou = False
            for uid in list(users):
                r = api("sendMessage", chat_id=uid, text=PROMO_TXT, parse_mode="HTML",
                        disable_web_page_preview=True, reply_markup=kb_promo())
                if not r.get("ok") and r.get("error_code") == 403:  # bloqueou o bot
                    users.pop(uid); mudou = True
                time.sleep(0.05)
            if mudou: gravar(F_USERS, users)
        except Exception as e:
            print("promover:", e)


# ---------- VIP: venda por Pix, comprovante e documentos ----------
PLANOS_TXT = ("💎 <b>Koala VIP</b>\n\n💰 <b>Planos</b>\n"
              "• R$ 15 – 30 dias\n• R$ 80 – 6 meses\n• R$ 150 – 1 ano")
BOAS = ("🎉 <b>Bem-vindo ao Koala VIP!</b>\n"
        "Vou te mandar os documentos e o passo a passo do cadastro.\n"
        "Para escolher seus países, mande /start.")

if not GRATIS:
    MENU_KB["inline_keyboard"].append([btn("📄 Documentos", "docs")])


def tela_planos(chat):
    if PIX_CHAVE:
        pix = f"<b>Pix:</b> <code>{esc(PIX_CHAVE)}</code>" + (f"\n{esc(PIX_NOME)}" if PIX_NOME else "")
    else:
        pix = "Chame o administrador para receber a chave Pix."
    txt = (PLANOS_TXT + "\n\n" + pix +
           "\n\n📎 Depois de pagar, envie aqui o <b>comprovante (foto ou PDF)</b>. "
           "O acesso é liberado após a confirmação.")
    kb = teclado([[btn("💬 Falar com o admin", url=CONTATO)]] if CONTATO else [])
    enviar_menu(chat, txt, kb)


def enviar_arquivo(chat, caminho):
    try:
        with open(caminho, "rb") as fh:
            requests.post(f"{API}/sendDocument", data={"chat_id": chat},
                          files={"document": fh}, timeout=60)
    except Exception as e:
        print("enviar_arquivo:", e)


def enviar_docs(chat):
    arqs = sorted(f for f in os.listdir(DOCS_DIR) if not f.startswith(".")) if os.path.isdir(DOCS_DIR) else []
    if not arqs:
        enviar(chat, "📄 Os documentos serão enviados em breve."); return
    for f in arqs:
        enviar_arquivo(chat, os.path.join(DOCS_DIR, f))


def comprovante(m):
    """Cliente mandou foto/PDF no privado: encaminha aos admins com botões."""
    u = m.get("from", {})
    uid = str(u.get("id", ""))
    if uid in ADMINS: return
    nome_ = " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or uid
    arroba = f"@{u['username']}" if u.get("username") else "sem @"
    pg = ler(F_PAG); pg[uid] = nome_; gravar(F_PAG, pg)
    kb = teclado([[btn("✅ 30 dias", f"pg:{uid}:30"), btn("✅ 6 meses", f"pg:{uid}:180")],
                  [btn("✅ 1 ano", f"pg:{uid}:365"), btn("❌ Recusar", f"pr:{uid}")]])
    cap = (f"💸 <b>Comprovante recebido</b>\n{esc(nome_)} ({esc(arroba)})\nID: <code>{uid}</code>\n"
           "Confira no app do banco se o valor caiu antes de aprovar.")
    for a in ADMINS:
        api("copyMessage", chat_id=a, from_chat_id=m["chat"]["id"], message_id=m["message_id"],
            caption=cap, parse_mode="HTML", reply_markup=kb)
    enviar(uid, "✅ Comprovante recebido! Assim que for confirmado, seu acesso é liberado por aqui.")


def aprovar_pagamento(uid, dias, nome_, admin_chat):
    ate = liberar(uid, dias, nome_)
    link, ja_no_grupo = None, False
    if GRUPO_ID:
        st = api("getChatMember", chat_id=GRUPO_ID, user_id=int(uid)).get("result", {}).get("status")
        if st in ("member", "administrator", "creator"):
            ja_no_grupo = True
        else:
            r = api("createChatInviteLink", chat_id=GRUPO_ID, member_limit=1,
                    expire_date=int(time.time()) + 86400, name=f"VIP {uid}")
            link = r.get("result", {}).get("invite_link")
    txt = f"✅ <b>Pagamento confirmado!</b>\nSeu acesso ao Koala VIP vai até <b>{ate}</b>."
    if link:
        txt += f"\n\n👉 Entre no grupo VIP (link de uso único, vale 24h):\n{link}"
    enviar(uid, txt)
    enviar(uid, BOAS)
    enviar_docs(uid)
    res = f"✅ <b>{esc(nome_)}</b> liberado até <b>{ate}</b>."
    if GRUPO_ID and not link and not ja_no_grupo:
        res += "\n⚠️ Não consegui gerar o link do grupo. O bot é admin com permissão de convidar?"
    enviar(admin_chat, res)


def tela_paises(estado, seguindo, pag):
    nomes = sorted(estado.keys(), key=lambda p: unicodedata.normalize('NFD', nome(p)).lower())
    total = max(1, -(-len(nomes) // POR_PAGINA))
    pag = max(0, min(pag, total - 1))
    fatia = nomes[pag * POR_PAGINA:(pag + 1) * POR_PAGINA]
    linhas, par = [], []
    for p in fatia:
        marca = "✅ " if p in seguindo else ""
        par.append(btn(f"{marca}{EMOJI.get(estado[p], '⚪')} {nome(p)}", f"c:{p}"))
        if len(par) == 2:
            linhas.append(par); par = []
    if par: linhas.append(par)
    nav = []
    if pag > 0: nav.append(btn("⬅️", f"pl:{pag-1}"))
    nav.append(btn(f"{pag+1}/{total}", "noop"))
    if pag < total - 1: nav.append(btn("➡️", f"pl:{pag+1}"))
    linhas.append(nav)
    linhas.append(VOLTAR)
    txt = "🔔 <b>Escolha o país</b>\nToque para ver o status e ativar o alerta.\n✅ = você já acompanha"
    return txt, teclado(linhas)


def tela_pais(p, estado, caps, seguindo):
    if p in seguindo:
        acao = btn("🔕 Deixar de acompanhar", f"t:{p}")
    else:
        acao = btn("🔔 Acompanhar este país", f"t:{p}")
    return bloco_pais(p, estado.get(p, "?"), caps.get(p)) + "\n\n" + NOTA, \
        teclado([[acao], [btn("⬅️ Países", "pl:0"), btn("🏠 Menu", "m")]])


def callback(q):
    cb_id = q["id"]
    m = q.get("message") or {}
    chat = str(m.get("chat", {}).get("id", ""))
    mid = m.get("message_id")
    user = str(q.get("from", {}).get("id", ""))
    dado = q.get("data", "")
    if not autorizado(chat, user):
        api("answerCallbackQuery", callback_query_id=cb_id, text="🔒 Bot privado", show_alert=True)
        return
    ass, estado, caps = ler(F_ASSIN), ler(F_ESTADO), ler(F_CAPS)
    seguindo = ass.get(chat, [])
    aviso = None
    if dado == "m":
        editar(chat, mid, MENU_TXT, MENU_KB)
    elif dado == "all":
        editar(chat, mid, msg_lista(estado, caps), teclado([VOLTAR]))
    elif dado == "my":
        if not seguindo:
            editar(chat, mid, "⭐ Você ainda não acompanha nenhum país.", teclado([[btn("🔔 Acompanhar país", "pl:0")], VOLTAR]))
        else:
            linhas = [[btn(f"{EMOJI.get(estado.get(p), '⚪')} {nome(p)}", f"c:{p}")] for p in seguindo]
            editar(chat, mid, msg_status(seguindo, estado, caps), teclado(linhas + [VOLTAR]))
    elif dado.startswith("pl:"):
        if not estado:
            aviso = "Ainda sem dados. Tente em 1 minuto."
        else:
            txt, kb = tela_paises(estado, seguindo, int(dado[3:] or 0))
            editar(chat, mid, txt, kb)
    elif dado.startswith("c:"):
        txt, kb = tela_pais(dado[2:], estado, caps, seguindo)
        editar(chat, mid, txt, kb)
    elif dado.startswith("t:"):
        p = dado[2:]
        if p in seguindo:
            seguindo.remove(p); aviso = f"🔕 Parou de acompanhar {nome(p)}"
        elif GRATIS and len(seguindo) >= LIMITE_PAISES:
            aviso = f"🔒 O plano grátis acompanha {LIMITE_PAISES} país. Assine o VIP para mais."
        else:
            seguindo.append(p); aviso = f"🔔 Vou avisar quando {nome(p)} abrir"
        if seguindo: ass[chat] = seguindo
        else: ass.pop(chat, None)
        gravar(F_ASSIN, ass)
        txt, kb = tela_pais(p, estado, caps, seguindo)
        editar(chat, mid, txt, kb)
    elif dado == "docs":
        aviso = "📄 Enviando seus documentos"
        enviar_docs(chat)
    elif dado.startswith(("pg:", "pr:")):
        if user not in ADMINS:
            aviso = "⛔ Só administradores."
        else:
            partes = dado.split(":")
            uid = partes[1]
            api("editMessageReplyMarkup", chat_id=chat, message_id=mid, reply_markup=teclado([]))
            pg = ler(F_PAG)
            if uid not in pg:
                enviar(chat, f"⚠️ O pedido de <code>{uid}</code> já foi tratado.")
            else:
                nome_ = pg.pop(uid); gravar(F_PAG, pg)
                if dado.startswith("pg:"):
                    aprovar_pagamento(uid, int(partes[2]), nome_, chat)
                else:
                    enviar(uid, "❌ Não consegui confirmar seu pagamento. Fale com o administrador."
                           + (f"\n{CONTATO}" if CONTATO else ""))
                    enviar(chat, f"❌ Comprovante de <b>{esc(nome_)}</b> recusado.")
    elif dado.startswith(("ap:", "rc:")):
        if user not in ADMINS:
            aviso = "⛔ Só administradores."
        else:
            partes = dado.split(":")
            uid = partes[1]
            pend = ler(F_PEND)
            nome_ = pend.pop(uid, uid)
            if dado.startswith("ap:"):
                r = api("approveChatJoinRequest", chat_id=GRUPO_ID, user_id=int(uid))
                if r.get("ok"):
                    ate = liberar(uid, int(partes[2]), nome_)
                    gravar(F_PEND, pend)
                    editar(chat, mid, f"✅ <b>{esc(nome_)}</b> aprovado até <b>{ate}</b>.", teclado([]))
                    enviar(uid, f"✅ Pedido aprovado! Seu acesso ao Koala Alerta vai até <b>{ate}</b>.\n"
                                "Mande /start para abrir o menu.")
                else:
                    editar(chat, mid, f"⚠️ Não consegui aprovar {esc(nome_)}: {esc(r.get('description', 'pedido já tratado ou expirado'))}", teclado([]))
            else:
                r = api("declineChatJoinRequest", chat_id=GRUPO_ID, user_id=int(uid))
                gravar(F_PEND, pend)
                editar(chat, mid, f"❌ Pedido de <b>{esc(nome_)}</b> recusado." if r.get("ok")
                       else f"⚠️ {esc(r.get('description', 'pedido já tratado'))}", teclado([]))
    elif dado == "stop":
        ass.pop(chat, None); gravar(F_ASSIN, ass)
        aviso = "🛑 Alertas cancelados"
        editar(chat, mid, MENU_TXT, MENU_KB)
    api("answerCallbackQuery", callback_query_id=cb_id, **({"text": aviso} if aviso else {}))


def mensagem(m):
    if (not GRATIS and m.get("chat", {}).get("type") == "private"
            and (m.get("photo") or m.get("document"))):
        comprovante(m); return
    txt = (m.get("text") or "").strip()
    chat = str(m.get("chat", {}).get("id", ""))
    if not txt or not chat: return
    tipo = m.get("chat", {}).get("type")
    user = str(m.get("from", {}).get("id", ""))
    cmd, _, arg = txt.partition(" ")
    cmd = cmd.split("@")[0].lower()
    if GRATIS and tipo == "private":
        us = ler(F_USERS)
        if chat not in us:
            us[chat] = m.get("from", {}).get("first_name", "")
            gravar(F_USERS, us)
    if not autorizado(chat, user):
        if tipo == "private":
            tela_planos(chat)
        return
    if admin_cmd(cmd, arg, chat, user): return
    ass, estado, caps = ler(F_ASSIN), ler(F_ESTADO), ler(F_CAPS)
    if cmd in ("/start", "/menu", "/help"):
        if tipo == "private":
            enviar_menu(chat, MENU_TXT, MENU_KB)
        else:  # em grupo: leva a pessoa para o privado, onde o menu é só dela
            enviar_menu(chat, "🐨 <b>Koala Alerta</b>\nPara ver o status e escolher seus países, abra o menu no privado (só você vê).",
                        teclado([[btn("📲 Abrir meu menu", url=f"https://t.me/{BOT_USER}?start=menu")]]))
    elif cmd == "/id":
        enviar(chat, f"ID deste chat: <code>{chat}</code>\nSeu ID: <code>{user}</code>")
    elif cmd == "/lista":
        enviar(chat, msg_lista(estado, caps))
    elif cmd == "/pais":
        p = achar_pais(arg.split("@")[0], estado.keys()) if estado else None
        if not p:
            enviar(chat, "País não encontrado. Use /lista para ver os nomes.")
        elif GRATIS and p not in ass.get(chat, []) and len(ass.get(chat, [])) >= LIMITE_PAISES:
            enviar_menu(chat, LIMITE_TXT, kb_promo())
        else:
            ass.setdefault(chat, [])
            if p not in ass[chat]: ass[chat].append(p)
            gravar(F_ASSIN, ass)
            enviar(chat, "✅ Pronto, vou avisar quando abrir.\n\n" + bloco_pais(p, estado.get(p, "?"), caps.get(p)))
    elif cmd == "/status":
        enviar(chat, msg_status(ass.get(chat, []), estado, caps))
    elif cmd == "/parar":
        ass.pop(chat, None); gravar(F_ASSIN, ass)
        enviar(chat, "🛑 Alertas cancelados.")


def comandos():
    global BOT_USER
    me = api("getMe").get("result", {})
    if me.get("username"):
        BOT_USER = me["username"]
        print(f"Conectado como @{BOT_USER} (modo {MODO})", flush=True)
    else:
        print("ERRO: token inválido ou ausente (getMe falhou). Confira TELEGRAM_BOT_TOKEN.", flush=True)
    api("setMyCommands", commands=[
        {"command": "menu", "description": "Abrir o menu"},
        {"command": "status", "description": "Ver meus países"},
        {"command": "lista", "description": "Status de todos os países"},
        {"command": "parar", "description": "Cancelar alertas"}])
    offset = 0
    while True:
        try:
            r = requests.get(f"{API}/getUpdates", params={"offset": offset, "timeout": 30,
                    "allowed_updates": json.dumps(["message", "callback_query", "chat_join_request"])}, timeout=40).json()
        except Exception as e:
            print("getUpdates:", e); time.sleep(5); continue
        if not r.get("ok"):
            print("getUpdates erro:", r, flush=True); time.sleep(5); continue
        for u in r.get("result", []):
            offset = u["update_id"] + 1
            try:
                if u.get("callback_query"): callback(u["callback_query"])
                elif u.get("chat_join_request"): pedido_entrada(u["chat_join_request"])
                elif u.get("message"): mensagem(u["message"])
            except Exception as e:
                print("erro ao tratar update:", e)


def monitorar():
    anterior = ler(F_ESTADO)
    falhas = 0
    while True:
        atual, caps = buscar()
        if atual is None:
            falhas += 1
            if falhas == 10: print("10 falhas seguidas")
        else:
            falhas = 0
            ass = ler(F_ASSIN)
            for pais, novo in atual.items():
                antigo = anterior.get(pais)
                if antigo is None or novo == antigo: continue
                for chat, ps in ass.items():
                    if pais not in ps: continue
                    enviar(chat, msg_abriu(pais, antigo, caps.get(pais)) if novo == "open"
                           else msg_mudou(pais, antigo, novo))
            anterior = {**anterior, **atual}
            gravar(F_ESTADO, anterior)
            gravar(F_CAPS, caps)
        time.sleep(INTERVALO)


if __name__ == "__main__":
    print(f"Bot WHV iniciado (modo {MODO}).")
    threading.Thread(target=comandos, daemon=True).start()
    if GRATIS:
        threading.Thread(target=promover, daemon=True).start()
    else:
        threading.Thread(target=vigiar_acessos, daemon=True).start()
    monitorar()
