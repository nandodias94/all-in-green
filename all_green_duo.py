
import os
import re
import json
import time
import base64
import logging
import requests

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# ============================================================
# ALL GREEN CANTOS ASIÁTICOS V1
#
# MERCADOS: +0.5 | +1.0 | +1.5 CANTOS
# 1.ª PARTE: 20-40 MINUTOS
# 2.ª PARTE: 65-85 MINUTOS
# FONTE: GOAL API
# TELEGRAM: ALL GREEN NANDO
# ESTADO: GITHUB
# ============================================================

API_BASE = "https://api.goal-api.com/v1"

API_KEY = (
    os.getenv("GOAL_API_KEY")
    or os.getenv("FOOTBALL_API_KEY")
    or os.getenv("API_KEY")
    or ""
).strip()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

TELEGRAM_CHAT = (
    os.getenv("TELEGRAM_CHAT_ID_NANDO")
    or os.getenv("TELEGRAM_CHAT_ID")
    or ""
).strip()

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main").strip()

STATE_FILE = "all_green_cantos_state.json"
TZ = ZoneInfo("Europe/Lisbon")

MAX_LIVE_FIXTURES = 100
MAX_STATS_REQUESTS = 55
TIMEOUT = 25

# JANELAS DE ENTRADA
H1_START, H1_END = 20, 40
H2_START, H2_END = 65, 85

# ============================================================
# CRITÉRIOS POR MERCADO
#
# Cada linha exige maior pressão estatística.
# Os valores representam mínimos acumulados no jogo.
# ============================================================

CRITERIOS = {
    "1H": {
        "+0.5": {
            "corners": 3,
            "shots": 7,
            "target": 2,
            "team_corners": 2,
            "team_shots": 3,
            "team_target": 1
        },
        "+1.0": {
            "corners": 4,
            "shots": 9,
            "target": 3,
            "team_corners": 2,
            "team_shots": 4,
            "team_target": 1
        },
        "+1.5": {
            "corners": 5,
            "shots": 11,
            "target": 4,
            "team_corners": 3,
            "team_shots": 5,
            "team_target": 2
        }
    },

    "2H": {
        "+0.5": {
            "corners": 5,
            "shots": 10,
            "target": 3,
            "team_corners": 3,
            "team_shots": 4,
            "team_target": 2
        },
        "+1.0": {
            "corners": 6,
            "shots": 12,
            "target": 4,
            "team_corners": 3,
            "team_shots": 5,
            "team_target": 2
        },
        "+1.5": {
            "corners": 7,
            "shots": 14,
            "target": 5,
            "team_corners": 4,
            "team_shots": 6,
            "team_target": 2
        }
    }
}

# PRESSÃO RECENTE
DELTA_SHOTS = 1
DELTA_CORNERS = 1
DELTA_DANGEROUS = 4

STATE_RETENTION_DAYS = 5

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("ALL_GREEN_CANTOS_ASIATICOS")


# ============================================================
# TEMPO E HTTP
# ============================================================

def agora():
    return datetime.now(TZ)


def agora_iso():
    return agora().isoformat()


def normalizar(valor):
    return re.sub(r"[^a-z0-9]", "", str(valor).lower())


def numero(valor):
    if valor is None or isinstance(valor, bool):
        return None

    if isinstance(valor, (int, float)):
        return int(valor)

    match = re.search(r"-?\d+", str(valor))

    return int(match.group()) if match else None


def request_json(
    url,
    headers=None,
    params=None,
    method="GET",
    payload=None,
    retries=2
):
    for tentativa in range(retries + 1):
        try:
            r = requests.request(
                method,
                url,
                headers=headers,
                params=params,
                json=payload,
                timeout=TIMEOUT
            )

            if r.status_code == 404:
                return {"__http_status": 404}

            if r.status_code == 429:
                time.sleep(10 * (tentativa + 1))
                continue

            r.raise_for_status()

            return r.json() if r.text else {}

        except requests.RequestException as erro:
            log.warning("Erro HTTP: %s", erro)

            if tentativa < retries:
                time.sleep(3 * (tentativa + 1))

    return {}


def api_get(endpoint):
    if not API_KEY:
        raise RuntimeError("GOAL_API_KEY não configurada.")

    return request_json(
        API_BASE + endpoint,
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Accept": "application/json"
        }
    )


