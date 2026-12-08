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
# ALL GREEN DUO V3 - PRE-LIVE + LIVE CANTOS
#
# MOTOR 1: PRE-LIVE TOP 10
# MOTOR 2: LIVE - MAIS 0.5 CANTOS
#
# 1.ª PARTE: 38-43
# 2.ª PARTE: 80-87
#
# MELHORIAS V3:
# - Cantos LIVE validados individualmente por equipa
# - Cache de estatisticas indisponiveis durante 10 minutos
# - Erros API nao ficam presos no cache de indisponibilidade
# - Frequencia PRE-LIVE equilibrada entre casa e fora
# - Ranking com frequencia, amostra e equilibrio
#
# Odds: DESATIVADAS
# Apostas automaticas: DESATIVADAS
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
# API
# ============================================================

MAX_API_REQUESTS = 55
MAX_LIVE_FIXTURES = 100

# Cache de jogos sem estatisticas
NO_STATS_CACHE_MINUTES = 10

TELEGRAM_MAX_LENGTH = 3500

# ============================================================
# JANELAS LIVE
# ============================================================

FIRST_HALF_MINUTE = 38
FIRST_HALF_MAX_MINUTE = 43

SECOND_HALF_MINUTE = 80
SECOND_HALF_MAX_MINUTE = 87

# ============================================================
# CRITERIOS LIVE - 1.ª PARTE
# ============================================================

FIRST_HALF_MIN_CORNERS = 3
FIRST_HALF_MIN_SHOTS = 8
FIRST_HALF_MIN_ON_TARGET = 2
FIRST_HALF_MIN_DANGEROUS = 20

# Cantos minimos de cada equipa
FIRST_HALF_MIN_TEAM_CORNERS = 1

# ============================================================
# CRITERIOS LIVE - 2.ª PARTE
# ============================================================

SECOND_HALF_MIN_CORNERS = 2
SECOND_HALF_MIN_SHOTS = 12
SECOND_HALF_MIN_ON_TARGET = 3
SECOND_HALF_MIN_DANGEROUS = 35

# Cantos minimos de cada equipa
SECOND_HALF_MIN_TEAM_CORNERS = 1

# ============================================================
# ESTADO
# ============================================================

STATE_FILE = "all_green_duo_state.json"

PRINT_UNKNOWN_STATISTICS = True
MAX_DIAGNOSTIC_LENGTH = 10000

API_REQUESTS = 0
ANALYSIS_LIMIT_REACHED = False

LISBON = ZoneInfo("Europe/Lisbon")

session = requests.Session()

