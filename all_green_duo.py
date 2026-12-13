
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
# ALL GREEN CANTOS V2
# BOT EXCLUSIVO DE CANTOS LIVE
#
# FONTE: GOAL API
# TELEGRAM: ALL GREEN NANDO
# ESTADO: GITHUB
#
# 1.ª PARTE: 10' A 40'
# 2.ª PARTE: 55' A 85'
#
# UM ALERTA INDEPENDENTE POR CADA PARTE
# TODAS AS LIGAS DISPONÍVEIS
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
    or os.getenv("TELEGRAM_CHAT_ID_CHAT")
    or ""
).strip()

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()

GITHUB_BRANCH = (
    os.getenv("GITHUB_BRANCH")
    or os.getenv("GITHUB_REF_NAME")
    or "main"
).strip()

STATE_FILE = "all_green_cantos_state.json"

TZ = ZoneInfo("Europe/Lisbon")

MAX_LIVE_FIXTURES = 100
MAX_STATS_REQUESTS = 55
REQUEST_TIMEOUT = 25
MAX_RETRIES = 3

# ---------------- JANELAS ----------------

H1_MINUTE_START = 10
H1_MINUTE_END = 40

H2_MINUTE_START = 55
H2_MINUTE_END = 85

# ---------------- CRITÉRIOS 1.ª PARTE ----------------

H1_CORNERS = 3
H1_TEAM_CORNERS = 2
H1_SHOTS = 7
H1_TARGET = 2

H1_TEAM_SHOTS = 3
H1_TEAM_TARGET = 1

# ---------------- CRITÉRIOS 2.ª PARTE ----------------

H2_CORNERS = 5
H2_TEAM_CORNERS = 3
H2_SHOTS = 10
H2_TARGET = 3

H2_TEAM_SHOTS = 4
H2_TEAM_TARGET = 2

# ---------------- PRESSÃO RECENTE ----------------

DELTA_SHOTS = 1
DELTA_CORNERS = 1
DELTA_DANGEROUS = 4

# Se ataques perigosos estiverem disponíveis,
# podem reforçar a avaliação da pressão.
USE_DANGEROUS_AS_BONUS = True

# ---------------- HISTÓRICO ----------------

STATE_RETENTION_DAYS = 5

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("ALL_GREEN_CANTOS")


# ============================================================
# TEMPO
# ============================================================

def agora():
    return datetime.now(TZ)


def agora_iso():
    return agora().isoformat()


def parse_data(valor):
    try:
        return datetime.fromisoformat(
            str(valor).replace("Z", "+00:00")
        )
    except Exception:
        return None


# ============================================================
# HTTP
# ============================================================

def request_json(url, headers=None, params=None,
                 method="GET", payload=None,
                 retry=True):

    tentativas = MAX_RETRIES if retry else 1

    for tentativa in range(tentativas):

        try:

            resposta = requests.request(
                method=method,
                url=url,
                headers=headers,
                params=params,
                json=payload,
                timeout=REQUEST_TIMEOUT
            )

            # Um 404 do ficheiro de estado GitHub significa
            # simplesmente que o ficheiro ainda não existe.
            if resposta.status_code == 404:
                return {
                    "__http_status": 404,
                    "__error": resposta.text[:300]
                }

            if resposta.status_code == 429:
                espera = min(20 * (tentativa + 1), 60)
                log.warning(
                    "Limite API atingido. Espera %ss",
                    espera
                )
                time.sleep(espera)
                continue

            if resposta.status_code in (500, 502, 503, 504):
                espera = 5 * (tentativa + 1)
                log.warning(
                    "Erro servidor HTTP %s. Espera %ss",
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
                "Erro HTTP (%s/%s): %s",
                tentativa + 1,
                tentativas,
                erro
            )

            if tentativa + 1 < tentativas:
                time.sleep(3 * (tentativa + 1))

        except ValueError:
            log.error("Resposta JSON inválida.")
            return {}

    return {}


def api_get(endpoint):

    if not API_KEY:
        raise RuntimeError("GOAL_API_KEY não configurada.")

    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Accept": "application/json"
    }

    resultado = request_json(
        API_BASE + endpoint,
        headers=headers
    )

    if resultado.get("__http_status"):
        log.error(
            "API HTTP %s em %s",
            resultado["__http_status"],
            endpoint
        )

    if resultado.get("success") is False:
        log.error("Erro API: %s", resultado.get("error"))

    return resultado