# ============================================================
# ESTADO GITHUB
# ============================================================

def estado_novo():
    return {
        "sent": {},
        "snapshots": {},
        "updated_at": ""
    }


def github_url():
    if not GITHUB_REPOSITORY:
        return None

    return (
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}"
        f"/contents/{STATE_FILE}"
    )


def github_headers():
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }


def carregar_estado():
    estado = estado_novo()

    if GITHUB_TOKEN and GITHUB_REPOSITORY:
        resultado = request_json(
            github_url(),
            headers=github_headers(),
            params={"ref": GITHUB_BRANCH},
            retries=0
        )

        if resultado.get("content"):
            try:
                conteudo = base64.b64decode(
                    resultado["content"]
                ).decode("utf-8")

                dados = json.loads(conteudo)

                if isinstance(dados, dict):
                    estado.update(dados)

                log.info("Estado recuperado do GitHub.")

                return estado

            except Exception as erro:
                log.warning("Erro a ler estado: %s", erro)

    if os.path.isfile(STATE_FILE):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                dados = json.load(f)

            if isinstance(dados, dict):
                estado.update(dados)

        except Exception as erro:
            log.warning("Erro estado local: %s", erro)

    return estado


def guardar_estado(estado):
    estado["updated_at"] = agora_iso()

    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(
                estado,
                f,
                ensure_ascii=False,
                indent=2
            )

    except Exception as erro:
        log.error("Erro estado local: %s", erro)

    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        log.warning("GitHub não configurado.")
        return

    atual = request_json(
        github_url(),
        headers=github_headers(),
        params={"ref": GITHUB_BRANCH},
        retries=0
    )

    conteudo = base64.b64encode(
        json.dumps(
            estado,
            ensure_ascii=False,
            indent=2
        ).encode("utf-8")
    ).decode("ascii")

    payload = {
        "message": "Atualizar ALL GREEN CANTOS ASIATICOS V1",
        "content": conteudo,
        "branch": GITHUB_BRANCH
    }

    if atual.get("sha"):
        payload["sha"] = atual["sha"]

    resultado = request_json(
        github_url(),
        headers=github_headers(),
        method="PUT",
        payload=payload,
        retries=0
    )

    if resultado.get("content"):
        log.info("Estado guardado no GitHub.")
    else:
        log.error("Falha ao guardar estado: %s", resultado)


def limpar_estado(estado):
    limite = agora() - timedelta(days=STATE_RETENTION_DAYS)

    sent = estado.setdefault("sent", {})

    for chave, valor in list(sent.items()):
        try:
            data = datetime.fromisoformat(valor["sent_at"])

            if data < limite:
                del sent[chave]

        except Exception:
            del sent[chave]

    snapshots = estado.setdefault("snapshots", {})

    for chave, valor in list(snapshots.items()):
        try:
            data = datetime.fromisoformat(valor["updated_at"])

            if data < limite:
                del snapshots[chave]

        except Exception:
            del snapshots[chave]


# ============================================================
# TELEGRAM
# ============================================================

def enviar_telegram(texto):
    print("\n" + texto + "\n")

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT:
        log.error("Telegram não configurado.")
        return False

    resultado = request_json(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
        method="POST",
        payload={
            "chat_id": TELEGRAM_CHAT,
            "text": texto,
            "disable_web_page_preview": True
        }
    )

    if resultado.get("ok"):
        log.info("Alerta enviado ao ALL GREEN NANDO.")
        return True

    log.error("Erro Telegram: %s", resultado)

    return False


# ============================================================
# JOGOS LIVE E MINUTOS
# ============================================================

def lista_jogos(resposta):
    data = resposta.get("data", [])

    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        for chave in ("fixtures", "matches", "items", "results"):
            if isinstance(data.get(chave), list):
                return data[chave]

    return []


def fixture_id(jogo):
    return (
        jogo.get("id")
        or jogo.get("fixtureId")
        or jogo.get("matchId")
    )


def nome_equipa(jogo, lado):
    equipa = jogo.get(lado)

    if isinstance(equipa, dict):
        return equipa.get("name", lado)

    return (
        jogo.get(
            "homeTeamName" if lado == "home"
            else "awayTeamName"
        )
        or jogo.get(
            "home_team_name" if lado == "home"
            else "away_team_name"
        )
        or lado
    )


