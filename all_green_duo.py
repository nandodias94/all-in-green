import os
import re
import json
import time
import html
import base64
import requests

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# ============================================================
# ALL GREEN DUO - PRE-LIVE + LIVE CANTOS
# VERSAO 4.1 - DIAGNOSTICO LIVE
# ============================================================

API_BASE = "https://api.goal-api.com/v1"

API_KEY = (
    os.getenv("GOAL_API_KEY")
    or os.getenv("FOOTBALL_API_KEY")
    or os.getenv("API_KEY")
    or ""
).strip().strip('"').strip("'").strip()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

TELEGRAM_CHAT_ID = (
    os.getenv("TELEGRAM_CHAT_ID_NANDO")
    or os.getenv("TELEGRAM_CHAT_ID_CHAT")
    or os.getenv("TELEGRAM_CHAT_ID")
    or ""
).strip()

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main").strip()

# PRE-LIVE
MIN_PROBABILITY = 65.0
MAX_SIGNALS = 10

HISTORY_LIMIT = 30
SAMPLE_SIZE = 10
MIN_SAMPLE = 5
CACHE_HOURS = 24

# API
MAX_API_REQUESTS = 55
MAX_LIVE_FIXTURES = 30

TELEGRAM_MAX_LENGTH = 3500

# JANELAS LIVE
FIRST_HALF_MINUTE = 38
FIRST_HALF_MAX_MINUTE = 43

SECOND_HALF_MINUTE = 80
SECOND_HALF_MAX_MINUTE = 87

# CRITERIOS 1.ª PARTE
FIRST_HALF_MIN_CORNERS = 3
FIRST_HALF_MIN_SHOTS = 8
FIRST_HALF_MIN_ON_TARGET = 2
FIRST_HALF_MIN_DANGEROUS = 20

# CRITERIOS 2.ª PARTE
SECOND_HALF_MIN_CORNERS = 2
SECOND_HALF_MIN_SHOTS = 12
SECOND_HALF_MIN_ON_TARGET = 3
SECOND_HALF_MIN_DANGEROUS = 35

STATE_FILE = "all_green_duo_state.json"

API_REQUESTS = 0
ANALYSIS_LIMIT_REACHED = False

session = requests.Session()
session.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json",
    "User-Agent": "ALL-GREEN-DUO/4.1"
})

LISBON = ZoneInfo("Europe/Lisbon")


# ============================================================
# DATA E UTILITARIOS
# ============================================================

def portugal_now():
    return datetime.now(timezone.utc).astimezone(LISBON)


def portugal_date():
    return portugal_now().strftime("%Y-%m-%d")


def safe_int(value):
    if value is None or isinstance(value, bool):
        return None

    if isinstance(value, dict):
        for key in ("value", "total", "count", "elapsed", "minute"):
            if value.get(key) is not None:
                return safe_int(value[key])
        return None

    try:
        if isinstance(value, (int, float)):
            return int(value)

        match = re.search(r"-?\d+", str(value))

        if match:
            return int(match.group(0))

    except (ValueError, TypeError):
        pass

    return None


def extract_list(response):
    if isinstance(response, list):
        return response

    if not isinstance(response, dict):
        return []

    for key in (
        "data", "results", "fixtures",
        "matches", "live", "items"
    ):
        value = response.get(key)

        if isinstance(value, list):
            return value

        if isinstance(value, dict):
            result = extract_list(value)

            if result:
                return result

    return []


def get_team_object(match, side):
    value = match.get(f"{side}Team")

    if isinstance(value, dict):
        return value

    return {}


def get_team_id(match, side):
    team = get_team_object(match, side)

    for value in (
        match.get(f"{side}TeamId"),
        match.get(f"{side}Id"),
        team.get("id"),
        team.get("teamId")
    ):
        if value is not None:
            return str(value)

    return None


def get_team_name(match, side):
    team = get_team_object(match, side)

    for value in (
        team.get("name"),
        match.get(f"{side}TeamName"),
        match.get(f"{side}Name")
    ):
        if value:
            return str(value)

    return "Desconhecido"


def get_fixture_id(match):
    value = (
        match.get("id")
        or match.get("fixtureId")
        or match.get("matchId")
        or match.get("match_id")
    )

    return str(value) if value is not None else None


def get_score(match):
    home = None
    away = None

    for key in (
        "homeScore",
        "homeTeamScore",
        "homeGoals",
        "scoreHome",
        "home_score",
        "match_hometeam_score"
    ):
        if match.get(key) is not None:
            home = safe_int(match[key])
            break

    for key in (
        "awayScore",
        "awayTeamScore",
        "awayGoals",
        "scoreAway",
        "away_score",
        "match_awayteam_score"
    ):
        if match.get(key) is not None:
            away = safe_int(match[key])
            break

    score = match.get("score")

    if isinstance(score, dict):
        if home is None:
            home = safe_int(score.get("home"))

        if away is None:
            away = safe_int(score.get("away"))

    return home, away