# ============================================================
# GITHUB - ESTADO PERSISTENTE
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
        "https://api.github.com/repos/"
        f"{GITHUB_REPOSITORY}/contents/"
        f"{STATE_FILE}"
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
            retry=False
        )

        if resultado.get("__http_status") == 404:

            log.info(
                "Estado ainda não existe no GitHub. "
                "Será criado automaticamente."
            )

        elif resultado.get("content"):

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
                log.warning("Erro ao ler estado GitHub: %s", erro)

    # Recuperação local
    if os.path.isfile(STATE_FILE):

        try:

            with open(STATE_FILE, "r", encoding="utf-8") as f:
                dados = json.load(f)

            if isinstance(dados, dict):
                estado.update(dados)

            log.info("Estado local recuperado.")

        except Exception as erro:
            log.warning("Erro estado local: %s", erro)

    return estado


def limpar_estado(estado):

    limite = agora() - timedelta(days=STATE_RETENTION_DAYS)

    for secao in ("sent", "snapshots"):

        dados = estado.setdefault(secao, {})

        for chave in list(dados.keys()):

            registo = dados[chave]

            if not isinstance(registo, dict):
                continue

            data = parse_data(
                registo.get("updated_at")
                or registo.get("sent_at")
            )

            if data and data < limite:
                del dados[chave]

    # Limites de segurança de tamanho
    if len(estado["sent"]) > 2000:
        estado["sent"] = dict(
            list(estado["sent"].items())[-1500:]
        )

    if len(estado["snapshots"]) > 1000:
        estado["snapshots"] = dict(
            list(estado["snapshots"].items())[-700:]
        )


def guardar_estado(estado):

    estado["updated_at"] = agora_iso()

    limpar_estado(estado)

    try:

        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(
                estado,
                f,
                ensure_ascii=False,
                indent=2
            )

    except Exception as erro:
        log.error("Erro a guardar estado local: %s", erro)

    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:

        log.warning(
            "GitHub não configurado. "
            "Estado guardado apenas localmente."
        )
        return False

    # Obter SHA se o ficheiro já existir
    atual = request_json(
        github_url(),
        headers=github_headers(),
        params={"ref": GITHUB_BRANCH},
        retry=False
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
        "message": "Atualizar ALL GREEN CANTOS V2",
        "content": conteudo,
        "branch": GITHUB_BRANCH
    }

    if sha:
        dados["sha"] = sha

    resultado = request_json(
        github_url(),
        headers=github_headers(),
        method="PUT",
        payload=dados,
        retry=False
    )

    if resultado.get("content"):
        log.info("Estado guardado no GitHub.")
        return True

    log.error(
        "Erro ao guardar estado GitHub: %s",
        resultado
    )

    return False


# ============================================================
# TELEGRAM
# ============================================================

