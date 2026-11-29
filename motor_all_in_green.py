
import os
import json
import html
import re
import unicodedata
import requests

from datetime import datetime, timezone, timedelta

# ==========================================================
# ALL GREEN - MOTOR TRIPLO
#
# MOTOR 1: ALL GREEN 45-65
# MOTOR 2: ALL GREEN OVER 0.5 HT
# MOTOR 3: GOLO LIMITE
#
# GOAL API + TELEGRAM
# SEM ODDS | SEM MULTIPLAS
# ==========================================================

BASE_URL = "https://api.goal-api.com/v1"

API_KEY = (
    os.getenv("FOOTBALL_API_KEY", "").strip()
    or os.getenv("GOAL_API_KEY", "").strip()
)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

REQUEST_TIMEOUT = 20

# ==========================================================
# MOTOR 1 - ALL GREEN 45-65
# ==========================================================

MIN_MINUTE = 45
MAX_MINUTE = 65

MIN_COMBINED_AVERAGE = 1.0

RECENT_MATCHES = 3

MAX_HISTORY_REQUESTS = 20

# ==========================================================
# MOTOR 2 - OVER 0.5 HT
# ==========================================================

HT_MIN_MINUTE = 14
HT_MAX_MINUTE = 25

HT_RECENT_MATCHES = 10

HT_MIN_GOALS_AVERAGE = 0.70
HT_MIN_OVER_PROBABILITY = 70.0

MAX_OVER05_API_REQUESTS = 12

# ==========================================================
# MOTOR 3 - GOLO LIMITE
# ==========================================================

GL_MIN_MINUTE = 60
GL_MAX_MINUTE = 65

GL_MIN_POSSESSION = 65.0
GL_MIN_SHOTS = 5
GL_MIN_SHOTS_ON_TARGET = 1
GL_MIN_CORNERS = 2

# Limite próprio de pedidos de estatísticas por execução.
MAX_GOLO_LIMITE_API_REQUESTS = 15

# Cache curto para não repetir pedidos de estatísticas.
GOLO_LIMITE_CACHE_MINUTES = 3

# ==========================================================
# CACHE E ESTADO
# ==========================================================

CACHE_HOURS = 12

STATE_FILE = "all_green_45_state.json"

# ==========================================================
# SESSÃO API
# ==========================================================

session = requests.Session()

session.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json",
    "Content-Type": "application/json"
})

api_requests = 0
legacy_history_requests = 0
over05_api_requests = 0
goal_limit_api_requests = 0


# ==========================================================
# ESTADO
# ==========================================================

def load_state():

    default_state = {
        "sent_fixtures": [],
        "team_cache": {},
        "over05_sent_fixtures": [],
        "over05_team_cache": {},
        "over05_events_cache": {},
        "goal_limit_sent_fixtures": [],
        "goal_limit_stats_cache": {}
    }

    if not os.path.exists(STATE_FILE):
        return default_state

    try:

        with open(STATE_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)

        for key, value in default_state.items():
            state.setdefault(key, value)

        return state

    except (OSError, ValueError):

        return default_state


def save_state(state):

    temporary = STATE_FILE + ".tmp"

    with open(temporary, "w", encoding="utf-8") as file:

        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temporary, STATE_FILE)


# ==========================================================
# PEDIDOS API
# ==========================================================

def goal_get(endpoint, params=None, budget="general"):

    global api_requests
    global legacy_history_requests
    global over05_api_requests
    global goal_limit_api_requests

    if budget == "legacy":

        if legacy_history_requests >= MAX_HISTORY_REQUESTS:
            raise Exception(
                "Limite interno de pedidos ALL GREEN 45-65."
            )

    if budget == "over05":

        if over05_api_requests >= MAX_OVER05_API_REQUESTS:
            raise Exception(
                "Limite interno de pedidos OVER 0.5 HT."
            )

    if budget == "goal_limit":

        if goal_limit_api_requests >= MAX_GOLO_LIMITE_API_REQUESTS:
            raise Exception(
                "Limite interno de pedidos GOLO LIMITE."
            )

    url = BASE_URL + endpoint

    response = session.get(
        url,
        params=params,
        timeout=REQUEST_TIMEOUT
    )

    api_requests += 1

    if budget == "legacy":
        legacy_history_requests += 1

    elif budget == "over05":
        over05_api_requests += 1

    elif budget == "goal_limit":
        goal_limit_api_requests += 1

    if response.status_code == 401:
        raise Exception("GOAL API: chave invalida.")

    if response.status_code == 403:
        raise Exception("GOAL API: acesso recusado.")

    if response.status_code == 429:
        raise Exception("GOAL API: limite de pedidos atingido.")

    response.raise_for_status()

    result = response.json()

    if isinstance(result, dict):

        if result.get("success") is False:
            raise Exception(str(result))

        return result.get("data", result)

    return result


# ==========================================================
# NORMALIZAÇÃO DE RESPOSTAS
# ==========================================================

def get_list(data):

    if isinstance(data, list):
        return data

    if isinstance(data, dict):

        for key in (
            "results",
            "fixtures",
            "matches",
            "live",
            "items",
            "events"
        ):

            value = data.get(key)

            if isinstance(value, list):
                return value

    return []


def number(value):

    if isinstance(value, dict):
        value = value.get("value", 0)

    try:
        text = str(value).replace("%", "").replace(",", ".")
        return float(text)

    except (ValueError, TypeError):
        return 0.0


def get_value(data, *keys):

    if not isinstance(data, dict):
        return None

    for key in keys:

        value = data.get(key)

        if value is not None:
            return value

    return None


# ==========================================================
# EQUIPAS
# ==========================================================

def get_team(match, side):

    return match.get(side + "Team", {})