def kickoff_datetime(match):
    for key in (
        "kickoffUtc",
        "kickoff",
        "date",
        "startTime",
        "fixtureDate"
    ):
        value = match.get(key)

        if not value:
            continue

        try:
            dt = datetime.fromisoformat(
                str(value).replace("Z", "+00:00")
            )

            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)

            return dt.astimezone(timezone.utc)

        except ValueError:
            continue

    return None


def is_not_started(match):
    status = str(
        match.get("matchStatus")
        or match.get("status")
        or match.get("state")
        or ""
    ).upper()

    period = str(match.get("matchPeriod") or "").upper()

    excluded = (
        "FINISHED", "FULL_TIME", "FT", "AET", "PEN",
        "LIVE", "INPLAY", "IN_PLAY", "HALFTIME", "HT",
        "FIRST_HALF", "SECOND_HALF", "POSTPONED",
        "CANCELLED", "ABANDONED"
    )

    if period not in ("", "NOT_STARTED", "NONE"):
        return False

    if any(item in status for item in excluded):
        return False

    dt = kickoff_datetime(match)

    if dt is None:
        return False

    return dt > datetime.now(timezone.utc)


# ============================================================
# CONFIGURACAO
# ============================================================

def validate_configuration():
    print("\nVERIFICACAO DA CONFIGURACAO")

    if not API_KEY:
        print("ERRO: GOAL_API_KEY nao configurada.")
        return False

    if API_KEY.startswith("Bearer "):
        print("ERRO: coloca apenas a chave API no secret.")
        return False

    print("GOAL API KEY: configurada.")

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("AVISO: Telegram nao configurado.")

    return True


# ============================================================
# API
# ============================================================

def api_get(endpoint, params=None):
    global API_REQUESTS
    global ANALYSIS_LIMIT_REACHED

    if API_REQUESTS >= MAX_API_REQUESTS:
        ANALYSIS_LIMIT_REACHED = True
        print("Limite interno de pedidos API atingido.")
        return None

    if not API_KEY:
        return None

    API_REQUESTS += 1

    try:
        response = session.get(
            API_BASE + endpoint,
            params=params or {},
            timeout=25
        )

        if response.status_code == 401:
            print("API ERRO 401: chave nao autorizada.")
            return None

        if response.status_code == 403:
            print("API ERRO 403: acesso ao endpoint recusado.")
            return None

        if response.status_code == 429:
            print("API ERRO 429: limite de pedidos atingido.")
            ANALYSIS_LIMIT_REACHED = True
            return None

        if response.status_code >= 400:
            print(
                f"API ERRO {response.status_code}: "
                f"{response.text[:250]}"
            )
            return None

        data = response.json()

        if isinstance(data, dict):
            if data.get("success") is False:
                print(
                    "API respondeu com erro:",
                    data.get("error") or data.get("message")
                )
                return None

        return data

    except requests.RequestException as error:
        print(f"Erro API: {error}")
        return None

    except ValueError:
        print("Resposta JSON invalida.")
        return None


# ============================================================
# ESTADO E CACHE
# ============================================================

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as file:
                state = json.load(file)

            if isinstance(state, dict):
                state.setdefault("sent", [])
                state.setdefault("history_cache", {})
                return state

        except Exception as error:
            print("Erro ao ler estado:", error)

    return {
        "sent": [],
        "history_cache": {}
    }


def save_local_state(state):
    try:
        temp_file = STATE_FILE + ".tmp"

        with open(temp_file, "w", encoding="utf-8") as file:
            json.dump(
                state,
                file,
                ensure_ascii=False,
                indent=2
            )

        os.replace(temp_file, STATE_FILE)

    except Exception as error:
        print("Erro ao guardar estado:", error)


def save_github_state(state):
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        return

    url = (
        "https://api.github.com/repos/"
        f"{GITHUB_REPOSITORY}/contents/{STATE_FILE}"
    )

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json"
    }

    try:
        existing = requests.get(
            url,
            headers=headers,
            params={"ref": GITHUB_BRANCH},
            timeout=20
        )

        payload = {
            "message": "Atualizar memoria ALL GREEN DUO",
            "content": base64.b64encode(
                json.dumps(
                    state,
                    ensure_ascii=False,
                    indent=2
                ).encode("utf-8")
            ).decode("utf-8"),
            "branch": GITHUB_BRANCH
        }

        if existing.status_code == 200:
            payload["sha"] = existing.json().get("sha")

        elif existing.status_code != 404:
            print("GitHub: erro ao consultar estado.")
            return

        result = requests.put(
            url,
            headers=headers,
            json=payload,
            timeout=25
        )

        if result.status_code in (200, 201):
            print("Memoria GitHub atualizada.")
        else:
            print(
                "Erro GitHub:",
                result.status_code,
                result.text[:200]
            )

    except requests.RequestException as error:
        print("Erro GitHub:", error)


def save_state(state):
    save_local_state(state)
    save_github_state(state)


def get_team_history(team_id, state):
    cache = state.setdefault("history_cache", {})
    cached = cache.get(str(team_id))
    now = time.time()

    if isinstance(cached, dict):
        if now - cached.get("timestamp", 0) < CACHE_HOURS * 3600:
            matches = cached.get("matches", [])

            if isinstance(matches, list):
                return matches

    response = api_get(
        f"/teams/{team_id}/results",
        params={"limit": HISTORY_LIMIT}
    )

    if response is None:
        return []

    matches = [
        item for item in extract_list(response)
        if isinstance(item, dict)
    ]

    cache[str(team_id)] = {
        "timestamp": now,
        "matches": matches
    }

    return matches


