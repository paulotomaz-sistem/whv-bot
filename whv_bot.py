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
import os, json, time, threading, html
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
def autorizado(chat, user):
    if not ALLOWED_CHATS and not ALLOWED_USERS: return True
    return chat in ALLOWED_CHATS or user in ALLOWED_USERS


def achar_pais(texto, conhecidos):
    n = texto.strip().lower()
    n = EN.get(n, n).lower()
    for p in conhecidos:
        if p.lower() == n: return p
    return None


def comandos():
    offset = 0
    while True:
        try:
            r = requests.get(f"{API}/getUpdates", params={"offset": offset, "timeout": 30}, timeout=40).json()
        except Exception as e:
            print("getUpdates:", e); time.sleep(5); continue
        for u in r.get("result", []):
            offset = u["update_id"] + 1
            m = u.get("message") or {}
            txt = (m.get("text") or "").strip()
            chat = str(m.get("chat", {}).get("id", ""))
            if not txt or not chat: continue
            user = str(m.get("from", {}).get("id", ""))
            cmd, _, arg = txt.partition(" ")
            cmd = cmd.split("@")[0].lower()
            if not autorizado(chat, user):
                if m.get("chat", {}).get("type") == "private":
                    enviar(chat, "🔒 Este bot é privado.")
                continue
            ass, estado, caps = ler(F_ASSIN), ler(F_ESTADO), ler(F_CAPS)
            if cmd in ("/start", "/help"):
                enviar(chat, AJUDA)
            elif cmd == "/id":
                enviar(chat, f"ID deste chat: <code>{chat}</code>\nSeu ID: <code>{user}</code>")
            elif cmd == "/lista":
                enviar(chat, msg_lista(estado, caps))
            elif cmd == "/pais":
                p = achar_pais(arg, estado.keys()) if estado else None
                if not p:
                    enviar(chat, "País não encontrado. Use /lista para ver os nomes.")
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
    print("Bot WHV iniciado.")
    threading.Thread(target=comandos, daemon=True).start()
    monitorar()