def get_team_id(match, side):

    team = get_team(match, side)

    if not isinstance(team, dict):
        team = {}

    return (
        team.get("id")
        or team.get("teamId")
        or get_value(
            match,
            side + "TeamId",
            side + "_team_id"
        )
    )


def get_team_name(match, side):

    team = get_team(match, side)

    if not isinstance(team, dict):
        team = {}

    return (
        team.get("name")
        or match.get(side + "TeamName")
        or "Desconhecida"
    )


# ==========================================================
# RESULTADOS
# ==========================================================

def get_score(match):

    home = get_value(
        match,
        "homeTeamScore",
        "homeScore",
        "home_score",
        "match_hometeam_score"
    )

    away = get_value(
        match,
        "awayTeamScore",
        "awayScore",
        "away_score",
        "match_awayteam_score"
    )

    if home is None or away is None:

        score = match.get("score", {})

        if isinstance(score, dict):

            home = home if home is not None else score.get("home")
            away = away if away is not None else score.get("away")

    if home is None or away is None:
        return None, None

    try:
        return int(float(home)), int(float(away))

    except (ValueError, TypeError):
        return None, None


# ==========================================================
# RELÓGIO E PERÍODO DO JOGO
# ==========================================================

def get_match_minute(match):

    minute = get_value(
        match,
        "matchMinute",
        "matchElapsed",
        "elapsed",
        "minute"
    )

    if minute is None:

        clock = match.get("clock")

        if isinstance(clock, dict):

            minute = get_value(
                clock,
                "matchMinute",
                "matchElapsed",
                "elapsed",
                "minute"
            )

        elif clock is not None:
            minute = clock

    if isinstance(minute, dict):
        minute = minute.get("value")

    if minute is None:
        return None

    try:

        if isinstance(minute, str):

            minute = minute.replace("'", "").strip()

            if "+" in minute:
                minute = minute.split("+")[0]

            if ":" in minute:
                minute = minute.split(":")[0]

        return int(float(minute))

    except (ValueError, TypeError):
        return None


def get_period(match):

    period = match.get("matchPeriod", "")

    if not period and isinstance(match.get("clock"), dict):
        period = match["clock"].get("period", "")

    return str(period).upper().replace(" ", "_")


def is_first_half(match):

    return get_period(match) == "FIRST_HALF"


def is_second_half(match):

    period = get_period(match)

    status = str(
        match.get("matchStatus", "")
    ).upper().replace(" ", "_")

    return (
        period in {
            "SECOND_HALF",
            "2ND_HALF",
            "2H",
            "SECONDHALF"
        }
        or status in {
            "2H",
            "SECOND_HALF",
            "SECONDHALF"
        }
    )


def is_eligible_minute(match):

    minute = get_match_minute(match)

    if minute is None:
        return False

    return (
        MIN_MINUTE <= minute <= MAX_MINUTE
        and is_second_half(match)
    )


def is_eligible_ht_minute(match):

    minute = get_match_minute(match)

    if minute is None:
        return False

    return (
        HT_MIN_MINUTE <= minute <= HT_MAX_MINUTE
        and is_first_half(match)
    )


def is_eligible_goal_limit_minute(match):

    minute = get_match_minute(match)

    if minute is None:
        return False

    return (
        GL_MIN_MINUTE <= minute <= GL_MAX_MINUTE
        and is_second_half(match)
    )


# ==========================================================
# JOGOS AO VIVO
# ==========================================================

def get_live_matches():

    data = goal_get("/fixtures/live")

    return get_list(data)


# ==========================================================
# HISTÓRICO - FUNÇÕES COMUNS
# ==========================================================

def get_match_date(match):

    return (
        match.get("kickoffUtc")
        or match.get("matchDate")
        or match.get("date")
        or ""
    )


def get_fixture_id(match):

    value = (
        match.get("id")
        or match.get("fixtureId")
        or match.get("matchId")
    )

    return str(value) if value else None


def is_completed(match):

    status = str(
        match.get("matchStatus", "")
    ).upper().replace(" ", "_")

    if not status:
        return True

    completed_statuses = {
        "FT",
        "FINISHED",
        "FULL_TIME",
        "FINISHED_AET",
        "FINISHED_PEN",
        "AET",
        "PEN"
    }

    return status in completed_statuses


# ==========================================================
# MOTOR 1 - HISTÓRICO DOS ÚLTIMOS 3 JOGOS
# ==========================================================

def get_team_history(team_id, state):

    global legacy_history_requests

    team_id = str(team_id)

    now = datetime.now(timezone.utc)

    cached = state["team_cache"].get(team_id)

    if cached:

        try:

            cached_at = datetime.fromisoformat(
                cached["timestamp"]
            )

            if now - cached_at < timedelta(hours=CACHE_HOURS):

                print("Historico 45-65 em cache:", team_id)

                return cached["matches"]

        except (ValueError, KeyError, TypeError):
            pass

    if legacy_history_requests >= MAX_HISTORY_REQUESTS:

        print("Limite de pedidos 45-65 atingido.")
        return None

    print("A consultar historico 45-65:", team_id)

    data = goal_get(
        f"/teams/{team_id}/results",
        params={"limit": 10},
        budget="legacy"
    )

    matches = get_list(data)

    if not matches:
        return None

    completed = []

    for match in matches:

        if not isinstance(match, dict):
            continue

        if not is_completed(match):
            continue

        home, away = get_score(match)

        if home is None or away is None:
            continue

        completed.append({
            "date": get_match_date(match),
            "home": home,
            "away": away,
            "total": home + away
        })

    completed.sort(
        key=lambda item: item["date"],
        reverse=True
    )

    recent = completed[:RECENT_MATCHES]

    if len(recent) < RECENT_MATCHES:
        return None

    state["team_cache"][team_id] = {
        "timestamp": now.isoformat(),
        "matches": recent
    }

    return recent