# ============================================================
# FIXTURES PRE-LIVE
# ============================================================

def get_fixtures():
    response = api_get(
        f"/fixtures/date/{portugal_date()}"
    )

    if response is None:
        return []

    return [
        item for item in extract_list(response)
        if isinstance(item, dict)
    ]


# ============================================================
# HISTORICO
# ============================================================

def prepare_team_matches(matches):
    prepared = []

    for match in matches:
        home, away = get_score(match)

        if home is None or away is None:
            continue

        prepared.append({
            "raw": match,
            "home": home,
            "away": away,
            "total": home + away
        })

    prepared.sort(
        key=lambda item: (
            kickoff_datetime(item["raw"])
            or datetime.min.replace(tzinfo=timezone.utc)
        ),
        reverse=True
    )

    return prepared


def select_venue_sample(matches, team_id, venue):
    selected = []

    for match in matches:
        home_id = get_team_id(match, "home")
        away_id = get_team_id(match, "away")

        if venue == "home" and home_id == str(team_id):
            selected.append(match)

        elif venue == "away" and away_id == str(team_id):
            selected.append(match)

    return prepare_team_matches(selected)[:SAMPLE_SIZE]


def frequency(values):
    values = [
        value for value in values
        if value is not None
    ]

    if not values:
        return None

    return 100.0 * sum(values) / len(values)


def average_probability(first, second):
    valid = [
        value for value in (first, second)
        if value is not None
    ]

    if not valid:
        return None

    return sum(valid) / len(valid)


# ============================================================
# CANTOS HISTORICOS
# ============================================================

def find_corner_value(match, side):
    keys = (
        f"{side}Corners",
        f"{side}TeamCorners",
        f"{side}CornerKicks",
        f"{side}TeamCornerKicks"
    )

    for key in keys:
        value = safe_int(match.get(key))

        if value is not None:
            return value

    def walk(obj):
        if isinstance(obj, dict):
            name = str(
                obj.get("name")
                or obj.get("type")
                or obj.get("statistic")
                or obj.get("label")
                or ""
            ).lower()

            if "corner" in name or "canto" in name:
                value = safe_int(
                    obj.get("value")
                    if obj.get("value") is not None
                    else obj.get("total")
                )

                if value is None:
                    value = safe_int(obj.get("count"))

                if value is not None:
                    return value

            for key, value in obj.items():
                key_lower = str(key).lower()

                if "corner" in key_lower or "canto" in key_lower:
                    if isinstance(value, (int, float, str)):
                        parsed = safe_int(value)

                        if parsed is not None:
                            return parsed

                result = walk(value)

                if result is not None:
                    return result

        elif isinstance(obj, list):
            for item in obj:
                result = walk(item)

                if result is not None:
                    return result

        return None

    statistics = (
        match.get("statistics")
        or match.get("stats")
        or match.get("teamStatistics")
    )

    if isinstance(statistics, (dict, list)):
        return walk(statistics)

    return None


def get_match_corners(match):
    home = find_corner_value(match, "home")
    away = find_corner_value(match, "away")

    if home is None or away is None:
        return None

    return home + away


# ============================================================
# MERCADOS PRE-LIVE
# ============================================================

def market_probability(home_sample, away_sample):
    markets = {}
    combined = home_sample + away_sample

    if not home_sample or not away_sample:
        return markets

    markets["Mais de 1.5 golos"] = frequency([
        item["total"] >= 2 for item in combined
    ])

    markets["Mais de 2.5 golos"] = frequency([
        item["total"] >= 3 for item in combined
    ])

    markets["Menos de 3.5 golos"] = frequency([
        item["total"] <= 3 for item in combined
    ])

    markets["Ambas marcam - SIM"] = frequency([
        item["home"] >= 1 and item["away"] >= 1
        for item in combined
    ])

    markets["Ambas marcam - NAO"] = frequency([
        item["home"] == 0 or item["away"] == 0
        for item in combined
    ])

    home_wins = frequency([
        item["home"] > item["away"]
        for item in home_sample
    ])

    home_draws = frequency([
        item["home"] == item["away"]
        for item in home_sample
    ])

    away_wins = frequency([
        item["away"] > item["home"]
        for item in away_sample
    ])

    away_draws = frequency([
        item["away"] == item["home"]
        for item in away_sample
    ])

    home_not_lost = frequency([
        item["home"] >= item["away"]
        for item in home_sample
    ])

    away_not_lost = frequency([
        item["away"] >= item["home"]
        for item in away_sample
    ])

    markets["Vitoria casa"] = average_probability(
        home_wins,
        frequency([
            item["away"] < item["home"]
            for item in away_sample
        ])
    )

    markets["Empate"] = average_probability(
        home_draws,
        away_draws
    )

    markets["Vitoria visitante"] = average_probability(
        away_wins,
        frequency([
            item["home"] < item["away"]
            for item in home_sample
        ])
    )

    markets["1X"] = average_probability(
        home_not_lost,
        frequency([
            item["away"] <= item["home"]
            for item in away_sample
        ])
    )

    markets["X2"] = average_probability(
        away_not_lost,
        frequency([
            item["home"] <= item["away"]
            for item in home_sample
        ])
    )

    home_corners = [
        get_match_corners(item["raw"])
        for item in home_sample
    ]

    away_corners = [
        get_match_corners(item["raw"])
        for item in away_sample
    ]

    corner_values = [
        value for value in home_corners + away_corners
        if value is not None
    ]

    if len(corner_values) >= MIN_SAMPLE:
        for line in (7.5, 8.5, 9.5, 10.5):
            markets[f"Mais de {line} cantos"] = frequency([
                value > line for value in corner_values
            ])

    return markets


