"""
ALL GREEN GOLO V2 - ao vivo, dois mercados:
  GOLOS:  Over golos atuais + 0.5  (55'-80')
  CANTOS: Over cantos atuais + 1.5 (70'-83')

Estratégia
  1. Janela 55'-80', diferença no marcador <= 2.
  2. Exige uma leitura anterior (2 a 12 min) com remates novos: pressão ATUAL.
  3. Modelo Poisson estima a probabilidade de haver pelo menos mais 1 golo.
  4. O alerta indica a ODD MÍNIMA. Abaixo dela não se aposta.
  5. Cada sinal é registado e liquidado (green/red) automaticamente.

Os coeficientes do modelo são estimativas iniciais, NÃO calibradas.
Usar em papel até haver pelo menos 200 sinais liquidados.

Uso
  python all_green_golo_v2.py              # um ciclo
  DURACAO_MIN=350 python all_green_golo_v2.py   # ciclo contínuo
  python all_green_golo_v2.py --relatorio
  python all_green_golo_v2.py --ver-odds ID_DO_JOGO   # requer plano pago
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

# Mercado de cantos (mais 1.5)
CANTOS_INI, CANTOS_FIM = 70, 83
CANTOS_PROB_MIN, CANTOS_PROB_MAX = 0.45, 0.82
CANTOS_MEDIA = 10.0
PESOS_CANTOS = {"corners": 0.40, "dangerous": 0.30, "shots": 0.30}

# Modelo
GOLOS_MEDIA = 2.7
MEDIA_90 = {"target": 8.5, "shots": 20.0, "corners": 10.0, "dangerous": 90.0}
PESOS = {"target": 0.45, "shots": 0.25, "corners": 0.15, "dangerous": 0.15}

# Consumo da API (plano gratuito: confirmar o limite na tua conta)
LIMITE_DIARIO = int(os.getenv("LIMITE_DIARIO", "950"))
STATS_POR_CICLO = 4
INTERVALO_SEG = 180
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


def ler_estatisticas(resposta):
    dados = resposta.get("data") if isinstance(resposta, dict) else None
    if not isinstance(dados, dict):
        return None
    linhas = (dados.get("match") or {}).get("fullTime") or []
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


def prob_mais_dois_cantos(t, minuto):
    restante = 0.53 * max(90 - minuto, 0) / 45 + 0.07
    fator = fator_pressao(t, minuto, PESOS_CANTOS)
    lam = CANTOS_MEDIA * restante * fator
    return 1 - math.exp(-lam) * (1 + lam), fator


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
    if s.get("mercado") == "cantos":
        return f"Over {s['cantos'] + 1.5} cantos"
    return f"Over {s['golos'] + 0.5} golos"


def fechar(estado, s, resultado):
    s["resultado"] = resultado
    icone = "✅" if resultado == "GREEN" else "❌"
    enviar_telegram(
        f"{icone} {resultado}\n{s['jogo']}\n"
        f"{linha(s)} (sinal aos {s['minuto']}')\n\n" + relatorio(estado))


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
        if st in FINAIS_PROLONGAMENTO:
            s["resultado"] = "VERIFICAR"  # o prolongamento não conta
            continue
        final = st in FINAIS
        if cantos:
            # só no fim, para não gastar pedidos durante o jogo
            if not final:
                continue
            t = ler_estatisticas(
                api_get(estado, f"/fixtures/{fid}/statistics"))
            if t:
                fechar(estado, s, "GREEN"
                       if t["corners"] >= s["cantos"] + 2 else "RED")
        else:
            m = marcador(j)
            if m and sum(m) >= s["golos"] + 1:
                fechar(estado, s, "GREEN")
            elif m and final:
                fechar(estado, s, "RED")


def relatorio(estado):
    blocos = []
    for mercado in ("golos", "cantos"):
        fechados = [s for s in estado["sinais"].values()
                    if s.get("mercado", "golos") == mercado
                    and s["resultado"] in ("GREEN", "RED")]
        if not fechados:
            continue
        n = len(fechados)
        greens = sum(s["resultado"] == "GREEN" for s in fechados)
        necessario = sum(1 / s["odd_min"] for s in fechados) / n
        lucro = sum(s["odd_min"] - 1 if s["resultado"] == "GREEN" else -1
                    for s in fechados)
        blocos.append(
            f"📈 {mercado.upper()}: {greens}/{n} greens ({greens / n:.0%})\n"
            f"Necessário para não perder: {necessario:.0%}\n"
            f"Saldo teórico (1u à odd mínima): {lucro:+.2f}u")
    return "\n\n".join(blocos) or "Ainda sem sinais liquidados."


def alerta(j, t, minuto, golos, p, fator, mercado):
    h, a = golos
    if mercado == "cantos":
        titulo = "🚩 ALL GREEN CANTOS"
        entrada = f"OVER {t['corners'] + 1.5} CANTOS"
        aviso = "⛔ Abaixo disso, ou se já houve canto: não entrar."
    else:
        titulo = "🟢 ALL GREEN GOLO V2"
        entrada = f"OVER {h + a + 0.5} GOLOS"
        aviso = "⛔ Abaixo disso, ou se já houve golo: não entrar."
    return (
        f"{titulo}\n"
        f"⚽ {nome(j, 'home')} {h}-{a} {nome(j, 'away')}\n"
        f"🏆 {(j.get('league') or {}).get('name', '')}\n"
        f"⏱️ {minuto}' ({agora():%H:%M:%S})\n\n"
        f"Remates {t['shots']} | À baliza {t['target']} | "
        f"Cantos {t['corners']}\n"
        f"Pressão: {fator:.2f}x | Probabilidade estimada: {p:.0%}\n\n"
        f"✅ {entrada} (90 min)\n"
        f"💰 ODD MÍNIMA: {(1 + MARGEM) / p:.2f}\n"
        f"{aviso}")


def mercados_abertos(estado, fid, minuto, golos):
    abertos = []
    if (fid not in estado["sinais"] and MIN_INI <= minuto <= MIN_FIM
            and abs(golos[0] - golos[1]) <= DIF_GOLOS_MAX):
        abertos.append("golos")
    if (f"{fid}:cantos" not in estado["sinais"]
            and CANTOS_INI <= minuto <= CANTOS_FIM):
        abertos.append("cantos")
    return abertos


def ciclo(estado):
    resposta = api_get(estado, "/fixtures/live")
    jogos = resposta.get("data") or []
    if isinstance(jogos, dict):
        jogos = jogos.get("fixtures") or jogos.get("matches") or []
    ao_vivo = {str(j["id"]): j for j in jogos if j.get("id")}
    verificar_pendentes(estado, ao_vivo)

    candidatos = []
    for fid, j in ao_vivo.items():
        minuto, golos = minuto_jogo(j), marcador(j)
        if not golos or minuto is None or estado_jogo(j) in PARADOS:
            continue
        if mercados_abertos(estado, fid, minuto, golos):
            candidatos.append((fid, j, minuto, golos))

    snaps = estado["snapshots"]

    # Primeiro os jogos já em observação (têm leitura anterior recente)
    def prioridade(c):
        s = snaps.get(c[0])
        if not s:
            return (1, c[2])
        idade = (agora() - datetime.fromisoformat(s["em"])).total_seconds()
        return (0 if s["quente"] and idade <= 720 else 2, -idade)

    candidatos.sort(key=prioridade)
    log.info("Live: %s | candidatos: %s | pedidos hoje: %s",
             len(ao_vivo), len(candidatos), estado["uso"].get("n"))

    for fid, j, minuto, golos in candidatos[:STATS_POR_CICLO]:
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
            if mercado == "golos":
                p, fator = prob_mais_um_golo(t, minuto)
                pmin, pmax, chave = PROB_MIN, PROB_MAX, fid
            else:
                p, fator = prob_mais_dois_cantos(t, minuto)
                pmin, pmax = CANTOS_PROB_MIN, CANTOS_PROB_MAX
                chave = f"{fid}:cantos"
            quente = quente or fator >= FATOR_MIN - 0.05
            motivo = ("sem pressão recente" if not recente
                      else "pressão baixa" if fator < FATOR_MIN
                      else "probabilidade fora do intervalo"
                      if not pmin <= p <= pmax else None)
            if motivo:
                log.info("%s vs %s | %s | %s' | %s (%.2fx, %.0f%%)",
                         nome(j, "home"), nome(j, "away"), mercado, minuto,
                         motivo, fator, p * 100)
                continue
            if enviar_telegram(
                    alerta(j, t, minuto, golos, p, fator, mercado)):
                estado["sinais"][chave] = {
                    "mercado": mercado,
                    "jogo": f"{nome(j, 'home')} vs {nome(j, 'away')}",
                    "minuto": minuto, "golos": sum(golos),
                    "cantos": t["corners"], "prob": round(p, 3),
                    "odd_min": round((1 + MARGEM) / p, 2),
                    "fator": round(fator, 2), "resultado": None,
                    "em": agora().isoformat()}
                guardar_estado(estado)
        snaps[fid] = {**t, "em": agora().isoformat(), "golos": sum(golos),
                      "quente": quente}


def limpar(estado):
    limite = (agora() - timedelta(days=1)).isoformat()
    estado["snapshots"] = {k: v for k, v in estado["snapshots"].items()
                           if v["em"] > limite}
    # os sinais ficam todos: são o histórico para calibrar


def main():
    estado = carregar_estado()
    if "--relatorio" in sys.argv:
        print(relatorio(estado))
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