# ==========================================================
# MOTOR 1 - ANÁLISE DE CADA EQUIPA
# ==========================================================

def analyse_team(team_id, state):

    history = get_team_history(team_id, state)

    if not history:
        return None

    for match in history:

        if match["total"] < 1:

            print(
                "REJEITADA 45-65: jogo anterior terminou 0-0."
            )

            return None

    total_goals = sum(
        match["total"] for match in history
    )

    average = total_goals / RECENT_MATCHES

    return {
        "matches": history,
        "goals": total_goals,
        "average": average
    }


# ==========================================================
# MOTOR 1 - ANÁLISE COMPLETA
# ==========================================================

def analyse_fixture(match, state):

    home_id = get_team_id(match, "home")
    away_id = get_team_id(match, "away")

    if not home_id or not away_id:
        return None

    home_data = analyse_team(home_id, state)

    if not home_data:
        return None

    away_data = analyse_team(away_id, state)

    if not away_data:
        return None

    total_goals = (
        home_data["goals"]
        + away_data["goals"]
    )

    combined_average = total_goals / 6

    print(
        "Media combinada 45-65:",
        round(combined_average, 2)
    )

    if combined_average < MIN_COMBINED_AVERAGE:
        return None

    return {
        "home": home_data,
        "away": away_data,
        "combined_average": combined_average
    }


# ==========================================================
# MOTOR 2 - IDENTIFICAR EQUIPA EM CADA RESULTADO
# ==========================================================

def result_team_id(match, side):

    return get_team_id(match, side)


def result_team_name(match, side):

    return get_team_name(match, side)


def identify_team_side(match, team_id, team_name):

    home_id = result_team_id(match, "home")
    away_id = result_team_id(match, "away")

    if home_id and str(home_id) == str(team_id):
        return "home"

    if away_id and str(away_id) == str(team_id):
        return "away"

    home_name = result_team_name(match, "home").strip().lower()
    away_name = result_team_name(match, "away").strip().lower()

    target = str(team_name).strip().lower()

    if target and home_name == target:
        return "home"

    if target and away_name == target:
        return "away"

    return None


# ==========================================================
# MOTOR 2 - ÚLTIMOS 10 JOGOS CASA/FORA
# ==========================================================

def get_context_history(team_id, team_name, venue, state):

    team_id = str(team_id)

    cache_key = f"{team_id}_{venue}"

    now = datetime.now(timezone.utc)

    cached = state["over05_team_cache"].get(cache_key)

    if cached:

        try:

            cached_at = datetime.fromisoformat(
                cached["timestamp"]
            )

            if now - cached_at < timedelta(hours=CACHE_HOURS):

                print(
                    "Historico OVER HT em cache:",
                    team_name,
                    venue
                )

                return cached["matches"]

        except (ValueError, KeyError, TypeError):
            pass

    print(
        "A consultar últimos 10 jogos:",
        team_name,
        venue
    )

    data = goal_get(
        f"/teams/{team_id}/results",
        params={"limit": 50},
        budget="over05"
    )

    matches = get_list(data)

    if not matches:
        return None

    contextual = []

    for match in matches:

        if not isinstance(match, dict):
            continue

        if not is_completed(match):
            continue

        side = identify_team_side(
            match,
            team_id,
            team_name
        )

        if side != venue:
            continue

        home, away = get_score(match)

        if home is None or away is None:
            continue

        if side == "home":

            goals_for = home
            goals_against = away

        else:

            goals_for = away
            goals_against = home

        if goals_for > goals_against:
            points = 3

        elif goals_for == goals_against:
            points = 1

        else:
            points = 0

        contextual.append({
            "fixture_id": get_fixture_id(match),
            "date": get_match_date(match),
            "home": home,
            "away": away,
            "goals_for": goals_for,
            "goals_against": goals_against,
            "points": points,
            "total": home + away
        })

    contextual.sort(
        key=lambda item: item["date"],
        reverse=True
    )

    recent = contextual[:HT_RECENT_MATCHES]

    if len(recent) < HT_RECENT_MATCHES:

        print(
            "Historico insuficiente para:",
            team_name,
            venue
        )

        return None

    state["over05_team_cache"][cache_key] = {
        "timestamp": now.isoformat(),
        "matches": recent
    }

    return recent


# ==========================================================
# MOTOR 2 - RESULTADO AO INTERVALO
# ==========================================================

def get_half_time_score(match):

    home = get_value(
        match,
        "homeTeamHalfTimeScore",
        "homeHalfTimeScore",
        "halfTimeHomeScore",
        "halftimeHomeScore",
        "home_halftime_score",
        "match_hometeam_halftime_score"
    )

    away = get_value(
        match,
        "awayTeamHalfTimeScore",
        "awayHalfTimeScore",
        "halfTimeAwayScore",
        "halftimeAwayScore",
        "away_halftime_score",
        "match_awayteam_halftime_score"
    )

    if home is not None and away is not None:

        try:
            return int(float(home)), int(float(away))
        except (ValueError, TypeError):
            pass

    for key in (
        "halfTimeScore",
        "halftimeScore",
        "half_time_score",
        "halftime",
        "halfTime"
    ):

        score = match.get(key)

        if isinstance(score, dict):

            home = get_value(score, "home", "homeScore")
            away = get_value(score, "away", "awayScore")

            if home is not None and away is not None:

                try:
                    return int(float(home)), int(float(away))
                except (ValueError, TypeError):
                    pass

    return None, None


# ==========================================================
# MOTOR 2 - EVENTOS DE GOLO
# ==========================================================

