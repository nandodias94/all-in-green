"""
ALL GREEN GOLO V4:
  GOLOS:  Over golos atuais + 0.5  (55'-80')
  OVER05HT: Over 0.5 golos na 1.ª parte, com 0-0 entre os 12' e os 24'
  UNDER:  jogo calmo aos 65'-78' -> Under golos atuais + 1.5
  CANTOS8: sem cantos entre os 8' e os 10', mas com ataque -> Mais de 2 cantos
           asiáticos 1.ª parte
  CANTOS8 2.ª PARTE: o mesmo entre os 53' e os 55', contando só a 2.ª parte

  BTTS:    Ambas marcam. Ao vivo (10'-70', só uma equipa marcou) e pré-jogo.
  CARTOES: ao vivo (25'-75'), Over cartões atuais + 1.5.

Estratégia
  1. Janela 55'-80', diferença no marcador <= 2.
  2. Exige uma leitura anterior (2 a 12 min) com remates novos: pressão ATUAL.
  3. Modelo Poisson estima a probabilidade de haver pelo menos mais 1 golo.
  4. O alerta indica a ODD MÍNIMA. Abaixo dela não se aposta.
  5. Cada sinal é registado e liquidado (green/red) automaticamente.

DUPLAS (2 jogos diferentes, golos ou vencedor):
  PRÉ:  uma por dia, pelos últimos resultados de cada equipa.
  LIVE: Over golos ou vencedor de quem já está à frente.

Os coeficientes do modelo são estimativas iniciais, NÃO calibradas.
Usar em papel até haver pelo menos 200 sinais liquidados.

Uso
  python all_green_golo_v4.py              # um ciclo
  DURACAO_MIN=350 python all_green_golo_v4.py   # ciclo contínuo
  python all_green_golo_v4.py --relatorio
  python all_green_golo_v4.py --diagnostico  # confirma os dados do pré-jogo
  python all_green_golo_v4.py --ver-stats ID_DO_JOGO  # nomes das estatísticas (cartões)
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

# Mercado UNDER (jogo calmo): Under golos atuais + 1.5
UNDER_MIN_INI, UNDER_MIN_FIM = 65, 78
UNDER_GOLOS_MAX = 3
UNDER_DIF_MAX = 2
UNDER_FATOR_MAX = 0.95    # pressão abaixo da média
UNDER_PROB_MIN, UNDER_PROB_MAX = 0.75, 0.88  # acima: odd inútil
UNDER_PRUDENCIA = 1.10    # soma 10% aos golos esperados pelo modelo
UNDER_STATS_POR_CICLO = 3

# Sem cantos entre os 8' e os 10': Mais de 2 cantos asiáticos (1.ª parte)
# 3+ cantos = GREEN, 2 = devolvido, 0 ou 1 = RED
C8_MIN_INI, C8_MIN_FIM = 8, 10
C8_STATS_POR_CICLO = 8    # cada jogo verificado gasta 1 pedido
C8_CANTOS_1P = 4.6        # média na 1.ª parte (estimativa, não calibrada)
C8_DIF_MAX = 1            # jogo equilibrado no marcador
C8_REMATES_MIN = 2        # remates totais até ao momento
C8_PERIGOSOS_POR_MIN = 1.0  # ataques perigosos por minuto
C8_PROB_MIN = 0.72        # probabilidade mínima de 3+ cantos

# O mesmo na 2.ª parte: os valores ao intervalo são o ponto de partida
C8_2P_MIN_INI, C8_2P_MIN_FIM = 53, 55
C8_CANTOS_2P = 5.2        # média na 2.ª parte (estimativa, não calibrada)
C8_BASE_POR_CICLO = 6     # leituras ao intervalo (1 pedido cada)

# Ambas marcam (BTTS)
BTTS_MIN_INI, BTTS_MIN_FIM = 10, 70
BTTS_PROB_MIN = 0.55          # ao vivo
BTTS_FATOR_MIN = 1.05         # pressão da equipa que ainda não marcou
BTTS_STATS_POR_CICLO = 2
BTTS_PRE_PROB_MIN = 0.60      # pré-jogo
BTTS_PRE_DIA = 3

# Cartões (ao vivo): Over cartões atuais + 1.5
CART_MIN_INI, CART_MIN_FIM = 25, 75
CART_PROB_MIN, CART_PROB_MAX = 0.65, 0.82  # acima: odd inútil
CART_MEDIA = 4.5              # cartões por jogo (estimativa, não calibrada)
FALTAS_MEDIA = 24.0
CART_STATS_POR_CICLO = 2

REVER_SEG = 300               # BTTS e cartões: não repetir o jogo antes de 5 min

# Duplas
DUPLA_PERNA_MIN = 0.75            # probabilidade mínima de cada seleção
DUPLA_MIN, DUPLA_MAX = 0.57, 0.80 # probabilidade conjunta (acima: odd inútil)
PRE_HORA = 10                     # só procura a dupla pré a partir desta hora
PRE_MAX_JOGOS = 30                # cada jogo gasta 2 pedidos
PRE_MIN_HISTORICO = 6             # jogos mínimos por equipa
LIVE_DUPLAS_DIA = 3
NAO_INICIADO = {"", "scheduled", "notstarted", "ns", "timed", "fixture"}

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
            "offtarget": "offtarget", "dangerousattacks": "dangerous",
            "yellowcards": "amarelos", "yellowcard": "amarelos",
            "redcards": "vermelhos", "redcard": "vermelhos",
            "fouls": "faltas"}
    t, casa, fora = {}, {}, {}
    for item in linhas:
        k = mapa.get(normalizar(item.get("type")))
        h, a = numero(item.get("home")), numero(item.get("away"))
        if k and h is not None and a is not None:
            t[k], casa[k], fora[k] = h + a, h, a
    if not {"corners", "target", "offtarget"} <= t.keys():
        return None
    for d in (t, casa, fora):
        d["shots"] = d["target"] + d.pop("offtarget")
    t["lados"] = [casa, fora]
    # sem a linha dos amarelos não se assume zero cartões
    if "amarelos" in t:
        t["cartoes"] = t["amarelos"] + t.get("vermelhos", 0)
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
        return "Dupla: " + " + ".join(p["texto"] for p in s["pernas"])
    if s.get("mercado") == "cantos8":
        return "Mais de 2 cantos asiáticos 1.ª parte"
    if s.get("mercado") == "cantos8_2p":
        return "Mais de 2 cantos asiáticos 2.ª parte"
    if s.get("mercado") == "over05ht":
        return "Over 0.5 golos 1.ª parte"
    if s.get("mercado") == "over15":
        return "Over 1.5 golos"
    if s.get("mercado") == "under":
        return f"Under {s['golos'] + 1.5} golos"
    if s.get("mercado") in ("btts", "btts_pre"):
        return "Ambas as equipas marcam: SIM"
    if s.get("mercado") == "cartoes":
        return f"Over {s['cartoes'] + 1.5} cartões"
    return f"Over {s['golos'] + 0.5} golos"


def fechar(estado, s, resultado):
    s["resultado"] = resultado
    icone = {"GREEN": "✅", "RED": "❌"}.get(resultado, "↩️")
    enviar_telegram(
        f"{icone} {resultado}\n{s['jogo']}\n"
        + (f"{linha(s)}\n\n" if "pernas" in s or not s["minuto"]
           else f"{linha(s)} (sinal aos {s['minuto']}')\n\n")
        + relatorio(estado, s.get("mercado", "golos")))


def verificar_pendentes(estado, ao_vivo):
    for chave, s in estado["sinais"].items():
        # sinais de cantos antigos ficam no histórico, mas já não são tratados
        mercado = s.get("mercado", "golos")
        if s["resultado"] or mercado not in ("golos", "over15", "under",
                                             "btts", "btts_pre"):
            continue
        fid = s.get("fid", chave)
        j = ao_vivo.get(fid)
        if j is None:
            idade = agora() - datetime.fromisoformat(s["em"])
            ultima = s.get("verificado")
            if idade < timedelta(minutes=20) or (
                    ultima and agora() - datetime.fromisoformat(ultima)
                    < timedelta(minutes=60 if mercado == "btts_pre" else 15)):
                continue
            s["verificado"] = agora().isoformat()
            j = api_get(estado, f"/fixtures/{fid}").get("data")
            if not isinstance(j, dict):
                continue
        st = estado_jogo(j)
        if st in FINAIS_PROLONGAMENTO:
            s["resultado"] = "VERIFICAR"  # o prolongamento não conta
            continue
        if st in ("postponed", "cancelled", "abandoned"):
            s["resultado"] = "VERIFICAR"
            continue
        m = marcador(j)
        if mercado in ("btts", "btts_pre"):
            ganhou = bool(m) and min(m) >= 1
        else:
            alvo = 2 if mercado == "over15" else s["golos"] + 1
            ganhou = bool(m) and sum(m) >= alvo
        if mercado == "under":
            if m and sum(m) >= s["golos"] + 2:
                fechar(estado, s, "RED")
            elif m and st in FINAIS:
                fechar(estado, s, "GREEN")
        elif ganhou:
            fechar(estado, s, "GREEN")
        elif m and st in FINAIS:
            fechar(estado, s, "RED")


def relatorio(estado, mercado="golos"):
    decididos = [s for s in estado["sinais"].values()
                 if s.get("mercado", "golos") == mercado
                 and s["resultado"] in ("GREEN", "RED")
                 # cantos: só conta os sinais já com os filtros novos
                 and (mercado != "cantos8" or s.get("versao") == 2)]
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
    return (1 + MARGEM) / p


def alerta(j, t, minuto, golos, p, fator):
    h, a = golos
    return (
        f"🟢 ALL GREEN GOLO V3\n"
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


# ---------------------------------------------------------------- Under
def prob_under(minuto, fator):
    """Probabilidade de haver no máximo mais 1 golo."""
    restante = 0.55 * max(90 - minuto, 0) / 45 + 0.05
    lam = GOLOS_MEDIA * restante * fator * UNDER_PRUDENCIA
    return math.exp(-lam) * (1 + lam)


def alerta_under(j, t, minuto, golos, p, fator):
    h, a = golos
    return (
        f"🔵 ALL GREEN UNDER\n"
        f"⚽ {nome(j, 'home')} {h}-{a} {nome(j, 'away')}\n"
        f"🏆 {(j.get('league') or {}).get('name', '')}\n"
        f"⏱️ {minuto}' ({agora():%H:%M:%S})\n\n"
        f"Remates {t['shots']} | À baliza {t['target']} | "
        f"Cantos {t['corners']}\n"
        f"Pressão: {fator:.2f}x | Probabilidade estimada: {p:.0%}\n\n"
        f"✅ UNDER {h + a + 1.5} GOLOS (90 min)\n"
        f"💰 ODD MÍNIMA: {odd_minima(p):.2f}\n"
        f"⛔ Abaixo disso, ou se houve golo ou vermelho: não entrar.")


def ciclo_under(estado, ao_vivo, cache):
    lidos = estado.setdefault("under_lido", {})
    snaps = estado.setdefault("under_snaps", {})
    candidatos = []
    for fid, j in ao_vivo.items():
        minuto, golos = minuto_jogo(j), marcador(j)
        if (not golos or minuto is None or estado_jogo(j) in PARADOS
                or not UNDER_MIN_INI <= minuto <= UNDER_MIN_FIM
                or sum(golos) > UNDER_GOLOS_MAX
                or abs(golos[0] - golos[1]) > UNDER_DIF_MAX
                or f"{fid}:under" in estado["sinais"]
                or fid in estado["sinais"]):  # já há sinal de mais golos
            continue
        candidatos.append((fid, j, minuto, golos))

    pedidos = 0
    # primeiro os que já têm uma leitura anterior, para fechar a comparação
    for fid, j, minuto, golos in sorted(candidatos,
                                        key=lambda c: c[0] not in snaps):
        t, pedidos = stats_partilhadas(estado, fid, cache, lidos, pedidos,
                                       UNDER_STATS_POR_CICLO)
        if not t:
            continue
        anterior = snaps.get(fid)
        idade = ((agora() - datetime.fromisoformat(anterior["em"]))
                 .total_seconds() if anterior else None)
        calmo = bool(anterior and anterior["golos"] == sum(golos)
                     and 120 <= idade <= 720
                     and not pressao_recente(t, anterior))
        # guardar a leitura, sem substituir uma com menos de 2 minutos
        if idade is None or idade >= 120:
            snaps[fid] = {**t, "em": agora().isoformat(), "golos": sum(golos)}
        fator = fator_pressao(t, minuto)
        p = prob_under(minuto, fator)
        if (not calmo or t.get("vermelhos") or fator > UNDER_FATOR_MAX
                or not UNDER_PROB_MIN <= p <= UNDER_PROB_MAX):
            continue
        if enviar_telegram(alerta_under(j, t, minuto, golos, p, fator)):
            estado["sinais"][f"{fid}:under"] = {
                "mercado": "under", "fid": fid,
                "jogo": f"{nome(j, 'home')} vs {nome(j, 'away')}",
                "minuto": minuto, "golos": sum(golos),
                "prob": round(p, 3), "odd_min": round(odd_minima(p), 2),
                "fator": round(fator, 2), "resultado": None,
                "em": agora().isoformat()}
            guardar_estado(estado)


# ---------------------------------------------------------------- Sem cantos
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


def prob_cantos8(minuto, fator=1.0):
    """(prob. de 3+ cantos, prob. de 0 ou 1) até ao intervalo."""
    lam = C8_CANTOS_1P * fator * (47 - minuto) / 47  # 47' com compensação
    p0 = math.exp(-lam)
    p1, p2 = p0 * lam, p0 * lam ** 2 / 2
    return 1 - p0 - p1 - p2, p0 + p1


def filtro_cantos8(t, minuto):
    """Fator de ritmo se o jogo tem ataque suficiente; senão None."""
    if t["shots"] < C8_REMATES_MIN:
        return None
    if "dangerous" in t:
        if t["dangerous"] < C8_PERIGOSOS_POR_MIN * minuto:
            return None
    elif t["shots"] < C8_REMATES_MIN + 1:  # sem ataques perigosos: mais remates
        return None
    # os cantos ficam fora do fator: são zero por definição
    fator = fator_pressao({k: v for k, v in t.items() if k != "corners"}, minuto)
    return fator if fator >= 1.0 else None


def alerta_sem_cantos(j, t, minuto, golos, ganha, odd):
    h, a = golos
    return (
        f"🟡 CANTOS 1.ª PARTE\n"
        f"⚽ {nome(j, 'home')} {h}-{a} {nome(j, 'away')}\n"
        f"🏆 {(j.get('league') or {}).get('name', '')}\n"
        f"⏱️ {minuto}' ({agora():%H:%M:%S}) | 🚩 0 cantos\n\n"
        f"Remates {t['shots']} | À baliza {t['target']} | "
        f"Ataques perigosos {t.get('dangerous', 's/d')}\n\n"
        f"✅ MAIS DE 2 CANTOS ASIÁTICOS (1.ª parte)\n"
        f"Probabilidade estimada de 3+: {ganha:.0%} (2 = devolvido)\n"
        f"💰 ODD MÍNIMA: {odd:.2f}\n"
        f"⛔ Abaixo disso, ou se já houve canto: não entrar.")


def verificar_cantos8(estado, ao_vivo):
    """Liquida ao intervalo, com o total de cantos desse momento."""
    for s in estado["sinais"].values():
        if s["resultado"] or s.get("mercado") != "cantos8":
            continue
        fid = s["fid"]
        j = ao_vivo.get(fid)
        idade = agora() - datetime.fromisoformat(s["em"])
        if j is None:
            if idade < timedelta(minutes=30):
                continue
            j = api_get(estado, f"/fixtures/{fid}").get("data")
            if not isinstance(j, dict):
                continue
        st = estado_jogo(j)
        if st in ("ht", "halftime"):
            n = total_cantos(api_get(estado, f"/fixtures/{fid}/statistics"))
            if n is not None:
                fechar(estado, s, "GREEN" if n >= 3
                       else "DEVOLVIDO" if n == 2 else "RED")
        elif (st in FINAIS | FINAIS_PROLONGAMENTO | {"2h", "secondhalf"}
              or (minuto_jogo(j) or 0) > 50
              or idade > timedelta(hours=2)):
            # intervalo não apanhado: o total já não é o da 1.ª parte
            s["resultado"] = "VERIFICAR"
            enviar_telegram(f"⚠️ VERIFICAR À MÃO\n{s['jogo']}\n{linha(s)}")


def ciclo_sem_cantos(estado, ao_vivo):
    vistos = estado.setdefault("cantos8_visto", {})
    pedidos = 0
    for fid, j in ao_vivo.items():
        minuto, golos = minuto_jogo(j), marcador(j)
        if (fid in vistos or not golos or minuto is None
                or not C8_MIN_INI <= minuto <= C8_MIN_FIM
                or abs(golos[0] - golos[1]) > C8_DIF_MAX
                or estado_jogo(j) in PARADOS):
            continue
        if pedidos >= C8_STATS_POR_CICLO:
            break
        pedidos += 1
        resposta = api_get(estado, f"/fixtures/{fid}/statistics")
        cantos = total_cantos(resposta)
        if cantos is None:
            continue  # sem dados não é o mesmo que zero
        if cantos > 0:  # já há cantos: não voltar a pedir
            vistos[fid] = agora().isoformat()
            continue
        # sem ritmo agora: não marcar como visto, pode melhorar até aos 10'
        t = ler_estatisticas(resposta)
        fator = filtro_cantos8(t, minuto) if t else None
        if fator is None:
            continue
        ganha, perde = prob_cantos8(minuto, fator)
        if ganha < C8_PROB_MIN:
            continue
        odd = 1 + (perde + MARGEM) / ganha  # a devolução não conta
        if enviar_telegram(alerta_sem_cantos(j, t, minuto, golos, ganha, odd)):
            vistos[fid] = agora().isoformat()
            estado["sinais"][f"{fid}:cantos8"] = {
                "mercado": "cantos8", "fid": fid, "versao": 2,
                "jogo": f"{nome(j, 'home')} vs {nome(j, 'away')}",
                "minuto": minuto, "golos": sum(golos),
                "remates": t["shots"], "perigosos": t.get("dangerous"),
                "fator": round(fator, 2),
                "prob": round(ganha, 3), "odd_min": round(odd, 2),
                "resultado": None, "em": agora().isoformat()}
            guardar_estado(estado)


# ---------------------------------------------------------------- Cantos 2.ª parte
def guardar_intervalo(estado, ao_vivo):
    """Guarda as estatísticas ao intervalo dos jogos equilibrados."""
    bases = estado.setdefault("cantos_ht", {})
    pedidos = 0
    for fid, j in ao_vivo.items():
        golos = marcador(j)
        if (fid in bases or estado_jogo(j) not in ("ht", "halftime")
                or not golos or abs(golos[0] - golos[1]) > C8_DIF_MAX):
            continue
        if pedidos >= C8_BASE_POR_CICLO:
            break
        pedidos += 1
        t = ler_estatisticas(api_get(estado, f"/fixtures/{fid}/statistics"))
        if t:
            bases[fid] = {k: t[k] for k in ("corners", "shots", "target",
                                            "dangerous") if k in t}
            bases[fid]["em"] = agora().isoformat()


def prob_cantos8_2p(minuto, fator):
    """(prob. de 3+ cantos, prob. de 0 ou 1) até ao fim da 2.ª parte."""
    lam = C8_CANTOS_2P * fator * (95 - minuto) / 50  # 95' com compensação
    p0 = math.exp(-lam)
    p1, p2 = p0 * lam, p0 * lam ** 2 / 2
    return 1 - p0 - p1 - p2, p0 + p1


def alerta_cantos_2p(j, d, minuto, golos, ganha, odd):
    h, a = golos
    return (
        f"🟡 CANTOS 2.ª PARTE\n"
        f"⚽ {nome(j, 'home')} {h}-{a} {nome(j, 'away')}\n"
        f"🏆 {(j.get('league') or {}).get('name', '')}\n"
        f"⏱️ {minuto}' ({agora():%H:%M:%S}) | 🚩 0 cantos na 2.ª parte\n\n"
        f"Desde o intervalo: remates {d['shots']} | à baliza {d['target']} | "
        f"ataques perigosos {d.get('dangerous', 's/d')}\n\n"
        f"✅ MAIS DE 2 CANTOS ASIÁTICOS (2.ª parte)\n"
        f"Probabilidade estimada de 3+: {ganha:.0%} (2 = devolvido)\n"
        f"💰 ODD MÍNIMA: {odd:.2f}\n"
        f"⛔ Abaixo disso, ou se já houve canto: não entrar.")


def ciclo_cantos_2p(estado, ao_vivo):
    bases = estado.setdefault("cantos_ht", {})
    vistos = estado.setdefault("cantos8_2p_visto", {})
    pedidos = 0
    for fid, j in ao_vivo.items():
        minuto, golos = minuto_jogo(j), marcador(j)
        base = bases.get(fid)
        if (not base or fid in vistos or not golos or minuto is None
                or not C8_2P_MIN_INI <= minuto <= C8_2P_MIN_FIM
                or abs(golos[0] - golos[1]) > C8_DIF_MAX
                or estado_jogo(j) in PARADOS):
            continue
        if pedidos >= C8_STATS_POR_CICLO:
            break
        pedidos += 1
        t = ler_estatisticas(api_get(estado, f"/fixtures/{fid}/statistics"))
        if not t:
            continue
        # só o que aconteceu desde o intervalo
        d = {k: t[k] - base[k] for k in ("corners", "shots", "target",
                                         "dangerous") if k in t and k in base}
        if d["corners"] > 0:
            vistos[fid] = agora().isoformat()
            continue
        fator = filtro_cantos8(d, minuto - 45)
        if fator is None:
            continue
        ganha, perde = prob_cantos8_2p(minuto, fator)
        if ganha < C8_PROB_MIN:
            continue
        odd = 1 + (perde + MARGEM) / ganha
        if enviar_telegram(alerta_cantos_2p(j, d, minuto, golos, ganha, odd)):
            vistos[fid] = agora().isoformat()
            estado["sinais"][f"{fid}:cantos8_2p"] = {
                "mercado": "cantos8_2p", "fid": fid,
                "jogo": f"{nome(j, 'home')} vs {nome(j, 'away')}",
                "minuto": minuto, "golos": sum(golos),
                "cantos_ht": base["corners"],
                "remates": d["shots"], "perigosos": d.get("dangerous"),
                "fator": round(fator, 2),
                "prob": round(ganha, 3), "odd_min": round(odd, 2),
                "resultado": None, "em": agora().isoformat()}
            guardar_estado(estado)


def verificar_cantos_2p(estado, ao_vivo):
    """Liquida no fim: total de cantos menos os do intervalo."""
    for s in estado["sinais"].values():
        if s["resultado"] or s.get("mercado") != "cantos8_2p":
            continue
        fid, j = s["fid"], ao_vivo.get(s["fid"])
        idade = agora() - datetime.fromisoformat(s["em"])
        if j is None:
            ultima = s.get("verificado")
            if idade < timedelta(minutes=40) or (
                    ultima and agora() - datetime.fromisoformat(ultima)
                    < timedelta(minutes=15)):
                continue
            s["verificado"] = agora().isoformat()
            j = api_get(estado, f"/fixtures/{fid}").get("data")
            if not isinstance(j, dict):
                continue
        st = estado_jogo(j)
        if st in FINAIS:
            n = total_cantos(api_get(estado, f"/fixtures/{fid}/statistics"))
            if n is not None:
                n -= s["cantos_ht"]
                fechar(estado, s, "GREEN" if n >= 3
                       else "DEVOLVIDO" if n == 2 else "RED")
                continue
        # no prolongamento o total já não serve
        if (st in FINAIS_PROLONGAMENTO | {"postponed", "cancelled", "abandoned",
                                          "extratime", "penalties"}
                or idade > timedelta(hours=3)):
            s["resultado"] = "VERIFICAR"
            enviar_telegram(f"⚠️ VERIFICAR À MÃO\n{s['jogo']}\n{linha(s)}")


# ---------------------------------------------------------------- Ambas marcam
def resto_golos(minuto):
    """Fração dos golos de um jogo que ainda está por vir."""
    if minuto < 45:
        return 0.45 * (45 - minuto) / 45 + 0.60
    return 0.55 * max(90 - minuto, 0) / 45 + 0.05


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


def alerta_btts(j, t, minuto, golos, p, fator):
    h, a = golos
    atras = 1 if h else 0  # quem ainda não marcou
    lado = t["lados"][atras]
    return (
        f"🟠 AMBAS MARCAM\n"
        f"⚽ {nome(j, 'home')} {h}-{a} {nome(j, 'away')}\n"
        f"🏆 {(j.get('league') or {}).get('name', '')}\n"
        f"⏱️ {minuto}' ({agora():%H:%M:%S})\n\n"
        f"{nome(j, ('home', 'away')[atras])} (sem golos): remates "
        f"{lado['shots']} | à baliza {lado['target']} | cantos {lado['corners']}\n"
        f"Pressão: {fator:.2f}x | Probabilidade estimada: {p:.0%}\n\n"
        f"✅ AMBAS MARCAM: SIM (90 min)\n"
        f"💰 ODD MÍNIMA: {odd_minima(p):.2f}\n"
        f"⛔ Abaixo disso, ou se o marcador mudou: não entrar.")


def ciclo_btts(estado, ao_vivo, cache):
    lidos = estado.setdefault("btts_lido", {})
    candidatos = []
    for fid, j in ao_vivo.items():
        minuto, golos = minuto_jogo(j), marcador(j)
        if (not golos or minuto is None or estado_jogo(j) in PARADOS
                or not BTTS_MIN_INI <= minuto <= BTTS_MIN_FIM
                or min(golos) != 0 or max(golos) not in (1, 2)
                or f"{fid}:btts" in estado["sinais"]
                or f"{fid}:btts_pre" in estado["sinais"]):
            continue
        teto = 1 - math.exp(-GOLOS_MEDIA / 2 * resto_golos(minuto) * 1.35)
        if teto >= BTTS_PROB_MIN:
            candidatos.append((teto, fid, j, minuto, golos))

    pedidos = 0
    for _, fid, j, minuto, golos in sorted(candidatos, key=lambda c: c[0],
                                           reverse=True):
        t, pedidos = stats_partilhadas(estado, fid, cache, lidos, pedidos,
                                       BTTS_STATS_POR_CICLO)
        if not t:
            continue
        lado = t["lados"][1 if golos[0] else 0]
        # dobrar os valores de uma equipa para comparar com a média de jogo
        fator = fator_pressao({k: v * 2 for k, v in lado.items()}, minuto)
        p = 1 - math.exp(-GOLOS_MEDIA / 2 * resto_golos(minuto) * fator)
        if p < BTTS_PROB_MIN or fator < BTTS_FATOR_MIN or lado["target"] < 1:
            continue
        if enviar_telegram(alerta_btts(j, t, minuto, golos, p, fator)):
            estado["sinais"][f"{fid}:btts"] = {
                "mercado": "btts", "fid": fid,
                "jogo": f"{nome(j, 'home')} vs {nome(j, 'away')}",
                "minuto": minuto, "golos": sum(golos),
                "prob": round(p, 3), "odd_min": round(odd_minima(p), 2),
                "fator": round(fator, 2), "resultado": None,
                "em": agora().isoformat()}
            guardar_estado(estado)


def enviar_btts_pre(estado, candidatos):
    for p, fid, j in sorted(candidatos, key=lambda c: c[0],
                            reverse=True)[:BTTS_PRE_DIA]:
        jogo = f"{nome(j, 'home')} vs {nome(j, 'away')}"
        texto = (f"🟠 AMBAS MARCAM (PRÉ-JOGO)\n⚽ {jogo}\n"
                 f"🏆 {(j.get('league') or {}).get('name', '')}\n\n"
                 f"✅ AMBAS MARCAM: SIM (90 min)\n"
                 f"Probabilidade estimada: {p:.0%}\n"
                 f"💰 ODD MÍNIMA: {odd_minima(p):.2f}\n"
                 f"⛔ Abaixo disso, não entrar.")
        if enviar_telegram(texto):
            estado["sinais"][f"{fid}:btts_pre"] = {
                "mercado": "btts_pre", "fid": fid, "jogo": jogo,
                "minuto": 0, "golos": 0, "prob": round(p, 3),
                "odd_min": round(odd_minima(p), 2), "resultado": None,
                "em": agora().isoformat()}
            guardar_estado(estado)


# ---------------------------------------------------------------- Cartões
def prob_cartoes(t, minuto):
    """(prob. de pelo menos mais 2 cartões, ritmo do jogo)."""
    # cartões concentram-se na 2.ª parte: 35% / 65%
    if minuto < 45:
        feito, resto = 0.35 * minuto / 45, 0.35 * (45 - minuto) / 45 + 0.65
    else:
        feito = 0.35 + 0.57 * (minuto - 45) / 45
        resto = 0.57 * max(90 - minuto, 0) / 45 + 0.08  # 8% na compensação
    ritmo = t["cartoes"] / (CART_MEDIA * feito)
    if "faltas" in t:
        ritmo = (ritmo + t["faltas"] / (FALTAS_MEDIA * minuto / 90)) / 2
    fator = min(max(1 + 0.6 * (ritmo - 1) * minuto / (minuto + 30), 0.75), 1.35)
    lam = CART_MEDIA * resto * fator
    return 1 - math.exp(-lam) * (1 + lam), fator


def alerta_cartoes(j, t, minuto, golos, p, fator):
    h, a = golos
    faltas = f" | Faltas {t['faltas']}" if "faltas" in t else ""
    return (
        f"🟥 CARTÕES\n"
        f"⚽ {nome(j, 'home')} {h}-{a} {nome(j, 'away')}\n"
        f"🏆 {(j.get('league') or {}).get('name', '')}\n"
        f"⏱️ {minuto}' ({agora():%H:%M:%S})\n\n"
        f"Cartões {t['cartoes']}{faltas}\n"
        f"Ritmo: {fator:.2f}x | Probabilidade estimada: {p:.0%}\n\n"
        f"✅ OVER {t['cartoes'] + 1.5} CARTÕES (90 min)\n"
        f"💰 ODD MÍNIMA: {odd_minima(p):.2f}\n"
        f"ℹ️ Conta 1 por cartão: confirma a regra da tua casa.\n"
        f"⛔ Abaixo disso, ou se já houve outro cartão: não entrar.")


def ciclo_cartoes(estado, ao_vivo, cache):
    lidos = estado.setdefault("cartoes_lido", {})
    pedidos = 0
    for fid, j in ao_vivo.items():
        minuto, golos = minuto_jogo(j), marcador(j)
        if (not golos or minuto is None or estado_jogo(j) in PARADOS
                or not CART_MIN_INI <= minuto <= CART_MIN_FIM
                or abs(golos[0] - golos[1]) > 1  # jogo decidido: menos cartões
                or f"{fid}:cartoes" in estado["sinais"]):
            continue
        t, pedidos = stats_partilhadas(estado, fid, cache, lidos, pedidos,
                                       CART_STATS_POR_CICLO)
        if not t or "cartoes" not in t:
            continue
        p, fator = prob_cartoes(t, minuto)
        if not CART_PROB_MIN <= p <= CART_PROB_MAX or fator < 1.0:
            continue
        if enviar_telegram(alerta_cartoes(j, t, minuto, golos, p, fator)):
            estado["sinais"][f"{fid}:cartoes"] = {
                "mercado": "cartoes", "fid": fid,
                "jogo": f"{nome(j, 'home')} vs {nome(j, 'away')}",
                "minuto": minuto, "golos": sum(golos), "cartoes": t["cartoes"],
                "prob": round(p, 3), "odd_min": round(odd_minima(p), 2),
                "fator": round(fator, 2), "resultado": None,
                "em": agora().isoformat()}
            guardar_estado(estado)


def verificar_cartoes(estado, ao_vivo):
    for s in estado["sinais"].values():
        if s["resultado"] or s.get("mercado") != "cartoes":
            continue
        fid, j = s["fid"], ao_vivo.get(s["fid"])
        idade = agora() - datetime.fromisoformat(s["em"])
        ultima = s.get("verificado")
        acabou = j is not None and estado_jogo(j) in FINAIS
        if not acabou and (idade < timedelta(minutes=10) or (
                ultima and agora() - datetime.fromisoformat(ultima)
                < timedelta(minutes=15))):
            continue
        s["verificado"] = agora().isoformat()
        if j is None:
            j = api_get(estado, f"/fixtures/{fid}").get("data")
            if not isinstance(j, dict):
                continue
        st = estado_jogo(j)
        if st in FINAIS_PROLONGAMENTO | {"postponed", "cancelled", "abandoned"}:
            s["resultado"] = "VERIFICAR"
        else:
            t = ler_estatisticas(api_get(estado, f"/fixtures/{fid}/statistics"))
            total = (t or {}).get("cartoes")
            if total is not None and total >= s["cartoes"] + 2:
                fechar(estado, s, "GREEN")
                continue
            if total is not None and st in FINAIS:
                fechar(estado, s, "RED")
                continue
            if idade < timedelta(hours=4):
                continue
            s["resultado"] = "VERIFICAR"
        enviar_telegram(f"⚠️ VERIFICAR À MÃO\n{s['jogo']}\n{linha(s)}")


def ciclo(estado):
    resposta = api_get(estado, "/fixtures/live")
    jogos = resposta.get("data") or []
    if isinstance(jogos, dict):
        jogos = jogos.get("fixtures") or jogos.get("matches") or []
    ao_vivo = {str(j["id"]): j for j in jogos if j.get("id")}
    verificar_pendentes(estado, ao_vivo)
    verificar_over05ht(estado, ao_vivo)
    verificar_cantos8(estado, ao_vivo)
    verificar_cartoes(estado, ao_vivo)
    verificar_cantos_2p(estado, ao_vivo)
    ciclo_sem_cantos(estado, ao_vivo)  # primeiro: a janela é curta
    ciclo_cantos_2p(estado, ao_vivo)
    guardar_intervalo(estado, ao_vivo)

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
    ciclo_under(estado, ao_vivo, cache)
    ciclo_btts(estado, ao_vivo, cache)
    ciclo_cartoes(estado, ao_vivo, cache)
    verificar_duplas(estado, ao_vivo)
    ciclo_dupla_live(estado, ao_vivo, cache)
    ciclo_dupla_pre(estado)


# ---------------------------------------------------------------- Duplas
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
        media = GOLOS_MEDIA / 2
        memo[equipa] = tuple((sum(j[i] for j in jogos) + 5 * media) / (n + 5)
                             for i in (1, 2))
    return memo[equipa]


def poisson(lam, k):
    return math.exp(-lam) * lam ** k / math.factorial(k)


def prob_resultado(lam_c, lam_f, dif=0):
    """(prob. casa vence, prob. fora vence) partindo da diferença atual."""
    casa = fora = 0.0
    for x in range(11):
        for y in range(11):
            p = poisson(lam_c, x) * poisson(lam_f, y)
            if dif + x - y > 0:
                casa += p
            elif dif + x - y < 0:
                fora += p
    return casa, fora


def perna(fid, j, tipo, p, linha_golos=None):
    casa, fora = nome(j, "home"), nome(j, "away")
    texto = {"over": f"Over {linha_golos} golos",
             "casa": f"Vence {casa}", "fora": f"Vence {fora}"}[tipo]
    return {"fid": fid, "tipo": tipo, "linha": linha_golos, "p": p,
            "jogo": f"{casa} vs {fora}", "texto": texto, "res": None}


def escolher_dupla(pernas):
    """As duas seleções mais prováveis, de jogos diferentes, dentro do intervalo."""
    melhor = None
    for i, a in enumerate(pernas):
        for b in pernas[i + 1:]:
            p = a["p"] * b["p"]
            if (a["fid"] != b["fid"] and DUPLA_MIN <= p <= DUPLA_MAX
                    and (not melhor or p > melhor[0])):
                melhor = (p, a, b)
    return melhor


def enviar_dupla(estado, mercado, dupla):
    p, a, b = dupla
    titulo = "PRÉ-JOGO" if mercado == "dupla_pre" else "AO VIVO"
    texto = f"🟣 DUPLA {titulo}\n\n"
    for i, x in enumerate((a, b), 1):
        texto += f"{i}) {x['jogo']}\n✅ {x['texto']} ({x['p']:.0%})\n\n"
    texto += (f"Probabilidade conjunta estimada: {p:.0%}\n"
              f"💰 ODD TOTAL MÍNIMA: {odd_minima(p):.2f}\n"
              f"⛔ Abaixo disso, não entrar.")
    if not enviar_telegram(texto):
        return False
    chave = f"{mercado}:{a['fid']}:{b['fid']}"
    estado["sinais"][chave] = {
        "mercado": mercado, "pernas": [a, b],
        "jogo": f"{a['jogo']} | {b['jogo']}", "minuto": 0,
        "prob": round(p, 3), "odd_min": round(odd_minima(p), 2),
        "resultado": None, "em": agora().isoformat()}
    guardar_estado(estado)
    return True


def jogos_do_dia(estado):
    dia = agora().date().isoformat()
    jogos = []
    for offset in (0, 100, 200):
        r = api_get(estado, f"/fixtures/date/{dia}?limit=100&offset={offset}")
        jogos += r.get("data") or []
        if not (r.get("pagination") or {}).get("hasMore"):
            break
    return jogos


def ciclo_dupla_pre(estado):
    hoje = agora().date().isoformat()
    if agora().hour < PRE_HORA or estado.get("dupla_pre_dia") == hoje:
        return
    jogos = jogos_do_dia(estado)
    if not jogos:
        return  # falha da API: volta a tentar no ciclo seguinte
    estado["dupla_pre_dia"] = hoje
    por_jogar = [j for j in jogos if j.get("id") and estado_jogo(j) in NAO_INICIADO
                 and id_equipa(j, "home") and id_equipa(j, "away")]
    log.info("Dupla pré: %s jogos hoje, %s por começar (estados: %s)",
             len(jogos), len(por_jogar), sorted({estado_jogo(j) for j in jogos}))
    memo, pernas, ambas = {}, [], []
    for j in por_jogar[:PRE_MAX_JOGOS]:
        c = medias(estado, id_equipa(j, "home"), memo)
        f = medias(estado, id_equipa(j, "away"), memo) if c else None
        if not (c and f):
            continue
        lam_c = (c[0] + f[1]) / 2 * 1.10  # fator casa
        lam_f = (f[0] + c[1]) / 2 * 0.90
        total = lam_c + lam_f
        p_ambas = (1 - math.exp(-lam_c)) * (1 - math.exp(-lam_f))
        if p_ambas >= BTTS_PRE_PROB_MIN:
            ambas.append((p_ambas, str(j["id"]), j))
        casa, fora = prob_resultado(lam_c, lam_f)
        opcoes = [("over", 1 - math.exp(-total) * (1 + total), 1.5),
                  ("casa", casa, None), ("fora", fora, None)]
        tipo, p, lg = max(opcoes, key=lambda o: o[1])
        if p >= DUPLA_PERNA_MIN:
            pernas.append(perna(str(j["id"]), j, tipo, round(p, 3), lg))
    enviar_btts_pre(estado, ambas)
    dupla = escolher_dupla(pernas)
    if dupla:
        enviar_dupla(estado, "dupla_pre", dupla)
    else:
        log.info("Dupla pré: hoje não há duas seleções fortes.")


def ciclo_dupla_live(estado, ao_vivo, cache):
    hoje = agora().date().isoformat()
    feitas = [s for s in estado["sinais"].values()
              if s.get("mercado") == "dupla_live" and s["em"][:10] == hoje]
    if len(feitas) >= LIVE_DUPLAS_DIA:
        return
    usados = {p["fid"] for s in feitas for p in s["pernas"]}
    pernas = []
    for fid, j in ao_vivo.items():
        minuto, golos = minuto_jogo(j), marcador(j)
        if (fid in usados or not golos or minuto is None
                or not 55 <= minuto <= 80 or estado_jogo(j) in PARADOS):
            continue
        opcoes = []
        dif = golos[0] - golos[1]
        if dif:  # vencedor: só quem já está à frente
            resto = 0.55 * (90 - minuto) / 45 + 0.05
            lam = GOLOS_MEDIA * resto / 2
            casa, fora = prob_resultado(lam, lam, dif)
            opcoes.append(("casa", casa, None) if dif > 0 else ("fora", fora, None))
        t = cache.get(fid)
        if t:
            p, fator = prob_mais_um_golo(t, minuto)
            if fator >= FATOR_MIN:
                opcoes.append(("over", p, sum(golos) + 0.5))
        opcoes = [o for o in opcoes if DUPLA_PERNA_MIN <= o[1] <= 0.92]
        if opcoes:
            tipo, p, lg = max(opcoes, key=lambda o: o[1])
            pernas.append(perna(fid, j, tipo, round(p, 3), lg))
    dupla = escolher_dupla(pernas)
    if dupla:
        enviar_dupla(estado, "dupla_live", dupla)


def resolver_perna(x, j):
    st, m = estado_jogo(j), marcador(j)
    if st in FINAIS_PROLONGAMENTO | {"postponed", "cancelled", "abandoned"}:
        return "VERIFICAR"
    if x["tipo"] == "over" and m and sum(m) > x["linha"]:
        return "GREEN"
    if not m or st not in FINAIS:
        return None
    if x["tipo"] == "over":
        return "RED"
    ganhou = m[0] > m[1] if x["tipo"] == "casa" else m[1] > m[0]
    return "GREEN" if ganhou else "RED"


def verificar_duplas(estado, ao_vivo):
    for s in list(estado["sinais"].values()):
        if s["resultado"] or "pernas" not in s:
            continue
        for x in s["pernas"]:
            if x["res"]:
                continue
            j = ao_vivo.get(x["fid"])
            if j is None:
                ultima = x.get("verificado")
                if ultima and (agora() - datetime.fromisoformat(ultima)
                               < timedelta(minutes=20)):
                    continue
                x["verificado"] = agora().isoformat()
                j = api_get(estado, f"/fixtures/{x['fid']}").get("data")
            if isinstance(j, dict):
                x["res"] = resolver_perna(x, j)
        res = [x["res"] for x in s["pernas"]]
        if "RED" in res:
            fechar(estado, s, "RED")
        elif res == ["GREEN", "GREEN"]:
            fechar(estado, s, "GREEN")
        elif "VERIFICAR" in res and None not in res:
            s["resultado"] = "VERIFICAR"
            enviar_telegram(f"⚠️ VERIFICAR À MÃO\n{s['jogo']}\n{linha(s)}")


def limpar(estado):
    limite = (agora() - timedelta(days=1)).isoformat()
    estado["snapshots"] = {k: v for k, v in estado["snapshots"].items()
                           if v["em"] > limite}
    estado.pop("over15_lido", None)  # mercado substituído pelo under
    estado["under_snaps"] = {k: v for k, v in
                             estado.get("under_snaps", {}).items()
                             if v["em"] > limite}
    for chave in ("btts_lido", "cartoes_lido", "over05ht_lido",
                  "under_lido"):
        estado[chave] = {k: v for k, v in estado.get(chave, {}).items()
                         if v > limite}
    estado["cantos8_visto"] = {k: v for k, v in
                               estado.get("cantos8_visto", {}).items()
                               if v > limite}
    estado["cantos_ht"] = {k: v for k, v in
                           estado.get("cantos_ht", {}).items()
                           if v["em"] > limite}
    estado["cantos8_2p_visto"] = {k: v for k, v in
                                  estado.get("cantos8_2p_visto", {}).items()
                                  if v > limite}
    estado.pop("obs", None)  # leituras dos cantos, já não usadas
    # os sinais ficam todos: são o histórico para calibrar


def main():
    estado = carregar_estado()
    if "--relatorio" in sys.argv:
        print(relatorio(estado, "golos"))
        print(relatorio(estado, "over05ht"))
        print(relatorio(estado, "under"))
        print(relatorio(estado, "cantos8"))
        print(relatorio(estado, "cantos8_2p"))
        print(relatorio(estado, "dupla_pre"))
        print(relatorio(estado, "dupla_live"))
        print(relatorio(estado, "btts"))
        print(relatorio(estado, "btts_pre"))
        print(relatorio(estado, "cartoes"))
        return
    if not API_KEY:
        raise SystemExit("GOAL_API_KEY não configurada.")
    if "--diagnostico" in sys.argv:
        jogos = jogos_do_dia(estado)
        print("Jogos hoje:", len(jogos))
        if jogos:
            print(json.dumps(jogos[0], indent=2, ensure_ascii=False))
            equipa = id_equipa(jogos[0], "home")
            print("Médias (marcados, sofridos):", medias(estado, equipa, {}))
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