def liga_nome(jogo):
    liga = jogo.get("league")

    if isinstance(liga, dict):
        return liga.get("name", "Desconhecida")

    return (
        jogo.get("leagueName")
        or jogo.get("competitionName")
        or "Competição desconhecida"
    )


def obter_periodo_minuto(jogo):
    clock = jogo.get("clock") or {}

    periodo = (
        jogo.get("matchPeriod")
        or jogo.get("period")
        or (
            clock.get("period")
            if isinstance(clock, dict)
            else ""
        )
        or ""
    )

    periodo = normalizar(periodo)

    if periodo in (
        "firsthalf",
        "1h",
        "firstperiod",
        "1sthalf"
    ):
        fase = "1H"

    elif periodo in (
        "secondhalf",
        "2h",
        "secondperiod",
        "2ndhalf"
    ):
        fase = "2H"

    else:
        return None, None

    minuto = numero(jogo.get("matchElapsed"))

    if minuto is None:
        minuto = numero(jogo.get("matchMinute"))

    if minuto is None and isinstance(clock, dict):
        minuto = numero(clock.get("elapsed"))

        if minuto is None:
            minuto = numero(clock.get("minute"))

    return (fase, minuto) if minuto is not None else (None, None)


# ============================================================
# PARSER GOAL API
# ============================================================

def ler_estatisticas(resposta):
    if not isinstance(resposta, dict):
        return None

    if resposta.get("success") is not True:
        return None

    dados = resposta.get("data", {})

    if not isinstance(dados, dict):
        return None

    if dados.get("hasStatistics") is not True:
        return None

    match = dados.get("match", {})

    if not isinstance(match, dict):
        return None

    linhas = match.get("fullTime", [])

    if not isinstance(linhas, list) or not linhas:
        return None

    encontrados = {}

    for item in linhas:
        if not isinstance(item, dict):
            continue

        tipo = normalizar(item.get("type", ""))

        home = numero(item.get("home"))
        away = numero(item.get("away"))

        if home is None or away is None:
            continue

        if tipo == "corners":
            encontrados["corners"] = (home, away)

        elif tipo == "ontarget":
            encontrados["target"] = (home, away)

        elif tipo == "offtarget":
            encontrados["offtarget"] = (home, away)

        elif tipo == "dangerousattacks":
            encontrados["dangerous"] = (home, away)

    obrigatorias = (
        "corners",
        "target",
        "offtarget"
    )

    if not all(k in encontrados for k in obrigatorias):
        return None

    resultado = {}

    for indice, lado in enumerate(("home", "away")):

        resultado[lado] = {
            "corners": encontrados["corners"][indice],
            "target": encontrados["target"][indice],
            "offtarget": encontrados["offtarget"][indice],

            "shots": (
                encontrados["target"][indice]
                + encontrados["offtarget"][indice]
            ),

            "dangerous": (
                encontrados.get(
                    "dangerous",
                    (None, None)
                )[indice]
            )
        }

    return resultado


# ============================================================
# TOTAIS E PRESSÃO
# ============================================================

def totais(stats):
    h = stats["home"]
    a = stats["away"]

    return {
        "corners": h["corners"] + a["corners"],

        "shots": h["shots"] + a["shots"],

        "target": h["target"] + a["target"],

        "dangerous": (
            (h["dangerous"] or 0)
            + (a["dangerous"] or 0)
        )
    }


def equipa_em_pressao(stats, criterio):
    for lado in ("home", "away"):
        e = stats[lado]

        if (
            e["corners"] >= criterio["team_corners"]
            and e["shots"] >= criterio["team_shots"]
            and e["target"] >= criterio["team_target"]
        ):
            return True

    return False


def pressao_recente(atual, anterior):
    if not anterior:
        return True

    novo = totais(atual)

    try:
        if (
            novo["corners"] - anterior["corners"]
            >= DELTA_CORNERS
        ):
            return True

        if (
            novo["shots"] - anterior["shots"]
            >= DELTA_SHOTS
        ):
            return True

        if (
            novo["dangerous"] - anterior["dangerous"]
            >= DELTA_DANGEROUS
        ):
            return True

    except (TypeError, KeyError):
        return True

    return False


