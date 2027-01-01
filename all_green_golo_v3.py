"""
ALL GREEN GOLO V5 (5 bots):
  1. OVER05HT: Over 0.5 golos na 1.ª parte, com 0-0 entre os 12' e os 24'
  2. CANTOS:   pelo menos mais 1 canto até ao fim da parte, com ataque:
               30'-36' (1.ª parte) e 78'-84' (2.ª parte)
  3. GOLOS:    Over golos atuais + 0.5  (55'-80')
  4. AGRESSIVO: Over golos atuais + 0.5 (30'-75'), filtros mais largos,
               sempre 0.20€, até 10 por dia
  5. PRÉ-JOGO: uma dupla ou tripla por dia (1.ª e 2.ª divisões europeias):
               vencedor, dupla hipótese, golos e ambas marcam

Estratégia do bot GOLOS
  1. Janela 55'-80', diferença no marcador <= 2.
  2. Exige uma leitura anterior (2 a 12 min) com remates novos: pressão ATUAL.
  3. Modelo Poisson estima a probabilidade de haver pelo menos mais 1 golo.
  4. O alerta indica a ODD MÍNIMA. Abaixo dela não se aposta.
  5. Cada sinal é registado e liquidado (green/red) automaticamente.

Banca: cada sinal indica quanto apostar conforme o risco (mínimo 0.20€).
  Se não entrares, responde "não" à mensagem da aposta no Telegram.

Os coeficientes do modelo são estimativas iniciais, NÃO calibradas.
Usar em papel até haver pelo menos 200 sinais liquidados.

Uso
  python all_green_golo_v4.py              # um ciclo
  DURACAO_MIN=350 python all_green_golo_v4.py   # ciclo contínuo
  python all_green_golo_v4.py --relatorio
  python all_green_golo_v4.py --ligas      # confirma as ligas do pré-jogo
  python all_green_golo_v4.py --ver-stats ID_DO_JOGO  # nomes das estatísticas
  python all_green_golo_v4.py --ver-odds ID_DO_JOGO   # requer plano pago
"""

import base64
import json
import logging
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

API_BASE = "https://api.goal-api.com/v1"
API_KEY = (os.getenv("GOAL_API_KEY") or os.getenv("FOOTBALL_API_KEY")
           or os.getenv("API_KEY") or "").strip()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT = (os.getenv("TELEGRAM_CHAT_ID_NANDO")
                 or os.getenv("TELEGRAM_CHAT_ID") or "").strip()
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main").strip()

STATE_FILE = "all_green_golo_state.json"
TZ = ZoneInfo("Europe/Lisbon")

# Janela e filtros
MIN_INI, MIN_FIM = 55, 80
DIF_GOLOS_MAX = 2
PROB_MIN, PROB_MAX = 0.40, 0.82
FATOR_MIN = 1.10          # pressão pelo menos 10% acima da média
MARGEM = 0.06             # valor exigido acima da odd justa

# Mercado OVER 0.5 HT (golo até ao intervalo, com 0-0)
HT05_MIN_INI, HT05_MIN_FIM = 12, 24   # depois dos 24' já não chega aos 55%
HT05_PROB_MIN = 0.55        # estimativa, não calibrada
HT05_FATOR_MIN = 1.10       # pressão pelo menos 10% acima da média
HT05_REMATES_BALIZA_MIN = 1
HT05_STATS_POR_CICLO = 3


# Cantos: pelo menos mais 1 canto até ao fim da parte
CANTO_JANELAS = {"canto1p": (30, 36), "canto2p": (78, 84)}
CANTOS_1P = 4.6               # média na 1.ª parte (estimativa, não calibrada)
CANTOS_2P = 5.2               # média na 2.ª parte (estimativa, não calibrada)
CANTO_PROB_MIN, CANTO_PROB_MAX = 0.65, 0.85  # acima: odd inútil
CANTO_FATOR_MIN = 1.10        # ataque pelo menos 10% acima da média
CANTO_STATS_POR_CICLO = 3

REVER_SEG = 300               # over 0.5 HT e cantos: não repetir o jogo antes de 5 min


# Bot agressivo: mais entradas, filtros mais largos, sempre a aposta mínima
AGR_MIN_INI, AGR_MIN_FIM = 30, 75
AGR_PROB_MIN, AGR_PROB_MAX = 0.55, 0.82
AGR_FATOR_MIN = 1.0           # basta pressão na média
AGR_STATS_POR_CICLO = 2       # cada jogo verificado gasta 1 pedido
AGR_MAX_DIA = 10              # trava de segurança: 10 x 0.20 = 2 euros

# Bot pré-jogo: uma dupla ou tripla por dia, nas principais ligas
PRE_HORA = 10                 # só procura a partir desta hora
PRE_MAX_JOGOS = 60            # cada jogo gasta até 2 pedidos
PRE_MIN_HISTORICO = 6         # jogos mínimos por equipa
PRE_PERNA_MIN, PRE_PERNA_MAX = 0.65, 0.84  # acima: odd inútil
PRE_TRIPLA_MIN = 0.40         # probabilidade conjunta mínima para tripla
NAO_INICIADO = {"", "scheduled", "notstarted", "ns", "timed", "fixture"}
# país: 1.ª e 2.ª divisão (confirmar os nomes com --ligas)
LIGAS = {
    "portugal": ("Primeira Liga", "Liga Portugal", "Liga Portugal Betclic",
                 "Liga Portugal 2", "Segunda Liga"),
    "england": ("Premier League", "Championship"),
    "spain": ("La Liga", "LaLiga", "Primera Division", "Segunda Division",
              "La Liga 2", "LaLiga2"),
    "italy": ("Serie A", "Serie B"),
    "germany": ("Bundesliga", "2. Bundesliga"),
    "france": ("Ligue 1", "Ligue 2"),
    "netherlands": ("Eredivisie", "Eerste Divisie"),
    "belgium": ("Jupiler Pro League", "Pro League", "First Division A",
                "Challenger Pro League", "First Division B"),
    "turkey": ("Super Lig", "1. Lig"),
    "scotland": ("Premiership", "Championship"),
}

# Betclic
ODD_MIN_CASA = 1.20           # a casa não aceita abaixo disto
SO_LIGAS_PRINCIPAIS = True    # sinais só das ligas em LIGAS (confirmar com --ligas)

