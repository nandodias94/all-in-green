
import os
import re
import json
import time
import base64
import logging
import requests

from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import quote

# ============================================================
# ALL GREEN CANTOS V1
#
# BOT INDEPENDENTE - EXCLUSIVAMENTE CANTOS LIVE
#
# FONTE: GOAL API
# TELEGRAM: ALL GREEN NANDO
# ESTADO: GITHUB
#
# 1.ª PARTE: 10' A 40'
# 2.ª PARTE: 55' A 85'
#
# PERMITE UM ALERTA EM CADA PARTE DO MESMO JOGO
# ============================================================

# ---------------- CONFIGURAÇÃO ----------------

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

TIMEZONE = ZoneInfo("Europe/Lisbon")

# Intervalo recomendado entre execuções do GitHub Actions.
# Cada execução consulta os jogos LIVE uma vez.
MAX_STATS_REQUESTS = 55
MAX_LIVE_FIXTURES = 100

MAX_RETRIES = 4
REQUEST_TIMEOUT = 25

# ---------------- JANELAS LIVE ----------------

FIRST_HALF_MIN = 10
FIRST_HALF_MAX = 40

SECOND_HALF_MIN = 55
SECOND_HALF_MAX = 85

# ---------------- CRITÉRIOS 1.ª PARTE ----------------

H1_MIN_CORNERS = 3
H1_MIN_TEAM_CORNERS = 2
H1_MIN_SHOTS = 7
H1_MIN_ON_TARGET = 2
H1_MIN_DANGEROUS = 20

# Pressão individual de uma equipa
H1_TEAM_SHOTS = 3
H1_TEAM_ON_TARGET = 1
H1_TEAM_DANGEROUS = 12

# ---------------- CRITÉRIOS 2.ª PARTE ----------------

H2_MIN_CORNERS = 5
H2_MIN_TEAM_CORNERS = 3
H2_MIN_SHOTS = 10
H2_MIN_ON_TARGET = 3
H2_MIN_DANGEROUS = 30

H2_TEAM_SHOTS = 4
H2_TEAM_ON_TARGET = 2
H2_TEAM_DANGEROUS = 18

# Pressão recente entre duas consultas
MIN_DELTA_DANGEROUS = 5
MIN_DELTA_SHOTS = 2
MIN_DELTA_CORNERS = 1

# ---------------- LOG ----------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("ALL_GREEN_CANTOS")


# ============================================================
# FUNÇÕES GERAIS
# ============================================================

def agora_pt():
    return datetime.now(TIMEZONE)


def numero(valor):
    if valor is None:
        return None

    if isinstance(valor, bool):
        return None

    if isinstance(valor, (int, float)):
        return int(valor)

    if isinstance(valor, str):
        valor = valor.strip().replace(",", ".")

        if not valor or valor in ("-", "N/A", "null"):
            return None

        match = re.search(r"-?\d+(?:\.\d+)?", valor)

        if match:
            return int(float(match.group()))

    return None


def normalizar(texto):
    return re.sub(
        r"[^a-z0-9]",
        "",
        str(texto).lower()
    )


def requisicao(url, params=None, headers=None, metodo="GET",
               payload=None):

    for tentativa in range(MAX_RETRIES):

        try:
            if metodo == "PUT":
                resposta = requests.put(
                    url,
                    params=params,
                    headers=headers,
                    json=payload,
                    timeout=REQUEST_TIMEOUT
                )
            else:
                resposta = requests.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=REQUEST_TIMEOUT
                )

            if resposta.status_code in (429, 500, 502, 503, 504):
                espera = min(5 * (tentativa + 1), 30)
                log.warning(
                    "HTTP %s. Nova tentativa em %ss",
                    resposta.status_code,
                    espera
                )
                time.sleep(espera)
                continue

            resposta.raise_for_status()

            if not resposta.text:
                return {}

            return resposta.json()

        except requests.RequestException as erro:
            log.warning(
                "Erro de ligação (%s/%s): %s",
                tentativa + 1,
                MAX_RETRIES,
                erro
            )

            if tentativa + 1 < MAX_RETRIES:
                time.sleep(3 * (tentativa + 1))

        except ValueError as erro:
            log.error("Resposta JSON inválida: %s", erro)
            return {}

    return {}