# ============================================================
# ANALISE PRE-LIVE
# ============================================================

def analyse_fixture(fixture, state):
    fixture_id = get_fixture_id(fixture)

    home_id = get_team_id(fixture, "home")
    away_id = get_team_id(fixture, "away")

    if not fixture_id or not home_id or not away_id:
        return None

    home_name = get_team_name(fixture, "home")
    away_name = get_team_name(fixture, "away")

    home_history = get_team_history(home_id, state)

    if ANALYSIS_LIMIT_REACHED:
        return None

    away_history = get_team_history(away_id, state)

    home_sample = select_venue_sample(
        home_history, home_id, "home"
    )

    away_sample = select_venue_sample(
        away_history, away_id, "away"
    )

    if (
        len(home_sample) < MIN_SAMPLE
        or len(away_sample) < MIN_SAMPLE
    ):
        return None

    probabilities = market_probability(
        home_sample,
        away_sample
    )

    eligible = [
        (market, probability)
        for market, probability in probabilities.items()
        if probability is not None
        and probability >= MIN_PROBABILITY
    ]

    if not eligible:
        return None

    eligible.sort(
        key=lambda item: item[1],
        reverse=True
    )

    market, probability = eligible[0]
    kickoff = kickoff_datetime(fixture)

    return {
        "fixture_id": fixture_id,
        "home": home_name,
        "away": away_name,
        "kickoff": (
            kickoff.astimezone(LISBON).strftime("%H:%M")
            if kickoff else "Hora n/d"
        ),
        "market": market,
        "probability": round(probability, 1),
        "home_sample": len(home_sample),
        "away_sample": len(away_sample)
    }


# ============================================================
# RANKING PRE-LIVE
# ============================================================

def rank_signals(signals):
    signals.sort(
        key=lambda signal: (
            signal["probability"],
            signal["home_sample"] + signal["away_sample"]
        ),
        reverse=True
    )

    return signals[:MAX_SIGNALS]


def signal_key(signal):
    return (
        f'{portugal_date()}_'
        f'{signal["fixture_id"]}_'
        f'{signal["market"]}'
    )


def classification(probability):
    if probability >= 80:
        return "ELEVADA FREQUENCIA"

    if probability >= 75:
        return "FORTE"

    if probability >= 70:
        return "INTERESSANTE"

    return "MINIMO ELEGIVEL"


def format_signal(signal, position):
    return (
        f'<b>#{position} | '
        f'{html.escape(signal["home"])} - '
        f'{html.escape(signal["away"])}</b>\n'
        f'Hora: {signal["kickoff"]}\n'
        f'Mercado: <b>{html.escape(signal["market"])}</b>\n'
        f'Frequencia historica: '
        f'<b>{signal["probability"]:.1f}%</b>\n'
        f'Classificacao: {classification(signal["probability"])}\n'
        f'Amostra: {signal["home_sample"]} casa / '
        f'{signal["away_sample"]} fora'
    )


# ============================================================
# LIVE - MINUTO E ESTADO DO JOGO
# ============================================================

def get_live_minute(match):
    candidates = [
        match.get("matchElapsed"),
        match.get("minute"),
        match.get("elapsed")
    ]

    clock = match.get("clock")

    if isinstance(clock, dict):
        candidates.extend([
            clock.get("elapsed"),
            clock.get("minute")
        ])

    for value in candidates:
        parsed = safe_int(value)

        if parsed is not None:
            return parsed

    display_values = [
        match.get("matchMinute"),
        match.get("matchStatus"),
        match.get("match_status")
    ]

    if isinstance(clock, dict):
        display_values.append(clock.get("minute"))

    for value in display_values:
        if value is None:
            continue

        text = str(value).strip()
        match_minute = re.match(r"^(\d+)", text)

        if match_minute:
            return int(match_minute.group(1))

    return None


def get_live_period(match):
    clock = match.get("clock")

    if not isinstance(clock, dict):
        clock = {}

    period = (
        match.get("matchPeriod")
        or match.get("match_period")
        or clock.get("period")
        or ""
    )

    return str(period).upper().strip()


def get_live_status(match):
    return str(
        match.get("matchStatus")
        or match.get("match_status")
        or match.get("status")
        or match.get("state")
        or ""
    ).upper().strip()