# Gestão da banca: quanto apostar conforme o risco
BANCA_INICIAL = 5.00          # euros
APOSTA_MIN = 0.20             # mínimo da casa
RISCOS = (                    # probabilidade mínima, nível, % da banca
    (0.80, "🟢 Risco baixo", 0.06),
    (0.70, "🟡 Risco médio", 0.05),
    (0.00, "🔴 Risco alto", 0.04),
)

# Modelo
GOLOS_MEDIA = 2.7
MEDIA_90 = {"target": 8.5, "shots": 20.0, "corners": 10.0, "dangerous": 90.0}
PESOS = {"target": 0.45, "shots": 0.25, "corners": 0.15, "dangerous": 0.15}

# Consumo da API (plano gratuito: confirmar o limite na tua conta)
LIMITE_DIARIO = int(os.getenv("LIMITE_DIARIO", "950"))
STATS_POR_CICLO = 4
INTERVALO_SEG = 150      # leituras repetidas para medir a pressão (2 a 12 min)
DURACAO_MIN = int(os.getenv("DURACAO_MIN", "0"))

FINAIS = {"finished", "ft", "fulltime", "ended", "matchfinished"}
FINAIS_PROLONGAMENTO = {"aet", "afterextratime", "pen", "afterpenalties"}
PARADOS = FINAIS | FINAIS_PROLONGAMENTO | {
    "ht", "halftime", "postponed", "cancelled", "abandoned",
    "suspended", "extratime", "penalties"}

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("ALL_GREEN_GOLO")


def agora():
    return datetime.now(TZ)


def normalizar(v):
    return re.sub(r"[^a-z0-9]", "", str(v or "").lower())


def numero(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"\d+", str(v))
    return int(m.group()) if m else None


# ---------------------------------------------------------------- HTTP
def request_json(url, method="GET", retries=1, **kw):
    for tentativa in range(retries + 1):
        try:
            r = requests.request(method, url, timeout=20, **kw)
            if r.status_code == 429:
                time.sleep(15 * (tentativa + 1))
                continue
            if r.status_code >= 400:
                # não registar o URL: o do Telegram contém o token
                log.warning("HTTP %s", r.status_code)
                return {}
            return r.json() if r.text else {}
        except (requests.RequestException, ValueError) as e:
            log.warning("Erro de rede: %s", type(e).__name__)
            time.sleep(3)
    return {}


def api_get(estado, caminho):
    """Pedido à GOAL API com orçamento diário (dia UTC)."""
    dia = datetime.now(ZoneInfo("UTC")).date().isoformat()
    uso = estado.setdefault("uso", {})
    if uso.get("dia") != dia:
        uso.update(dia=dia, n=0)
    if uso["n"] >= LIMITE_DIARIO:
        log.warning("Orçamento diário da API esgotado.")
        return {}
    uso["n"] += 1
    return request_json(API_BASE + caminho,
                        headers={"Authorization": f"Bearer {API_KEY}"})


# ---------------------------------------------------------------- Estado
def gh(method="GET", **kw):
    url = (f"https://api.github.com/repos/{GITHUB_REPOSITORY}"
           f"/contents/{STATE_FILE}")
    cab = {"Authorization": f"Bearer {GITHUB_TOKEN}",
           "Accept": "application/vnd.github+json"}
    return request_json(url, method=method, headers=cab, **kw)