def api_get(endpoint, params=None):

    if not API_KEY:
        raise RuntimeError("GOAL_API_KEY não configurada.")

    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Accept": "application/json"
    }

    return requisicao(
        API_BASE + endpoint,
        params=params,
        headers=headers
    )


# ============================================================
# ESTADO PERSISTENTE
# ============================================================

def estado_vazio():
    return {
        "sent": {},
        "snapshots": {},
        "updated_at": ""
    }


def carregar_estado():

    estado = estado_vazio()

    # Primeiro tenta recuperar o estado do GitHub.
    if GITHUB_TOKEN and GITHUB_REPOSITORY:

        url = (
            "https://api.github.com/repos/"
            f"{GITHUB_REPOSITORY}/contents/"
            f"{STATE_FILE}"
        )

        headers = {
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json"
        }

        resposta = requisicao(
            url,
            params={"ref": GITHUB_BRANCH},
            headers=headers
        )

        if resposta.get("content"):

            try:
                conteudo = base64.b64decode(
                    resposta["content"]
                ).decode("utf-8")

                dados = json.loads(conteudo)

                if isinstance(dados, dict):
                    estado.update(dados)

                log.info("Estado recuperado do GitHub.")

                return estado

            except Exception as erro:
                log.warning(
                    "Não foi possível ler o estado remoto: %s",
                    erro
                )

    # Recuperação local, caso exista.
    if os.path.exists(STATE_FILE):

        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                dados = json.load(f)

            if isinstance(dados, dict):
                estado.update(dados)

            log.info("Estado local recuperado.")

        except Exception as erro:
            log.warning("Erro ao ler estado local: %s", erro)

    return estado


def guardar_estado(estado):

    estado["updated_at"] = agora_pt().isoformat()

    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(
                estado,
                f,
                ensure_ascii=False,
                indent=2
            )

    except Exception as erro:
        log.error("Erro ao guardar estado local: %s", erro)

    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        log.warning("GitHub sem configuração: estado apenas local.")
        return False

    url = (
        "https://api.github.com/repos/"
        f"{GITHUB_REPOSITORY}/contents/"
        f"{STATE_FILE}"
    )

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json"
    }

    # Obter SHA da versão atual.
    atual = requisicao(
        url,
        params={"ref": GITHUB_BRANCH},
        headers=headers
    )

    sha = atual.get("sha")

    conteudo = base64.b64encode(
        json.dumps(
            estado,
            ensure_ascii=False,
            indent=2
        ).encode("utf-8")
    ).decode("ascii")

    dados = {
        "message": "Atualizar estado ALL GREEN CANTOS",
        "content": conteudo,
        "branch": GITHUB_BRANCH
    }

    if sha:
        dados["sha"] = sha

    resultado = requisicao(
        url,
        headers=headers,
        metodo="PUT",
        payload=dados
    )

    if resultado.get("content"):
        log.info("Estado guardado no GitHub.")
        return True

    log.error("Não foi possível guardar o estado no GitHub.")
    return False


# ============================================================
# TELEGRAM
# ============================================================

def enviar_telegram(mensagem):

    print("\n" + mensagem + "\n")

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT:
        log.warning("Telegram não configurado.")
        return False

    url = (
        f"https://api.telegram.org/bot"
        f"{TELEGRAM_TOKEN}/sendMessage"
    )

    resposta = requisicao(
        url,
        params={
            "chat_id": TELEGRAM_CHAT,
            "text": mensagem
        }
    )

    if resposta.get("ok"):
        log.info("Alerta enviado para ALL GREEN NANDO.")
        return True

    log.error("Falha no envio Telegram: %s", resposta)
    return False


# ============================================================
# LEITURA DAS ESTATÍSTICAS
# ============================================================