# ============================================================
# ANÁLISE INDIVIDUAL DOS MERCADOS
# ============================================================

def analisar_mercado(stats, fase, mercado, anterior):
    criterio = CRITERIOS[fase][mercado]

    t = totais(stats)

    # CANTOS MÍNIMOS
    if t["corners"] < criterio["corners"]:
        return False

    # REMATES TOTAIS
    if t["shots"] < criterio["shots"]:
        return False

    # REMATES ENQUADRADOS
    if t["target"] < criterio["target"]:
        return False

    # PELO MENOS UMA EQUIPA EM PRESSÃO
    if not equipa_em_pressao(stats, criterio):
        return False

    # PRESSÃO RECENTE
    if not pressao_recente(stats, anterior):
        return False

    return True


# ============================================================
# MERCADOS E LIQUIDAÇÃO ASIÁTICA
# ============================================================

def informacao_mercado(mercado):
    if mercado == "+0.5":
        return (
            "MAIS 0.5 CANTOS",
            "1 canto adicional para ganhar"
        )

    if mercado == "+1.0":
        return (
            "MAIS 1.0 CANTOS ASIÁTICOS",
            "1 canto: devolução | 2+: ganha"
        )

    return (
        "MAIS 1.5 CANTOS",
        "2 cantos adicionais para ganhar"
    )


# ============================================================
# CRIAR ALERTA
# ============================================================

def criar_alerta(
    jogo,
    stats,
    fase,
    minuto,
    mercado
):
    casa = nome_equipa(jogo, "home")
    fora = nome_equipa(jogo, "away")

    h = stats["home"]
    a = stats["away"]

    t = totais(stats)

    nome_mercado, explicacao = informacao_mercado(mercado)

    if fase == "1H":
        periodo = "PRIMEIRA PARTE"
        limite = "ATÉ AO INTERVALO"
    else:
        periodo = "SEGUNDA PARTE"
        limite = "ATÉ AO FINAL"

    perigosos = ""

    if (
        h["dangerous"] is not None
        and a["dangerous"] is not None
    ):
        perigosos = (
            f"\n🔥 Ataques perigosos: {t['dangerous']}"
            f"\n{casa}: {h['dangerous']}"
            f" | {fora}: {a['dangerous']}\n"
        )

    return (
        "🟢 ALL GREEN CANTOS ASIÁTICOS V1\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"

        f"🏆 {liga_nome(jogo)}\n"
        f"⚽ {casa} vs {fora}\n"
        f"⏱️ Minuto: {minuto}'\n"
        f"📍 {periodo}\n\n"

        f"🚩 Cantos: {t['corners']}\n"
        f"{casa}: {h['corners']}"
        f" | {fora}: {a['corners']}\n\n"

        f"🎯 Remates totais: {t['shots']}\n"
        f"{casa}: {h['shots']}"
        f" | {fora}: {a['shots']}\n\n"

        f"🥅 Remates enquadrados: {t['target']}\n"
        f"{casa}: {h['target']}"
        f" | {fora}: {a['target']}\n"

        f"{perigosos}\n"

        "━━━━━━━━━━━━━━━━━━━━\n"
        f"✅ ENTRADA: {nome_mercado}\n"
        f"⏳ Período: {limite}\n"
        f"📊 Liquidação: {explicacao}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "ALL GREEN | EXCLUSIVO CANTOS"
    )


# ============================================================
# EXECUÇÃO
# ============================================================