def carregar_estado():
    estado = {"sinais": {}, "snapshots": {}, "uso": {}}
    if GITHUB_TOKEN and GITHUB_REPOSITORY:
        r = gh(params={"ref": GITHUB_BRANCH})
        if r.get("content"):
            estado.update(json.loads(base64.b64decode(r["content"])))
            return estado
    if os.path.isfile(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            estado.update(json.load(f))
    return estado


def guardar_local(estado):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(estado, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_FILE)


def guardar_estado(estado):
    guardar_local(estado)
    if not (GITHUB_TOKEN and GITHUB_REPOSITORY):
        return
    atual = gh(params={"ref": GITHUB_BRANCH})
    payload = {
        "message": "Atualizar estado ALL GREEN GOLO [skip ci]",
        "branch": GITHUB_BRANCH,
        "content": base64.b64encode(
            json.dumps(estado, ensure_ascii=False, indent=1).encode()
        ).decode(),
    }
    if atual.get("sha"):
        payload["sha"] = atual["sha"]
    if not gh("PUT", json=payload).get("content"):
        log.error("Falha ao guardar estado no GitHub.")


# ---------------------------------------------------------------- Telegram
def enviar_telegram(texto):
    print("\n" + texto + "\n")
    if not (TELEGRAM_TOKEN and TELEGRAM_CHAT):
        log.error("Telegram não configurado.")
        return False
    r = request_json(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
        method="POST", json={"chat_id": TELEGRAM_CHAT, "text": texto})
    return bool(r.get("ok"))


# ---------------------------------------------------------------- Parsing
def marcador(j):
    for a, b in (("homeTeamScore", "awayTeamScore"),
                 ("homeScore", "awayScore")):
        h, f = numero(j.get(a)), numero(j.get(b))
        if h is not None and f is not None:
            return h, f
    return None


def estado_jogo(j):
    return normalizar(j.get("matchStatus") or j.get("status"))


def minuto_jogo(j):
    clock = j.get("clock") if isinstance(j.get("clock"), dict) else {}
    for v in (j.get("matchElapsed"), j.get("matchMinute"),
              clock.get("elapsed"), clock.get("minute"), j.get("matchStatus")):
        # ignora textos que não são minutos (datas, "2H", etc.)
        if re.fullmatch(r"\s*\d{1,3}(\s*\+\s*\d+)?\s*'?", str(v)):
            return numero(v)
    return None


def nome(j, lado):
    e = j.get(lado + "Team") or j.get(lado)
    if isinstance(e, dict):
        return e.get("name", lado)
    return j.get(lado + "TeamName") or lado


def ler_estatisticas(resposta, periodo="fullTime"):
    dados = resposta.get("data") if isinstance(resposta, dict) else None
    if not isinstance(dados, dict):
        return None
    linhas = (dados.get("match") or {}).get(periodo) or []
    mapa = {"corners": "corners", "ontarget": "target",
            "offtarget": "offtarget", "dangerousattacks": "dangerous"}
    t = {}
    for item in linhas:
        k = mapa.get(normalizar(item.get("type")))
        h, a = numero(item.get("home")), numero(item.get("away"))
        if k and h is not None and a is not None:
            t[k] = h + a
    if not {"corners", "target", "offtarget"} <= t.keys():
        return None
    t["shots"] = t["target"] + t.pop("offtarget")
    return t


# ---------------------------------------------------------------- Modelo
def fator_pressao(t, minuto):
    soma = peso = 0.0
    for k, w in PESOS.items():
        if k in t:
            esperado = MEDIA_90[k] * minuto / 90
            soma += w * t[k] / esperado
            peso += w
    racio = soma / peso
    # encolhe para 1.0: poucos minutos = pouca evidência
    f = 1 + 0.6 * (racio - 1) * minuto / (minuto + 30)
    return min(max(f, 0.75), 1.35)


def prob_mais_um_golo(t, minuto):
    # 55% dos golos na 2.ª parte, mais uma parcela de compensação
    restante = 0.55 * max(90 - minuto, 0) / 45 + 0.05
    fator = fator_pressao(t, minuto)
    return 1 - math.exp(-GOLOS_MEDIA * restante * fator), fator


def pressao_recente(atual, anterior):
    if not anterior:
        return False
    idade = (agora() - datetime.fromisoformat(anterior["em"])).total_seconds()
    if not 120 <= idade <= 720:
        return False
    novos = atual["shots"] - anterior["shots"]
    perigo = atual.get("dangerous", 0) - anterior.get("dangerous", 0)
    cantos = atual["corners"] - anterior["corners"]
    return novos >= 2 or (novos >= 1 and (cantos >= 1 or perigo >= 6))


# ---------------------------------------------------------------- Sinais
def linha(s):
    if "pernas" in s:
        return " + ".join(f"{p['jogo']}: {p['texto']}" for p in s["pernas"])
    if s.get("mercado") in CANTO_JANELAS:
        parte = "1.ª" if s["mercado"] == "canto1p" else "2.ª"
        return (f"Mais 1 canto na {parte} parte "
                f"(Over {s['cantos'] + 0.5} cantos no marcador de cantos"
                f"{' da 1.ª parte' if s['mercado'] == 'canto1p' else ' do jogo'})")
    if s.get("mercado") == "over05ht":
        return "Over 0.5 golos 1.ª parte"
    return f"Over {s['golos'] + 0.5} golos"


def fechar(estado, s, resultado):
    s["resultado"] = resultado
    icone = {"GREEN": "✅", "RED": "❌"}.get(resultado, "↩️")
    enviar_telegram(
        f"{icone} {resultado}\n{s['jogo']}\n"
        + f"{linha(s)}"
        + ("\n\n" if "pernas" in s else f" (sinal aos {s['minuto']}')\n\n")
        + relatorio(estado, s.get("mercado", "golos")))


def verificar_pendentes(estado, ao_vivo):
    """Liquida os sinais do bot de golos."""
    for chave, s in estado["sinais"].items():
        # sinais de mercados retirados ficam no histórico, sem serem tratados
        if s["resultado"] or s.get("mercado", "golos") not in ("golos", "agressivo"):
            continue
        fid = s.get("fid", chave)
        j = ao_vivo.get(fid)
        if j is None:
            idade = agora() - datetime.fromisoformat(s["em"])
            ultima = s.get("verificado")
            if idade < timedelta(minutes=20) or (
                    ultima and agora() - datetime.fromisoformat(ultima)
                    < timedelta(minutes=15)):
                continue
            s["verificado"] = agora().isoformat()
            j = api_get(estado, f"/fixtures/{fid}").get("data")
            if not isinstance(j, dict):
                continue
        st = estado_jogo(j)
        if st in FINAIS_PROLONGAMENTO | {"postponed", "cancelled", "abandoned"}:
            s["resultado"] = "VERIFICAR"  # o prolongamento não conta
            continue
        m = marcador(j)
        if m and sum(m) >= s["golos"] + 1:
            fechar(estado, s, "GREEN")
        elif m and st in FINAIS:
            fechar(estado, s, "RED")


def relatorio(estado, mercado="golos"):
    decididos = [s for s in estado["sinais"].values()
                 if s.get("mercado", "golos") == mercado
                 and s["resultado"] in ("GREEN", "RED")]
    n = len(decididos)
    if not n:
        return "Ainda sem sinais liquidados."
    greens = sum(s["resultado"] == "GREEN" for s in decididos)
    necessario = sum(1 / s["odd_min"] for s in decididos) / n
    lucro = sum(s["odd_min"] - 1 if s["resultado"] == "GREEN" else -1
                for s in decididos)
    return (f"📈 {mercado.upper()}: {greens}/{n} greens ({greens / n:.0%})\n"
            f"Necessário para não perder: {necessario:.0%}\n"
            f"Saldo teórico (1u à odd mínima): {lucro:+.2f}u")


def odd_minima(p):
    return max((1 + MARGEM) / p, ODD_MIN_CASA)


def alerta(j, t, minuto, golos, p, fator):
    h, a = golos
    return (
        f"🟢 ALL GREEN GOLO V5\n"
        f"⚽ {nome(j, 'home')} {h}-{a} {nome(j, 'away')}\n"
        f"🏆 {(j.get('league') or {}).get('name', '')}\n"
        f"⏱️ {minuto}' ({agora():%H:%M:%S})\n\n"
        f"Remates {t['shots']} | À baliza {t['target']} | "
        f"Cantos {t['corners']}\n"
        f"Pressão: {fator:.2f}x | Probabilidade estimada: {p:.0%}\n\n"
        f"✅ OVER {h + a + 0.5} GOLOS (90 min)\n"
        f"💰 ODD MÍNIMA: {odd_minima(p):.2f}\n"
        f"⛔ Abaixo disso, ou se já houve golo: não entrar.")


# ---------------------------------------------------------------- Over 0.5 HT
def prob_over05ht(minuto, fator):
    """Probabilidade de haver pelo menos 1 golo até ao intervalo."""
    # 45% dos golos na 1.ª parte; 47' para contar a compensação
    lam = GOLOS_MEDIA * 0.45 * max(47 - minuto, 0) / 47 * fator
    return 1 - math.exp(-lam)


def alerta_over05ht(j, t, minuto, p, fator):
    return (
        f"🟤 OVER 0.5 HT\n"
        f"⚽ {nome(j, 'home')} 0-0 {nome(j, 'away')}\n"
        f"🏆 {(j.get('league') or {}).get('name', '')}\n"
        f"⏱️ {minuto}' ({agora():%H:%M:%S})\n\n"
        f"Remates {t['shots']} | À baliza {t['target']} | "
        f"Cantos {t['corners']}\n"
        f"Pressão: {fator:.2f}x | Probabilidade estimada: {p:.0%}\n\n"
        f"✅ OVER 0.5 GOLOS (1.ª parte)\n"
        f"💰 ODD MÍNIMA: {odd_minima(p):.2f}\n"
        f"⛔ Abaixo disso, ou se já houve golo: não entrar.")


def ciclo_over05ht(estado, ao_vivo, cache):
    lidos = estado.setdefault("over05ht_lido", {})
    candidatos = []
    for fid, j in ao_vivo.items():
        minuto, golos = minuto_jogo(j), marcador(j)
        if (golos != (0, 0) or minuto is None
                or not HT05_MIN_INI <= minuto <= HT05_MIN_FIM
                or estado_jogo(j) in PARADOS
                or f"{fid}:over05ht" in estado["sinais"]):
            continue
        # nem com a pressão máxima chega ao mínimo: não gastar pedidos
        if prob_over05ht(minuto, 1.35) >= HT05_PROB_MIN:
            candidatos.append((minuto, fid, j))

    pedidos = 0
    # primeiro os minutos mais cedo: maior probabilidade e melhor margem
    for minuto, fid, j in sorted(candidatos, key=lambda c: c[0]):
        t, pedidos = stats_partilhadas(estado, fid, cache, lidos, pedidos,
                                       HT05_STATS_POR_CICLO)
        if not t or t["target"] < HT05_REMATES_BALIZA_MIN:
            continue
        fator = fator_pressao(t, minuto)
        p = prob_over05ht(minuto, fator)
        if fator < HT05_FATOR_MIN or p < HT05_PROB_MIN:
            continue
        if enviar_telegram(alerta_over05ht(j, t, minuto, p, fator)):
            estado["sinais"][f"{fid}:over05ht"] = {
                "mercado": "over05ht", "fid": fid,
                "jogo": f"{nome(j, 'home')} vs {nome(j, 'away')}",
                "minuto": minuto, "golos": 0,
                "prob": round(p, 3), "odd_min": round(odd_minima(p), 2),
                "fator": round(fator, 2), "resultado": None,
                "em": agora().isoformat()}
            guardar_estado(estado)


def verificar_over05ht(estado, ao_vivo):
    for s in estado["sinais"].values():
        if s["resultado"] or s.get("mercado") != "over05ht":
            continue
        fid, j = s["fid"], ao_vivo.get(s["fid"])
        idade = agora() - datetime.fromisoformat(s["em"])
        if j is None:
            ultima = s.get("verificado")
            if idade < timedelta(minutes=20) or (
                    ultima and agora() - datetime.fromisoformat(ultima)
                    < timedelta(minutes=15)):
                continue
            s["verificado"] = agora().isoformat()
            j = api_get(estado, f"/fixtures/{fid}").get("data")
            if not isinstance(j, dict):
                continue
        st, m, minuto = estado_jogo(j), marcador(j), minuto_jogo(j)
        intervalo = st in ("ht", "halftime")
        na_1p = intervalo or (minuto is not None and minuto <= 45
                              and st not in FINAIS | FINAIS_PROLONGAMENTO
                              | {"2h", "secondhalf"})
        if st in ("postponed", "cancelled", "abandoned"):
            s["resultado"] = "VERIFICAR"
        elif na_1p and m and sum(m) >= 1:
            fechar(estado, s, "GREEN")
        elif m == (0, 0) and (intervalo or not na_1p):
            fechar(estado, s, "RED")  # 0-0 agora = 0-0 ao intervalo
        elif (m and not na_1p) or idade > timedelta(hours=3):
            # intervalo não apanhado: não se sabe quando foi o golo
            s["resultado"] = "VERIFICAR"
            enviar_telegram(f"⚠️ VERIFICAR À MÃO\n{s['jogo']}\n{linha(s)}")


# ---------------------------------------------------------------- Cantos
def prob_canto(mercado, minuto, fator):
    """Probabilidade de pelo menos mais 1 canto até ao fim da parte."""
    if mercado == "canto1p":
        lam = CANTOS_1P * fator * (47 - minuto) / 47  # 47' com compensação
    else:
        lam = CANTOS_2P * fator * (95 - minuto) / 50  # 95' com compensação
    return 1 - math.exp(-lam)


def alerta_canto(mercado, j, t, minuto, golos, p, fator):
    h, a = golos
    parte = "1.ª" if mercado == "canto1p" else "2.ª"
    onde = "cantos da 1.ª parte" if mercado == "canto1p" else "cantos do jogo"
    return (
        f"🟡 CANTO {parte} PARTE\n"
        f"⚽ {nome(j, 'home')} {h}-{a} {nome(j, 'away')}\n"
        f"🏆 {(j.get('league') or {}).get('name', '')}\n"
        f"⏱️ {minuto}' ({agora():%H:%M:%S}) | 🚩 Cantos: {t['corners']}\n\n"
        f"Remates {t['shots']} | À baliza {t['target']} | "
        f"Ataques perigosos {t.get('dangerous', 's/d')}\n"
        f"Pressão: {fator:.2f}x | Probabilidade estimada: {p:.0%}\n\n"
        f"✅ OVER {t['corners'] + 0.5} ({onde})\n"
        f"💰 ODD MÍNIMA: {odd_minima(p):.2f}\n"
        f"⛔ Abaixo disso, ou se já houve outro canto: não entrar.")


def stats_partilhadas(estado, fid, cache, lidos, pedidos, limite):
    """Devolve (estatísticas, pedidos gastos). Reutiliza o que já foi pedido."""
    if fid in cache:
        return cache[fid], pedidos
    ultima = lidos.get(fid)
    if pedidos >= limite or (ultima and (
            agora() - datetime.fromisoformat(ultima)).total_seconds() < REVER_SEG):
        return None, pedidos
    cache[fid] = ler_estatisticas(api_get(estado, f"/fixtures/{fid}/statistics"))
    lidos[fid] = agora().isoformat()
    return cache[fid], pedidos + 1


def total_cantos(resposta):
    """Total de cantos, ou None se a API não os indicar."""
    dados = resposta.get("data") if isinstance(resposta, dict) else None
    if not isinstance(dados, dict):
        return None
    for item in (dados.get("match") or {}).get("fullTime") or []:
        if normalizar(item.get("type")) == "corners":
            h, a = numero(item.get("home")), numero(item.get("away"))
            if h is not None and a is not None:
                return h + a
    return None


def ciclo_cantos(estado, ao_vivo, cache):
    lidos = estado.setdefault("cantos_lido", {})
    pedidos = 0
    for fid, j in ao_vivo.items():
        minuto, golos = minuto_jogo(j), marcador(j)
        if (not golos or minuto is None or estado_jogo(j) in PARADOS
                or abs(golos[0] - golos[1]) > 1):  # jogo equilibrado
            continue
        mercado = next((m for m, (ini, fim) in CANTO_JANELAS.items()
                        if ini <= minuto <= fim), None)
        if not mercado or f"{fid}:{mercado}" in estado["sinais"]:
            continue
        t, pedidos = stats_partilhadas(estado, fid, cache, lidos, pedidos,
                                       CANTO_STATS_POR_CICLO)
        if not t:
            continue
        fator = fator_pressao(t, minuto)
        p = prob_canto(mercado, minuto, fator)
        if fator < CANTO_FATOR_MIN or not CANTO_PROB_MIN <= p <= CANTO_PROB_MAX:
            continue
        if enviar_telegram(alerta_canto(mercado, j, t, minuto, golos, p, fator)):
            estado["sinais"][f"{fid}:{mercado}"] = {
                "mercado": mercado, "fid": fid,
                "jogo": f"{nome(j, 'home')} vs {nome(j, 'away')}",
                "minuto": minuto, "golos": sum(golos), "cantos": t["corners"],
                "prob": round(p, 3), "odd_min": round(odd_minima(p), 2),
                "fator": round(fator, 2), "resultado": None,
                "em": agora().isoformat()}
            guardar_estado(estado)


def verificar_cantos(estado, ao_vivo):
    """GREEN assim que há mais 1 canto; RED no intervalo ou no fim."""
    for s in estado["sinais"].values():
        if s["resultado"] or s.get("mercado") not in CANTO_JANELAS:
            continue
        fid, j = s["fid"], ao_vivo.get(s["fid"])
        idade = agora() - datetime.fromisoformat(s["em"])
        ultima = s.get("verificado")
        parou = j is not None and estado_jogo(j) in FINAIS | {"ht", "halftime"}
        if not parou and ultima and (
                agora() - datetime.fromisoformat(ultima) < timedelta(minutes=5)):
            continue
        if j is None:
            if idade < timedelta(minutes=10):
                continue
            s["verificado"] = agora().isoformat()
            j = api_get(estado, f"/fixtures/{fid}").get("data")
            if not isinstance(j, dict):
                continue
        s["verificado"] = agora().isoformat()
        st, minuto = estado_jogo(j), minuto_jogo(j)
        if s["mercado"] == "canto1p":
            acabou = st in ("ht", "halftime")
            # depois do intervalo o total já não é o da 1.ª parte
            tarde = (st in FINAIS | FINAIS_PROLONGAMENTO | {"2h", "secondhalf"}
                     or (minuto or 0) > 50)
        else:
            acabou = st in FINAIS
            tarde = st in FINAIS_PROLONGAMENTO | {"extratime", "penalties"}
        anulado = st in ("postponed", "cancelled", "abandoned")
        if not (tarde or anulado):
            n = total_cantos(api_get(estado, f"/fixtures/{fid}/statistics"))
            if n is not None and n > s["cantos"]:
                fechar(estado, s, "GREEN")
                continue
            if n is not None and acabou:
                fechar(estado, s, "RED")
                continue
            if idade < timedelta(hours=3):
                continue
        s["resultado"] = "VERIFICAR"
        enviar_telegram(f"⚠️ VERIFICAR À MÃO\n{s['jogo']}\n{linha(s)}")


# ---------------------------------------------------------------- Pré-jogo
def pais_e_liga(j):
    liga = j.get("league") if isinstance(j.get("league"), dict) else {}
    pais = (liga.get("country") or liga.get("countryName")
            or j.get("country") or j.get("countryName") or "")
    if isinstance(pais, dict):
        pais = pais.get("name", "")
    return normalizar(pais), normalizar(liga.get("name") or j.get("leagueName"))


def liga_principal(j):
    pais, liga = pais_e_liga(j)
    return liga in {normalizar(n) for n in LIGAS.get(pais, ())}


def jogos_do_dia(estado):
    dia = agora().date().isoformat()
    jogos = []
    for offset in range(0, 1000, 100):
        r = api_get(estado, f"/fixtures/date/{dia}?limit=100&offset={offset}")
        dados = r.get("data")
        if not isinstance(dados, list):
            break
        jogos += dados
        if not (r.get("pagination") or {}).get("hasMore"):
            break
    return jogos


def id_equipa(j, lado):
    e = j.get(lado + "Team")
    v = (e.get("id") if isinstance(e, dict) else None) or j.get(lado + "TeamId")
    return str(v) if v else None


def medias(estado, equipa, memo):
    """(golos marcados, sofridos) por jogo nos últimos 10, ou None."""
    if equipa in memo:
        return memo[equipa]
    hoje = agora().date()
    r = api_get(estado, f"/results?teamId={equipa}&limit=100"
                        f"&from={hoje - timedelta(days=240)}&to={hoje}")
    jogos = []
    for j in r.get("data") or []:
        m = marcador(j)
        if not m or estado_jogo(j) in FINAIS_PROLONGAMENTO:
            continue
        data = str(j.get("matchDate") or j.get("date") or "")
        if id_equipa(j, "home") == equipa:
            jogos.append((data, m[0], m[1]))
        elif id_equipa(j, "away") == equipa:
            jogos.append((data, m[1], m[0]))
    jogos = sorted(jogos, reverse=True)[:10]
    n = len(jogos)
    memo[equipa] = None
    if n >= PRE_MIN_HISTORICO:
        # junta 5 jogos "médios" para não confiar em séries curtas
        memo[equipa] = tuple(
            (sum(j[i] for j in jogos) + 5 * GOLOS_MEDIA / 2) / (n + 5)
            for i in (1, 2))
    return memo[equipa]


def poisson(lam, k):
    return math.exp(-lam) * lam ** k / math.factorial(k)


def opcoes_pre(lam_c, lam_f, casa_nome, fora_nome):
    """[(tipo, probabilidade, texto)] de todos os mercados de um jogo."""
    grelha = [(x, y, poisson(lam_c, x) * poisson(lam_f, y))
              for x in range(11) for y in range(11)]
    mercados = (
        ("casa", f"Vence {casa_nome}", lambda x, y: x > y),
        ("fora", f"Vence {fora_nome}", lambda x, y: y > x),
        ("1x", f"Dupla hipótese: {casa_nome} ou empate", lambda x, y: x >= y),
        ("x2", f"Dupla hipótese: {fora_nome} ou empate", lambda x, y: y >= x),
        ("12", "Dupla hipótese: não há empate", lambda x, y: x != y),
        ("over15", "Over 1.5 golos", lambda x, y: x + y >= 2),
        ("over25", "Over 2.5 golos", lambda x, y: x + y >= 3),
        ("under35", "Under 3.5 golos", lambda x, y: x + y <= 3),
        ("btts", "Ambas marcam: SIM", lambda x, y: x > 0 and y > 0),
    )
    return [(tipo, sum(p for x, y, p in grelha if ganha(x, y)), texto)
            for tipo, texto, ganha in mercados]


def ciclo_pre(estado):
    """Uma múltipla por dia: tripla se houver 3 jogos fortes, senão dupla."""
    hoje = agora().date().isoformat()
    if agora().hour < PRE_HORA or estado.get("pre_dia") == hoje:
        return
    jogos = jogos_do_dia(estado)
    if not jogos:
        return  # falha da API: volta a tentar no ciclo seguinte
    estado["pre_dia"] = hoje
    por_jogar = [j for j in jogos if j.get("id") and liga_principal(j)
                 and estado_jogo(j) in NAO_INICIADO
                 and id_equipa(j, "home") and id_equipa(j, "away")]
    log.info("Pré-jogo: %s jogos hoje, %s das ligas escolhidas por começar",
             len(jogos), len(por_jogar))
    memo, pernas = {}, []
    for j in por_jogar[:PRE_MAX_JOGOS]:
        c = medias(estado, id_equipa(j, "home"), memo)
        f = medias(estado, id_equipa(j, "away"), memo) if c else None
        if not (c and f):
            continue
        lam_c = (c[0] + f[1]) / 2 * 1.10  # fator casa
        lam_f = (f[0] + c[1]) / 2 * 0.90
        casa, fora = nome(j, "home"), nome(j, "away")
        boas = [o for o in opcoes_pre(lam_c, lam_f, casa, fora)
                if PRE_PERNA_MIN <= o[1] <= PRE_PERNA_MAX]
        if boas:
            tipo, p, texto = max(boas, key=lambda o: o[1])
            pernas.append({"fid": str(j["id"]), "tipo": tipo, "p": round(p, 3),
                           "jogo": f"{casa} vs {fora}", "texto": texto,
                           "res": None})
    pernas = sorted(pernas, key=lambda x: x["p"], reverse=True)[:3]
    if len(pernas) == 3 and math.prod(x["p"] for x in pernas) < PRE_TRIPLA_MIN:
        pernas = pernas[:2]
    if len(pernas) < 2:
        log.info("Pré-jogo: hoje não há duas seleções fortes.")
        return
    p = math.prod(x["p"] for x in pernas)
    tipo_nome = "TRIPLA" if len(pernas) == 3 else "DUPLA"
    texto = f"🟣 {tipo_nome} PRÉ-JOGO\n\n"
    for i, x in enumerate(pernas, 1):
        texto += f"{i}) {x['jogo']}\n✅ {x['texto']} ({x['p']:.0%})\n\n"
    texto += (f"Probabilidade conjunta estimada: {p:.0%}\n"
              f"💰 ODD TOTAL MÍNIMA: {odd_minima(p):.2f}\n"
              f"⛔ Abaixo disso, não entrar.")
    if not enviar_telegram(texto):
        estado.pop("pre_dia")
        return
    estado["sinais"][f"pre:{hoje}"] = {
        "mercado": "pre", "pernas": pernas, "jogo": f"{tipo_nome} pré-jogo",
        "minuto": 0, "prob": round(p, 3), "odd_min": round(odd_minima(p), 2),
        "resultado": None, "em": agora().isoformat()}
    guardar_estado(estado)


def resolver_perna(tipo, m):
    x, y = m
    return {"casa": x > y, "fora": y > x, "1x": x >= y, "x2": y >= x,
            "12": x != y, "over15": x + y >= 2, "over25": x + y >= 3,
            "under35": x + y <= 3, "btts": x > 0 and y > 0}[tipo]


def verificar_pre(estado, ao_vivo):
    """Liquida cada perna no fim do jogo."""
    for s in estado["sinais"].values():
        if s["resultado"] or s.get("mercado") != "pre":
            continue
        for x in s["pernas"]:
            if x["res"]:
                continue
            j = ao_vivo.get(x["fid"])
            if j is None:
                ultima = x.get("verificado") or s["em"]
                if agora() - datetime.fromisoformat(ultima) < timedelta(minutes=30):
                    continue
                x["verificado"] = agora().isoformat()
                j = api_get(estado, f"/fixtures/{x['fid']}").get("data")
            if not isinstance(j, dict):
                continue
            st, m = estado_jogo(j), marcador(j)
            if st in FINAIS_PROLONGAMENTO | {"postponed", "cancelled", "abandoned"}:
                x["res"] = "VERIFICAR"
            elif st in FINAIS and m:
                x["res"] = "GREEN" if resolver_perna(x["tipo"], m) else "RED"
        res = [x["res"] for x in s["pernas"]]
        velho = agora() - datetime.fromisoformat(s["em"]) > timedelta(hours=36)
        if "RED" in res:
            fechar(estado, s, "RED")
        elif all(r == "GREEN" for r in res):
            fechar(estado, s, "GREEN")
        elif None not in res or velho:
            s["resultado"] = "VERIFICAR"
            enviar_telegram(f"⚠️ VERIFICAR À MÃO\n{s['jogo']}\n{linha(s)}")


# ---------------------------------------------------------------- Banca
def dados_banca(estado):
    return estado.setdefault("gestao", {
        "saldo": BANCA_INICIAL, "abertas": {}, "offset": 0})


def valor_aposta(saldo, prob):
    nivel, pct = next((n, p) for minimo, n, p in RISCOS if prob >= minimo)
    # arredonda para baixo a 5 cêntimos, sem descer do mínimo
    valor = math.floor(saldo * pct * 20 + 1e-6) / 20
    return nivel, max(valor, APOSTA_MIN)


def ler_respostas(estado):
    """"não" anula a última aposta, ou aquela a que se responde."""
    b = dados_banca(estado)
    if not (TELEGRAM_TOKEN and TELEGRAM_CHAT):
        return
    r = request_json(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates",
                     params={"offset": b["offset"], "timeout": 0})
    for u in r.get("result") or []:
        b["offset"] = u["update_id"] + 1
        m = u.get("message") or {}
        if (str((m.get("chat") or {}).get("id")) != TELEGRAM_CHAT
                or str(m.get("text", "")).strip().lower() not in ("nao", "não")):
            continue
        citada = (m.get("reply_to_message") or {}).get("text", "")
        chaves = [k for k, a in b["abertas"].items()
                  if a["desde"] <= m.get("date", 0)
                  and (not citada or a["id"] in citada)]
        if chaves:
            a = b["abertas"].pop(chaves[-1])
            enviar_telegram(f"↩️ Aposta anulada: {a['id']}")


def liquidar_banca(estado):
    b = dados_banca(estado)
    for chave, a in list(b["abertas"].items()):
        s = estado["sinais"].get(chave)
        if not s or not s["resultado"]:
            continue
        del b["abertas"][chave]
        if s["resultado"] == "GREEN":
            ganho = math.floor(a["valor"] * (s["odd_min"] - 1) * 100 + 1e-6) / 100
            b["saldo"] = round(b["saldo"] + ganho, 2)
            texto = f"✅ +{ganho:.2f}€"
        elif s["resultado"] == "RED":
            b["saldo"] = round(b["saldo"] - a["valor"], 2)
            texto = f"❌ -{a['valor']:.2f}€"
        else:  # DEVOLVIDO ou VERIFICAR
            texto = f"↩️ {s['resultado']}: a banca não mexe"
        enviar_telegram(f"💶 {texto}\n{a['id']}\nBanca: {b['saldo']:.2f}€")


def apostar_banca(estado, antes):
    """Diz quanto apostar em cada sinal novo."""
    b = dados_banca(estado)
    for chave, s in estado["sinais"].items():
        if chave in antes or s["resultado"]:
            continue
        livre = b["saldo"] - sum(a["valor"] for a in b["abertas"].values())
        nivel, valor = valor_aposta(b["saldo"], s["prob"])
        if s.get("mercado") == "agressivo":
            nivel, valor = "🔥 Agressivo", APOSTA_MIN
        ident = f"{s['jogo']} | {linha(s)}"
        if livre + 1e-6 < valor:
            enviar_telegram(f"⛔ Sem saldo livre para apostar\n{ident}")
            continue
        if enviar_telegram(
                f"💶 APOSTA {valor:.2f}€\n{nivel} ({s['prob']:.0%})\n"
                f"{ident}\n"
                f"Odd mínima: {s['odd_min']:.2f} | Banca: {b['saldo']:.2f}€\n\n"
                f"Se não entraste, responde a esta mensagem: não"):
            b["abertas"][chave] = {"valor": valor, "id": ident,
                                   "desde": int(time.time()) - 5}
            guardar_estado(estado)


# ---------------------------------------------------------------- Agressivo
def ciclo_agressivo(estado, ao_vivo, cache):
    """Over golos atuais + 0.5, sem exigir pressão recente."""
    lidos = estado.setdefault("agressivo_lido", {})
    hoje = agora().date().isoformat()
    feitos = sum(s.get("mercado") == "agressivo" and s["em"][:10] == hoje
                 for s in estado["sinais"].values())
    pedidos = 0
    for fid, j in ao_vivo.items():
        if feitos >= AGR_MAX_DIA:
            break
        minuto, golos = minuto_jogo(j), marcador(j)
        if (not golos or minuto is None or estado_jogo(j) in PARADOS
                or not AGR_MIN_INI <= minuto <= AGR_MIN_FIM
                or abs(golos[0] - golos[1]) > DIF_GOLOS_MAX
                # não repetir um jogo que já tem um sinal de golos
                or any(f"{fid}{x}" in estado["sinais"]
                       for x in ("", ":agressivo", ":over05ht"))):
            continue
        t, pedidos = stats_partilhadas(estado, fid, cache, lidos, pedidos,
                                       AGR_STATS_POR_CICLO)
        if not t:
            continue
        p, fator = prob_mais_um_golo(t, minuto)
        if fator < AGR_FATOR_MIN or not AGR_PROB_MIN <= p <= AGR_PROB_MAX:
            continue
        h, a = golos
        if enviar_telegram(
                f"🔥 AGRESSIVO\n⚽ {nome(j, 'home')} {h}-{a} {nome(j, 'away')}\n"
                f"🏆 {(j.get('league') or {}).get('name', '')}\n"
                f"⏱️ {minuto}' ({agora():%H:%M:%S})\n\n"
                f"Remates {t['shots']} | À baliza {t['target']} | "
                f"Cantos {t['corners']}\n"
                f"Pressão: {fator:.2f}x | Probabilidade estimada: {p:.0%}\n\n"
                f"✅ OVER {h + a + 0.5} GOLOS (90 min)\n"
                f"💰 ODD MÍNIMA: {odd_minima(p):.2f}\n"
                f"⛔ Abaixo disso, ou se já houve golo: não entrar."):
            feitos += 1
            estado["sinais"][f"{fid}:agressivo"] = {
                "mercado": "agressivo", "fid": fid,
                "jogo": f"{nome(j, 'home')} vs {nome(j, 'away')}",
                "minuto": minuto, "golos": h + a,
                "prob": round(p, 3), "odd_min": round(odd_minima(p), 2),
                "fator": round(fator, 2), "resultado": None,
                "em": agora().isoformat()}
            guardar_estado(estado)


def ciclo(estado):
    ler_respostas(estado)
    antes = set(estado["sinais"])
    resposta = api_get(estado, "/fixtures/live")
    jogos = resposta.get("data") or []
    if isinstance(jogos, dict):
        jogos = jogos.get("fixtures") or jogos.get("matches") or []
    ao_vivo = {str(j["id"]): j for j in jogos if j.get("id")}
    verificar_pendentes(estado, ao_vivo)
    verificar_over05ht(estado, ao_vivo)
    verificar_cantos(estado, ao_vivo)
    verificar_pre(estado, ao_vivo)
    liquidar_banca(estado)
    # os sinais em aberto já foram verificados; os novos só nas ligas escolhidas
    if SO_LIGAS_PRINCIPAIS:
        total = len(ao_vivo)
        ao_vivo = {k: j for k, j in ao_vivo.items() if liga_principal(j)}
        log.info("Ligas escolhidas: %s de %s jogos ao vivo", len(ao_vivo), total)

    candidatos = []
    for fid, j in ao_vivo.items():
        minuto, golos = minuto_jogo(j), marcador(j)
        if not golos or minuto is None or estado_jogo(j) in PARADOS:
            continue
        if (fid not in estado["sinais"] and MIN_INI <= minuto <= MIN_FIM
                and abs(golos[0] - golos[1]) <= DIF_GOLOS_MAX):
            candidatos.append((fid, j, minuto, golos))

    snaps = estado["snapshots"]

    # Primeiro os jogos já em observação (têm leitura anterior recente)
    def prioridade(c):
        s = snaps.get(c[0])
        if not s:
            return (1, c[2])
        idade = (agora() - datetime.fromisoformat(s["em"])).total_seconds()
        if idade > 720:  # leitura antiga: tratar como novo
            return (1, c[2])
        return (0 if s["quente"] else 2, -idade)

    candidatos.sort(key=prioridade)
    log.info("Live: %s | candidatos: %s | pedidos hoje: %s",
             len(ao_vivo), len(candidatos), estado["uso"].get("n"))

    cache = {}  # estatísticas já pedidas neste ciclo
    for fid, j, minuto, golos in candidatos[:STATS_POR_CICLO]:
        t = ler_estatisticas(api_get(estado, f"/fixtures/{fid}/statistics"))
        cache[fid] = t
        anterior = snaps.get(fid)
        if t is None:
            log.info("%s vs %s | sem estatísticas",
                     nome(j, "home"), nome(j, "away"))
            snaps[fid] = {"em": agora().isoformat(), "quente": False,
                          "shots": 0, "corners": 0}
            continue
        # após um golo, a pressão anterior deixa de contar
        recente = bool(anterior and anterior.get("shots")
                       and anterior.get("golos") == sum(golos)
                       and pressao_recente(t, anterior))
        p, fator = prob_mais_um_golo(t, minuto)
        quente = fator >= FATOR_MIN - 0.05
        motivo = ("sem pressão recente" if not recente
                  else "pressão baixa" if fator < FATOR_MIN
                  else "probabilidade fora do intervalo"
                  if not PROB_MIN <= p <= PROB_MAX else None)
        if motivo:
            log.info("%s vs %s | %s' | %s (%.2fx, %.0f%%)",
                     nome(j, "home"), nome(j, "away"), minuto,
                     motivo, fator, p * 100)
        elif enviar_telegram(alerta(j, t, minuto, golos, p, fator)):
            estado["sinais"][fid] = {
                "mercado": "golos",
                "jogo": f"{nome(j, 'home')} vs {nome(j, 'away')}",
                "minuto": minuto, "golos": sum(golos),
                "cantos": t["corners"], "prob": round(p, 3),
                "odd_min": round(odd_minima(p), 2),
                "fator": round(fator, 2), "resultado": None,
                "em": agora().isoformat()}
            guardar_estado(estado)
        snaps[fid] = {**t, "em": agora().isoformat(), "golos": sum(golos),
                      "quente": quente}

    ciclo_over05ht(estado, ao_vivo, cache)
    ciclo_cantos(estado, ao_vivo, cache)
    ciclo_agressivo(estado, ao_vivo, cache)
    ciclo_pre(estado)
    apostar_banca(estado, antes)


def limpar(estado):
    limite = (agora() - timedelta(days=1)).isoformat()
    for chave in ("snapshots",):
        estado[chave] = {k: v for k, v in estado.get(chave, {}).items()
                         if v["em"] > limite}
    for chave in ("over05ht_lido", "cantos_lido", "agressivo_lido"):
        estado[chave] = {k: v for k, v in estado.get(chave, {}).items()
                         if v > limite}
    # restos dos mercados retirados
    for chave in ("banca", "obs", "cantos_ht", "cantos8_visto", "cantos8_2p_visto", "over15_lido", "under_lido", "under_snaps",
                  "btts_lido", "cartoes_lido", "dupla_pre_dia"):
        estado.pop(chave, None)
    # os sinais ficam todos: são o histórico para calibrar


def main():
    estado = carregar_estado()
    if "--relatorio" in sys.argv:
        for mercado in ("over05ht", "canto1p", "canto2p", "golos", "agressivo",
                        "pre"):
            print(relatorio(estado, mercado))
        return
    if not API_KEY:
        raise SystemExit("GOAL_API_KEY não configurada.")
    if "--ligas" in sys.argv:
        jogos = jogos_do_dia(estado)
        for pais, liga in sorted({pais_e_liga(j) for j in jogos}):
            print(f"{pais or '?'} | {liga}")
        print("Jogos das ligas escolhidas:", sum(map(liga_principal, jogos)))
        if jogos:
            print(json.dumps(jogos[0], indent=2, ensure_ascii=False))
        return
    if "--ver-stats" in sys.argv:
        fid = sys.argv[sys.argv.index("--ver-stats") + 1]
        print(json.dumps(api_get(estado, f"/fixtures/{fid}/statistics"),
                         indent=2, ensure_ascii=False))
        return
    if "--ver-odds" in sys.argv:
        fid = sys.argv[sys.argv.index("--ver-odds") + 1]
        print(json.dumps(api_get(estado, f"/fixtures/{fid}/live-odds"),
                         indent=2, ensure_ascii=False))
        return

    fim = time.time() + DURACAO_MIN * 60
    ultimo_guardado = time.time()
    try:
        while True:
            limpar(estado)
            try:
                ciclo(estado)
            except Exception:
                log.exception("Erro no ciclo")
            guardar_local(estado)
            if time.time() - ultimo_guardado > 900:
                guardar_estado(estado)
                ultimo_guardado = time.time()
            if time.time() + INTERVALO_SEG > fim:
                break
            time.sleep(INTERVALO_SEG)
    finally:
        guardar_estado(estado)


if __name__ == "__main__":
    main()
