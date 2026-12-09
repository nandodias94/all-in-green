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
# ALL GREEN DUO V4
#
# MOTOR 1: PRE-LIVE TOP 10
# MOTOR 2: LIVE GOLOS
# MOTOR 3: LIVE REMATES ENQUADRADOS
# MOTOR 4: LIVE CARTOES
# MOTOR 5: LIVE CANTOS
#
# LIVE: TODO O JOGO
#
# GOLOS:
# - Mais de 0.5 golos no jogo
# - Mais de 0.5 golos na parte em curso
#
# REMATES ENQUADRADOS:
# - Mais de 0.5
# - Mais de 1.5
#
# CARTOES:
# - Mais de 0.5
# - Mais de 1.5
#
# CANTOS:
# - Criterios V3 preservados
#
# PRE-LIVE:
# - TOP 10
# - Frequencia minima 65%
# - Casa/fora equilibrado
#
# Odds: DESATIVADAS
# Apostas automaticas: DESATIVADAS
# ============================================================


# ============================================================
# CONFIGURACAO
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

STATE_FILE = "all_green_duo_state.json"

LISBON = ZoneInfo("Europe/Lisbon")


# ============================================================
# LIMITES API
# ============================================================

MAX_API_REQUESTS = 55
MAX_LIVE_FIXTURES = 25

# Pedidos guardados para o PRE-LIVE
PRE_LIVE_RESERVE = 8

# Pedidos maximos por ciclo para confirmar GREEN/RED
SETTLE_MAX_REQUESTS = 8

# Sem resultado ao fim de X dias: fica SEM_DADOS
SETTLE_MAX_DAYS = 3

MAX_STORED_SIGNALS = 1000

TELEGRAM_MAX_LENGTH = 3500

NO_STATS_CACHE_MINUTES = 5

API_REQUESTS = 0
ANALYSIS_LIMIT_REACHED = False


# ============================================================
# PRE-LIVE
# ============================================================

MIN_PROBABILITY = 65.0
MAX_SIGNALS = 10

HISTORY_LIMIT = 30
SAMPLE_SIZE = 10
MIN_SAMPLE = 5
CACHE_HOURS = 24


# ============================================================
# LIVE - JANELA
# ============================================================

# 0 = todos os minutos do jogo
LIVE_ALL_MINUTES = True

LIVE_MIN_MINUTE = 1
LIVE_MAX_MINUTE = 90

# Nao analisar intervalo, prolongamento ou penaltis.
EXTRA_TIME_ENABLED = False


# ============================================================
# LIVE - GOLOS
# ============================================================

GOALS_ENABLED = True

GOALS_MINUTE_MIN = 15
GOALS_MINUTE_MAX = 85

# Estatisticas minimas para Mais 0.5 golos
GOALS_MIN_SHOTS = 9
GOALS_MIN_ON_TARGET = 3
GOALS_MIN_DANGEROUS = 25

# Mais 0.5 golos na parte em curso
GOALS_PERIOD_MIN_SHOTS = 4
GOALS_PERIOD_MIN_ON_TARGET = 2

# Na 2a parte os remates sao do jogo inteiro: exigir mais
GOALS_PERIOD_2H_MIN_SHOTS = 12
GOALS_PERIOD_2H_MIN_ON_TARGET = 4


# ============================================================
# LIVE - REMATES ENQUADRADOS
# ============================================================

SHOTS_ENABLED = True

SHOTS_MINUTE_MIN = 10
SHOTS_MINUTE_MAX = 85

# Mais 0.5
SHOTS_05_MIN_TOTAL_SHOTS = 6
SHOTS_05_MIN_ON_TARGET = 0
SHOTS_05_MIN_DANGEROUS = 15

# Mais 1.5
SHOTS_15_MIN_TOTAL_SHOTS = 10
SHOTS_15_MIN_ON_TARGET = 1
SHOTS_15_MIN_DANGEROUS = 25


# ============================================================
# LIVE - CARTOES
# ============================================================

CARDS_ENABLED = True

CARDS_MINUTE_MIN = 15
CARDS_MINUTE_MAX = 85

# Mais 0.5 cartoes
CARDS_05_MIN_FOULS = 12
CARDS_05_MIN_DANGEROUS = 20

# Mais 1.5 cartoes
CARDS_15_MIN_FOULS = 18
CARDS_15_MIN_DANGEROUS = 30

# Evitar sinais quando ja foi atingida a linha.
CARDS_IGNORE_RED_CARD = True


# ============================================================
# LIVE - CANTOS V3
# ============================================================

CORNERS_ENABLED = True

FIRST_HALF_MIN_CORNERS = 3
FIRST_HALF_MIN_SHOTS = 8
FIRST_HALF_MIN_ON_TARGET = 2
FIRST_HALF_MIN_DANGEROUS = 20
FIRST_HALF_MIN_TEAM_CORNERS = 1

SECOND_HALF_MIN_CORNERS = 2
SECOND_HALF_MIN_SHOTS = 12
SECOND_HALF_MIN_ON_TARGET = 3
SECOND_HALF_MIN_DANGEROUS = 35
SECOND_HALF_MIN_TEAM_CORNERS = 1

# Mantem as janelas originais dos cantos.
CORNER_FIRST_MINUTE = 38
CORNER_FIRST_MAX_MINUTE = 43
CORNER_SECOND_MINUTE = 80
CORNER_SECOND_MAX_MINUTE = 87


# ============================================================
# HTTP
# ============================================================

session = requests.Session()

session.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json",
    "User-Agent": "ALL-GREEN-DUO-V4/4.0"
})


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

        for key in (
            "value", "total", "count",
            "elapsed", "minute", "displayValue",
            "amount"
        ):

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


def unwrap_data(response):

    current = response

    for _ in range(8):

        if not isinstance(current, dict):
            break

        next_value = None

        for key in ("data", "response", "result"):

            value = current.get(key)

            if isinstance(value, (dict, list)):
                next_value = value
                break

        if next_value is None:
            break

        current = next_value

    return current


def normalized_name(value):

    text = str(value or "").lower().strip()

    text = text.replace("_", " ")
    text = text.replace("-", " ")

    return re.sub(r"\s+", " ", text)


# ============================================================
# EQUIPAS E JOGOS
# ============================================================