ALIASES = {
    "corners": {
        "cornerkicks", "corners", "corner"
    },
    "shots": {
        "totalshots", "shots", "totalshot"
    },
    "target": {
        "shotsongoal", "shotontarget",
        "shotsontarget", "ontarget"
    },
    "dangerous": {
        "dangerousattacks", "dangerousattack"
    }
}


def obter_dados(data):

    if isinstance(data, dict):
        return data.get("data", data)

    return data


def procurar_valor(obj, aliases):

    if isinstance(obj, dict):

        # Campos diretos.
        for chave, valor in obj.items():

            if normalizar(chave) in aliases:

                if isinstance(valor, (int, float, str)):
                    n = numero(valor)

                    if n is not None:
                        return n

                if isinstance(valor, dict):
                    for k in ("value", "total", "count"):
                        if k in valor:
                            n = numero(valor[k])
                            if n is not None:
                                return n

        # Formato: {"type": "Corner Kicks", "value": 4}
        etiqueta = None

        for chave in ("type", "name", "stat", "label", "key"):
            if chave in obj:
                etiqueta = normalizar(obj[chave])
                break

        if etiqueta in aliases:

            for chave in (
                "value", "total", "count",
                "home", "away", "homeValue", "awayValue"
            ):

                if chave in obj:
                    valor = obj[chave]

                    if isinstance(valor, (int, float, str)):
                        n = numero(valor)
                        if n is not None:
                            return n

        for valor in obj.values():

            resultado = procurar_valor(valor, aliases)

            if resultado is not None:
                return resultado

    elif isinstance(obj, list):

        for item in obj:

            resultado = procurar_valor(item, aliases)

            if resultado is not None:
                return resultado

    return None


def procurar_equipa(data, aliases, lado):

    if not isinstance(data, dict):
        return None

    nomes = (
        ("home", "homeTeam", "homeStats",
         "homeStatistics", "homeTeamStatistics")
        if lado == "home"
        else
        ("away", "awayTeam", "awayStats",
         "awayStatistics", "awayTeamStatistics")
    )

    for chave, valor in data.items():

        if normalizar(chave) in {
            normalizar(x) for x in nomes
        }:

            resultado = procurar_valor(valor, aliases)

            if resultado is not None:
                return resultado

    return None


def extrair_estatistica(data, tipo, lado):

    aliases = ALIASES[tipo]

    resultado = procurar_equipa(data, aliases, lado)

    if resultado is not None:
        return resultado

    # Suporte a formatos de estatísticas com linhas:
    # {"type": "Corners", "home": 3, "away": 2}
    def procurar_linhas(obj):

        if isinstance(obj, dict):

            etiqueta = None

            for chave in ("type", "name", "stat", "label", "key"):
                if chave in obj:
                    etiqueta = normalizar(obj[chave])
                    break

            if etiqueta in aliases:

                chaves = (
                    ("home", "homeValue", "homeTeam", "homeTotal")
                    if lado == "home"
                    else
                    ("away", "awayValue", "awayTeam", "awayTotal")
                )

                for chave in chaves:

                    if chave in obj:
                        n = numero(obj[chave])

                        if n is not None:
                            return n

                        if isinstance(obj[chave], dict):
                            n = procurar_valor(
                                obj[chave],
                                {"value", "total", "count"}
                            )

                            if n is not None:
                                return n

            for valor in obj.values():
                n = procurar_linhas(valor)
                if n is not None:
                    return n

        elif isinstance(obj, list):

            for item in obj:
                n = procurar_linhas(item)
                if n is not None:
                    return n

        return None

    return procurar_linhas(data)


def ler_estatisticas(data):

    data = obter_dados(data)

    resultado = {}

    for lado in ("home", "away"):

        resultado[lado] = {
            "corners": extrair_estatistica(
                data, "corners", lado
            ),
            "shots": extrair_estatistica(
                data, "shots", lado
            ),
            "target": extrair_estatistica(
                data, "target", lado
            ),
            "dangerous": extrair_estatistica(
                data, "dangerous", lado
            )
        }

    # Só aceitar dados completos.
    for lado in ("home", "away"):

        if any(
            resultado[lado][campo] is None
            for campo in (
                "corners", "shots", "target", "dangerous"
            )
        ):
            return None

    return resultado


