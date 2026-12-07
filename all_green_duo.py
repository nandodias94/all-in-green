
import os
import json
import requests

from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from urllib.parse import quote

# ============================================================
# ALL GREEN PRE-LIVE - DIAGNOSTICO DA GOAL API
#
# OBJETIVO:
# Descobrir a estrutura real dos resultados historicos.
#
# PEDIDOS MAXIMOS:
# 1 pedido para jogos do dia
# 1 pedido para historico de uma equipa
#
# NAO ENVIA SINAIS
# NAO FAZ APOSTAS
# NAO UTILIZA /predictions
# ============================================================

BASE_URL = "https://api.goal-api.com/v1"
TIMEZONE = ZoneInfo("Europe/Lisbon")
REQUEST_TIMEOUT = 30

API_KEY = (
    os.getenv("FOOTBALL_API_KEY", "").strip()
    or os.getenv("GOAL_API_KEY", "").strip()
)

SESSION = requests.Session()


# ============================================================
# LOG
# ============================================================

def log(message):
    print(message, flush=True)


# ============================================================
# GOAL API
# ============================================================

def api_get(endpoint, params=None):

    url = BASE_URL + endpoint

    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Accept": "application/json",
    }

    response = SESSION.get(
        url,
        headers=headers,
        params=params or {},
        timeout=REQUEST_TIMEOUT,
    )

    log(f"Pedido API: {endpoint}")
    log(f"Estado HTTP: {response.status_code}")

    if response.status_code >= 400:
        log("Resposta de erro:")
        log(response.text[:3000])
        response.raise_for_status()

    payload = response.json()

    if isinstance(payload, dict):
        if payload.get("success") is False:
            raise RuntimeError(
                "GOAL API devolveu success=false: "
                + str(payload)
            )

    return payload


# ============================================================
# EXTRAIR LISTAS
# ============================================================

def extract_list(payload):

    if isinstance(payload, list):
        return payload

    if not isinstance(payload, dict):
        return []

    data = payload.get("data")

    if isinstance(data, list):
        return data

    if isinstance(data, dict):

        for key in (
            "fixtures",
            "results",
            "matches",
            "items",
            "data",
        ):

            value = data.get(key)

            if isinstance(value, list):
                return value

    for key in (
        "fixtures",
        "results",
        "matches",
        "items",
    ):

        value = payload.get(key)

        if isinstance(value, list):
            return value

    return []


# ============================================================
# EQUIPAS
# ============================================================

def get_team(fixture, side):

    keys = (
        ("homeTeam", "home_team", "home")
        if side == "home"
        else ("awayTeam", "away_team", "away")
    )

    for key in keys:

        value = fixture.get(key)

        if isinstance(value, dict):
            return value

    return {}


def get_team_id(fixture, side):

    team = get_team(fixture, side)

    for key in (
        "id",
        "teamId",
        "team_id",
    ):

        value = team.get(key)

        if value is not None:
            return str(value)

    alternatives = (
        ("homeTeamId", "home_team_id", "hometeam_id")
        if side == "home"
        else ("awayTeamId", "away_team_id", "awayteam_id")
    )

    for key in alternatives:

        value = fixture.get(key)

        if value is not None:
            return str(value)

    return None


def get_team_name(fixture, side):

    team = get_team(fixture, side)

    if team.get("name"):
        return str(team["name"])

    alternatives = (
        ("homeTeamName", "home_team_name")
        if side == "home"
        else ("awayTeamName", "away_team_name")
    )

    for key in alternatives:

        if fixture.get(key):
            return str(fixture[key])

    return "Desconhecido"


# ============================================================
# JOGOS AINDA NAO INICIADOS
# ============================================================

def is_not_started(fixture):

    status = str(
        fixture.get("matchStatus")
        or fixture.get("status")
        or fixture.get("shortStatus")
        or ""
    ).lower()

    invalid_statuses = (
        "finished",
        "live",
        "in play",
        "first half",
        "second half",
        "half time",
        "extra time",
        "penalties",
        "cancelled",
        "postponed",
        "abandoned",
    )

    if any(item in status for item in invalid_statuses):
        return False

    kickoff = fixture.get("kickoffUtc")

    if not kickoff:
        return False

    try:

        kickoff = str(kickoff).replace(
            "Z",
            "+00:00",
        )

        match_time = datetime.fromisoformat(kickoff)

        if match_time.tzinfo is None:
            match_time = match_time.replace(
                tzinfo=timezone.utc
            )

        return match_time > datetime.now(timezone.utc)

    except Exception:
        return False


# ============================================================
# DIAGNOSTICO DO HISTORICO
# ============================================================