def get_team_object(match, side):

    value = match.get(f"{side}Team")

    return value if isinstance(value, dict) else {}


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
        "homeScore", "homeTeamScore",
        "homeGoals", "scoreHome",
        "home_score", "match_hometeam_score"
    ):

        if match.get(key) is not None:
            home = safe_int(match[key])
            break

    for key in (
        "awayScore", "awayTeamScore",
        "awayGoals", "scoreAway",
        "away_score", "match_awayteam_score"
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
        "kickoffUtc", "kickoff", "date",
        "startTime", "fixtureDate"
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

        except (ValueError, TypeError):
            continue

    return None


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
            print("API 401: chave nao autorizada.")
            return None

        if response.status_code == 403:
            print("API 403: acesso recusado.")
            return None

        if response.status_code == 429:

            print("API 429: limite de pedidos atingido.")

            ANALYSIS_LIMIT_REACHED = True

            return None

        if response.status_code >= 400:

            print(
                f"API ERRO {response.status_code}: "
                f"{response.text[:200]}"
            )

            return None

        data = response.json()

        if isinstance(data, dict):

            if data.get("success") is False:

                print(
                    "Erro API:",
                    data.get("error") or data.get("message")
                )

                return None

        return data

    except requests.RequestException as error:

        print("Erro API:", error)

        return None

    except ValueError:

        print("Resposta JSON invalida.")

        return None


# ============================================================
# ESTADO
# ============================================================

def load_state():

    if os.path.exists(STATE_FILE):

        try:

            with open(STATE_FILE, "r", encoding="utf-8") as file:
                state = json.load(file)

            if isinstance(state, dict):

                state.setdefault("sent", [])
                state.setdefault("history_cache", {})
                state.setdefault("unavailable_stats", {})

                return state

        except Exception as error:

            print("Erro ao ler estado:", error)

    return {
        "sent": [],
        "history_cache": {},
        "unavailable_stats": {}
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
            "message": "Atualizar memoria ALL GREEN DUO V4",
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

            print("Erro ao consultar memoria GitHub.")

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


# ============================================================
# CACHE
# ============================================================

def stats_cache_key(fixture_id):

    return str(fixture_id)


def stats_temporarily_unavailable(state, fixture_id):

    cache = state.setdefault("unavailable_stats", {})

    entry = cache.get(stats_cache_key(fixture_id))

    if not isinstance(entry, dict):
        return False

    age = time.time() - entry.get("timestamp", 0)

    if age < NO_STATS_CACHE_MINUTES * 60:
        return True

    cache.pop(stats_cache_key(fixture_id), None)

    return False


def mark_stats_unavailable(state, fixture_id, reason):

    cache = state.setdefault("unavailable_stats", {})

    cache[stats_cache_key(fixture_id)] = {
        "timestamp": time.time(),
        "reason": str(reason)[:150]
    }


def clean_cache(state):

    cache = state.setdefault("unavailable_stats", {})

    now = time.time()

    ttl = NO_STATS_CACHE_MINUTES * 60

    for key in list(cache):

        entry = cache[key]

        if not isinstance(entry, dict):

            cache.pop(key, None)

            continue

        if now - entry.get("timestamp", 0) >= ttl:

            cache.pop(key, None)


# ============================================================
# HISTORICO PRE-LIVE
# ============================================================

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


def balanced_frequency(home_values, away_values):

    home_probability = frequency(home_values)
    away_probability = frequency(away_values)

    if home_probability is None or away_probability is None:
        return None

    return (home_probability + away_probability) / 2


# ============================================================
# CANTOS HISTORICOS
# ============================================================

def get_match_corners(match):

    result = {
        "home": None,
        "away": None
    }

    def walk(obj):

        if isinstance(obj, list):

            for item in obj:
                walk(item)

            return

        if not isinstance(obj, dict):
            return

        for key, side in (
            ("homeCorners", "home"),
            ("homeTeamCorners", "home"),
            ("home_corners", "home"),
            ("awayCorners", "away"),
            ("awayTeamCorners", "away"),
            ("away_corners", "away")
        ):

            if obj.get(key) is not None:

                value = safe_int(obj[key])

                if value is not None:
                    result[side] = value

        name = normalized_name(
            obj.get("name")
            or obj.get("type")
            or obj.get("statistic")
            or obj.get("label")
            or ""
        )

        if "corner" in name or "canto" in name:

            for key in ("home", "homeValue", "home_value"):

                if obj.get(key) is not None:
                    result["home"] = safe_int(obj[key])
                    break

            for key in ("away", "awayValue", "away_value"):

                if obj.get(key) is not None:
                    result["away"] = safe_int(obj[key])
                    break

        for value in obj.values():

            if isinstance(value, (dict, list)):
                walk(value)

    walk(match.get("statistics") or match.get("stats") or {})

    if result["home"] is None or result["away"] is None:
        return None

    return result["home"] + result["away"]


# ============================================================
# MERCADOS PRE-LIVE
# ============================================================

def market_probability(home_sample, away_sample):

    markets = {}

    if not home_sample or not away_sample:
        return markets

    markets["Mais de 1.5 golos"] = balanced_frequency(
        [x["total"] >= 2 for x in home_sample],
        [x["total"] >= 2 for x in away_sample]
    )

    markets["Mais de 2.5 golos"] = balanced_frequency(
        [x["total"] >= 3 for x in home_sample],
        [x["total"] >= 3 for x in away_sample]
    )

    markets["Menos de 3.5 golos"] = balanced_frequency(
        [x["total"] <= 3 for x in home_sample],
        [x["total"] <= 3 for x in away_sample]
    )

    markets["Ambas marcam - SIM"] = balanced_frequency(
        [
            x["home"] >= 1 and x["away"] >= 1
            for x in home_sample
        ],
        [
            x["home"] >= 1 and x["away"] >= 1
            for x in away_sample
        ]
    )

    markets["Ambas marcam - NAO"] = balanced_frequency(
        [
            x["home"] == 0 or x["away"] == 0
            for x in home_sample
        ],
        [
            x["home"] == 0 or x["away"] == 0
            for x in away_sample
        ]
    )

    markets["Vitoria casa"] = balanced_frequency(
        [x["home"] > x["away"] for x in home_sample],
        [x["home"] < x["away"] for x in away_sample]
    )

    markets["Empate"] = balanced_frequency(
        [x["home"] == x["away"] for x in home_sample],
        [x["home"] == x["away"] for x in away_sample]
    )

    markets["Vitoria visitante"] = balanced_frequency(
        [x["away"] > x["home"] for x in away_sample],
        [x["away"] < x["home"] for x in home_sample]
    )

    markets["1X"] = balanced_frequency(
        [x["home"] >= x["away"] for x in home_sample],
        [x["away"] <= x["home"] for x in away_sample]
    )

    markets["X2"] = balanced_frequency(
        [x["away"] >= x["home"] for x in away_sample],
        [x["home"] <= x["away"] for x in home_sample]
    )

    home_corners = [
        get_match_corners(x["raw"])
        for x in home_sample
    ]

    away_corners = [
        get_match_corners(x["raw"])
        for x in away_sample
    ]

    valid_home = [x for x in home_corners if x is not None]
    valid_away = [x for x in away_corners if x is not None]

    if len(valid_home) >= MIN_SAMPLE and len(valid_away) >= MIN_SAMPLE:

        for line in (7.5, 8.5, 9.5, 10.5):

            markets[f"Mais de {line} cantos"] = balanced_frequency(
                [x > line for x in valid_home],
                [x > line for x in valid_away]
            )

    return markets


# ============================================================
# FIXTURES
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


def is_not_started(match):

    status = str(
        match.get("matchStatus")
        or match.get("status")
        or match.get("state")
        or ""
    ).upper()

    period = str(match.get("matchPeriod") or "").upper()

    if period not in ("", "NOT_STARTED", "NONE"):
        return False

    if any(x in status for x in (
        "FINISHED", "FULL_TIME", "FT",
        "LIVE", "INPLAY", "IN_PLAY",
        "HALFTIME", "HT", "FIRST_HALF",
        "SECOND_HALF", "POSTPONED", "CANCELLED"
    )):
        return False

    dt = kickoff_datetime(match)

    return dt is not None and dt > datetime.now(timezone.utc)


def analyse_fixture(fixture, state):

    fixture_id = get_fixture_id(fixture)

    home_id = get_team_id(fixture, "home")
    away_id = get_team_id(fixture, "away")

    if not fixture_id or not home_id or not away_id:
        return None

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

    if len(home_sample) < MIN_SAMPLE or len(away_sample) < MIN_SAMPLE:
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

    eligible.sort(key=lambda x: x[1], reverse=True)

    market, probability = eligible[0]

    kickoff = kickoff_datetime(fixture)

    return {
        "fixture_id": fixture_id,
        "home": get_team_name(fixture, "home"),
        "away": get_team_name(fixture, "away"),
        "kickoff": (
            kickoff.astimezone(LISBON).strftime("%H:%M")
            if kickoff else "N/D"
        ),
        "market": market,
        "probability": round(probability, 1),
        "home_sample": len(home_sample),
        "away_sample": len(away_sample)
    }


# ============================================================
# PRE-LIVE RANKING
# ============================================================

def rank_signals(signals):

    signals.sort(
        key=lambda x: (
            x["probability"],
            min(x["home_sample"], x["away_sample"]),
            -abs(x["home_sample"] - x["away_sample"])
        ),
        reverse=True
    )

    return signals[:MAX_SIGNALS]


def pre_live_key(signal):

    return (
        f'{portugal_date()}_PRE_'
        f'{signal["fixture_id"]}_{signal["market"]}'
    )


def run_pre_live(state):

    print("\n" + "=" * 58)
    print("ALL GREEN PRE-LIVE V4 - TOP 10")
    print("=" * 58)

    fixtures = get_fixtures()

    upcoming = [
        x for x in fixtures
        if is_not_started(x)
    ]

    print(f"Jogos por iniciar: {len(upcoming)}")

    signals = []

    for index, fixture in enumerate(upcoming, start=1):

        if ANALYSIS_LIMIT_REACHED:
            break

        print(
            f"\n[{index}/{len(upcoming)}] "
            f"{get_team_name(fixture, 'home')} - "
            f"{get_team_name(fixture, 'away')}"
        )

        signal = analyse_fixture(fixture, state)

        if signal:
            signals.append(signal)

            print(
                f"SINAL: {signal['market']} "
                f"| {signal['probability']}%"
            )

        else:
            print("Sem sinal.")

        if index % 5 == 0:
            save_state(state)

    ranked = rank_signals(signals)

    sent = set(state.get("sent", []))

    new_signals = [
        x for x in ranked
        if pre_live_key(x) not in sent
    ]

    print("\nRESUMO PRE-LIVE")
    print(f"Jogos analisados: {len(upcoming)}")
    print(f"Sinais elegiveis: {len(signals)}")
    print(f"TOP 10: {len(ranked)}")

    if not new_signals:
        print("Sem novos sinais PRE-LIVE.")
        return

    message = (
        "<b>🟢 ALL GREEN PRE-LIVE V4 - TOP 10</b>\n"
        f"Data: {portugal_date()}\n"
        f"Frequencia minima: {MIN_PROBABILITY}%\n\n"
    )

    for position, signal in enumerate(new_signals, start=1):

        message += (
            f"<b>#{position} "
            f"{html.escape(signal['home'])} - "
            f"{html.escape(signal['away'])}</b>\n"
            f"Hora: {signal['kickoff']}\n"
            f"Mercado: <b>{html.escape(signal['market'])}</b>\n"
            f"Frequencia: <b>{signal['probability']}%</b>\n"
            f"Amostra: {signal['home_sample']} casa / "
            f"{signal['away_sample']} fora\n\n"
        )

    message += (
        "<i>Frequencias historicas, "
        "nao garantias de resultado.</i>"
    )

    if telegram_send(message):

        for signal in new_signals:
            sent.add(pre_live_key(signal))
            record_signal(state, pre_live_key(signal), signal, "PRE")

        state["sent"] = sorted(sent)

        save_state(state)


# ============================================================
# LIVE - MINUTO E PERIODO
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

    for value in (
        match.get("matchMinute"),
        match.get("matchStatus"),
        match.get("match_status")
    ):

        if value is None:
            continue

        found = re.match(r"^(\d+)", str(value).strip())

        if found:
            return int(found.group(1))

    return None


def get_live_period(match):

    clock = match.get("clock")

    if not isinstance(clock, dict):
        clock = {}

    return str(
        match.get("matchPeriod")
        or match.get("match_period")
        or clock.get("period")
        or ""
    ).upper().strip()


def is_live_match(match):

    minute = get_live_minute(match)
    period = get_live_period(match)

    status = str(
        match.get("matchStatus")
        or match.get("status")
        or match.get("state")
        or ""
    ).upper()

    if minute is None:
        return False

    if any(x in status for x in (
        "FINISHED", "FULL_TIME", "CANCELLED",
        "POSTPONED", "ABANDONED", "SUSPENDED"
    )):
        return False

    if period in (
        "NOT_STARTED", "HALF_TIME",
        "EXTRA_TIME", "PENALTIES", "FINISHED"
    ):
        return False

    if not EXTRA_TIME_ENABLED and minute > 90:
        return False

    return 1 <= minute <= 110


def live_window(match):

    minute = get_live_minute(match)
    period = get_live_period(match)

    if minute is None:
        return None

    if period in ("FIRST_HALF", "") and minute <= 45:
        return "1H"

    if period in ("SECOND_HALF", "") and minute >= 46:
        return "2H"

    return None


def live_allowed_minute(minute):

    if LIVE_ALL_MINUTES:

        return (
            LIVE_MIN_MINUTE
            <= minute
            <= LIVE_MAX_MINUTE
        )

    return False


# ============================================================
# LIVE - ESTATISTICAS
# ============================================================

STAT_ALIASES = {
    "shots": (
        "total shots", "shots", "shots total",
        "total attempts", "attempts"
    ),
    "shots_on": (
        "shots on target", "shot on target",
        "shots on goal", "shot on goal",
        "on target", "on goal"
    ),
    "shots_off": (
        "shots off target", "shot off target",
        "off target", "off goal"
    ),
    "corners": (
        "corner kicks", "corners", "corner",
        "cantos"
    ),
    "dangerous": (
        "dangerous attacks", "dangerous attack",
        "attacks dangerous"
    ),
    "yellow": (
        "yellow cards", "yellow card",
        "yellow"
    ),
    "red": (
        "red cards", "red card",
        "red"
    ),
    "fouls": (
        "fouls", "total fouls"
    )
}


def classify_stat(name):

    name = normalized_name(name)

    for category, aliases in STAT_ALIASES.items():

        if name in aliases:
            return category

    return None


def parse_statistics(response):

    data = unwrap_data(response)

    totals = {
        "shots": [],
        "shots_on": [],
        "shots_off": [],
        "corners": [],
        "dangerous": [],
        "yellow": [],
        "red": [],
        "fouls": []
    }

    sides = {
        "home": {},
        "away": {}
    }

    def add(category, value):

        if category not in totals:
            return

        number = safe_int(value)

        if number is not None and number >= 0:
            totals[category].append(number)

    def walk(obj, side=None):

        if isinstance(obj, list):

            for item in obj:
                walk(item, side)

            return

        if not isinstance(obj, dict):
            return

        # Estatisticas por equipa.
        for key, value in obj.items():

            key_name = normalized_name(key)

            if key_name in ("home", "hometeam", "home team"):

                walk(value, "home")

            elif key_name in ("away", "awayteam", "away team"):

                walk(value, "away")

        name = (
            obj.get("type")
            or obj.get("name")
            or obj.get("statistic")
            or obj.get("label")
            or obj.get("description")
            or obj.get("key")
        )

        category = classify_stat(name) if name else None

        if category:

            home_value = None
            away_value = None

            for key in ("home", "homeValue", "home_value"):

                if obj.get(key) is not None:
                    home_value = safe_int(obj[key])
                    break

            for key in ("away", "awayValue", "away_value"):

                if obj.get(key) is not None:
                    away_value = safe_int(obj[key])
                    break

            if home_value is not None and away_value is not None:

                sides["home"][category] = max(
                    sides["home"].get(category, 0),
                    home_value
                )

                sides["away"][category] = max(
                    sides["away"].get(category, 0),
                    away_value
                )

                add(category, home_value + away_value)

            else:

                value = None

                for key in (
                    "value", "total", "count",
                    "displayValue", "amount"
                ):

                    if obj.get(key) is not None:
                        value = obj[key]
                        break

                if value is not None:

                    number = safe_int(value)

                    if number is not None:

                        if side:
                            sides[side][category] = max(
                                sides[side].get(category, 0),
                                number
                            )

                        add(category, number)

        # Campos diretos, quando existem.
        for key, value in obj.items():

            category = classify_stat(key)

            if category:
                number = safe_int(value)

                if side and number is not None and number >= 0:
                    sides[side][category] = max(
                        sides[side].get(category, 0),
                        number
                    )

                add(category, value)

        for value in obj.values():

            if isinstance(value, (dict, list)):
                walk(value, side)

    walk(data)

    result = {}

    for category, values in totals.items():

        result[category] = max(values) if values else None

        home = sides["home"].get(category)
        away = sides["away"].get(category)

        if home is not None and away is not None:
            result[category] = home + away

    if result["shots"] is None:

        if (
            result["shots_on"] is not None
            and result["shots_off"] is not None
        ):

            result["shots"] = (
                result["shots_on"] + result["shots_off"]
            )

    # Cantos individuais por equipa.
    home_corners = sides["home"].get("corners")
    away_corners = sides["away"].get("corners")

    result["corners_home"] = home_corners
    result["corners_away"] = away_corners

    if home_corners is not None and away_corners is not None:

        result["corners"] = home_corners + away_corners

    return result


def get_live_statistics(fixture_id, state):

    if stats_temporarily_unavailable(state, fixture_id):
        return None

    response = api_get(
        f"/fixtures/{fixture_id}/statistics"
    )

    if response is None:
        return None

    stats = parse_statistics(response)

    if not any(
        stats.get(key) is not None
        for key in (
            "shots", "shots_on", "corners",
            "yellow", "red", "fouls"
        )
    ):

        mark_stats_unavailable(
            state,
            fixture_id,
            "Sem estatisticas reconhecidas"
        )

        return None

    return stats


# ============================================================
# LIVE - EVENTOS E GOLOS POR PARTE
# ============================================================

def get_match_events(fixture_id):

    response = api_get(
        f"/fixtures/{fixture_id}/events"
    )

    if response is None:
        return None

    return extract_list(unwrap_data(response))


def event_minute(event):

    for key in (
        "minute", "elapsed", "time",
        "matchMinute", "eventMinute"
    ):

        value = event.get(key)

        if isinstance(value, dict):
            value = value.get("elapsed") or value.get("minute")

        parsed = safe_int(value)

        if parsed is not None:
            return parsed

    return None


def event_text(event):

    # Nao usa nomes de jogadores (ex.: "Golovin" nao e golo)
    return normalized_name(" ".join(
        str(event.get(key) or "")
        for key in ("type", "eventType", "detail", "card", "info")
    ))


def count_period_goals(events, window, total_score):

    if not isinstance(events, list):
        return None

    period_count = 0
    all_goals = 0

    for event in events:

        if not isinstance(event, dict):
            continue

        text = event_text(event)

        if not re.search(r"\b(goal|golo|scored|goalscored)\b", text):
            continue

        if re.search(r"disallowed|cancel|missed|\bkick\b|\bvar\b", text):
            continue

        all_goals += 1

        minute = event_minute(event)

        if minute is None:
            return None

        if (window == "1H" and minute <= 45) or (
            window == "2H" and minute > 45
        ):
            period_count += 1

    # Eventos incompletos face ao resultado: nao confiar
    if all_goals < total_score:
        return None

    return period_count


# ============================================================
# LIVE - CONTAGEM DE CARTOES
# ============================================================

def count_cards_from_events(events):

    yellow = 0
    red = 0

    for event in events or []:

        if not isinstance(event, dict):
            continue

        text = event_text(event)

        if re.search(r"second yellow|yellow ?red", text):
            red += 1

        elif "yellow" in text or "amarelo" in text:
            yellow += 1

        elif re.search(r"\bred\b|redcard|vermelho", text):
            red += 1

    return {"yellow": yellow, "red": red}


def get_card_total(stats, events):

    # Sem amarelos nas estatisticas nao ha forma segura
    # de saber se a linha ja foi batida.
    if stats.get("yellow") is None:
        return None

    from_events = count_cards_from_events(events)

    yellow = max(stats["yellow"], from_events["yellow"])
    red = max(stats.get("red") or 0, from_events["red"])

    return {"yellow": yellow, "red": red, "total": yellow + red}


# ============================================================
# LIVE - AVALIACAO GOLOS
# ============================================================

def evaluate_goals(match, stats, events, window):

    if not GOALS_ENABLED:
        return []

    minute = get_live_minute(match)

    if minute is None:
        return []

    if not GOALS_MINUTE_MIN <= minute <= GOALS_MINUTE_MAX:
        return []

    shots = stats.get("shots")
    shots_on = stats.get("shots_on")
    dangerous = stats.get("dangerous")

    home_score, away_score = get_score(match)

    if home_score is None or away_score is None:
        return []

    total_score = home_score + away_score

    signals = []

    # --------------------------------------------------------
    # MERCADO 1 - MAIS 0.5 GOLOS NO JOGO
    # --------------------------------------------------------

    if total_score == 0:

        if (
            shots is not None
            and shots_on is not None
            and shots >= GOALS_MIN_SHOTS
            and shots_on >= GOALS_MIN_ON_TARGET
            and (
                dangerous is None
                or dangerous >= GOALS_MIN_DANGEROUS
            )
        ):

            signals.append({
                "market": "Mais de 0.5 golos no jogo",
                "engine": "GOLOS",
                "reason": (
                    "Jogo 0-0 com atividade ofensiva suficiente."
                )
            })

    # --------------------------------------------------------
    # MERCADO 2 - MAIS 0.5 GOLOS NA PARTE EM CURSO
    # --------------------------------------------------------

    # Com 0-0 na 2a parte e a mesma aposta que o mercado 1
    same_bet = window == "2H" and total_score == 0

    if window and not same_bet:

        period_goals = count_period_goals(
            events,
            window,
            total_score
        )

        if window == "1H":
            min_shots = GOALS_PERIOD_MIN_SHOTS
            min_target = GOALS_PERIOD_MIN_ON_TARGET
            part = "1a"
        else:
            min_shots = GOALS_PERIOD_2H_MIN_SHOTS
            min_target = GOALS_PERIOD_2H_MIN_ON_TARGET
            part = "2a"

        if (
            period_goals == 0
            and shots is not None
            and shots_on is not None
            and shots >= min_shots
            and shots_on >= min_target
        ):

            signals.append({
                "market": f"Mais de 0.5 golos na {part} parte",
                "engine": "GOLOS",
                "reason": (
                    "Sem golos nesta parte e com remates "
                    "enquadrados suficientes."
                )
            })

    return signals


# ============================================================
# LIVE - AVALIACAO REMATES ENQUADRADOS
# ============================================================

def evaluate_shots(match, stats):

    if not SHOTS_ENABLED:
        return []

    minute = get_live_minute(match)

    if minute is None:
        return []

    if not SHOTS_MINUTE_MIN <= minute <= SHOTS_MINUTE_MAX:
        return []

    shots = stats.get("shots")
    shots_on = stats.get("shots_on")
    dangerous = stats.get("dangerous")

    if shots is None or shots_on is None:
        return []

    signals = []

    # Mais 0.5
    # So sinalizar se a linha ainda nao foi atingida.

    if (
        shots_on == 0
        and shots >= SHOTS_05_MIN_TOTAL_SHOTS
        and (
            dangerous is None
            or dangerous >= SHOTS_05_MIN_DANGEROUS
        )
    ):

        signals.append({
            "market": "Mais de 0.5 remates enquadrados",
            "engine": "REMATES",
            "reason": (
                "Volume de remates e pressao ofensiva."
            )
        })

    # Mais 1.5
    # So sinalizar quando existem no maximo 1 remate.

    if (
        shots_on <= 1
        and shots >= SHOTS_15_MIN_TOTAL_SHOTS
        and (
            dangerous is None
            or dangerous >= SHOTS_15_MIN_DANGEROUS
        )
    ):

        signals.append({
            "market": "Mais de 1.5 remates enquadrados",
            "engine": "REMATES",
            "reason": (
                "Volume ofensivo elevado e linha ainda por atingir."
            )
        })

    return signals


# ============================================================
# LIVE - AVALIACAO CARTOES
# ============================================================

def evaluate_cards(match, stats, events):

    if not CARDS_ENABLED:
        return []

    minute = get_live_minute(match)

    if minute is None:
        return []

    if not CARDS_MINUTE_MIN <= minute <= CARDS_MINUTE_MAX:
        return []

    cards = get_card_total(stats, events)

    if cards is None:
        return []

    if CARDS_IGNORE_RED_CARD and cards["red"] > 0:
        return []

    fouls = stats.get("fouls")
    dangerous = stats.get("dangerous")

    if fouls is None:
        return []

    signals = []

    # Mais 0.5 cartoes
    if (
        cards["total"] == 0
        and fouls >= CARDS_05_MIN_FOULS
        and (
            dangerous is None
            or dangerous >= CARDS_05_MIN_DANGEROUS
        )
    ):

        signals.append({
            "market": "Mais de 0.5 cartoes",
            "engine": "CARTOES",
            "reason": (
                "Numero de faltas e intensidade do encontro."
            )
        })

    # Mais 1.5 cartoes
    if (
        cards["total"] <= 1
        and fouls >= CARDS_15_MIN_FOULS
        and (
            dangerous is None
            or dangerous >= CARDS_15_MIN_DANGEROUS
        )
    ):

        signals.append({
            "market": "Mais de 1.5 cartoes",
            "engine": "CARTOES",
            "reason": (
                "Elevado numero de faltas e intensidade."
            )
        })

    return signals


# ============================================================
# LIVE - AVALIACAO CANTOS V3
# ============================================================

def evaluate_corners(match, stats, window):

    if not CORNERS_ENABLED:
        return None

    minute = get_live_minute(match)

    if minute is None:
        return None

    if window == "1H":

        if not CORNER_FIRST_MINUTE <= minute <= CORNER_FIRST_MAX_MINUTE:
            return None

        min_corners = FIRST_HALF_MIN_CORNERS
        min_shots = FIRST_HALF_MIN_SHOTS
        min_target = FIRST_HALF_MIN_ON_TARGET
        min_dangerous = FIRST_HALF_MIN_DANGEROUS
        min_team_corners = FIRST_HALF_MIN_TEAM_CORNERS

    elif window == "2H":

        if not CORNER_SECOND_MINUTE <= minute <= CORNER_SECOND_MAX_MINUTE:
            return None

        min_corners = SECOND_HALF_MIN_CORNERS
        min_shots = SECOND_HALF_MIN_SHOTS
        min_target = SECOND_HALF_MIN_ON_TARGET
        min_dangerous = SECOND_HALF_MIN_DANGEROUS
        min_team_corners = SECOND_HALF_MIN_TEAM_CORNERS

    else:
        return None

    corners = stats.get("corners")
    home_corners = stats.get("corners_home")
    away_corners = stats.get("corners_away")

    shots = stats.get("shots")
    shots_on = stats.get("shots_on")
    dangerous = stats.get("dangerous")

    # Validacao individual obrigatoria.
    if home_corners is None or away_corners is None:
        return None

    if home_corners < min_team_corners:
        return None

    if away_corners < min_team_corners:
        return None

    if corners is None:
        return None

    if corners != home_corners + away_corners:
        return None

    if shots is None or shots_on is None:
        return None

    if corners < min_corners:
        return None

    if shots < min_shots:
        return None

    if shots_on < min_target:
        return None

    if dangerous is not None and dangerous < min_dangerous:
        return None

    return {
        "market": (
            "Mais de 0.5 cantos na "
            f"{'1a' if window == '1H' else '2a'} parte"
        ),
        "engine": "CANTOS",
        "reason": (
            f"Cantos casa {home_corners}, "
            f"fora {away_corners}."
        ),
        "corners": corners,
        "corners_home": home_corners,
        "corners_away": away_corners
    }


# ============================================================
# IDENTIFICACAO DE SINAIS
# ============================================================

def live_signal_key(signal):

    return (
        f'{portugal_date()}_LIVE_'
        f'{signal["fixture_id"]}_'
        f'{signal["engine"]}_'
        f'{signal["market"]}'
    )


def build_live_signal(match, data):

    home_score, away_score = get_score(match)

    if home_score is None:
        home_score = 0

    if away_score is None:
        away_score = 0

    signal = {
        "fixture_id": get_fixture_id(match),
        "home": get_team_name(match, "home"),
        "away": get_team_name(match, "away"),
        "minute": get_live_minute(match),
        "period": get_live_period(match),
        "score": f"{home_score}-{away_score}",
        "engine": data["engine"],
        "market": data["market"],
        "reason": data.get("reason", "")
    }

    for key in (
        "corners",
        "corners_home",
        "corners_away"
    ):

        if key in data:
            signal[key] = data[key]

    return signal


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


def send_live_signal(signal, state):

    sent = set(state.get("sent", []))

    key = live_signal_key(signal)

    if key in sent:
        return True

    engine_titles = {
        "GOLOS": "⚽ LIVE GOLOS",
        "REMATES": "🎯 LIVE REMATES ENQUADRADOS",
        "CARTOES": "🟨 LIVE CARTOES",
        "CANTOS": "🚩 LIVE CANTOS"
    }

    title = engine_titles.get(
        signal["engine"],
        "LIVE"
    )

    message = (
        f"<b>🟢 ALL GREEN DUO V4</b>\n"
        f"<b>{title}</b>\n\n"
        f'<b>{html.escape(signal["home"])} - '
        f'{html.escape(signal["away"])}</b>\n\n'
        f'Minuto: <b>{signal["minute"]}</b>\n'
        f'Resultado: <b>{signal["score"]}</b>\n'
        f'Mercado: <b>{html.escape(signal["market"])}</b>\n\n'
        f'Validacao: {html.escape(signal["reason"])}\n'
    )

    if signal["engine"] == "CANTOS":

        message += (
            f'\nCantos totais: <b>{signal.get("corners")}</b>\n'
            f'Cantos casa: <b>{signal.get("corners_home")}</b>\n'
            f'Cantos visitante: <b>{signal.get("corners_away")}</b>\n'
        )

    message += (
        "\n<i>Sinal estatistico. "
        "Nao representa garantia de resultado.</i>"
    )

    print(
        f"TELEGRAM: {signal['engine']} | "
        f"{signal['home']} - {signal['away']} | "
        f"{signal['market']}"
    )

    if not telegram_send(message):
        return False

    sent.add(key)

    record_signal(state, key, signal, signal["engine"])

    state["sent"] = sorted(sent)

    save_state(state)

    return True


# ============================================================
# REGISTO GREEN / RED
# ============================================================

def record_signal(state, key, signal, engine):

    records = state.setdefault("signals", [])

    if any(r.get("key") == key for r in records):
        return

    records.append({
        "key": key,
        "date": portugal_date(),
        "fixture_id": str(signal["fixture_id"]),
        "game": f'{signal["home"]} - {signal["away"]}',
        "engine": engine,
        "market": signal["market"],
        "minute": signal.get("minute"),
        "score": signal.get("score"),
        "corners": signal.get("corners"),
        "result": "PENDENTE"
    })

    del records[:-MAX_STORED_SIGNALS]


def match_status_words(match):

    return {
        str(match.get(key) or "").upper().strip()
        for key in ("matchStatus", "status", "state", "matchPeriod")
    }


def over_line(value, market):

    line = float(re.search(r"\d+\.\d+", market).group(0))

    return "GREEN" if value > line else "RED"


def judge_score_market(market, home, away):

    total = home + away

    checks = {
        "Ambas marcam - SIM": home > 0 and away > 0,
        "Ambas marcam - NAO": home == 0 or away == 0,
        "Vitoria casa": home > away,
        "Empate": home == away,
        "Vitoria visitante": away > home,
        "1X": home >= away,
        "X2": away >= home
    }

    if market in checks:
        return "GREEN" if checks[market] else "RED"

    if market.startswith("Menos de 3.5 golos"):
        return "GREEN" if total <= 3 else "RED"

    return over_line(total, market)


def settle_record(record, match, get_stats, get_events):

    """Devolve GREEN, RED ou None (ainda sem resposta)."""

    words = match_status_words(match)

    finished = bool(words & {
        "FINISHED", "FULL_TIME", "FULLTIME", "FT", "AET", "PEN"
    })

    half_time = bool(words & {"HALF_TIME", "HALFTIME", "HT"})

    market = record["market"]
    home, away = get_score(match)

    # Mercados da 1a parte
    if "1a parte" in market:

        if "golos" in market:

            if half_time and home is not None and away is not None:
                return "GREEN" if home + away > 0 else "RED"

            if finished and home is not None and away is not None:

                goals = count_period_goals(
                    get_events(), "1H", home + away
                )

                if goals is not None:
                    return "GREEN" if goals > 0 else "RED"

        elif half_time and record.get("corners") is not None:

            corners = (get_stats() or {}).get("corners")

            if corners is not None:
                return "GREEN" if corners > record["corners"] else "RED"

        return None

    if not finished:
        return None

    if "remates enquadrados" in market:

        value = (get_stats() or {}).get("shots_on")

        return None if value is None else over_line(value, market)

    if "cartoes" in market:

        stats = get_stats() or {}

        if stats.get("yellow") is None:
            return None

        return over_line(stats["yellow"] + (stats.get("red") or 0), market)

    if "cantos" in market:

        corners = (get_stats() or {}).get("corners")

        if corners is None:
            return None

        if "2a parte" in market:

            if record.get("corners") is None:
                return None

            return "GREEN" if corners > record["corners"] else "RED"

        return over_line(corners, market)

    if home is None or away is None:
        return None

    # Golos na 2a parte: nao havia golos nessa parte no sinal
    if "2a parte" in market:

        before = sum(int(x) for x in record["score"].split("-"))

        return "GREEN" if home + away > before else "RED"

    return judge_score_market(market, home, away)


def results_summary(state):

    table = {}

    for record in state.get("signals", []):

        if record["result"] not in ("GREEN", "RED"):
            continue

        name = f'{record["engine"]} | {record["market"]}'
        row = table.setdefault(name, [0, 0])
        row[0 if record["result"] == "GREEN" else 1] += 1

    lines = []

    for name, (green, red) in sorted(table.items()):

        lines.append(
            f"{name}: {green} GREEN / {red} RED "
            f"({100 * green / (green + red):.0f}%)"
        )

    return "\n".join(lines)


def settle_signals(state):

    pending = [
        r for r in state.setdefault("signals", [])
        if r["result"] == "PENDENTE"
    ]

    if not pending:
        return

    print(f"\nREGISTO: {len(pending)} sinais por confirmar.")

    start = API_REQUESTS
    cache = {}
    new_results = []
    today = portugal_now().date()

    def cached(endpoint):

        if endpoint not in cache:

            if API_REQUESTS - start >= SETTLE_MAX_REQUESTS:
                return None

            cache[endpoint] = api_get(endpoint)

        return cache[endpoint]

    for record in pending:

        signal_date = datetime.strptime(record["date"], "%Y-%m-%d").date()
        response = cached(f'/fixtures/date/{record["date"]}')

        match = next(
            (
                m for m in extract_list(response)
                if isinstance(m, dict)
                and get_fixture_id(m) == record["fixture_id"]
            ),
            None
        )

        base = f'/fixtures/{record["fixture_id"]}'

        def get_stats():
            data = cached(base + "/statistics")
            return None if data is None else parse_statistics(data)

        def get_events():
            data = cached(base + "/events")
            return None if data is None else extract_list(unwrap_data(data))

        result = None

        if match is not None:

            if match_status_words(match) & {
                "CANCELLED", "POSTPONED", "ABANDONED"
            }:
                result = "SEM_DADOS"

            else:
                result = settle_record(record, match, get_stats, get_events)

        if result is None and (today - signal_date).days >= SETTLE_MAX_DAYS:
            result = "SEM_DADOS"

        if result:

            record["result"] = result
            new_results.append(record)
            print(f'{result}: {record["game"]} | {record["market"]}')

    if not new_results:
        print("Ainda sem resultados novos.")
        return

    icons = {"GREEN": "✅", "RED": "❌", "SEM_DADOS": "➖"}

    message = "<b>📊 RESULTADOS</b>\n\n" + "\n".join(
        f'{icons[r["result"]]} {html.escape(r["game"])}: '
        f'{html.escape(r["market"])}'
        for r in new_results[:25]
    )

    summary = results_summary(state)

    if summary:
        message += "\n\n<b>Acumulado</b>\n" + html.escape(summary)

    telegram_send(message[:TELEGRAM_MAX_LENGTH])

    save_state(state)


# ============================================================
# MOTOR LIVE - ANALISE COMPLETA
# ============================================================

def scan_live(state):

    print("\n" + "=" * 60)
    print("          ALL GREEN DUO V4 - LIVE")
    print("=" * 60)

    fixtures_response = api_get("/fixtures/live")

    if fixtures_response is None:
        print("Nao foi possivel obter jogos LIVE.")
        return

    fixtures = [
        x for x in extract_list(fixtures_response)
        if isinstance(x, dict)
    ]

    print(f"Jogos LIVE recebidos: {len(fixtures)}")
    print(f"Limite de analise: {MAX_LIVE_FIXTURES}")

    fixtures = fixtures[:MAX_LIVE_FIXTURES]

    checked = 0
    signals_found = 0
    no_stats = 0
    outside_window = 0

    already_sent = 0
    sample_shown = False

    for index, match in enumerate(fixtures, start=1):

        if ANALYSIS_LIMIT_REACHED:
            break

        if API_REQUESTS >= MAX_API_REQUESTS - PRE_LIVE_RESERVE:
            print("\nLIVE parado: reserva de pedidos para o PRE-LIVE.")
            break

        if not is_live_match(match):
            continue

        minute = get_live_minute(match)

        if minute is None or not live_allowed_minute(minute):
            outside_window += 1
            continue

        fixture_id = get_fixture_id(match)

        if not fixture_id:
            continue

        print(
            f"\n[{index}/{len(fixtures)}] "
            f"{get_team_name(match, 'home')} - "
            f"{get_team_name(match, 'away')} "
            f"| {minute}'"
        )

        # Evita pedidos repetidos quando todos os motores
        # deste jogo ja emitiram sinais.
        stats = get_live_statistics(
            fixture_id,
            state
        )

        if stats is None:

            no_stats += 1

            print("Estatisticas indisponiveis.")

            continue

        checked += 1

        print(
            "ESTATISTICAS:",
            f"Remates={stats.get('shots')}",
            f"Baliza={stats.get('shots_on')}",
            f"Cantos={stats.get('corners')}",
            f"Cartoes amarelos={stats.get('yellow')}",
            f"Cartoes vermelhos={stats.get('red')}",
            f"Faltas={stats.get('fouls')}",
            f"Ataques perigosos={stats.get('dangerous')}"
        )

        window = live_window(match)

        candidates = []

        candidates.extend(
            evaluate_shots(match, stats)
        )

        corner = evaluate_corners(
            match,
            stats,
            window
        )

        if corner:
            candidates.append(corner)

        goals_need_events = (
            GOALS_ENABLED
            and GOALS_MINUTE_MIN <= minute <= GOALS_MINUTE_MAX
            and (stats.get("shots_on") or 0) >= GOALS_PERIOD_MIN_ON_TARGET
        )

        cards_need_events = (
            CARDS_ENABLED
            and CARDS_MINUTE_MIN <= minute <= CARDS_MINUTE_MAX
            and stats.get("yellow") is not None
            and (stats.get("fouls") or 0) >= CARDS_05_MIN_FOULS
        )

        events = None

        if goals_need_events or cards_need_events:

            events = get_match_events(fixture_id)

            # Diagnostico: mostra um evento que nao seja golo
            other = next(
                (
                    e for e in events or []
                    if isinstance(e, dict)
                    and normalized_name(e.get("type")) != "goal"
                ),
                None
            )

            if other and not sample_shown:
                print(
                    "AMOSTRA EVENTO:",
                    json.dumps(other, ensure_ascii=False)[:900]
                )
                sample_shown = True

        candidates.extend(
            evaluate_cards(match, stats, events)
        )

        candidates.extend(
            evaluate_goals(match, stats, events, window)
        )

        for candidate in candidates:

            signal = build_live_signal(
                match,
                candidate
            )

            key = live_signal_key(signal)

            if key in set(state.get("sent", [])):

                already_sent += 1

                continue

            signals_found += 1

            print(
                f"SINAL {signal['engine']}: "
                f"{signal['market']}"
            )

            send_live_signal(
                signal,
                state
            )

            time.sleep(0.5)

        if index % 5 == 0:
            save_state(state)

    print("\nRESUMO LIVE V4")
    print(f"Jogos recebidos: {len(fixtures)}")
    print(f"Jogos com estatisticas: {checked}")
    print(f"Jogos sem estatisticas: {no_stats}")
    print(f"Jogos fora da janela: {outside_window}")
    print(f"Sinais encontrados: {signals_found}")
    print(f"Sinais anteriormente enviados: {already_sent}")


# ============================================================
# CONFIGURACAO
# ============================================================

def validate_configuration():

    print("\nVERIFICACAO DA CONFIGURACAO")

    if not API_KEY:

        print("ERRO: GOAL_API_KEY nao configurada.")

        return False

    if API_KEY.startswith("Bearer "):

        print("ERRO: utiliza apenas a chave API.")

        return False

    print("GOAL API KEY: configurada.")

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:

        print("AVISO: Telegram nao configurado.")

    else:

        print("TELEGRAM: configurado.")

    return True


# ============================================================
# EXECUCAO PRINCIPAL
# ============================================================

def run_cycle():

    global API_REQUESTS
    global ANALYSIS_LIMIT_REACHED

    API_REQUESTS = 0
    ANALYSIS_LIMIT_REACHED = False

    print("\n" + "=" * 65)
    print("                 ALL GREEN DUO V4")
    print("=" * 65)

    print(
        "Data Portugal:",
        portugal_now().strftime("%d/%m/%Y %H:%M:%S")
    )

    print("\nMOTORES ATIVOS:")

    print("1. PRE-LIVE TOP 10")
    print("2. LIVE GOLOS")
    print("3. LIVE REMATES ENQUADRADOS")
    print("4. LIVE CARTOES")
    print("5. LIVE CANTOS V3")

    print("\nMERCADOS LIVE:")

    print("GOLOS:")
    print("- Mais de 0.5 no jogo")
    print("- Mais de 0.5 na parte em curso")

    print("REMATES ENQUADRADOS:")
    print("- Mais de 0.5")
    print("- Mais de 1.5")

    print("CARTOES:")
    print("- Mais de 0.5")
    print("- Mais de 1.5")

    print("CANTOS:")
    print("- Criterios V3 preservados")

    print("\nJANELAS:")
    print("- LIVE: todos os minutos")
    print("- Cantos: janelas V3")

    print("\nPROTECOES:")
    print("- Uma entrada por jogo/mercado/dia")
    print("- Cache de estatisticas indisponiveis")
    print("- Validacao de estatisticas")
    print("- Memoria GitHub")
    print("- Odds desativadas")
    print("- Apostas automaticas desativadas")

    print(f"\nLimite API: {MAX_API_REQUESTS}")
    print(f"Maximo jogos LIVE: {MAX_LIVE_FIXTURES}")

    print("=" * 65)

    if not validate_configuration():

        print("Execucao interrompida.")

        raise SystemExit(1)

    state = load_state()

    clean_cache(state)

    # Confirmar sinais anteriores
    settle_signals(state)

    # PRIORIDADE 1 - LIVE
    scan_live(state)

    save_state(state)

    # PRIORIDADE 2 - PRE-LIVE
    if not ANALYSIS_LIMIT_REACHED:

        print("\nPRE-LIVE: a iniciar.")

        run_pre_live(state)

    else:

        print(
            "\nPRE-LIVE NAO EXECUTADO: "
            "limite interno API atingido durante LIVE."
        )

    save_state(state)

    print("\n" + "=" * 65)
    print("       RESUMO FINAL ALL GREEN DUO V4")
    print("=" * 65)

    print(
        f"Pedidos API: "
        f"{API_REQUESTS}/{MAX_API_REQUESTS}"
    )

    print(
        f"Sinais guardados: "
        f"{len(state.get('sent', []))}"
    )

    print(
        f"Equipas em cache: "
        f"{len(state.get('history_cache', {}))}"
    )

    print(
        f"Jogos sem estatisticas em cache: "
        f"{len(state.get('unavailable_stats', {}))}"
    )

    if ANALYSIS_LIMIT_REACHED:

        print("AVISO: limite API atingido.")
        print("Analise possivelmente parcial.")

    print("\nACUMULADO GREEN/RED")
    print(results_summary(state) or "Ainda sem sinais confirmados.")

    print("\nALL GREEN DUO V4 - CICLO TERMINADO")

    print("=" * 65)


if __name__ == "__main__":
    run_cycle()
