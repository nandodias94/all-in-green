"""
ALL GREEN GOLO V3 - ao vivo, dois mercados:
  GOLOS:  Over golos atuais + 0.5  (55'-80')
  CANTOS: canto asiático, over cantos atuais + 1.0 (37' e 85')

Estratégia
  1. Janela 55'-80', diferença no marcador <= 2.
  2. Exige uma leitura anterior (2 a 12 min) com remates novos: pressão ATUAL.
  3. Modelo Poisson estima a probabilidade de haver pelo menos mais 1 golo.
  4. O alerta indica a ODD MÍNIMA. Abaixo dela não se aposta.
  5. Cada sinal é registado e liquidado (green/red) automaticamente.

Cantos asiáticos
  - Aos 37' conta só a 1.ª parte; aos 85' contam os 90 minutos.
  - Filtro: média de pelo menos 1 ataque perigoso por minuto (duas equipas).
  - Linha +1.0: 2 ou mais cantos = green, 1 = devolvida, 0 = red.
  - Observa o jogo antes da janela (28'-33' e 76'-81') e só entra se o
    ritmo de ataques perigosos se mantiver desde essa leitura.
  - Diferença no marcador <= 1.
  - Aposta fixa de 1% da banca. Nunca aumentar para recuperar um red.

Os coeficientes do modelo são estimativas iniciais, NÃO calibradas.
Usar em papel até haver pelo menos 200 sinais liquidados.

Uso
  python all_green_golo_v3.py              # um ciclo
  DURACAO_MIN=350 python all_green_golo_v3.py   # ciclo contínuo
  python all_green_golo_v3.py --relatorio
  python all_green_golo_v3.py --ver-odds ID_DO_JOGO   # requer plano pago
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

# Mercado de cantos asiáticos
# período: (minuto inicial, minuto final). Margem de 2' porque o bot lê por ciclos.
CANTOS_JANELAS = {"1P": (37, 39), "2P": (85, 87)}
CANTOS_LINHA = 1.0        # linha = cantos atuais + este valor (1.0 ou 0.5)
ATAQUES_MIN = 1.0         # ataques perigosos por minuto (soma das duas equipas)
# leitura prévia, para medir a pressão recente
CANTOS_OBS = {"1P": (28, 33), "2P": (76, 81)}
OBS_POR_CICLO = 4         # limita o gasto de pedidos da API
ATAQUES_OBS_MIN = 0.90    # ritmo mínimo já na observação
ATAQUES_RECENTES_MIN = 1.0  # ataques perigosos/min desde a observação
CANTOS_DIF_MAX = 1        # empate ou 1 golo: há quem precise de atacar
CANTOS_MEDIA = 10.0
PESOS_CANTOS = {"corners": 0.40, "dangerous": 0.30, "shots": 0.30}

# Modelo
GOLOS_MEDIA = 2.7
MEDIA_90 = {"target": 8.5, "shots": 20.0, "corners": 10.0, "dangerous": 90.0}
PESOS = {"target": 0.45, "shots": 0.25, "corners": 0.15, "dangerous": 0.15}

# Consumo da API (plano gratuito: confirmar o limite na tua conta)
LIMITE_DIARIO = int(os.getenv("LIMITE_DIARIO", "950"))
STATS_POR_CICLO = 4
INTERVALO_SEG = 150      # menor que as janelas de cantos (3 min)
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
def fator_pressao(t, minuto, pesos=PESOS):
    soma = peso = 0.0
    for k, w in pesos.items():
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


def probs_canto_asiatico(t, minuto, periodo):
    """Devolve (prob. green, prob. devolvida, fator de pressão)."""
    if periodo == "1P":
        restante = 0.47 * max(45 - minuto, 0) / 45 + 0.05
    else:
        restante = 0.53 * max(90 - minuto, 0) / 45 + 0.07
    fator = fator_pressao(t, minuto, PESOS_CANTOS)
    lam = CANTOS_MEDIA * restante * fator
    p0 = math.exp(-lam)
    p1 = p0 * lam
    if CANTOS_LINHA == 1.0:
        return 1 - p0 - p1, p1, fator
    return 1 - p0, 0.0, fator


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
def linha_cantos(s):
    # sinais antigos (V2) não têm "linha_canto": eram cantos + 1.5
    return s.get("linha_canto", s["cantos"] + 1.5)


def linha(s):
    if s.get("mercado") == "cantos":
        if "linha_canto" not in s:
            return f"Over {linha_cantos(s)} cantos"
        parte = " 1.ª parte" if s["periodo"] == "1P" else ""
        return f"Over {linha_cantos(s)} cantos asiáticos{parte}"
    return f"Over {s['golos'] + 0.5} golos"


def fechar(estado, s, resultado):
    s["resultado"] = resultado
    icone = {"GREEN": "✅", "RED": "❌"}.get(resultado, "↩️")
    enviar_telegram(
        f"{icone} {resultado}\n{s['jogo']}\n"
        f"{linha(s)} (sinal aos {s['minuto']}')\n\n" + relatorio(estado))


def liquidar_cantos(estado, fid, s, j):
    st = estado_jogo(j)
    periodo = s.get("periodo", "2P")
    campo = "fullTime"
    if periodo == "1P":
        if st not in ("ht", "halftime"):
            minuto = minuto_jogo(j) or 0
            if not (st in FINAIS or st in ("2h", "secondhalf", "2ndhalf")
                    or minuto >= 55):
                return
            campo = "firstHalf"  # já passou o intervalo
    elif st not in FINAIS:
        return  # só no fim, para não gastar pedidos durante o jogo
    t = ler_estatisticas(
        api_get(estado, f"/fixtures/{fid}/statistics"), campo)
    if not t:
        if campo == "firstHalf":
            s["resultado"] = "VERIFICAR"
        return
    alvo = linha_cantos(s)
    fechar(estado, s, "GREEN" if t["corners"] > alvo
           else "RED" if t["corners"] < alvo else "DEVOLVIDA")


def verificar_pendentes(estado, ao_vivo):
    for chave, s in estado["sinais"].items():
        if s["resultado"]:
            continue
        fid = chave.split(":")[0]
        cantos = s.get("mercado") == "cantos"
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
        if cantos and s.get("periodo") == "1P":
            liquidar_cantos(estado, fid, s, j)
            continue
        if st in FINAIS_PROLONGAMENTO:
            s["resultado"] = "VERIFICAR"  # o prolongamento não conta
            continue
        final = st in FINAIS
        if cantos:
            liquidar_cantos(estado, fid, s, j)
        else:
            m = marcador(j)
            if m and sum(m) >= s["golos"] + 1:
                fechar(estado, s, "GREEN")
            elif m and final:
                fechar(estado, s, "RED")


def categoria(s):
    if "linha_canto" in s:
        return "cantos asiáticos"
    return s.get("mercado", "golos")


def relatorio(estado):
    blocos = []
    for mercado in ("golos", "cantos asiáticos", "cantos"):
        liquidados = [s for s in estado["sinais"].values()
                      if categoria(s) == mercado
                      and s["resultado"] in ("GREEN", "RED", "DEVOLVIDA")]
        if not liquidados:
            continue
        decididos = [s for s in liquidados if s["resultado"] != "DEVOLVIDA"]
        devolvidas = len(liquidados) - len(decididos)
        n = len(decididos)
        bloco = f"📈 {mercado.upper()}: "
        if n:
            greens = sum(s["resultado"] == "GREEN" for s in decididos)
            necessario = sum(1 / s["odd_min"] for s in decididos) / n
            lucro = sum(s["odd_min"] - 1 if s["resultado"] == "GREEN" else -1
                        for s in decididos)
            bloco += (f"{greens}/{n} greens ({greens / n:.0%})\n"
                      f"Necessário para não perder: {necessario:.0%}\n"
                      f"Saldo teórico (1u à odd mínima): {lucro:+.2f}u")
        else:
            bloco += "sem greens/reds"
        if devolvidas:
            bloco += f"\nDevolvidas: {devolvidas}"
        blocos.append(bloco)
    return "\n\n".join(blocos) or "Ainda sem sinais liquidados."


def analise(estado):
    """Resultados dos cantos por grupo, para cortar o que não funciona."""
    grupos = {}
    for s in estado["sinais"].values():
        if ("ritmo_recente" not in s
                or s["resultado"] not in ("GREEN", "RED", "DEVOLVIDA")):
            continue
        for g in (f"janela {s['periodo']}",
                  f"diferença de golos {s['dif']}",
                  "ritmo recente " + ("1.3 ou mais"
                                      if s["ritmo_recente"] >= 1.3
                                      else "1.0 a 1.3")):
            grupos.setdefault(g, []).append(s)
    linhas = []
    for g, lista in sorted(grupos.items()):
        c = [s["resultado"] for s in lista]
        saldo = sum(s["odd_min"] - 1 if s["resultado"] == "GREEN"
                    else -1 if s["resultado"] == "RED" else 0 for s in lista)
        linhas.append(f"{g}: {c.count('GREEN')}G {c.count('RED')}R "
                      f"{c.count('DEVOLVIDA')}D | {saldo:+.2f}u")
    return "\n".join(linhas)


def odd_minima(p, devolve=0.0):
    # a parte devolvida recupera a aposta, por isso baixa a odd necessária
    return (1 + MARGEM - devolve) / p


def alerta(j, t, minuto, golos, p, fator, mercado, periodo=None, devolve=0.0):
    h, a = golos
    detalhe = f"Pressão: {fator:.2f}x | Probabilidade estimada: {p:.0%}"
    if mercado == "cantos":
        titulo = "🚩 ALL GREEN CANTO ASIÁTICO"
        prazo = "só 1.ª parte" if periodo == "1P" else "90 min"
        entrada = (f"OVER {t['corners'] + CANTOS_LINHA} CANTOS ASIÁTICOS "
                   f"({prazo})")
        detalhe = (f"Ataques perigosos: {t['dangerous']} "
                   f"({t['dangerous'] / minuto:.2f}/min)\n"
                   f"Green: {p:.0%}")
        if devolve:
            detalhe += f" | Devolvida: {devolve:.0%}"
        aviso = "⛔ Abaixo disso, ou se já houve canto: não entrar."
    else:
        titulo = "🟢 ALL GREEN GOLO V3"
        entrada = f"OVER {h + a + 0.5} GOLOS (90 min)"
        aviso = "⛔ Abaixo disso, ou se já houve golo: não entrar."
    return (
        f"{titulo}\n"
        f"⚽ {nome(j, 'home')} {h}-{a} {nome(j, 'away')}\n"
        f"🏆 {(j.get('league') or {}).get('name', '')}\n"
        f"⏱️ {minuto}' ({agora():%H:%M:%S})\n\n"
        f"Remates {t['shots']} | À baliza {t['target']} | "
        f"Cantos {t['corners']}\n"
        f"{detalhe}\n\n"
        f"✅ {entrada}\n"
        f"💰 ODD MÍNIMA: {odd_minima(p, devolve):.2f}\n"
        f"{aviso}")


def ritmo_recente(t, minuto, obs):
    """Ataques perigosos por minuto desde a observação (ou None)."""
    if not obs or "dangerous" not in t:
        return None
    passados = minuto - obs["minuto"]
    if not 4 <= passados <= 12:
        return None
    return (t["dangerous"] - obs["dangerous"]) / passados


def motivo_cantos(t, minuto, golos, obs):
    if "dangerous" not in t:
        return "sem dados de ataques perigosos"
    if abs(golos[0] - golos[1]) > CANTOS_DIF_MAX:
        return "marcador desequilibrado"
    if t["dangerous"] / minuto < ATAQUES_MIN:
        return "poucos ataques perigosos"
    ritmo = ritmo_recente(t, minuto, obs)
    if ritmo is None:
        return "sem leitura anterior"
    if ritmo < ATAQUES_RECENTES_MIN:
        return "pressão recente baixa"
    return None


def periodo_obs(minuto):
    for periodo, (ini, fim) in CANTOS_OBS.items():
        if ini <= minuto <= fim:
            return periodo
    return None


def observar(estado, ao_vivo):
    """Uma leitura por jogo antes de cada janela de cantos."""
    obs = estado.setdefault("obs", {})
    feitas = 0
    for fid, j in ao_vivo.items():
        minuto, golos = minuto_jogo(j), marcador(j)
        if not golos or minuto is None or estado_jogo(j) in PARADOS:
            continue
        periodo = periodo_obs(minuto)
        chave = f"{fid}:{periodo}"
        if (not periodo or chave in obs
                or abs(golos[0] - golos[1]) > CANTOS_DIF_MAX):
            continue
        if feitas >= OBS_POR_CICLO:
            break
        feitas += 1
        t = ler_estatisticas(api_get(estado, f"/fixtures/{fid}/statistics"))
        bom = bool(t and "dangerous" in t
                   and t["dangerous"] / minuto >= ATAQUES_OBS_MIN)
        obs[chave] = {"em": agora().isoformat(), "minuto": minuto,
                      "dangerous": t.get("dangerous", 0) if t else 0,
                      "bom": bom}


def periodo_cantos(minuto):
    for periodo, (ini, fim) in CANTOS_JANELAS.items():
        if ini <= minuto <= fim:
            return periodo
    return None


def chave_sinal(fid, mercado, minuto):
    if mercado == "golos":
        return fid
    return f"{fid}:cantos{periodo_cantos(minuto)}"


def mercados_abertos(estado, fid, minuto, golos):
    abertos = []
    if (fid not in estado["sinais"] and MIN_INI <= minuto <= MIN_FIM
            and abs(golos[0] - golos[1]) <= DIF_GOLOS_MAX):
        abertos.append("golos")
    if (periodo_cantos(minuto)
            and chave_sinal(fid, "cantos", minuto) not in estado["sinais"]):
        abertos.append("cantos")
    return abertos


def ciclo(estado):
    resposta = api_get(estado, "/fixtures/live")
    jogos = resposta.get("data") or []
    if isinstance(jogos, dict):
        jogos = jogos.get("fixtures") or jogos.get("matches") or []
    ao_vivo = {str(j["id"]): j for j in jogos if j.get("id")}
    verificar_pendentes(estado, ao_vivo)

    cantos, candidatos = [], []
    for fid, j in ao_vivo.items():
        minuto, golos = minuto_jogo(j), marcador(j)
        if not golos or minuto is None or estado_jogo(j) in PARADOS:
            continue
        abertos = mercados_abertos(estado, fid, minuto, golos)
        if "cantos" in abertos:
            # só gasta um pedido se a observação foi boa e o marcador serve
            o = estado.get("obs", {}).get(f"{fid}:{periodo_cantos(minuto)}")
            if not (o and o["bom"]
                    and abs(golos[0] - golos[1]) <= CANTOS_DIF_MAX):
                abertos.remove("cantos")
        if "cantos" in abertos:
            cantos.append((fid, j, minuto, golos))
        elif abertos:
            candidatos.append((fid, j, minuto, golos))

    snaps = estado["snapshots"]

    # Primeiro os jogos já em observação (têm leitura anterior recente)
    def prioridade(c):
        s = snaps.get(c[0])
        if not s:
            return (1, c[2])
        idade = (agora() - datetime.fromisoformat(s["em"])).total_seconds()
        if idade > 720:  # leitura antiga (ex.: cantos aos 37'): como novo
            return (1, c[2])
        return (0 if s["quente"] else 2, -idade)

    candidatos.sort(key=prioridade)
    log.info("Live: %s | cantos: %s | golos: %s | pedidos hoje: %s",
             len(ao_vivo), len(cantos), len(candidatos),
             estado["uso"].get("n"))

    observar(estado, ao_vivo)

    # as janelas de cantos são curtas: esses jogos são todos analisados
    for fid, j, minuto, golos in cantos + candidatos[:STATS_POR_CICLO]:
        t = ler_estatisticas(api_get(estado, f"/fixtures/{fid}/statistics"))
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
        quente = False
        for mercado in mercados_abertos(estado, fid, minuto, golos):
            periodo, devolve = None, 0.0
            if mercado == "golos":
                p, fator = prob_mais_um_golo(t, minuto)
                quente = fator >= FATOR_MIN - 0.05
                motivo = ("sem pressão recente" if not recente
                          else "pressão baixa" if fator < FATOR_MIN
                          else "probabilidade fora do intervalo"
                          if not PROB_MIN <= p <= PROB_MAX else None)
            else:
                periodo = periodo_cantos(minuto)
                p, devolve, fator = probs_canto_asiatico(t, minuto, periodo)
                obs = estado.get("obs", {}).get(f"{fid}:{periodo}")
                motivo = motivo_cantos(t, minuto, golos, obs)
            if motivo:
                log.info("%s vs %s | %s | %s' | %s (%.2fx, %.0f%%)",
                         nome(j, "home"), nome(j, "away"), mercado, minuto,
                         motivo, fator, p * 100)
                continue
            if enviar_telegram(alerta(j, t, minuto, golos, p, fator,
                                      mercado, periodo, devolve)):
                sinal = {
                    "mercado": mercado,
                    "jogo": f"{nome(j, 'home')} vs {nome(j, 'away')}",
                    "minuto": minuto, "golos": sum(golos),
                    "cantos": t["corners"], "prob": round(p, 3),
                    "odd_min": round(odd_minima(p, devolve), 2),
                    "fator": round(fator, 2), "resultado": None,
                    "em": agora().isoformat()}
                if mercado == "cantos":
                    sinal["periodo"] = periodo
                    sinal["linha_canto"] = t["corners"] + CANTOS_LINHA
                    sinal["dif"] = abs(golos[0] - golos[1])
                    sinal["ritmo_recente"] = round(
                        ritmo_recente(t, minuto, obs), 2)
                estado["sinais"][chave_sinal(fid, mercado, minuto)] = sinal
                guardar_estado(estado)
        snaps[fid] = {**t, "em": agora().isoformat(), "golos": sum(golos),
                      "quente": quente}


def limpar(estado):
    limite = (agora() - timedelta(days=1)).isoformat()
    estado["snapshots"] = {k: v for k, v in estado["snapshots"].items()
                           if v["em"] > limite}
    estado["obs"] = {k: v for k, v in estado.get("obs", {}).items()
                     if v["em"] > limite}
    # os sinais ficam todos: são o histórico para calibrar


def main():
    estado = carregar_estado()
    if "--relatorio" in sys.argv:
        print(relatorio(estado))
        print(analise(estado))
        return
    if not API_KEY:
        raise SystemExit("GOAL_API_KEY não configurada.")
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