def executar():
    inicio = agora()

    print("\n" + "=" * 60)
    print("          ALL GREEN CANTOS ASIÁTICOS V1")
    print("=" * 60)

    print(
        "Data Portugal:",
        inicio.strftime("%d/%m/%Y %H:%M:%S")
    )

    print("Mercados: +0.5 | +1.0 | +1.5 cantos")
    print("1.ª parte: 20-40 minutos")
    print("2.ª parte: 65-85 minutos")
    print("Estatísticas: GOAL API fullTime")
    print("Remates: On Target + Off Target")
    print("Telegram: ALL GREEN NANDO")
    print("Estado: GitHub")
    print("=" * 60)

    if not API_KEY:
        raise RuntimeError("GOAL_API_KEY não configurada.")

    estado = carregar_estado()

    sent = estado.setdefault("sent", {})
    snapshots = estado.setdefault("snapshots", {})

    limpar_estado(estado)

    resposta = api_get("/fixtures/live")

    jogos = lista_jogos(resposta)

    log.info("Jogos LIVE encontrados: %s", len(jogos))

    consultas = 0
    alertas = 0
    ignorados = 0
    janelas = 0
    sinais_analisados = 0

    for jogo in jogos[:MAX_LIVE_FIXTURES]:

        if not isinstance(jogo, dict):
            continue

        fid = fixture_id(jogo)

        if not fid:
            continue

        fase, minuto = obter_periodo_minuto(jogo)

        # FILTRO DAS JANELAS
        if fase == "1H":

            if (
                minuto is None
                or not H1_START <= minuto <= H1_END
            ):
                continue

        elif fase == "2H":

            if (
                minuto is None
                or not H2_START <= minuto <= H2_END
            ):
                continue

        else:
            continue

        janelas += 1

        chave_snapshot = f"{fid}:{fase}"

        # VERIFICAR SE AINDA EXISTEM MERCADOS POR ANALISAR
        mercados_pendentes = [
            mercado
            for mercado in ("+0.5", "+1.0", "+1.5")
            if f"{fid}:{fase}:{mercado}" not in sent
        ]

        if not mercados_pendentes:
            continue

        if consultas >= MAX_STATS_REQUESTS:
            log.warning("Limite de consultas atingido.")
            break

        try:
            resposta_stats = api_get(
                f"/fixtures/{fid}/statistics"
            )

            consultas += 1

            stats = ler_estatisticas(resposta_stats)

            if stats is None:
                log.info(
                    "Sem estatísticas utilizáveis: %s | %s",
                    fid,
                    fase
                )

                ignorados += 1
                continue

            atual = totais(stats)

            anterior = snapshots.get(chave_snapshot)

            # ANALISAR CADA LINHA INDEPENDENTEMENTE
            for mercado in mercados_pendentes:

                sinais_analisados += 1

                if not analisar_mercado(
                    stats,
                    fase,
                    mercado,
                    anterior
                ):
                    log.info(
                        "Sem sinal: %s | %s | %s | minuto %s",
                        fid,
                        fase,
                        mercado,
                        minuto
                    )

                    continue

                mensagem = criar_alerta(
                    jogo,
                    stats,
                    fase,
                    minuto,
                    mercado
                )

                if enviar_telegram(mensagem):

                    chave_alerta = (
                        f"{fid}:{fase}:{mercado}"
                    )

                    sent[chave_alerta] = {
                        "fixture_id": str(fid),
                        "phase": fase,
                        "market": mercado,
                        "minute": minuto,
                        "sent_at": agora_iso()
                    }

                    alertas += 1

                    # GUARDAR IMEDIATAMENTE
                    guardar_estado(estado)

                    log.info(
                        "SINAL ENVIADO: %s | %s | %s",
                        fid,
                        fase,
                        mercado
                    )

            # ATUALIZAR SNAPSHOT
            snapshots[chave_snapshot] = {
                **atual,
                "updated_at": agora_iso()
            }

        except Exception as erro:
            log.exception(
                "Erro no jogo %s: %s",
                fid,
                erro
            )

    guardar_estado(estado)

    print("\n" + "=" * 60)
    print("RESUMO ALL GREEN CANTOS ASIÁTICOS V1")
    print("=" * 60)

    print("Jogos LIVE:", len(jogos))
    print("Jogos nas janelas:", janelas)
    print("Consultas estatísticas:", consultas)
    print("Mercados analisados:", sinais_analisados)
    print("Alertas enviados:", alertas)
    print("Jogos ignorados:", ignorados)

    print(
        "Fim:",
        agora().strftime("%H:%M:%S")
    )

    print("=" * 60)


# ============================================================
# INÍCIO
# ============================================================

if __name__ == "__main__":

    try:
        executar()

    except KeyboardInterrupt:
        log.warning("Execução interrompida.")

    except Exception:
        log.exception(
            "Erro geral ALL GREEN CANTOS ASIÁTICOS V1"
        )
        raise