def parse_event_minute(event):

    value = get_value(
        event,
        "time",
        "minute",
        "matchMinute",
        "elapsed"
    )

    if value is None:
        return None

    if isinstance(value, dict):
        value = value.get("value")

    text = str(value).strip().replace("'", "")

    try:

        if "+" in text:
            text = text.split("+")[0]

        if ":" in text:
            text = text.split(":")[0]

        return int(float(text))

    except (ValueError, TypeError):
        return None


def is_goal_event(event):

    if not isinstance(event, dict):
        return False

    scorer_fields = (
        "homeScorer",
        "awayScorer",
        "homeScorerId",
        "awayScorerId",
        "scorer",
        "scorerName"
    )

    for field in scorer_fields:

        value = event.get(field)

        if value not in (None, "", 0):
            return True

    event_type = " ".join(
        str(event.get(key, ""))
        for key in (
            "type",
            "eventType",
            "detail",
            "event",
            "description"
        )
    ).lower()

    return "goal" in event_type or "golo" in event_type


def get_over05_ht_from_events(fixture_id, final_total, state):

    fixture_id = str(fixture_id)

    now = datetime.now(timezone.utc)

    cached = state["over05_events_cache"].get(fixture_id)

    if cached:

        try:

            cached_at = datetime.fromisoformat(
                cached["timestamp"]
            )

            if now - cached_at < timedelta(hours=CACHE_HOURS):

                return cached["over05_ht"]

        except (ValueError, KeyError, TypeError):
            pass

    print("A consultar eventos HT:", fixture_id)

    data = goal_get(
        f"/fixtures/{fixture_id}/events",
        budget="over05"
    )

    events = get_list(data)

    if not events:

        if final_total == 0:
            return False

        return None

    goal_events = [
        event for event in events
        if is_goal_event(event)
    ]

    for event in goal_events:

        minute = parse_event_minute(event)

        if minute is None:
            return None

        if minute <= 45:

            state["over05_events_cache"][fixture_id] = {
                "timestamp": now.isoformat(),
                "over05_ht": True
            }

            return True

    if goal_events:

        state["over05_events_cache"][fixture_id] = {
            "timestamp": now.isoformat(),
            "over05_ht": False
        }

        return False

    if final_total == 0:

        state["over05_events_cache"][fixture_id] = {
            "timestamp": now.isoformat(),
            "over05_ht": False
        }

        return False

    return None


# ==========================================================
# MOTOR 2 - ESTATÍSTICAS DOS ÚLTIMOS 10 JOGOS
# ==========================================================

def analyse_over05_team(history, state):

    if not history:
        return None

    goals_scored = sum(
        game["goals_for"] for game in history
    )

    goals_average = goals_scored / HT_RECENT_MATCHES

    points = sum(
        game["points"] for game in history
    )

    points_average = points / HT_RECENT_MATCHES

    over05_count = 0
    unknown_count = 0

    for game in history:

        fixture_id = game["fixture_id"]

        if not fixture_id:
            unknown_count += 1
            continue

        result = get_over05_ht_from_events(
            fixture_id,
            game["total"],
            state
        )

        if result is None:
            unknown_count += 1
            continue

        if result:
            over05_count += 1

    if unknown_count > 0:

        print(
            "OVER HT: existem jogos sem dados suficientes."
        )

        return None

    probability = (
        over05_count / HT_RECENT_MATCHES
    ) * 100

    return {
        "goals": goals_scored,
        "goals_average": goals_average,
        "points": points,
        "points_average": points_average,
        "over05_count": over05_count,
        "probability": probability,
        "matches": history
    }


# ==========================================================
# MOTOR 2 - IDENTIFICAR FAVORITO E ANALISAR
# ==========================================================

def analyse_over05_fixture(match, state):

    home_id = get_team_id(match, "home")
    away_id = get_team_id(match, "away")

    home_name = get_team_name(match, "home")
    away_name = get_team_name(match, "away")

    if not home_id or not away_id:
        return None

    home_history = get_context_history(
        home_id,
        home_name,
        "home",
        state
    )

    if not home_history:
        return None

    away_history = get_context_history(
        away_id,
        away_name,
        "away",
        state
    )

    if not away_history:
        return None

    home_points = sum(
        game["points"] for game in home_history
    ) / HT_RECENT_MATCHES

    away_points = sum(
        game["points"] for game in away_history
    ) / HT_RECENT_MATCHES

    print("Pontos por jogo - casa:", round(home_points, 2))
    print("Pontos por jogo - fora:", round(away_points, 2))

    if home_points == away_points:

        print("OVER HT: sem favorito estatistico.")
        return None

    if home_points > away_points:

        favorite_name = home_name
        favorite_history = home_history
        favorite_side = "CASA"

    else:

        favorite_name = away_name
        favorite_history = away_history
        favorite_side = "FORA"

    print("Favorito estatistico:", favorite_name)

    favorite_data = analyse_over05_team(
        favorite_history,
        state
    )

    if not favorite_data:
        return None

    print(
        "Media de golos do favorito:",
        round(favorite_data["goals_average"], 2)
    )

    print(
        "Probabilidade Over 0.5 HT:",
        round(favorite_data["probability"], 1),
        "%"
    )

    if favorite_data["goals_average"] < HT_MIN_GOALS_AVERAGE:

        print("OVER HT REJEITADO: media de golos inferior a 0.70.")
        return None

    if favorite_data["probability"] < HT_MIN_OVER_PROBABILITY:

        print("OVER HT REJEITADO: probabilidade inferior a 70%.")
        return None

    return {
        "favorite": favorite_name,
        "favorite_side": favorite_side,
        "home_points": home_points,
        "away_points": away_points,
        "favorite_data": favorite_data
    }