# ============================================================
# JOGOS LIVE E RELÓGIO
# ============================================================

def lista_jogos(data):

    data = obter_dados(data)

    if isinstance(data, list):
        return data

    if isinstance(data, dict):

        for chave in ("fixtures", "matches", "items", "results"):
            if isinstance(data.get(chave), list):
                return data[chave]

    return []


def nome_equipa(jogo, lado):

    equipa = jogo.get(
        "homeTeam" if lado == "home" else "awayTeam"
    )

    if isinstance(equipa, dict):
        return (
            equipa.get("name")
            or equipa.get("shortName")
            or "Desconhecido"
        )

    chave = "homeTeamName" if lado == "home" else "awayTeamName"

    return jogo.get(chave) or str(equipa or "Desconhecido")


def obter_id(jogo):

    return (
        jogo.get("id")
        or jogo.get("fixtureId")
        or jogo.get("matchId")
    )


def obter_liga(jogo):

    liga = jogo.get("league")

    if isinstance(liga, dict):
        return liga.get("name") or "Competição desconhecida"

    return (
        jogo.get("leagueName")
        or jogo.get("competitionName")
        or "Competição desconhecida"
    )


def obter_minuto_periodo(jogo):

    clock = jogo.get("clock") or {}

    if not isinstance(clock, dict):
        clock = {}

    periodo = (
        jogo.get("matchPeriod")
        or clock.get("period")
        or ""
    )

    periodo = normalizar(periodo)

    minuto = (
        numero(jogo.get("matchElapsed"))
        if jogo.get("matchElapsed") is not None
        else numero(clock.get("elapsed"))
    )

    if minuto is None:
        minuto = numero(jogo.get("matchMinute"))

    if minuto is None:
        minuto = numero(clock.get("minute"))

    status = normalizar(
        jogo.get("matchStatus")
        or jogo.get("status")
        or ""
    )

    if not periodo:

        if status in ("1h", "firsthalf", "live1h"):
            periodo = "firsthalf"

        elif status in ("2h", "secondhalf", "live2h"):
            periodo = "secondhalf"

    if periodo in ("firsthalf", "1h"):
        fase = "1H"

    elif periodo in ("secondhalf", "2h"):
        fase = "2H"

    else:
        return None, None

    if minuto is None:
        return None, None

    return fase, minuto


# ============================================================
# PRESSÃO RECENTE
# ============================================================

def calcular_totais(stats):

    home = stats["home"]
    away = stats["away"]

    return {
        "corners": home["corners"] + away["corners"],
        "shots": home["shots"] + away["shots"],
        "target": home["target"] + away["target"],
        "dangerous": home["dangerous"] + away["dangerous"]
    }


def pressao_individual(stats, fase):

    if fase == "1H":

        min_corners = H1_MIN_TEAM_CORNERS
        min_shots = H1_TEAM_SHOTS
        min_target = H1_TEAM_ON_TARGET
        min_dangerous = H1_TEAM_DANGEROUS

    else:

        min_corners = H2_MIN_TEAM_CORNERS
        min_shots = H2_TEAM_SHOTS
        min_target = H2_TEAM_ON_TARGET
        min_dangerous = H2_TEAM_DANGEROUS

    for lado in ("home", "away"):

        equipa = stats[lado]

        if (
            equipa["corners"] >= min_corners
            and equipa["shots"] >= min_shots
            and equipa["target"] >= min_target
            and equipa["dangerous"] >= min_dangerous
        ):
            return True

    return False


def pressao_recente(stats, anterior):

    if not anterior:
        return None

    atual = calcular_totais(stats)

    try:
        diferencas = {
            campo: max(0, atual[campo] - anterior[campo])
            for campo in atual
        }
    except (TypeError, KeyError):
        return None

    return (
        diferencas["dangerous"] >= MIN_DELTA_DANGEROUS
        or diferencas["shots"] >= MIN_DELTA_SHOTS
        or diferencas["corners"] >= MIN_DELTA_CORNERS
    )