def is_live_match(match):
    period = get_live_period(match)
    status = get_live_status(match)
    minute = get_live_minute(match)

    if minute is None:
        return False

    if minute < 1 or minute > 110:
        return False

    excluded = (
        "FINISHED", "FULL_TIME", "FT",
        "AET", "PEN", "CANCELLED",
        "POSTPONED", "ABANDONED",
        "SUSPENDED"
    )

    if any(item in status for item in excluded):
        return False

    if period in (
        "NOT_STARTED",
        "HALF_TIME",
        "EXTRA_TIME",
        "PENALTIES",
        "FINISHED"
    ):
        return False

    if period in ("FIRST_HALF", "SECOND_HALF"):
        return True

    return bool(minute <= 45 or minute >= 46)


def get_live_window(match):
    minute = get_live_minute(match)
    period = get_live_period(match)

    if minute is None:
        return None

    if (
        FIRST_HALF_MINUTE <= minute <= FIRST_HALF_MAX_MINUTE
        and period in ("", "FIRST_HALF")
    ):
        return "1H"

    if (
        SECOND_HALF_MINUTE <= minute <= SECOND_HALF_MAX_MINUTE
        and period in ("", "SECOND_HALF")
    ):
        return "2H"

    return None


# ============================================================
# DIAGNOSTICO LIVE
# ============================================================

def diagnose_live_fixture(fixture, index):
    clock = fixture.get("clock")

    if isinstance(clock, (dict, list)):
        clock_raw = json.dumps(
            clock,
            ensure_ascii=False
        )
    else:
        clock_raw = str(clock)

    if len(clock_raw) > 400:
        clock_raw = clock_raw[:400] + "..."

    print(
        f"\nDIAGNOSTICO JOGO {index}: "
        f"{get_team_name(fixture, 'home')} - "
        f"{get_team_name(fixture, 'away')}"
    )

    print("ID:", get_fixture_id(fixture))
    print("Minuto interpretado:", get_live_minute(fixture))
    print("Periodo interpretado:", get_live_period(fixture))
    print("Estado interpretado:", get_live_status(fixture))
    print("Janela interpretada:", get_live_window(fixture))

    print(
        "Campos originais:",
        json.dumps({
            "matchElapsed": fixture.get("matchElapsed"),
            "minute": fixture.get("minute"),
            "elapsed": fixture.get("elapsed"),
            "matchMinute": fixture.get("matchMinute"),
            "matchPeriod": fixture.get("matchPeriod"),
            "match_period": fixture.get("match_period"),
            "matchStatus": fixture.get("matchStatus"),
            "match_status": fixture.get("match_status"),
            "status": fixture.get("status"),
            "state": fixture.get("state")
        }, ensure_ascii=False)
    )

    print("Clock original:", clock_raw)
    print("É considerado LIVE:", is_live_match(fixture))


# ============================================================
# LIVE - LEITURA DAS ESTATISTICAS
# ============================================================

def unwrap_data(response):
    current = response

    for _ in range(6):
        if not isinstance(current, dict):
            break

        if isinstance(current.get("data"), dict):
            current = current["data"]
            continue

        break

    return current


def normalized_name(value):
    return (
        str(value or "")
        .lower()
        .replace("_", " ")
        .replace("-", " ")
        .replace("%", "")
        .strip()
    )


def stat_number(value):
    if isinstance(value, dict):
        for key in ("value", "total", "count"):
            if value.get(key) is not None:
                return safe_int(value[key])

    return safe_int(value)


def parse_stat_name(name, value, result):
    name = normalized_name(name)

    if value is None:
        return

    if "corner" in name or "canto" in name:
        result["corners"] = value

    elif (
        "shots on target" in name
        or "shot on target" in name
        or "shots on goal" in name
        or "on target" == name
    ):
        result["shots_on"] = value

    elif (
        "shots off target" in name
        or "shot off target" in name
        or "shots off goal" in name
        or "off target" == name
    ):
        result["shots_off"] = value

    elif (
        "dangerous attack" in name
        or "dangerous attacks" in name
    ):
        result["dangerous"] = value

    elif name in (
        "total shots",
        "shots",
        "total attempts",
        "shots total"
    ):
        result["shots"] = value


def parse_statistics(stat_data):
    result = {
        "corners": None,
        "shots_on": None,
        "shots_off": None,
        "shots": None,
        "dangerous": None
    }

    def walk(obj):
        if isinstance(obj, list):
            for item in obj:
                walk(item)

            return

        if not isinstance(obj, dict):
            return

        name = (
            obj.get("type")
            or obj.get("name")
            or obj.get("statistic")
            or obj.get("label")
        )

        if name:
            value = None

            if obj.get("value") is not None:
                value = stat_number(obj.get("value"))

            elif obj.get("total") is not None:
                value = stat_number(obj.get("total"))

            elif obj.get("count") is not None:
                value = stat_number(obj.get("count"))

            if value is None:
                home_value = stat_number(obj.get("home"))
                away_value = stat_number(obj.get("away"))

                if home_value is not None and away_value is not None:
                    value = home_value + away_value

            parse_stat_name(name, value, result)

        for key, value in obj.items():
            key_normalized = normalized_name(key)

            if key_normalized in (
                "statistics",
                "stats",
                "fulltime",
                "firsthalf",
                "secondhalf",
                "match",
                "data",
                "items"
            ):
                walk(value)

            elif isinstance(value, (dict, list)):
                walk(value)

    walk(stat_data)

    if result["shots"] is None:
        if (
            result["shots_on"] is not None
            and result["shots_off"] is not None
        ):
            result["shots"] = (
                result["shots_on"] + result["shots_off"]
            )

    return result