# ==========================================================
# MOTOR 3 - NORMALIZAÇÃO DE NOMES DAS ESTATÍSTICAS
# ==========================================================

def normalize_stat_name(value):

    text = str(value).strip().lower()

    text = unicodedata.normalize(
        "NFKD",
        text
    ).encode("ascii", "ignore").decode("ascii")

    text = re.sub(r"[^a-z0-9]+", " ", text)

    return " ".join(text.split())


# ==========================================================
# MOTOR 3 - EXTRAIR ESTATÍSTICAS
# ==========================================================

def extract_statistics_list(data):

    """
    A estrutura documentada pela GOAL API inclui:
    data.match.fullTime = [
        {"type": "...", "home": "...", "away": "..."}
    ]

    Esta função também aceita estruturas alternativas.
    """

    if isinstance(data, list):
        return data

    if not isinstance(data, dict):
        return []

    # Estrutura principal documentada.
    match_data = data.get("match")

    if isinstance(match_data, dict):

        for key in (
            "fullTime",
            "statistics",
            "stats"
        ):

            value = match_data.get(key)

            if isinstance(value, list):
                return value

            if isinstance(value, dict):
                for nested in value.values():
                    if isinstance(nested, list):
                        return nested

    # Estruturas alternativas.
    for key in (
        "statistics",
        "stats",
        "fullTime",
        "items"
    ):

        value = data.get(key)

        if isinstance(value, list):
            return value

        if isinstance(value, dict):

            for nested_key in (
                "fullTime",
                "statistics",
                "stats"
            ):

                nested = value.get(nested_key)

                if isinstance(nested, list):
                    return nested

    return []


def get_stat_pair(stat):

    if not isinstance(stat, dict):
        return None, None

    home = get_value(
        stat,
        "home",
        "homeValue",
        "home_value"
    )

    away = get_value(
        stat,
        "away",
        "awayValue",
        "away_value"
    )

    if home is None or away is None:
        return None, None

    return number(home), number(away)


def identify_stat_type(stat):

    if not isinstance(stat, dict):
        return ""

    return normalize_stat_name(
        get_value(
            stat,
            "type",
            "name",
            "statType",
            "label",
            "title"
        ) or ""
    )


def find_stat_pair(statistics, possible_names):

    accepted = {
        normalize_stat_name(name)
        for name in possible_names
    }

    for stat in statistics:

        if not isinstance(stat, dict):
            continue

        stat_name = identify_stat_type(stat)

        if stat_name in accepted:

            home, away = get_stat_pair(stat)

            if home is not None and away is not None:
                return home, away

    return None, None


# ==========================================================
# MOTOR 3 - CONSULTAR ESTATÍSTICAS AO VIVO
# ==========================================================

def get_goal_limit_statistics(fixture_id, state):

    fixture_id = str(fixture_id)

    now = datetime.now(timezone.utc)

    cached = state["goal_limit_stats_cache"].get(fixture_id)

    if cached:

        try:

            cached_at = datetime.fromisoformat(
                cached["timestamp"]
            )

            if now - cached_at < timedelta(
                minutes=GOLO_LIMITE_CACHE_MINUTES
            ):

                print(
                    "Estatisticas GOLO LIMITE em cache:",
                    fixture_id
                )

                return cached["statistics"]

        except (ValueError, KeyError, TypeError):
            pass

    print(
        "A consultar estatisticas GOLO LIMITE:",
        fixture_id
    )

    data = goal_get(
        f"/fixtures/{fixture_id}/statistics",
        budget="goal_limit"
    )

    statistics = extract_statistics_list(data)

    if not statistics:

        print(
            "GOLO LIMITE: API sem estatisticas disponiveis."
        )

        return None

    # Nomes utilizados pela API e possíveis variantes.
    possession = find_stat_pair(
        statistics,
        [
            "Ball Possession",
            "Possession",
            "Possession %",
            "Ball Possession %"
        ]
    )

    shots = find_stat_pair(
        statistics,
        [
            "Total Shots",
            "Shots",
            "Total shots"
        ]
    )

    shots_on_target = find_stat_pair(
        statistics,
        [
            "Shots on Target",
            "Shots on Goal",
            "Shots on target",
            "Shots on goal"
        ]
    )

    corners = find_stat_pair(
        statistics,
        [
            "Corner Kicks",
            "Corners",
            "Corner"
        ]
    )

    # Não inventar ou substituir estatísticas em falta.
    if any(
        value is None
        for pair in (
            possession,
            shots,
            shots_on_target,
            corners
        )
        for value in pair
    ):

        print(
            "GOLO LIMITE: faltam estatisticas obrigatorias."
        )

        return None

    result = {
        "home": {
            "possession": possession[0],
            "shots": shots[0],
            "shots_on_target": shots_on_target[0],
            "corners": corners[0]
        },
        "away": {
            "possession": possession[1],
            "shots": shots[1],
            "shots_on_target": shots_on_target[1],
            "corners": corners[1]
        }
    }

    state["goal_limit_stats_cache"][fixture_id] = {
        "timestamp": now.isoformat(),
        "statistics": result
    }

    return result


# ==========================================================
# MOTOR 3 - ANÁLISE GOLO LIMITE
# ==========================================================