def enviar_telegram(texto):

    print("\n" + texto + "\n")

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT:

        log.error("Telegram não configurado.")
        return False

    url = (
        "https://api.telegram.org/bot"
        f"{TELEGRAM_TOKEN}/sendMessage"
    )

    resultado = request_json(
        url,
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

    log.error("Falha Telegram: %s", resultado)

    return False


# ============================================================
# NORMALIZAÇÃO DE ESTATÍSTICAS
# ============================================================

def normalizar(valor):

    return re.sub(
        r"[^a-z0-9]",
        "",
        str(valor).lower()
    )


def numero(valor):

    if valor is None or isinstance(valor, bool):
        return None

    if isinstance(valor, (int, float)):
        return int(float(valor))

    if isinstance(valor, str):

        valor = valor.strip().replace(",", ".")

        if not valor or valor in ("-", "N/A", "null"):
            return None

        match = re.search(r"-?\d+(?:\.\d+)?", valor)

        if match:
            return int(float(match.group()))

    return None


STAT_MAP = {
    "corners": {
        "6",
        "corner",
        "corners",
        "cornerkicks",
        "totalcorners",
        "cornerkick"
    },

    "shots": {
        "3",
        "shots",
        "totalshots",
        "totalshot"
    },

    "target": {
        "4",
        "shotsongoal",
        "shotson",
        "shotsontarget",
        "shotontarget",
        "ontarget",
        "shotsongoal"
    },

    "dangerous": {
        "102",
        "dangerousattacks",
        "dangerousattack"
    }
}


def tipo_estatistica(obj):

    if not isinstance(obj, dict):
        return None

    for chave in (
        "statType",
        "stat_type",
        "type",
        "name",
        "label",
        "statName",
        "key"
    ):

        if chave in obj:

            valor = normalizar(obj[chave])

            for categoria, aliases in STAT_MAP.items():

                if valor in aliases:
                    return categoria

    return None


def valores_lados(obj):

    if not isinstance(obj, dict):
        return None, None

    home_keys = (
        "homeValue",
        "home_value",
        "home",
        "homeTeamValue",
        "homeTotal",
        "home_value_total"
    )

    away_keys = (
        "awayValue",
        "away_value",
        "away",
        "awayTeamValue",
        "awayTotal",
        "away_value_total"
    )

    home = None
    away = None

    for chave in home_keys:

        if chave in obj:
            home = numero(obj[chave])

            if home is not None:
                break

            if isinstance(obj[chave], dict):
                home = numero(
                    obj[chave].get("value")
                    or obj[chave].get("total")
                )

                if home is not None:
                    break

    for chave in away_keys:

        if chave in obj:
            away = numero(obj[chave])

            if away is not None:
                break

            if isinstance(obj[chave], dict):
                away = numero(
                    obj[chave].get("value")
                    or obj[chave].get("total")
                )

                if away is not None:
                    break

    return home, away


def extrair_stats_linha(obj, encontrados):

    if isinstance(obj, list):

        for item in obj:
            extrair_stats_linha(item, encontrados)

        return

    if not isinstance(obj, dict):
        return

    categoria = tipo_estatistica(obj)

    if categoria:

        home, away = valores_lados(obj)

        if home is not None and away is not None:

            encontrados[categoria] = {
                "home": home,
                "away": away
            }

    # Estruturas com estatísticas individuais por equipa
    for lado, aliases in (
        ("home", {"home", "hometeam", "homestats", "homestatistics"}),
        ("away", {"away", "awayteam", "awaystats", "awaystatistics"})
    ):

        for chave, valor in obj.items():

            if normalizar(chave) in aliases:

                if isinstance(valor, dict):
                    extrair_stats_equipa(
                        valor,
                        lado,
                        encontrados
                    )

    for chave, valor in obj.items():

        if isinstance(valor, (dict, list)):
            extrair_stats_linha(valor, encontrados)


def extrair_stats_equipa(obj, lado, encontrados):

    if isinstance(obj, list):

        for item in obj:
            extrair_stats_equipa(item, lado, encontrados)

        return

    if not isinstance(obj, dict):
        return

    categoria = tipo_estatistica(obj)

    if categoria:

        valor = None

        for chave in ("value", "total", "count", "statValue"):

            if chave in obj:
                valor = numero(obj[chave])

                if valor is not None:
                    break

        if valor is not None:

            encontrados.setdefault(
                categoria,
                {"home": None, "away": None}
            )

            encontrados[categoria][lado] = valor

    for valor in obj.values():

        if isinstance(valor, (dict, list)):
            extrair_stats_equipa(
                valor,
                lado,
                encontrados
            )


def ler_estatisticas(resposta):

    if not isinstance(resposta, dict):
        return None

    if resposta.get("success") is False:
        return None

    data = resposta.get("data", resposta)

    encontrados = {}

    extrair_stats_linha(data, encontrados)

    # Aceitar respostas que devolvam diretamente os campos
    # homeStats / awayStats, homeTeam / awayTeam, etc.
    obrigatorias = ("corners", "shots", "target")

    for categoria in obrigatorias:

        registo = encontrados.get(categoria)

        if not registo:
            return None

        if (
            registo.get("home") is None
            or registo.get("away") is None
        ):
            return None

    resultado = {}

    for lado in ("home", "away"):

        resultado[lado] = {
            "corners": encontrados["corners"][lado],
            "shots": encontrados["shots"][lado],
            "target": encontrados["target"][lado],
            "dangerous": None
        }

        if encontrados.get("dangerous"):
            resultado[lado]["dangerous"] = (
                encontrados["dangerous"].get(lado)
            )

    return resultado


# ============================================================
# JOGOS LIVE
# ============================================================

def lista_jogos(resposta):

    if not isinstance(resposta, dict):
        return []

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


def equipa_nome(jogo, lado):

    if lado == "home":

        return (
            jogo.get("homeTeamName")
            or jogo.get("home_team_name")
            or "Casa"
        )

    return (
        jogo.get("awayTeamName")
        or jogo.get("away_team_name")
        or "Fora"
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

    periodo = normalizar(
        jogo.get("matchPeriod")
        or jogo.get("period")
        or ""
    )

    clock = jogo.get("clock") or {}

    if isinstance(clock, dict):

        if not periodo:
            periodo = normalizar(clock.get("period", ""))

    if periodo in (
        "firsthalf",
        "1h",
        "firstperiod"
    ):
        fase = "1H"

    elif periodo in (
        "secondhalf",
        "2h",
        "secondperiod"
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

    if minuto is None:
        return None, None

    return fase, minuto


# ============================================================
# CÁLCULO DE PRESSÃO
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


def equipa_em_pressao(stats, fase):

    if fase == "1H":

        min_corners = H1_TEAM_CORNERS
        min_shots = H1_TEAM_SHOTS
        min_target = H1_TEAM_TARGET

    else:

        min_corners = H2_TEAM_CORNERS
        min_shots = H2_TEAM_SHOTS
        min_target = H2_TEAM_TARGET

    for lado in ("home", "away"):

        equipa = stats[lado]

        if (
            equipa["corners"] >= min_corners
            and equipa["shots"] >= min_shots
            and equipa["target"] >= min_target
        ):
            return True

    return False


def pressao_recente(atual, anterior):

    if not anterior:
        return True

    novo = totais(atual)

    try:

        delta_cantos = (
            novo["corners"] - anterior["corners"]
        )

        delta_remates = (
            novo["shots"] - anterior["shots"]
        )

        delta_perigosos = (
            novo["dangerous"] - anterior["dangerous"]
        )

    except (KeyError, TypeError):
        return True

    if delta_cantos >= DELTA_CORNERS:
        return True

    if delta_remates >= DELTA_SHOTS:
        return True

    if (
        USE_DANGEROUS_AS_BONUS
        and delta_perigosos >= DELTA_DANGEROUS
    ):
        return True

    return False


# ============================================================
# MOTOR DE DECISÃO
# ============================================================

def analisar(stats, fase, anterior):

    t = totais(stats)

    if fase == "1H":

        minimo_cantos = H1_CORNERS
        minimo_remates = H1_SHOTS
        minimo_enquadrados = H1_TARGET

    else:

        minimo_cantos = H2_CORNERS
        minimo_remates = H2_SHOTS
        minimo_enquadrados = H2_TARGET

    # Cantos acumulados no jogo
    if t["corners"] < minimo_cantos:
        return False

    if t["shots"] < minimo_remates:
        return False

    if t["target"] < minimo_enquadrados:
        return False

    # Uma equipa tem de demonstrar pressão ofensiva
    if not equipa_em_pressao(stats, fase):
        return False

    # Confirmar atividade entre consultas
    if not pressao_recente(stats, anterior):
        return False

    return True


# ============================================================
# ALERTA
# ============================================================

def criar_alerta(jogo, stats, fase, minuto):

    casa = equipa_nome(jogo, "home")
    fora = equipa_nome(jogo, "away")

    liga = liga_nome(jogo)

    h = stats["home"]
    a = stats["away"]

    t = totais(stats)

    if fase == "1H":

        nome_periodo = "PRIMEIRA PARTE"
        mercado = "MAIS 0.5 CANTOS ATÉ AO INTERVALO"

    else:

        nome_periodo = "SEGUNDA PARTE"
        mercado = "MAIS 0.5 CANTOS ATÉ AO FINAL"

    perigosos = ""

    if (
        h["dangerous"] is not None
        and a["dangerous"] is not None
    ):

        perigosos = (
            f"\n🔥 Ataques perigosos: "
            f"{h['dangerous'] + a['dangerous']}"
            f"\n   {casa}: {h['dangerous']}"
            f" | {fora}: {a['dangerous']}\n"
        )

    return (
        "🟢 ALL GREEN CANTOS V2\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🏆 {liga}\n"
        f"⚽ {casa} vs {fora}\n"
        f"⏱️ Minuto: {minuto}'\n"
        f"📍 {nome_periodo}\n\n"
        "📊 ESTATÍSTICAS LIVE\n\n"
        f"🚩 Cantos: {t['corners']}\n"
        f"   {casa}: {h['corners']}"
        f" | {fora}: {a['corners']}\n\n"
        f"🎯 Remates: {t['shots']}\n"
        f"   {casa}: {h['shots']}"
        f" | {fora}: {a['shots']}\n\n"
        f"🥅 Remates enquadrados: {t['target']}\n"
        f"   {casa}: {h['target']}"
        f" | {fora}: {a['target']}\n"
        f"{perigosos}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"✅ ENTRADA: {mercado}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "ALL GREEN | EXCLUSIVO CANTOS"
    )


# ============================================================
# PROCESSAMENTO
# ============================================================

def executar():

    inicio = agora()

    print("\n")
    print("=" * 60)
    print("             ALL GREEN CANTOS V2")
    print("=" * 60)
    print("Data Portugal:", inicio.strftime("%d/%m/%Y %H:%M:%S"))
    print("Competições: TODAS AS DISPONÍVEIS")
    print("Mercado: CANTOS LIVE")
    print("1.ª parte: 10-40 minutos")
    print("2.ª parte: 55-85 minutos")
    print("Telegram: ALL GREEN NANDO")
    print("Estatísticas: CANTOS + REMATES + ENQUADRADOS")
    print("Pressão recente: ATIVA")
    print("=" * 60)

    if not API_KEY:
        raise RuntimeError("GOAL_API_KEY não configurada.")

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT:
        log.warning("Telegram não está configurado.")

    estado = carregar_estado()

    sent = estado.setdefault("sent", {})
    snapshots = estado.setdefault("snapshots", {})

    try:
        resposta = api_get("/fixtures/live")

    except Exception as erro:
        log.exception("Erro ao consultar jogos LIVE: %s", erro)
        return

    jogos = lista_jogos(resposta)

    if not jogos:

        log.info("Sem jogos LIVE.")
        guardar_estado(estado)
        return

    log.info("Jogos LIVE encontrados: %s", len(jogos))

    consultas = 0
    alertas = 0
    ignorados = 0
    janelas = 0

    for jogo in jogos[:MAX_LIVE_FIXTURES]:

        fid = fixture_id(jogo)

        if not fid:
            ignorados += 1
            continue

        fase, minuto = obter_periodo_minuto(jogo)

        if fase is None:
            continue

        if fase == "1H":

            if not (
                H1_MINUTE_START <= minuto <= H1_MINUTE_END
            ):
                continue

        elif fase == "2H":

            if not (
                H2_MINUTE_START <= minuto <= H2_MINUTE_END
            ):
                continue

        else:
            continue

        janelas += 1

        # Chave independente por parte.
        chave = f"{fid}:{fase}"

        if chave in sent:
            continue

        if consultas >= MAX_STATS_REQUESTS:

            log.warning(
                "Limite de consultas estatísticas atingido."
            )
            break

        try:

            resposta_stats = api_get(
                f"/fixtures/{fid}/statistics"
            )

            consultas += 1

            stats = ler_estatisticas(resposta_stats)

            if stats is None:

                log.warning(
                    "Estatísticas não reconhecidas: %s",
                    fid
                )

                ignorados += 1
                continue

            atual = totais(stats)

            anterior = snapshots.get(chave)

            # Atualizar snapshot mesmo quando não há sinal.
            snapshots[chave] = {
                **atual,
                "updated_at": agora_iso()
            }

            # O motor recebe apenas os valores estatísticos.
            if analisar(stats, fase, anterior):

                mensagem = criar_alerta(
                    jogo,
                    stats,
                    fase,
                    minuto
                )

                enviado = enviar_telegram(mensagem)

                if enviado:

                    sent[chave] = {
                        "fixture_id": str(fid),
                        "phase": fase,
                        "minute": minuto,
                        "sent_at": agora_iso()
                    }

                    alertas += 1

                    # Persistir imediatamente após o alerta.
                    guardar_estado(estado)

                    log.info(
                        "SINAL ENVIADO: %s | %s",
                        fid,
                        fase
                    )

            else:

                log.info(
                    "Sem sinal: %s | %s | %s'",
                    fid,
                    fase,
                    minuto
                )

        except Exception as erro:

            log.exception(
                "Erro no jogo %s: %s",
                fid,
                erro
            )

    guardar_estado(estado)

    print("\n")
    print("=" * 60)
    print("RESUMO ALL GREEN CANTOS V2")
    print("=" * 60)
    print("Jogos LIVE:", len(jogos))
    print("Jogos nas janelas:", janelas)
    print("Consultas estatísticas:", consultas)
    print("Alertas enviados:", alertas)
    print("Jogos ignorados:", ignorados)
    print("Fim:", agora().strftime("%H:%M:%S"))
    print("=" * 60)


# ============================================================
# EXECUÇÃO
# ============================================================

if __name__ == "__main__":

    try:
        executar()

    except KeyboardInterrupt:
        log.warning("Execução interrompida.")

    except Exception:
        log.exception("Erro geral do ALL GREEN CANTOS V2")
        raise