def get_live_statistics(fixture_id, half):
    response = api_get(
        f"/fixtures/{fixture_id}/statistics",
        params={"half": "1half" if half == "1H" else "2half"}
    )

    if response is None:
        return None

    data = unwrap_data(response)

    if not isinstance(data, (dict, list)):
        return None

    stats = parse_statistics(data)

    if (
        stats["corners"] is None
        and stats["shots"] is None
        and stats["shots_on"] is None
    ):
        print("Resposta recebida, mas sem estatisticas reconhecidas.")
        return None

    return stats


# ============================================================
# LIVE - AVALIACAO DO SINAL
# ============================================================

def evaluate_live_corner(match, statistics, window):
    minute = get_live_minute(match)

    if minute is None or statistics is None:
        return None

    if window == "1H":
        period = "1.ª PARTE"

        min_corners = FIRST_HALF_MIN_CORNERS
        min_shots = FIRST_HALF_MIN_SHOTS
        min_target = FIRST_HALF_MIN_ON_TARGET
        min_dangerous = FIRST_HALF_MIN_DANGEROUS

    elif window == "2H":
        period = "2.ª PARTE"

        min_corners = SECOND_HALF_MIN_CORNERS
        min_shots = SECOND_HALF_MIN_SHOTS
        min_target = SECOND_HALF_MIN_ON_TARGET
        min_dangerous = SECOND_HALF_MIN_DANGEROUS

    else:
        return None

    corners = statistics.get("corners")
    shots = statistics.get("shots")
    shots_on = statistics.get("shots_on")
    dangerous = statistics.get("dangerous")

    if corners is None:
        print("Sem estatistica de cantos para esta parte.")
        return None

    if shots is None or shots_on is None:
        print("Sem estatisticas suficientes de remates.")
        return None

    if corners < min_corners:
        return None

    if shots < min_shots:
        return None

    if shots_on < min_target:
        return None

    if dangerous is not None and dangerous < min_dangerous:
        return None

    fixture_id = get_fixture_id(match)

    if not fixture_id:
        return None

    home_score, away_score = get_score(match)

    if home_score is None:
        home_score = 0

    if away_score is None:
        away_score = 0

    return {
        "fixture_id": fixture_id,
        "home": get_team_name(match, "home"),
        "away": get_team_name(match, "away"),
        "minute": minute,
        "period": period,
        "window": window,
        "market": "Mais de 0.5 cantos no periodo",
        "corners": corners,
        "shots": shots,
        "shots_on": shots_on,
        "dangerous": dangerous,
        "score": f"{home_score}-{away_score}"
    }


# ============================================================
# LIVE - FIXTURES
# ============================================================

def get_live_fixtures():
    response = api_get("/fixtures/live")

    if response is None:
        return []

    return [
        item for item in extract_list(response)
        if isinstance(item, dict)
    ]


def live_signal_key(signal):
    return (
        f'{portugal_date()}_LIVE_'
        f'{signal["fixture_id"]}_{signal["window"]}'
    )


def scan_live_corner_signals(state):
    print("\n" + "=" * 58)
    print("       ALL GREEN LIVE - MAIS 0.5 CANTOS")
    print("=" * 58)

    live_fixtures = get_live_fixtures()

    print(f"Jogos recebidos em direto: {len(live_fixtures)}")

    # DIAGNOSTICO: mostra os primeiros 30 jogos recebidos.
    # Nao altera os criterios nem consulta estatisticas adicionais.
    print("\n========== DIAGNOSTICO DOS JOGOS LIVE ==========")

    for index, fixture in enumerate(
        live_fixtures[:MAX_LIVE_FIXTURES],
        start=1
    ):
        diagnose_live_fixture(fixture, index)

    print("\n========== FIM DO DIAGNOSTICO LIVE ==========\n")

    signals = []
    checked = 0
    recognized_minutes = 0
    in_windows = 0

    already_sent = set(state.get("sent", []))

    for fixture in live_fixtures[:MAX_LIVE_FIXTURES]:
        if ANALYSIS_LIMIT_REACHED:
            break

        minute = get_live_minute(fixture)

        if minute is not None:
            recognized_minutes += 1

        if not is_live_match(fixture):
            continue

        window = get_live_window(fixture)

        if window is None:
            continue

        fixture_id = get_fixture_id(fixture)

        if not fixture_id:
            continue

        key = (
            f'{portugal_date()}_LIVE_'
            f'{fixture_id}_{window}'
        )

        if key in already_sent:
            continue

        in_windows += 1

        print(
            f"\n{get_team_name(fixture, 'home')} - "
            f"{get_team_name(fixture, 'away')} "
            f"| Minuto {minute} | {window}"
        )

        stats = get_live_statistics(fixture_id, window)
        checked += 1

        if stats is None:
            print("Estatisticas indisponiveis ou incompletas.")
            continue

        print(
            "Estatisticas:",
            f"Cantos={stats.get('corners')}",
            f"Remates={stats.get('shots')}",
            f"Baliza={stats.get('shots_on')}",
            f"Ataques perigosos={stats.get('dangerous')}"
        )

        signal = evaluate_live_corner(
            fixture,
            stats,
            window
        )

        if signal is None:
            print("Sem criterios suficientes para entrada.")
            continue

        signals.append(signal)

        print(
            f"SINAL LIVE: {signal['period']} | "
            f"{signal['corners']} cantos"
        )

    print("\nRESUMO LIVE:")
    print(f"Jogos em direto: {len(live_fixtures)}")
    print(f"Minutos reconhecidos: {recognized_minutes}")
    print(f"Jogos dentro das janelas: {in_windows}")
    print(f"Jogos com estatisticas consultadas: {checked}")
    print(f"Sinais encontrados: {len(signals)}")

    return signals