session.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json",
    "User-Agent": "ALL-GREEN-DUO/8.0"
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
            "value", "total", "count", "elapsed",
            "minute", "displayValue", "amount"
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
        "homeScore", "homeTeamScore", "homeGoals",
        "scoreHome", "home_score", "match_hometeam_score"
    ):
        if match.get(key) is not None:
            home = safe_int(match[key])
            break

    for key in (
        "awayScore", "awayTeamScore", "awayGoals",
        "scoreAway", "away_score", "match_awayteam_score"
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


def is_not_started(match):
    status = str(
        match.get("matchStatus")
        or match.get("status")
        or match.get("state")
        or ""
    ).upper()

    period = str(
        match.get("matchPeriod") or ""
    ).upper()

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

        if isinstance(data, dict) and data.get("success") is False:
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
            "message": "Atualizar memoria ALL GREEN DUO V3",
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


def unavailable_stats_key(fixture_id, window):
    return f"{fixture_id}_{window}"


def stats_temporarily_unavailable(state, fixture_id, window):
    cache = state.setdefault("unavailable_stats", {})

    key = unavailable_stats_key(fixture_id, window)
    entry = cache.get(key)

    if not isinstance(entry, dict):
        return False

    timestamp = entry.get("timestamp", 0)
    age = time.time() - timestamp

    if age < NO_STATS_CACHE_MINUTES * 60:
        return True

    cache.pop(key, None)

    return False


def mark_stats_unavailable(state, fixture_id, window, reason):
    cache = state.setdefault("unavailable_stats", {})

    cache[unavailable_stats_key(fixture_id, window)] = {
        "timestamp": time.time(),
        "reason": str(reason)[:150]
    }


def clean_expired_stats_cache(state):
    cache = state.setdefault("unavailable_stats", {})
    now = time.time()
    ttl = NO_STATS_CACHE_MINUTES * 60

    expired = []

    for key, entry in cache.items():
        if not isinstance(entry, dict):
            expired.append(key)
            continue

        timestamp = entry.get("timestamp", 0)

        if now - timestamp >= ttl:
            expired.append(key)

    for key in expired:
        cache.pop(key, None)

    if expired:
        print(
            f"Cache: {len(expired)} entradas expiradas removidas."
        )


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


def balanced_frequency(home_values, away_values):
    """
    Calcula a frequencia de cada amostra separadamente.
    Depois atribui o mesmo peso a casa e fora.
    """

    home_probability = frequency(home_values)
    away_probability = frequency(away_values)

    if home_probability is None or away_probability is None:
        return None

    return average_probability(
        home_probability,
        away_probability
    )


# ============================================================
# CANTOS HISTORICOS - LEITURA RIGOROSA
# ============================================================

def normalized_name(value):
    text = str(value or "").lower().strip()
    text = text.replace("_", " ").replace("-", " ")
    text = text.replace("%", "")

    return re.sub(r"\s+", " ", text)


def find_corner_value(match, side):
    """
    Só aceita cantos quando consegue identificar o lado.
    Nunca atribui um total generico a ambas as equipas.
    """

    direct_keys = (
        f"{side}Corners",
        f"{side}TeamCorners",
        f"{side}CornerKicks",
        f"{side}TeamCornerKicks",
        f"{side}_corners",
        f"{side}_corner_kicks"
    )

    for key in direct_keys:
        value = safe_int(match.get(key))

        if value is not None:
            return value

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

        name = normalized_name(
            obj.get("name")
            or obj.get("type")
            or obj.get("statistic")
            or obj.get("label")
            or obj.get("description")
            or ""
        )

        if "corner" in name or "canto" in name:
            for field in ("home", "homeValue", "home_value"):
                if obj.get(field) is not None:
                    value = safe_int(obj[field])

                    if value is not None:
                        result["home"] = value
                        break

            for field in ("away", "awayValue", "away_value"):
                if obj.get(field) is not None:
                    value = safe_int(obj[field])

                    if value is not None:
                        result["away"] = value
                        break

        for key, value in obj.items():
            key_name = normalized_name(key)

            if "corner" not in key_name and "canto" not in key_name:
                continue

            parsed = safe_int(value)

            if parsed is None:
                continue

            if key_name.startswith("home"):
                result["home"] = parsed

            elif key_name.startswith("away"):
                result["away"] = parsed

        for value in obj.values():
            if isinstance(value, (dict, list)):
                walk(value)

    statistics = (
        match.get("statistics")
        or match.get("stats")
        or match.get("teamStatistics")
    )

    if isinstance(statistics, (dict, list)):
        walk(statistics)

    return result.get(side)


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

    if not home_sample or not away_sample:
        return markets

    # GOLOS: frequencia calculada separadamente
    # para cada equipa e depois equilibrada.

    markets["Mais de 1.5 golos"] = balanced_frequency(
        [item["total"] >= 2 for item in home_sample],
        [item["total"] >= 2 for item in away_sample]
    )

    markets["Mais de 2.5 golos"] = balanced_frequency(
        [item["total"] >= 3 for item in home_sample],
        [item["total"] >= 3 for item in away_sample]
    )

    markets["Menos de 3.5 golos"] = balanced_frequency(
        [item["total"] <= 3 for item in home_sample],
        [item["total"] <= 3 for item in away_sample]
    )

    # AMBAS MARCAM

    markets["Ambas marcam - SIM"] = balanced_frequency(
        [
            item["home"] >= 1 and item["away"] >= 1
            for item in home_sample
        ],
        [
            item["home"] >= 1 and item["away"] >= 1
            for item in away_sample
        ]
    )

    markets["Ambas marcam - NAO"] = balanced_frequency(
        [
            item["home"] == 0 or item["away"] == 0
            for item in home_sample
        ],
        [
            item["home"] == 0 or item["away"] == 0
            for item in away_sample
        ]
    )

    # RESULTADOS

    home_wins = frequency([
        item["home"] > item["away"]
        for item in home_sample
    ])

    away_wins_as_home = frequency([
        item["home"] < item["away"]
        for item in away_sample
    ])

    home_draws = frequency([
        item["home"] == item["away"]
        for item in home_sample
    ])

    away_draws = frequency([
        item["away"] == item["home"]
        for item in away_sample
    ])

    away_wins = frequency([
        item["away"] > item["home"]
        for item in away_sample
    ])

    home_wins_as_away = frequency([
        item["away"] < item["home"]
        for item in home_sample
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
        away_wins_as_home
    )

    markets["Empate"] = average_probability(
        home_draws,
        away_draws
    )

    markets["Vitoria visitante"] = average_probability(
        away_wins,
        home_wins_as_away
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

    # CANTOS
    # Só calcula quando existem cantos identificados
    # para ambas as equipas nos jogos da amostra.

    home_corners = [
        get_match_corners(item["raw"])
        for item in home_sample
    ]

    away_corners = [
        get_match_corners(item["raw"])
        for item in away_sample
    ]

    valid_home_corners = [
        value for value in home_corners
        if value is not None
    ]

    valid_away_corners = [
        value for value in away_corners
        if value is not None
    ]

    if (
        len(valid_home_corners) >= MIN_SAMPLE
        and len(valid_away_corners) >= MIN_SAMPLE
    ):
        for line in (7.5, 8.5, 9.5, 10.5):
            markets[f"Mais de {line} cantos"] = balanced_frequency(
                [
                    value > line
                    for value in valid_home_corners
                ],
                [
                    value > line
                    for value in valid_away_corners
                ]
            )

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
        home_history,
        home_id,
        "home"
    )

    away_sample = select_venue_sample(
        away_history,
        away_id,
        "away"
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

    home_count = len(home_sample)
    away_count = len(away_sample)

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
        "home_sample": home_count,
        "away_sample": away_count,
        "total_sample": home_count + away_count,
        "smallest_sample": min(home_count, away_count),
        "sample_balance": abs(home_count - away_count)
    }


# ============================================================
# RANKING PRE-LIVE
# ============================================================

def rank_signals(signals):
    """
    Prioridade:
    1. Maior frequencia historica
    2. Maior amostra minima entre casa e fora
    3. Maior equilibrio entre amostras
    4. Maior numero total de jogos
    """

    signals.sort(
        key=lambda signal: (
            signal["probability"],
            signal.get("smallest_sample", 0),
            -signal.get("sample_balance", 99),
            signal.get("total_sample", 0)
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

        match_minute = re.match(
            r"^(\d+)",
            str(value).strip()
        )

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

    if minute is None or minute < 1 or minute > 110:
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
        "NOT_STARTED", "HALF_TIME",
        "EXTRA_TIME", "PENALTIES", "FINISHED"
    ):
        return False

    return True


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
# LIVE - LEITURA DAS ESTATISTICAS
# ============================================================

def stat_number(value):
    if isinstance(value, dict):
        for key in (
            "value", "total", "count",
            "displayValue", "amount"
        ):
            if value.get(key) is not None:
                return safe_int(value[key])

    return safe_int(value)


def classify_stat_name(name):
    name = normalized_name(name)

    if "corner" in name or "canto" in name:
        return "corners"

    if (
        "shots on target" in name
        or "shot on target" in name
        or "shots on goal" in name
        or "shot on goal" in name
        or name in ("on target", "on goal", "shots on")
    ):
        return "shots_on"

    if (
        "shots off target" in name
        or "shot off target" in name
        or "shots off goal" in name
        or name in ("off target", "off goal")
    ):
        return "shots_off"

    if "dangerous attack" in name or "dangerousattack" in name:
        return "dangerous"

    if name in (
        "total shots", "shots", "total attempts",
        "shots total", "total shot attempts",
        "attempts", "total shots attempts"
    ):
        return "shots"

    return None


def unwrap_data(response):
    current = response

    for _ in range(8):
        if not isinstance(current, dict):
            break

        next_value = None

        for key in ("data", "response", "result", "statistics"):
            value = current.get(key)

            if isinstance(value, (dict, list)):
                next_value = value
                break

        if next_value is None:
            break

        current = next_value

    return current


def has_explicit_no_statistics(obj):
    if isinstance(obj, list):
        return any(
            has_explicit_no_statistics(item)
            for item in obj
        )

    if not isinstance(obj, dict):
        return False

    if obj.get("hasStatistics") is False:
        return True

    for value in obj.values():
        if isinstance(value, (dict, list)):
            if has_explicit_no_statistics(value):
                return True

    return False


def extract_team_corner_totals(stat_data):
    """
    Procura valores de cantos separados por equipa.

    Aceita estruturas explicitas como:
    - {"name": "Corners", "home": 2, "away": 3}
    - {"homeCorners": 2, "awayCorners": 3}
    - {"home": [{"type": "Corners", "value": 2}],
       "away": [{"type": "Corners", "value": 3}]}

    Se nao conseguir identificar ambos os lados, devolve None.
    """

    totals = {
        "home": [],
        "away": []
    }

    def add(side, value):
        number = stat_number(value)

        if number is not None and number >= 0:
            totals[side].append(number)

    def walk(obj, inherited_side=None):
        if isinstance(obj, list):
            for item in obj:
                walk(item, inherited_side)

            return

        if not isinstance(obj, dict):
            return

        # Campos diretos explicitamente associados ao lado.
        direct_home_keys = (
            "homeCorners",
            "homeTeamCorners",
            "homeCornerKicks",
            "home_corners",
            "home_corner_kicks"
        )

        direct_away_keys = (
            "awayCorners",
            "awayTeamCorners",
            "awayCornerKicks",
            "away_corners",
            "away_corner_kicks"
        )

        for key in direct_home_keys:
            if obj.get(key) is not None:
                add("home", obj[key])

        for key in direct_away_keys:
            if obj.get(key) is not None:
                add("away", obj[key])

        # Identifica o nome da estatistica.
        name = (
            obj.get("type")
            or obj.get("name")
            or obj.get("statistic")
            or obj.get("label")
            or obj.get("description")
            or obj.get("key")
        )

        category = classify_stat_name(name) if name else None

        if category == "corners":
            home_value = None
            away_value = None

            for key in ("home", "homeValue", "home_value"):
                if obj.get(key) is not None:
                    home_value = obj[key]
                    break

            for key in ("away", "awayValue", "away_value"):
                if obj.get(key) is not None:
                    away_value = obj[key]
                    break

            if home_value is not None:
                add("home", home_value)

            if away_value is not None:
                add("away", away_value)

            # Estatistica organizada por equipa.
            if inherited_side and home_value is None and away_value is None:
                for key in (
                    "value", "total", "count",
                    "displayValue", "amount"
                ):
                    if obj.get(key) is not None:
                        add(inherited_side, obj[key])
                        break

        # Percorre os elementos internos mantendo o lado identificado.
        for key, value in obj.items():
            key_lower = str(key).lower()

            if key_lower in ("home", "hometeam", "home_team"):
                walk(value, "home")

            elif key_lower in ("away", "awayteam", "away_team"):
                walk(value, "away")

            elif isinstance(value, (dict, list)):
                walk(value, inherited_side)

    walk(stat_data)

    # Se existirem varias leituras duplicadas da mesma estrutura,
    # utiliza a maior leitura de cada lado, em vez de somar duplicados.
    home = max(totals["home"]) if totals["home"] else None
    away = max(totals["away"]) if totals["away"] else None

    return home, away


def parse_statistics(stat_data):
    result = {
        "corners": None,
        "corners_home": None,
        "corners_away": None,
        "shots_on": None,
        "shots_off": None,
        "shots": None,
        "dangerous": None
    }

    totals = {
        "corners": [],
        "shots_on": [],
        "shots_off": [],
        "shots": [],
        "dangerous": []
    }

    def add_value(category, value):
        if category not in totals:
            return

        number = stat_number(value)

        if number is not None:
            totals[category].append(number)

    def inspect_named_value(name, value):
        category = classify_stat_name(name)

        if category is None:
            return

        if isinstance(value, dict):
            home = None
            away = None

            for key in ("home", "homeValue", "home_value"):
                if value.get(key) is not None:
                    home = stat_number(value[key])
                    break

            for key in ("away", "awayValue", "away_value"):
                if value.get(key) is not None:
                    away = stat_number(value[key])
                    break

            if home is not None and away is not None:
                add_value(category, home + away)
                return

            for key in (
                "value", "total", "count",
                "displayValue", "amount"
            ):
                if value.get(key) is not None:
                    add_value(category, value[key])
                    return

            return

        add_value(category, value)

    def walk(obj):
        if isinstance(obj, list):
            for item in obj:
                walk(item)

            return

        if not isinstance(obj, dict):
            return

        for key, value in obj.items():
            if classify_stat_name(key) is not None:
                inspect_named_value(key, value)

        name = (
            obj.get("type")
            or obj.get("name")
            or obj.get("statistic")
            or obj.get("label")
            or obj.get("description")
            or obj.get("key")
        )

        if name:
            value = None

            for key in (
                "value", "total", "count",
                "displayValue", "amount"
            ):
                if obj.get(key) is not None:
                    value = obj[key]
                    break

            if value is not None:
                inspect_named_value(name, value)

            else:
                home = None
                away = None

                for key in ("home", "homeValue", "home_value"):
                    if obj.get(key) is not None:
                        home = stat_number(obj[key])
                        break

                for key in ("away", "awayValue", "away_value"):
                    if obj.get(key) is not None:
                        away = stat_number(obj[key])
                        break

                if home is not None and away is not None:
                    category = classify_stat_name(name)

                    if category:
                        add_value(category, home + away)

        for value in obj.values():
            if isinstance(value, (dict, list)):
                walk(value)

    walk(stat_data)

    for category, values in totals.items():
        if values:
            result[category] = max(values)

    if result["shots"] is None:
        if (
            result["shots_on"] is not None
            and result["shots_off"] is not None
        ):
            result["shots"] = (
                result["shots_on"] + result["shots_off"]
            )

    # Cantos individuais por equipa.
    home_corners, away_corners = extract_team_corner_totals(
        stat_data
    )

    result["corners_home"] = home_corners
    result["corners_away"] = away_corners

    if home_corners is not None and away_corners is not None:
        result["corners"] = home_corners + away_corners

    return result


def print_unknown_statistics(response):
    if not PRINT_UNKNOWN_STATISTICS:
        return

    print("\n========== DIAGNOSTICO DA GOAL API ==========")

    try:
        raw = json.dumps(
            response,
            ensure_ascii=False,
            indent=2
        )

        if len(raw) > MAX_DIAGNOSTIC_LENGTH:
            raw = (
                raw[:MAX_DIAGNOSTIC_LENGTH]
                + "\n... RESPOSTA CORTADA ..."
            )

        print(raw)

    except Exception as error:
        print("Nao foi possivel imprimir resposta:", error)

    print("======== FIM DO DIAGNOSTICO API ========\n")


def get_live_statistics(fixture_id, half, state):
    response = api_get(
        f"/fixtures/{fixture_id}/statistics",
        params={
            "half": "1half" if half == "1H" else "2half"
        }
    )

    # Erros de API nao sao guardados no cache.
    # Assim, podem ser novamente consultados no ciclo seguinte.
    if response is None:
        return None

    if has_explicit_no_statistics(response):
        print("Goal API indica hasStatistics=false.")

        mark_stats_unavailable(
            state,
            fixture_id,
            half,
            "hasStatistics=false"
        )

        return None

    data = unwrap_data(response)

    if not isinstance(data, (dict, list)):
        print("Formato de estatisticas inesperado.")
        print_unknown_statistics(response)

        # Nao guardar formato inesperado no cache.
        return None

    stats = parse_statistics(data)

    has_any_statistics = any(
        stats.get(key) is not None
        for key in (
            "corners",
            "shots",
            "shots_on",
            "shots_off",
            "dangerous"
        )
    )

    if not has_any_statistics:
        print("Resposta recebida, mas sem estatisticas reconhecidas.")
        print_unknown_statistics(response)

        # Nao guardar respostas malformadas ou desconhecidas.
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
        min_team_corners = FIRST_HALF_MIN_TEAM_CORNERS

    elif window == "2H":
        period = "2.ª PARTE"

        min_corners = SECOND_HALF_MIN_CORNERS
        min_shots = SECOND_HALF_MIN_SHOTS
        min_target = SECOND_HALF_MIN_ON_TARGET
        min_dangerous = SECOND_HALF_MIN_DANGEROUS
        min_team_corners = SECOND_HALF_MIN_TEAM_CORNERS

    else:
        return None

    corners = statistics.get("corners")
    corners_home = statistics.get("corners_home")
    corners_away = statistics.get("corners_away")

    shots = statistics.get("shots")
    shots_on = statistics.get("shots_on")
    dangerous = statistics.get("dangerous")

    # Cantos totais obrigatorios.
    if corners is None:
        print("Sem estatistica total de cantos.")
        return None

    # Nova validacao: cantos separados por equipa.
    if corners_home is None or corners_away is None:
        print(
            "Sem cantos identificados separadamente por equipa. "
            "Sinal bloqueado por seguranca."
        )
        return None

    if corners_home < min_team_corners:
        print(
            f"Cantos da equipa da casa insuficientes: "
            f"{corners_home}."
        )
        return None

    if corners_away < min_team_corners:
        print(
            f"Cantos da equipa visitante insuficientes: "
            f"{corners_away}."
        )
        return None

    # Confirma que o total corresponde a soma das equipas.
    if corners != corners_home + corners_away:
        print("Inconsistencia na soma dos cantos.")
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

    # Mantem a regra anterior:
    # se a API fornecer ataques perigosos, aplica o minimo.
    # Se nao fornecer, nao bloqueia por esse motivo.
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
        "corners_home": corners_home,
        "corners_away": corners_away,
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
    print("       ALL GREEN LIVE V3 - MAIS 0.5 CANTOS")
    print("=" * 58)

    live_fixtures = get_live_fixtures()

    print(f"Jogos recebidos em direto: {len(live_fixtures)}")
    print(f"Limite de jogos a analisar: {MAX_LIVE_FIXTURES}")

    signals = []

    checked = 0
    recognized_minutes = 0
    live_matches = 0

    first_half_window = 0
    second_half_window = 0

    already_sent_count = 0
    cached_no_stats_count = 0
    no_minute_count = 0

    missing_team_corners_count = 0

    already_sent = set(state.get("sent", []))

    fixtures_to_check = live_fixtures[:MAX_LIVE_FIXTURES]

    for fixture in fixtures_to_check:
        if ANALYSIS_LIMIT_REACHED:
            break

        minute = get_live_minute(fixture)

        if minute is not None:
            recognized_minutes += 1
        else:
            no_minute_count += 1

        if not is_live_match(fixture):
            continue

        live_matches += 1

        window = get_live_window(fixture)

        if window is None:
            continue

        if window == "1H":
            first_half_window += 1

        elif window == "2H":
            second_half_window += 1

        fixture_id = get_fixture_id(fixture)

        if not fixture_id:
            continue

        key = (
            f'{portugal_date()}_LIVE_'
            f'{fixture_id}_{window}'
        )

        if key in already_sent:
            already_sent_count += 1
            continue

        # Evita pedidos repetidos durante 10 minutos
        # quando a API confirmou que nao existem estatisticas.
        if stats_temporarily_unavailable(
            state,
            fixture_id,
            window
        ):
            cached_no_stats_count += 1

            print(
                f"\n{get_team_name(fixture, 'home')} - "
                f"{get_team_name(fixture, 'away')} "
                f"| Minuto {minute} | {window}"
            )

            print(
                "Consulta ignorada: sem estatisticas em cache "
                f"(validade {NO_STATS_CACHE_MINUTES} min)."
            )

            continue

        print(
            f"\n{get_team_name(fixture, 'home')} - "
            f"{get_team_name(fixture, 'away')} "
            f"| Minuto {minute} | {window}"
        )

        stats = get_live_statistics(
            fixture_id,
            window,
            state
        )

        checked += 1

        if stats is None:
            print("Estatisticas indisponiveis ou incompletas.")
            continue

        print(
            "Estatisticas:",
            f"Cantos={stats.get('corners')}",
            f"Cantos casa={stats.get('corners_home')}",
            f"Cantos fora={stats.get('corners_away')}",
            f"Remates={stats.get('shots')}",
            f"Baliza={stats.get('shots_on')}",
            f"Ataques perigosos={stats.get('dangerous')}"
        )

        if (
            stats.get("corners_home") is None
            or stats.get("corners_away") is None
        ):
            missing_team_corners_count += 1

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
            f"Cantos totais={signal['corners']} | "
            f"Casa={signal['corners_home']} | "
            f"Fora={signal['corners_away']}"
        )

    print("\nRESUMO LIVE:")
    print(f"Jogos recebidos pela API: {len(live_fixtures)}")
    print(f"Jogos efetivamente analisados: {len(fixtures_to_check)}")
    print(f"Jogos com minuto reconhecido: {recognized_minutes}")
    print(f"Jogos sem minuto reconhecido: {no_minute_count}")
    print(f"Jogos identificados como LIVE: {live_matches}")

    print(
        f"Jogos na janela 1.ª parte "
        f"(38-{FIRST_HALF_MAX_MINUTE}): {first_half_window}"
    )

    print(
        f"Jogos na janela 2.ª parte "
        f"({SECOND_HALF_MINUTE}-{SECOND_HALF_MAX_MINUTE}): "
        f"{second_half_window}"
    )

    print(f"Jogos ja sinalizados anteriormente: {already_sent_count}")

    print(
        "Jogos ignorados por cache sem estatisticas: "
        f"{cached_no_stats_count}"
    )

    print(f"Jogos com estatisticas consultadas: {checked}")

    print(
        "Jogos sem cantos separados por equipa: "
        f"{missing_team_corners_count}"
    )

    print(f"Sinais encontrados: {len(signals)}")

    if len(live_fixtures) > MAX_LIVE_FIXTURES:
        print(
            "AVISO: existem mais jogos do que o limite configurado. "
            "Alguns jogos nao foram analisados."
        )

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
            "<b>🟢 ALL GREEN LIVE V3 - CANTOS</b>\n\n"
            f'<b>{html.escape(signal["home"])} - '
            f'{html.escape(signal["away"])}</b>\n\n'
            f'Periodo: <b>{signal["period"]}</b>\n'
            f'Minuto: <b>{signal["minute"]}</b>\n'
            f'Resultado: <b>{signal["score"]}</b>\n\n'
            f'Mercado: <b>Mais 0.5 cantos no periodo</b>\n'
            f'Cantos totais: <b>{signal["corners"]}</b>\n'
            f'Cantos equipa casa: <b>{signal["corners_home"]}</b>\n'
            f'Cantos equipa visitante: <b>{signal["corners_away"]}</b>\n'
            f'Remates: <b>{signal["shots"]}</b>\n'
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
            "<b>ALL GREEN PRE-LIVE V3 - TOP 10</b>\n"
            f"Data: {portugal_date()}\n"
            f"Frequencia historica minima: "
            f"{MIN_PROBABILITY:.0f}%\n\n"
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
            "<b>ALL GREEN PRE-LIVE V3 - TOP 10</b>\n"
            f"Data: {portugal_date()}\n"
            f"Frequencia historica minima: "
            f"{MIN_PROBABILITY:.0f}%\n"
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
    print("          ALL GREEN PRE-LIVE V3 - TOP 10")
    print("=" * 58)

    print(f"Data Portugal: {portugal_date()}")
    print(f"Frequencia historica minima: {MIN_PROBABILITY:.1f}%")
    print(f"Maximo de sinais: {MAX_SIGNALS}")
    print(f"Amostra pretendida: ultimos {SAMPLE_SIZE}")
    print(f"Amostra minima: {MIN_SAMPLE}")

    print("Analise: APENAS JOGOS NAO INICIADOS")
    print("Mercados: GOLOS + RESULTADOS + AMBAS MARCAM + CANTOS")

    print("Frequencia: calculo equilibrado casa/fora")
    print("Ranking: frequencia + tamanho/equilibrio da amostra")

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
                f"- {signal['probability']:.1f}% "
                f"| Amostra: {signal['home_sample']}+"
                f"{signal['away_sample']}"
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
            f"{signal['market']} | "
            f"{signal['probability']:.1f}% | "
            f"Amostra {signal['home_sample']}+"
            f"{signal['away_sample']}"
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
    print("              ALL GREEN DUO V3")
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
    print("Cantos LIVE: VALIDACAO INDIVIDUAL POR EQUIPA")

    print("Cache de estatisticas indisponiveis: ATIVO")
    print(
        f"Validade cache sem estatisticas: "
        f"{NO_STATS_CACHE_MINUTES} min"
    )

    print(f"Jogos LIVE maximos analisados: {MAX_LIVE_FIXTURES}")

    print("Cantos historicos: VALIDACAO POR EQUIPA")
    print("PRE-LIVE: FREQUENCIA EQUILIBRADA CASA/FORA")
    print("Ranking PRE-LIVE: FREQUENCIA + AMOSTRA")

    print("Odds: DESATIVADAS")
    print("Apostas automaticas: DESATIVADAS")

    print(f"Limite API por execucao: {MAX_API_REQUESTS}")

    print("=" * 60)

    if not validate_configuration():
        print("Execucao interrompida.")
        raise SystemExit(1)

    state = load_state()

    clean_expired_stats_cache(state)

    # PRIMEIRO: LIVE CANTOS
    live_signals = scan_live_corner_signals(state)

    send_live_signals(
        live_signals,
        state
    )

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
    print("RESUMO FINAL ALL GREEN DUO V3")
    print("=" * 60)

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
        f"Jogos em cache sem estatisticas: "
        f"{len(state.get('unavailable_stats', {}))}"
    )

    if ANALYSIS_LIMIT_REACHED:
        print("AVISO: limite de pedidos API atingido.")
        print("Analise possivelmente parcial.")

    print("\nALL GREEN DUO V3 - CICLO TERMINADO")
    print("=" * 60)


if __name__ == "__main__":
    run_cycle()
