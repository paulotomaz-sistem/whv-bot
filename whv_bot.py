"""
WHV Bot - monitora a página oficial de status dos países (visto 462) e
avisa no Telegram quando um país passa para OPEN.

Comandos no Telegram:
  /start            ajuda
  /pais Brazil      começar a acompanhar um país (nome em inglês)
  /status           status atual dos países que você acompanha
  /lista            todos os países
  /parar            cancelar todos os alertas
"""
import os, json, time, threading
import requests
from bs4 import BeautifulSoup

URL = "https://immi.homeaffairs.gov.au/what-we-do/whm-program/status-of-country-caps"
TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
API = f"https://api.telegram.org/bot{TOKEN}"
INTERVALO = int(os.getenv("INTERVALO", "60"))
DATA_DIR = os.getenv("DATA_DIR", ".")
F_ESTADO = os.path.join(DATA_DIR, "estado.json")
F_ASSIN = os.path.join(DATA_DIR, "assinantes.json")   # {chat_id: [paises]}
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; WHVWatcher/1.0)"}
lock = threading.Lock()
os.makedirs(DATA_DIR, exist_ok=True)


def limpar(t): return t.replace("\u200b", "").replace("\xa0", " ").strip()


def normalizar(s):
    s = s.lower()
    if "ballot" in s: return "ballot"
    for k in ("open", "paused", "closed"):
        if k in s: return k
    return s or "desconhecido"


def parse_tabela(html):
    out = {}
    for tr in BeautifulSoup(html, "html.parser").select("table tr"):
        c = [limpar(td.get_text(" ")) for td in tr.find_all(["td", "th"])]
        if len(c) >= 2 and c[0] and c[0].lower() != "partner country":
            out[c[0]] = normalizar(c[1])
    return out


def buscar_status():
    try:
        r = requests.get(URL, headers=HEADERS, timeout=20)
        r.raise_for_status()
        return parse_tabela(r.text) or None
    except requests.RequestException as e:
        print("Falha ao ler a página:", e)
        return None


def ler(f):
    try:
        with open(f, encoding="utf-8") as fh: return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError): return {}


def gravar(f, d):
    with lock, open(f, "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False, indent=2)


def enviar(chat_id, msg):
    try:
        requests.post(f"{API}/sendMessage", json={"chat_id": chat_id, "text": msg}, timeout=15)
    except requests.RequestException as e:
        print("Erro Telegram:", e)


EMOJI = {"open": "🟢", "paused": "🟠", "closed": "🔴", "ballot": "🎟️"}


def achar_pais(nome, conhecidos):
    n = nome.strip().lower()
    for p in conhecidos:
        if p.lower() == n: return p
    return None


def comandos():
    """Escuta mensagens dos usuários (long polling)."""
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
            cmd, _, arg = txt.partition(" ")
            cmd = cmd.split("@")[0].lower()
            ass = ler(F_ASSIN)
            estado = ler(F_ESTADO)
            if cmd in ("/start", "/help"):
                enviar(chat, "👋 Eu aviso quando o visto 462 abre para o seu país.\n"
                             "/pais Brazil – acompanhar um país (nome em inglês)\n"
                             "/status – ver o status\n/lista – todos os países\n/parar – cancelar")
            elif cmd == "/lista":
                enviar(chat, "\n".join(f"{EMOJI.get(s,'')} {p}: {s}" for p, s in estado.items()) or "Ainda sem dados.")
            elif cmd == "/pais":
                p = achar_pais(arg, estado.keys()) if estado else arg.strip()
                if not p: enviar(chat, "País não encontrado. Use /lista para ver os nomes.")
                else:
                    ass.setdefault(chat, [])
                    if p not in ass[chat]: ass[chat].append(p)
                    gravar(F_ASSIN, ass)
                    enviar(chat, f"✅ Acompanhando {p}. Status agora: {estado.get(p, '?')}")
            elif cmd == "/status":
                ps = ass.get(chat, [])
                enviar(chat, "\n".join(f"{EMOJI.get(estado.get(p),'')} {p}: {estado.get(p,'?')}" for p in ps)
                       or "Você não acompanha nenhum país. Use /pais Brazil")
            elif cmd == "/parar":
                ass.pop(chat, None); gravar(F_ASSIN, ass)
                enviar(chat, "Alertas cancelados.")


def monitorar():
    anterior = ler(F_ESTADO)
    falhas = 0
    while True:
        atual = buscar_status()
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
                    if novo == "open":
                        enviar(chat, f"🚨🚨 [{pais.upper()}] INSCRIÇÕES ABERTAS! Entre no ImmiAccount AGORA!")
                    else:
                        enviar(chat, f"ℹ️ [{pais}] status mudou: {antigo} → {novo}")
            anterior = {**anterior, **atual}
            gravar(F_ESTADO, anterior)
        time.sleep(INTERVALO)


if __name__ == "__main__":
    print("Bot WHV iniciado.")
    threading.Thread(target=comandos, daemon=True).start()
    monitorar()