# ============================================================
# TELEGRAM
# ============================================================

def telegram_send(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram nao configurado.")
        return False

    url = (
        "https://api.telegram.org/"
        f"bot{TELEGRAM_TOKEN}/sendMessage"
    )

    try:
        response = requests.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "parse_mode": "HTML",
                "disable_web_page_preview": True
            },
            timeout=25
        )

        data = response.json()

        if response.status_code != 200 or not data.get("ok"):
            print("Erro Telegram:", data)
            return False

        return True

    except Exception as error:
        print("Erro Telegram:", error)
        return False


def send_live_signals(signals, state):
    if not signals:
        print("LIVE: sem novas entradas.")
        return True

    sent = set(state.get("sent", []))

    for signal in signals:
        message = (
            "<b>🟢 ALL GREEN LIVE - CANTOS</b>\n\n"
            f'<b>{html.escape(signal["home"])} - '
            f'{html.escape(signal["away"])}</b>\n\n'
            f'Periodo: <b>{signal["period"]}</b>\n'
            f'Minuto: <b>{signal["minute"]}</b>\n'
            f'Resultado: <b>{signal["score"]}</b>\n\n'
            f'Mercado: <b>Mais 0.5 cantos no periodo</b>\n'
            f'Cantos na parte: <b>{signal["corners"]}</b>\n'
            f'Remates na parte: <b>{signal["shots"]}</b>\n'
            f'Remates a baliza: <b>{signal["shots_on"]}</b>\n'
        )

        if signal["dangerous"] is not None:
            message += (
                f'Ataques perigosos: '
                f'<b>{signal["dangerous"]}</b>\n'
            )

        message += (
            "\n<i>Sinal estatistico. "
            "Nao representa garantia de resultado.</i>"
        )

        print(
            f"Telegram LIVE: {signal['home']} - "
            f"{signal['away']}"
        )

        if not telegram_send(message):
            print("Falha no envio do sinal LIVE.")
            return False

        sent.add(live_signal_key(signal))
        state["sent"] = sorted(sent)

        save_state(state)
        time.sleep(1)

    return True


def build_message_batches(signals, partial):
    if not signals:
        return []

    batches = []
    current = []

    for index, signal in enumerate(signals, start=1):
        entry = format_signal(signal, index)

        header = (
            "<b>ALL GREEN PRE-LIVE - TOP 10</b>\n"
            f"Data: {portugal_date()}\n"
            f"Probabilidade minima: {MIN_PROBABILITY:.0f}%\n\n"
        )

        footer = (
            "\n\n<i>Frequencias historicas, "
            "nao garantias de resultado.</i>"
        )

        candidate = (
            header
            + "\n\n".join(current + [entry])
            + footer
        )

        if len(candidate) > TELEGRAM_MAX_LENGTH and current:
            batches.append(current)
            current = [entry]
        else:
            current.append(entry)

    if current:
        batches.append(current)

    messages = []

    for number, batch in enumerate(batches, start=1):
        header = (
            "<b>ALL GREEN PRE-LIVE - TOP 10</b>\n"
            f"Data: {portugal_date()}\n"
            f"Probabilidade minima: {MIN_PROBABILITY:.0f}%\n"
        )

        if len(batches) > 1:
            header += f"Parte {number}/{len(batches)}\n"

        footer = (
            "\n\n<i>Frequencias historicas, "
            "nao garantias de resultado.</i>"
        )

        if partial and number == len(batches):
            footer += (
                "\n\nAnalise parcial: limite interno de pedidos "
                "API atingido."
            )

        messages.append(
            header + "\n" + "\n\n".join(batch) + footer
        )

    return messages


def send_pre_live_signals(signals, state):
    sent = set(state.get("sent", []))

    new_signals = [
        signal for signal in signals
        if signal_key(signal) not in sent
    ]

    if not new_signals:
        print("PRE-LIVE: nao existem novos sinais.")
        return True

    messages = build_message_batches(
        new_signals,
        ANALYSIS_LIMIT_REACHED
    )

    for number, message in enumerate(messages, start=1):
        print(
            f"Telegram PRE-LIVE: mensagem "
            f"{number}/{len(messages)}"
        )

        if not telegram_send(message):
            print("Falha no envio PRE-LIVE.")
            return False

        time.sleep(1)

    for signal in new_signals:
        sent.add(signal_key(signal))

    state["sent"] = sorted(sent)

    print(f"PRE-LIVE: {len(new_signals)} sinais enviados.")

    return True