# ============================================================
# MOTOR DE SINAIS
# ============================================================

def analisar_sinal(stats, fase, snapshot_anterior):

    totais = calcular_totais(stats)

    if fase == "1H":

        minimo_cantos = H1_MIN_CORNERS
        minimo_equipa = H1_MIN_TEAM_CORNERS
        minimo_remates = H1_MIN_SHOTS
        minimo_enquadrados = H1_MIN_ON_TARGET
        minimo_perigosos = H1_MIN_DANGEROUS

    else:

        minimo_cantos = H2_MIN_CORNERS
        minimo_equipa = H2_MIN_TEAM_CORNERS
        minimo_remates = H2_MIN_SHOTS
        minimo_enquadrados = H2_MIN_ON_TARGET
        minimo_perigosos = H2_MIN_DANGEROUS

    if totais["corners"] < minimo_cantos:
        return False

    if max(
        stats["home"]["corners"],
        stats["away"]["corners"]
    ) < minimo_equipa:
        return False

    if totais["shots"] < minimo_remates:
        return False

    if totais["target"] < minimo_enquadrados:
        return False

    if totais["dangerous"] < minimo_perigosos:
        return False

    if not pressao_individual(stats, fase):
        return False

    # Quando já existe uma observação anterior, exigir
    # confirmação de pressão entre consultas.
    recente = pressao_recente(stats, snapshot_anterior)

    if recente is False:
        return False

    # Na primeira observação, a pressão individual e os
    # restantes critérios funcionam como confirmação inicial.

    return True


# ============================================================
# FORMATAÇÃO DO ALERTA
# ============================================================

def criar_alerta(jogo, stats, fase, minuto):

    home = nome_equipa(jogo, "home")
    away = nome_equipa(jogo, "away")

    liga = obter_liga(jogo)

    h = stats["home"]
    a = stats["away"]

    totais = calcular_totais(stats)

    if fase == "1H":
        periodo = "1.ª PARTE"
        mercado = "MAIS 0.5 CANTOS ATÉ AO INTERVALO"
    else:
        periodo = "2.ª PARTE"
        mercado = "MAIS 0.5 CANTOS ATÉ AO FINAL"

    return (
        "🟢 ALL GREEN CANTOS V1\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🏆 {liga}\n"
        f"⚽ {home} vs {away}\n"
        f"⏱️ Minuto: {minuto}'\n"
        f"📍 {periodo}\n\n"
        "📊 ESTATÍSTICAS LIVE\n\n"
        f"🚩 Cantos: {totais['corners']}\n"
        f"   {home}: {h['corners']} | "
        f"{away}: {a['corners']}\n\n"
        f"🎯 Remates: {totais['shots']}\n"
        f"   {home}: {h['shots']} | "
        f"{away}: {a['shots']}\n\n"
        f"🥅 Remates enquadrados: {totais['target']}\n"
        f"   {home}: {h['target']} | "
        f"{away}: {a['target']}\n\n"
        f"🔥 Ataques perigosos: {totais['dangerous']}\n"
        f"   {home}: {h['dangerous']} | "
        f"{away}: {a['dangerous']}\n\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"✅ ENTRADA: {mercado}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "ALL GREEN | BOT EXCLUSIVO DE CANTOS"
    )


# ============================================================
# PROCESSAMENTO DOS JOGOS
# ============================================================