def analyse_goal_limit_fixture(match, state):

    fixture_id = get_fixture_id(match)

    if not fixture_id:
        return None

    home_score, away_score = get_score(match)

    if home_score is None or away_score is None:
        return None

    # Empate ou diferença máxima de um golo.
    if abs(home_score - away_score) > 1:

        print(
            "GOLO LIMITE rejeitado: diferenca de golos superior a 1."
        )

        return None

    statistics = get_goal_limit_statistics(
        fixture_id,
        state
    )

    if not statistics:
        return None

    home = statistics["home"]
    away = statistics["away"]

    # Determinar equipa mais pressionante pela posse.
    if home["possession"] >= GL_MIN_POSSESSION:

        pressing_side = "home"
        pressing_name = get_team_name(match, "home")
        pressing_stats = home

    elif away["possession"] >= GL_MIN_POSSESSION:

        pressing_side = "away"
        pressing_name = get_team_name(match, "away")
        pressing_stats = away

    else:

        print(
            "GOLO LIMITE rejeitado: nenhuma equipa tem 65% de posse."
        )

        return None

    # Todos os indicadores têm de pertencer à mesma equipa.
    if pressing_stats["shots"] < GL_MIN_SHOTS:

        print(
            "GOLO LIMITE rejeitado: menos de 5 remates."
        )

        return None

    if pressing_stats["shots_on_target"] < GL_MIN_SHOTS_ON_TARGET:

        print(
            "GOLO LIMITE rejeitado: menos de 1 remate a baliza."
        )

        return None

    if pressing_stats["corners"] < GL_MIN_CORNERS:

        print(
            "GOLO LIMITE rejeitado: menos de 2 cantos."
        )

        return None

    print(
        "GOLO LIMITE APROVADO:",
        pressing_name
    )

    return {
        "pressing_side": pressing_side,
        "pressing_name": pressing_name,
        "statistics": pressing_stats,
        "home_statistics": home,
        "away_statistics": away,
        "home_score": home_score,
        "away_score": away_score
    }


# ==========================================================
# TELEGRAM
# ==========================================================