# ============================================================
# EXECUCAO PRE-LIVE
# ============================================================

def run_pre_live(state):
    global ANALYSIS_LIMIT_REACHED

    print("\n" + "=" * 58)
    print("          ALL GREEN PRE-LIVE - TOP 10")
    print("=" * 58)

    print(f"Data Portugal: {portugal_date()}")
    print(f"Probabilidade minima: {MIN_PROBABILITY:.1f}%")
    print(f"Maximo de sinais: {MAX_SIGNALS}")
    print(f"Amostra pretendida: ultimos {SAMPLE_SIZE}")
    print(f"Amostra minima: {MIN_SAMPLE}")
    print("Analise: APENAS JOGOS NAO INICIADOS")
    print("Mercados: GOLOS + RESULTADOS + AMBAS MARCAM + CANTOS")
    print("Odds: DESATIVADAS")
    print("Apostas automaticas: DESATIVADAS")

    fixtures = get_fixtures()

    print(f"\nFixtures recebidos: {len(fixtures)}")

    upcoming = [
        fixture for fixture in fixtures
        if is_not_started(fixture)
    ]

    print(f"Jogos por iniciar: {len(upcoming)}")

    signals = []
    analysed = 0

    for index, fixture in enumerate(upcoming, start=1):
        if API_REQUESTS >= MAX_API_REQUESTS:
            ANALYSIS_LIMIT_REACHED = True
            print("Limite interno API atingido.")
            break

        if ANALYSIS_LIMIT_REACHED:
            break

        print(
            f"\n[{index}/{len(upcoming)}] "
            f"{get_team_name(fixture, 'home')} - "
            f"{get_team_name(fixture, 'away')}"
        )

        signal = analyse_fixture(fixture, state)
        analysed += 1

        if signal:
            signals.append(signal)

            print(
                f"SINAL: {signal['market']} "
                f"- {signal['probability']:.1f}%"
            )
        else:
            print("Sem sinal elegivel.")

        if index % 5 == 0:
            save_state(state)

    ranked = rank_signals(signals)

    print("\nRESUMO PRE-LIVE")
    print(f"Jogos analisados: {analysed}")
    print(f"Sinais elegiveis: {len(signals)}")
    print(f"Sinais TOP 10: {len(ranked)}")

    for position, signal in enumerate(ranked, start=1):
        print(
            f"{position}. {signal['home']} - {signal['away']} | "
            f"{signal['market']} | {signal['probability']:.1f}%"
        )

    send_pre_live_signals(ranked, state)


# ============================================================
# EXECUCAO PRINCIPAL
# ============================================================

def run_cycle():
    global API_REQUESTS
    global ANALYSIS_LIMIT_REACHED

    API_REQUESTS = 0
    ANALYSIS_LIMIT_REACHED = False

    print("\n" + "=" * 60)
    print("              ALL GREEN DUO")
    print("=" * 60)

    print(
        f"Data Portugal: "
        f"{portugal_now().strftime('%d/%m/%Y %H:%M:%S')}"
    )

    print("MOTOR 1: PRE-LIVE TOP 10")
    print("MOTOR 2: LIVE MAIS 0.5 CANTOS")
    print("1.ª PARTE: 38-43")
    print("2.ª PARTE: 80-87")
    print("Estatisticas LIVE: CONSULTA POR PARTE")
    print("DIAGNOSTICO LIVE: ATIVADO")
    print("Odds: DESATIVADAS")
    print("Apostas automaticas: DESATIVADAS")
    print(f"Limite API por execucao: {MAX_API_REQUESTS}")
    print("=" * 60)

    if not validate_configuration():
        print("Execucao interrompida.")
        raise SystemExit(1)

    state = load_state()

    # PRIMEIRO: LIVE CANTOS
    live_signals = scan_live_corner_signals(state)
    send_live_signals(live_signals, state)

    # SEGUNDO: PRE-LIVE TOP 10
    if not ANALYSIS_LIMIT_REACHED:
        run_pre_live(state)
    else:
        print(
            "\nPRE-LIVE nao executado: limite API "
            "atingido durante a analise LIVE."
        )

    save_state(state)

    print("\n" + "=" * 60)
    print("RESUMO FINAL ALL GREEN DUO")
    print("=" * 60)

    print(f"Pedidos API: {API_REQUESTS}/{MAX_API_REQUESTS}")

    print(
        f"Sinais guardados: "
        f"{len(state.get('sent', []))}"
    )

    print(
        f"Equipas em cache: "
        f"{len(state.get('history_cache', {}))}"
    )

    if ANALYSIS_LIMIT_REACHED:
        print("AVISO: limite de pedidos API atingido.")
        print("Analise possivelmente parcial.")

    print("\nALL GREEN DUO - CICLO TERMINADO")
    print("=" * 60)


if __name__ == "__main__":
    run_cycle()