def diagnose_history(team_id):

    log("")
    log("================================================")
    log("          DIAGNOSTICO DO HISTORICO")
    log("================================================")

    log(f"ID DA EQUIPA: {team_id}")

    payload = api_get(
        f"/teams/{quote(str(team_id))}/results",
        {
            "limit": 10,
            "offset": 0,
        },
    )

    log("")
    log("========== ESTRUTURA DA RESPOSTA ==========")

    log(
        "TIPO DA RESPOSTA: "
        + str(type(payload))
    )

    if isinstance(payload, dict):

        log(
            "CHAVES PRINCIPAIS: "
            + str(list(payload.keys()))
        )

        log(
            "SUCCESS: "
            + str(payload.get("success"))
        )

        data = payload.get("data")

        log(
            "TIPO DATA: "
            + str(type(data))
        )

        if isinstance(data, dict):

            log(
                "CHAVES DATA: "
                + str(list(data.keys()))
            )

    matches = extract_list(payload)

    log("")
    log(
        "JOGOS HISTORICOS ENCONTRADOS: "
        + str(len(matches))
    )

    if matches:

        log("")
        log("========== PRIMEIRO JOGO HISTORICO ==========")

        log(
            json.dumps(
                matches[0],
                ensure_ascii=False,
                indent=2,
                default=str,
            )[:7000]
        )

        if len(matches) > 1:

            log("")
            log("========== SEGUNDO JOGO HISTORICO ==========")

            log(
                json.dumps(
                    matches[1],
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )[:4000]
            )

    else:

        log("")
        log("========== RESPOSTA COMPLETA ==========")

        log(
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
                default=str,
            )[:7000]
        )

    log("")
    log("========== FIM DO DIAGNOSTICO ==========")


# ============================================================
# EXECUCAO PRINCIPAL
# ============================================================

def run():

    log("")
    log("================================================")
    log("          ALL GREEN PRE-LIVE")
    log("          MODO DE DIAGNOSTICO")
    log("================================================")

    if not API_KEY:

        raise RuntimeError(
            "Falta FOOTBALL_API_KEY ou GOAL_API_KEY "
            "nas variaveis do GitHub."
        )

    now = datetime.now(TIMEZONE)
    day = now.strftime("%Y-%m-%d")

    log(f"Data Portugal: {day}")

    # --------------------------------------------------------
    # 1. CONSULTAR JOGOS DO DIA
    # --------------------------------------------------------

    log("")
    log("A obter jogos do dia...")

    payload = api_get(
        f"/fixtures/date/{day}",
        {
            "limit": 100,
            "offset": 0,
        },
    )

    fixtures = extract_list(payload)

    log(
        f"Jogos recebidos: {len(fixtures)}"
    )

    upcoming = [
        fixture
        for fixture in fixtures
        if isinstance(fixture, dict)
        and is_not_started(fixture)
    ]

    log(
        f"Jogos ainda nao iniciados: {len(upcoming)}"
    )

    if not upcoming:

        log("Nao existem jogos por iniciar.")
        return

    # --------------------------------------------------------
    # 2. SELECIONAR PRIMEIRO JOGO
    # --------------------------------------------------------

    upcoming.sort(
        key=lambda item: item.get("kickoffUtc", "")
    )

    fixture = upcoming[0]

    home_name = get_team_name(
        fixture,
        "home",
    )

    away_name = get_team_name(
        fixture,
        "away",
    )

    home_id = get_team_id(
        fixture,
        "home",
    )

    away_id = get_team_id(
        fixture,
        "away",
    )

    log("")
    log("========== JOGO SELECIONADO ==========")

    log(f"Casa: {home_name}")
    log(f"ID casa: {home_id}")

    log(f"Visitante: {away_name}")
    log(f"ID visitante: {away_id}")

    log(
        "Inicio UTC: "
        + str(fixture.get("kickoffUtc"))
    )

    if not home_id:

        log("ERRO: nao foi possivel identificar o ID da equipa da casa.")

        log(
            json.dumps(
                fixture,
                ensure_ascii=False,
                indent=2,
                default=str,
            )[:5000]
        )

        return

    # --------------------------------------------------------
    # 3. CONSULTAR HISTORICO DE UMA UNICA EQUIPA
    # --------------------------------------------------------

    diagnose_history(home_id)

    # --------------------------------------------------------
    # 4. FIM
    # --------------------------------------------------------

    log("")
    log("================================================")
    log("DIAGNOSTICO CONCLUIDO")
    log("Pedidos API: maximo 2")
    log("Sinais enviados: 0")
    log("Apostas automaticas: desativadas")
    log("================================================")


# ============================================================
# ARRANQUE
# ============================================================

if __name__ == "__main__":

    try:
        run()

    except requests.exceptions.HTTPError as error:

        log("")
        log("ERRO HTTP:")
        log(str(error))
        raise

    except requests.exceptions.RequestException as error:

        log("")
        log("ERRO DE LIGACAO:")
        log(str(error))
        raise

    except Exception as error:

        log("")
        log("ERRO GERAL:")
        log(str(error))
        raise