def send_telegram(message):

    url = (
        f"https://api.telegram.org/bot{BOT_TOKEN}"
        "/sendMessage"
    )

    response = requests.post(
        url,
        json={
            "chat_id": CHAT_ID,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        },
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        raise Exception(str(result))

    print("Telegram: mensagem enviada.")


# ==========================================================
# MENSAGEM - MOTOR 1
# ==========================================================

def build_message_45(match, analysis):

    home = html.escape(get_team_name(match, "home"))
    away = html.escape(get_team_name(match, "away"))

    league = html.escape(
        str(
            match.get("leagueName")
            or (
                match.get("league", {}).get("name")
                if isinstance(match.get("league"), dict)
                else None
            )
            or "Competicao desconhecida"
        )
    )

    minute = get_match_minute(match)

    lines = [
        "🟢 <b>ALL GREEN 45-65</b>",
        "",
        "🔥 <b>OPORTUNIDADE DETETADA</b>",
        "",
        f"⚽ <b>{home} - {away}</b>",
        f"🏆 {league}",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "📊 <b>ANALISE ESTATISTICA</b>",
        "",
        "Resultado atual: <b>0-0</b>",
        f"Momento: <b>{minute}'</b>",
        f"Media combinada: <b>{analysis['combined_average']:.2f}</b>",
        "",
        "🏠 <b>ULTIMOS 3 JOGOS - CASA</b>"
    ]

    for game in analysis["home"]["matches"]:
        lines.append(
            f"• {game['home']}-{game['away']}"
        )

    lines.extend([
        "",
        "✈️ <b>ULTIMOS 3 JOGOS - VISITANTE</b>"
    ])

    for game in analysis["away"]["matches"]:
        lines.append(
            f"• {game['home']}-{game['away']}"
        )

    lines.extend([
        "",
        "━━━━━━━━━━━━━━━━━━",
        "🟢 <b>TODOS OS CRITERIOS APROVADOS</b>",
        "",
        "• Resultado 0-0",
        "• Segunda parte entre 45 e 65 minutos",
        "• Media combinada igual ou superior a 1",
        "• Ultimos 3 jogos de cada equipa com golos",
        "",
        "⚠️ Sinal estatistico. Sem garantia de golo.",
        "",
        "🟢 <b>ALL GREEN 45-65</b>"
    ])

    return "\n".join(lines)


# ==========================================================
# MENSAGEM - MOTOR 2
# ==========================================================

def build_message_over05(match, analysis):

    home = html.escape(get_team_name(match, "home"))
    away = html.escape(get_team_name(match, "away"))

    league = html.escape(
        str(
            match.get("leagueName")
            or (
                match.get("league", {}).get("name")
                if isinstance(match.get("league"), dict)
                else None
            )
            or "Competicao desconhecida"
        )
    )

    minute = get_match_minute(match)

    favorite = html.escape(analysis["favorite"])

    data = analysis["favorite_data"]

    lines = [
        "🟢 <b>ALL GREEN OVER 0.5 HT</b>",
        "",
        "🔥 <b>OPORTUNIDADE DETETADA</b>",
        "",
        f"⚽ <b>{home} - {away}</b>",
        f"🏆 {league}",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "📊 <b>ANALISE ESTATISTICA</b>",
        "",
        "Resultado atual: <b>0-0</b>",
        f"Momento: <b>{minute}'</b>",
        "",
        f"⭐ Favorito: <b>{favorite}</b>",
        f"Contexto: <b>{analysis['favorite_side']}</b>",
        "",
        "📈 <b>DESEMPENHO DO FAVORITO</b>",
        f"Media de pontos - casa: {analysis['home_points']:.2f}",
        f"Media de pontos - fora: {analysis['away_points']:.2f}",
        f"Media de golos marcados: <b>{data['goals_average']:.2f}</b>",
        "",
        "⚽ <b>OVER 0.5 HT - ULTIMOS 10 JOGOS</b>",
        f"Jogos com golo na primeira parte: <b>{data['over05_count']}/10</b>",
        f"Probabilidade historica: <b>{data['probability']:.0f}%</b>",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "🟢 <b>TODOS OS CRITERIOS APROVADOS</b>",
        "",
        "• Jogo 0-0",
        "• Minuto entre 14 e 25",
        "• Favorito identificado estatisticamente",
        "• Media de golos igual ou superior a 0.70",
        "• Over 0.5 HT em pelo menos 7 dos ultimos 10 jogos",
        "",
        "⚠️ Sinal estatistico. Sem garantia de golo.",
        "",
        "🟢 <b>ALL GREEN OVER 0.5 HT</b>"
    ]

    return "\n".join(lines)


# ==========================================================
# MENSAGEM - MOTOR 3 GOLO LIMITE
# ==========================================================

def build_message_goal_limit(match, analysis):

    home = html.escape(get_team_name(match, "home"))
    away = html.escape(get_team_name(match, "away"))

    league = html.escape(
        str(
            match.get("leagueName")
            or (
                match.get("league", {}).get("name")
                if isinstance(match.get("league"), dict)
                else None
            )
            or "Competicao desconhecida"
        )
    )

    minute = get_match_minute(match)

    stats = analysis["statistics"]

    pressing_name = html.escape(
        analysis["pressing_name"]
    )

    home_score = analysis["home_score"]
    away_score = analysis["away_score"]

    lines = [
        "🟢 <b>GOLO LIMITE</b>",
        "",
        "🔥 <b>PRESSÃO ESTATÍSTICA DETETADA</b>",
        "",
        f"⚽ <b>{home} - {away}</b>",
        f"🏆 {league}",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "📊 <b>ANÁLISE AO VIVO</b>",
        "",
        f"Resultado: <b>{home_score}-{away_score}</b>",
        f"Minuto: <b>{minute}'</b>",
        "",
        f"🔥 Equipa mais pressionante: <b>{pressing_name}</b>",
        "",
        "📈 <b>INDICADORES DA EQUIPA</b>",
        f"• Posse de bola: <b>{stats['possession']:.0f}%</b>",
        f"• Remates: <b>{stats['shots']:.0f}</b>",
        f"• Remates à baliza: <b>{stats['shots_on_target']:.0f}</b>",
        f"• Cantos: <b>{stats['corners']:.0f}</b>",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "🟢 <b>TODOS OS CRITÉRIOS APROVADOS</b>",
        "",
        "• Minuto entre 60 e 65",
        "• Resultado empatado ou diferença máxima de 1 golo",
        "• Posse de bola igual ou superior a 65%",
        "• Pelo menos 5 remates",
        "• Pelo menos 1 remate à baliza",
        "• Pelo menos 2 cantos",
        "",
        "⚠️ Sinal estatístico. Não garante a ocorrência de golo.",
        "",
        "🟢 <b>GOLO LIMITE</b>"
    ]

    return "\n".join(lines)


# ==========================================================
# EXECUÇÃO MOTOR 1 - ALL GREEN 45-65
# ==========================================================

def run_45_65_engine(matches, state):

    print("\n" + "=" * 55)
    print("             MOTOR ALL GREEN 45-65")
    print("=" * 55)

    eligible = []

    for match in matches:

        if not isinstance(match, dict):
            continue

        fixture_id = get_fixture_id(match)

        if not fixture_id:
            continue

        home_score, away_score = get_score(match)

        if home_score != 0 or away_score != 0:
            continue

        if not is_eligible_minute(match):
            continue

        eligible.append(match)

    print("Jogos elegiveis 45-65:", len(eligible))

    sent = 0
    rejected = 0
    failed = 0

    for index, match in enumerate(eligible, start=1):

        fixture_id = get_fixture_id(match)

        print(
            f"\nJogo 45-65 {index}/{len(eligible)}:",
            get_team_name(match, "home"),
            "-",
            get_team_name(match, "away")
        )

        if fixture_id in state["sent_fixtures"]:

            print("Sinal 45-65 ja enviado.")
            continue

        try:

            analysis = analyse_fixture(match, state)

            save_state(state)

            if not analysis:

                rejected += 1
                continue

            message = build_message_45(match, analysis)

            send_telegram(message)

            state["sent_fixtures"].append(fixture_id)

            sent += 1

            save_state(state)

            print("SINAL 45-65 ENVIADO!")

        except Exception as error:

            failed += 1

            print("ERRO MOTOR 45-65:", str(error))

            if "429" in str(error) or "limite de pedidos" in str(error).lower():
                raise

    state["sent_fixtures"] = state["sent_fixtures"][-500:]

    save_state(state)

    print("\nRESUMO MOTOR 45-65")
    print("Elegiveis:", len(eligible))
    print("Rejeitados:", rejected)
    print("Falhas:", failed)
    print("Enviados:", sent)


# ==========================================================
# EXECUÇÃO MOTOR 2 - OVER 0.5 HT
# ==========================================================

def run_over05_engine(matches, state):

    print("\n" + "=" * 55)
    print("          MOTOR ALL GREEN OVER 0.5 HT")
    print("=" * 55)

    eligible = []

    for match in matches:

        if not isinstance(match, dict):
            continue

        fixture_id = get_fixture_id(match)

        if not fixture_id:
            continue

        home_score, away_score = get_score(match)

        if home_score != 0 or away_score != 0:
            continue

        if not is_eligible_ht_minute(match):
            continue

        eligible.append(match)

    print("Jogos elegiveis OVER 0.5 HT:", len(eligible))

    sent = 0
    rejected = 0
    failed = 0

    for index, match in enumerate(eligible, start=1):

        fixture_id = get_fixture_id(match)

        print(
            f"\nJogo OVER HT {index}/{len(eligible)}:",
            get_team_name(match, "home"),
            "-",
            get_team_name(match, "away")
        )

        if fixture_id in state["over05_sent_fixtures"]:

            print("Sinal OVER HT ja enviado.")
            continue

        try:

            analysis = analyse_over05_fixture(match, state)

            save_state(state)

            if not analysis:

                rejected += 1
                continue

            message = build_message_over05(match, analysis)

            send_telegram(message)

            state["over05_sent_fixtures"].append(fixture_id)

            sent += 1

            save_state(state)

            print("SINAL OVER 0.5 HT ENVIADO!")

        except Exception as error:

            failed += 1

            print("ERRO MOTOR OVER 0.5 HT:", str(error))

            if "429" in str(error) or "limite de pedidos" in str(error).lower():
                raise

    state["over05_sent_fixtures"] = (
        state["over05_sent_fixtures"][-500:]
    )

    save_state(state)

    print("\nRESUMO MOTOR OVER 0.5 HT")
    print("Elegiveis:", len(eligible))
    print("Rejeitados:", rejected)
    print("Falhas:", failed)
    print("Enviados:", sent)


# ==========================================================
# EXECUÇÃO MOTOR 3 - GOLO LIMITE
# ==========================================================

def run_goal_limit_engine(matches, state):

    print("\n" + "=" * 55)
    print("                MOTOR GOLO LIMITE")
    print("=" * 55)

    eligible = []

    for match in matches:

        if not isinstance(match, dict):
            continue

        fixture_id = get_fixture_id(match)

        if not fixture_id:
            continue

        home_score, away_score = get_score(match)

        if home_score is None or away_score is None:
            continue

        # Empate ou diferença máxima de um golo.
        if abs(home_score - away_score) > 1:
            continue

        if not is_eligible_goal_limit_minute(match):
            continue

        eligible.append(match)

    print("Jogos elegiveis GOLO LIMITE:", len(eligible))

    sent = 0
    rejected = 0
    failed = 0

    for index, match in enumerate(eligible, start=1):

        fixture_id = get_fixture_id(match)

        print(
            f"\nJogo GOLO LIMITE {index}/{len(eligible)}:",
            get_team_name(match, "home"),
            "-",
            get_team_name(match, "away")
        )

        if fixture_id in state["goal_limit_sent_fixtures"]:

            print("Sinal GOLO LIMITE ja enviado.")
            continue

        try:

            analysis = analyse_goal_limit_fixture(
                match,
                state
            )

            save_state(state)

            if not analysis:

                rejected += 1
                continue

            message = build_message_goal_limit(
                match,
                analysis
            )

            send_telegram(message)

            state["goal_limit_sent_fixtures"].append(
                fixture_id
            )

            sent += 1

            save_state(state)

            print("SINAL GOLO LIMITE ENVIADO!")

        except Exception as error:

            failed += 1

            print("ERRO MOTOR GOLO LIMITE:", str(error))

            if (
                "429" in str(error)
                or "limite de pedidos" in str(error).lower()
            ):
                raise

    state["goal_limit_sent_fixtures"] = (
        state["goal_limit_sent_fixtures"][-500:]
    )

    save_state(state)

    print("\nRESUMO MOTOR GOLO LIMITE")
    print("Elegiveis:", len(eligible))
    print("Rejeitados:", rejected)
    print("Falhas:", failed)
    print("Enviados:", sent)


# ==========================================================
# MOTOR PRINCIPAL
# ==========================================================

def main():

    global api_requests

    print("=" * 55)
    print("             ALL GREEN - MOTOR TRIPLO")
    print("=" * 55)

    print("MOTOR 1: ALL GREEN 45-65")
    print("MOTOR 2: ALL GREEN OVER 0.5 HT")
    print("MOTOR 3: GOLO LIMITE")
    print("Odds: DESATIVADAS")
    print("Multipla: DESATIVADA")
    print("=" * 55)

    if not API_KEY:
        raise Exception("GOAL API KEY em falta.")

    if not BOT_TOKEN:
        raise Exception("TELEGRAM BOT TOKEN em falta.")

    if not CHAT_ID:
        raise Exception("TELEGRAM CHAT ID em falta.")

    state = load_state()

    print("\nA consultar jogos ao vivo...")

    matches = get_live_matches()

    print("Jogos recebidos:", len(matches))

    # MOTOR 1
    try:

        run_45_65_engine(matches, state)

    except Exception as error:

        print("ERRO NO MOTOR 45-65:", str(error))

    # MOTOR 2
    try:

        run_over05_engine(matches, state)

    except Exception as error:

        print("ERRO NO MOTOR OVER 0.5 HT:", str(error))

    # MOTOR 3
    try:

        run_goal_limit_engine(matches, state)

    except Exception as error:

        print("ERRO NO MOTOR GOLO LIMITE:", str(error))

    save_state(state)

    print("\n" + "=" * 55)
    print("             RESUMO GERAL")
    print("=" * 55)

    print("Jogos recebidos:", len(matches))
    print("Pedidos API totais:", api_requests)
    print("Pedidos historico 45-65:", legacy_history_requests)
    print("Pedidos OVER 0.5 HT:", over05_api_requests)
    print("Pedidos GOLO LIMITE:", goal_limit_api_requests)

    print("Sinais 45-65 guardados:", len(state["sent_fixtures"]))
    print("Sinais OVER HT guardados:", len(state["over05_sent_fixtures"]))
    print("Sinais GOLO LIMITE guardados:", len(state["goal_limit_sent_fixtures"]))

    print("=" * 55)
    print("FIM DA EXECUCAO ALL GREEN")


# ==========================================================
# EXECUÇÃO
# ==========================================================

if __name__ == "__main__":

    try:

        main()

    except Exception as error:

        print("\nERRO GERAL ALL GREEN:")
        print(str(error))

        raise