def executar_bot():

    inicio = agora_pt()

    print("\n")
    print("=" * 58)
    print("              ALL GREEN CANTOS V1")
    print("=" * 58)

    print("Data Portugal:", inicio.strftime("%d/%m/%Y %H:%M:%S"))
    print("Competições: TODAS AS DISPONÍVEIS")
    print("Mercado: EXCLUSIVAMENTE CANTOS")
    print("1.ª parte: 10-40 minutos")
    print("2.ª parte: 55-85 minutos")
    print("Telegram: ALL GREEN NANDO")
    print("=" * 58)

    if not API_KEY:
        log.error("GOAL_API_KEY não configurada.")
        return

    estado = carregar_estado()

    sent = estado.setdefault("sent", {})
    snapshots = estado.setdefault("snapshots", {})

    try:
        resposta = api_get("/fixtures/live")

    except Exception as erro:
        log.error("Erro ao consultar jogos LIVE: %s", erro)
        return

    jogos = lista_jogos(resposta)

    if not jogos:
        log.info("Não existem jogos LIVE disponíveis.")
        guardar_estado(estado)
        return

    log.info("Jogos LIVE encontrados: %s", len(jogos))

    processados = 0
    alertas = 0
    ignorados = 0

    for jogo in jogos[:MAX_LIVE_FIXTURES]:

        fixture_id = obter_id(jogo)

        if not fixture_id:
            ignorados += 1
            continue

        fase, minuto = obter_minuto_periodo(jogo)

        if fase is None or minuto is None:
            ignorados += 1
            continue

        if fase == "1H":

            if not (FIRST_HALF_MIN <= minuto <= FIRST_HALF_MAX):
                continue

            inicio_fase = "1H"

        else:

            if not (SECOND_HALF_MIN <= minuto <= SECOND_HALF_MAX):
                continue

            inicio_fase = "2H"

        # Chave separada por período:
        # permite 1 alerta na primeira parte e outro na segunda.
        chave = f"{fixture_id}:{inicio_fase}"

        if sent.get(chave):
            continue

        if processados >= MAX_STATS_REQUESTS:
            log.warning("Limite de consultas estatísticas atingido.")
            break

        try:
            resposta_stats = api_get(
                f"/fixtures/{fixture_id}/statistics",
                params={
                    "half": (
                        "1half" if fase == "1H" else "2half"
                    )
                }
            )

            processados += 1

            stats = ler_estatisticas(resposta_stats)

            if stats is None:
                log.info(
                    "Estatísticas incompletas: %s",
                    fixture_id
                )
                ignorados += 1
                continue

            snapshot_atual = calcular_totais(stats)

            snapshot_anterior = snapshots.get(chave)

            # Atualizar sempre a observação para comparar
            # com a próxima execução.
            snapshots[chave] = snapshot_atual

            if analisar_sinal(
                stats,
                fase,
                snapshot_anterior
            ):

                mensagem = criar_alerta(
                    jogo,
                    stats,
                    fase,
                    minuto
                )

                if enviar_telegram(mensagem):

                    sent[chave] = {
                        "fixture_id": str(fixture_id),
                        "phase": fase,
                        "minute": minuto,
                        "sent_at": agora_pt().isoformat()
                    }

                    alertas += 1

                    # Guardar imediatamente após cada alerta.
                    guardar_estado(estado)

                    log.info(
                        "ALERTA ENVIADO: %s | %s",
                        fixture_id,
                        fase
                    )

            else:
                log.info(
                    "Sem sinal: %s | %s | minuto %s",
                    fixture_id,
                    fase,
                    minuto
                )

        except Exception as erro:
            log.exception(
                "Erro no jogo %s: %s",
                fixture_id,
                erro
            )

    guardar_estado(estado)

    print("\n")
    print("=" * 58)
    print("RESUMO ALL GREEN CANTOS V1")
    print("=" * 58)
    print("Jogos LIVE:", len(jogos))
    print("Consultas estatísticas:", processados)
    print("Alertas enviados:", alertas)
    print("Jogos ignorados:", ignorados)
    print("Fim:", agora_pt().strftime("%H:%M:%S"))
    print("=" * 58)


# ============================================================
# EXECUÇÃO
# ============================================================

if __name__ == "__main__":

    try:
        executar_bot()

    except KeyboardInterrupt:
        print("Execução interrompida.")

    except Exception as erro:
        log.exception("Erro geral do bot: %s", erro)
        raise
