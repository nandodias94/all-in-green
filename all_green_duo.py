
import os
import json
import time
import html
import base64
import requests

from datetime import datetime, timezone, timedelta
from collections import defaultdict

# ============================================================
# ALL GREEN PRE-LIVE - TOP 10
#
# MOTOR ESTATISTICO INDEPENDENTE
#
# - Apenas jogos por iniciar
# - Historico: ultimos 10 jogos em casa / fora
# - Amostra minima: 5 jogos por equipa
# - Probabilidade minima: 65%
# - Maximo: 10 sinais por execucao
# - Uma entrada por jogo
# - Escolhe o mercado com maior frequencia estimada
# - Sem odds
# - Sem apostas automaticas
# - Cantos apenas quando existem dados explicitos
# - Cache historico
# - Persistencia GitHub
# - Telegram dividido em mensagens
# ============================================================

API_BASE = "https://api.goal-api.com/v1"

API_KEY = os.getenv("GOAL_API_KEY") or os.getenv("API_KEY", "")
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")

TELEGRAM_CHAT_ID = (
    os.getenv("TELEGRAM_CHAT_ID_NANDO")
    or os.getenv("TELEGRAM_CHAT_ID_CHAT")
    or os.getenv("TELEGRAM_CHAT_ID")
)

MIN_PROBABILITY = 65.0
MAX_SIGNALS = 10

HISTORY_LIMIT = 30
SAMPLE_SIZE = 10
MIN_SAMPLE = 5

MAX_API_REQUESTS = 55
TELEGRAM_MAX_LENGTH = 3500

CACHE_HOURS = 24
STATE_FILE = "all_green_duo_state.json"

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "")
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main")

API_REQUESTS = 0
ANALYSIS_LIMIT_REACHED = False

session = requests.Session()
session.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json",
    "User-Agent": "ALL-GREEN-PRELIVE/2.0"
})


# ============================================================
# UTILITARIOS
# ============================================================

def portugal_now():
    return datetime.now(
        timezone(timedelta(hours=0))
    )


def portugal_date():
    return portugal_now().strftime("%Y-%m-%d")


def extract_list(response):
    if isinstance(response, list):
        return response

    if not isinstance(response, dict):
        return []

    for key in ("data", "results", "fixtures", "matches"):
        value = response.get(key)

        if isinstance(value, list):
            return value

        if isinstance(value, dict):
            for subkey in ("data", "results", "items"):
                if isinstance(value.get(subkey), list):
                    return value[subkey]

    return []


def extract_object(response):
    if isinstance(response, dict):
        for key in ("data", "result", "fixture", "match"):
            value = response.get(key)
            if isinstance(value, dict):
                return value

        return response

    return {}


def safe_int(value):
    try:
        if value is None:
            return None

        if isinstance(value, bool):
            return None

        return int(float(str(value).strip()))

    except (ValueError, TypeError):
        return None


def get_team_id(match, side):
    keys = [
        f"{side}TeamId",
        f"{side}Id"
    ]

    for key in keys:
        value = match.get(key)
        if value is not None:
            return str(value)

    team = match.get(f"{side}Team")

    if isinstance(team, dict):
        value = team.get("id")
        if value is not None:
            return str(value)

    return None


def get_team_name(match, side):
    keys = [
        f"{side}TeamName",
        f"{side}Name"
    ]

    for key in keys:
        value = match.get(key)
        if value:
            return str(value)

    team = match.get(f"{side}Team")

    if isinstance(team, dict):
        return str(team.get("name") or "Desconhecido")

    return "Desconhecido"


def get_score(match):
    home = None
    away = None

    home_keys = (
        "homeTeamScore",
        "homeScore",
        "homeGoals",
        "scoreHome"
    )

    away_keys = (
        "awayTeamScore",
        "awayScore",
        "awayGoals",
        "scoreAway"
    )

    for key in home_keys:
        if match.get(key) is not None:
            home = safe_int(match.get(key))
            break

    for key in away_keys:
        if match.get(key) is not None:
            away = safe_int(match.get(key))
            break

    score = match.get("score")

    if (home is None or away is None) and isinstance(score, dict):
        if home is None:
            home = safe_int(
                score.get("home") or score.get("homeScore")
            )

        if away is None:
            away = safe_int(
                score.get("away") or score.get("awayScore")
            )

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

            return dt.astimezone(
                timezone(timedelta(hours=0))
            )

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

    finished = (
        "FINISHED", "FT", "AET", "PEN",
        "LIVE", "INPLAY", "IN_PLAY",
        "HALFTIME", "HT", "1H", "2H",
        "POSTPONED", "CANCELLED", "ABANDONED"
    )

    if any(item in status for item in finished):
        return False

    dt = kickoff_datetime(match)

    if dt is None:
        return False

    return dt > datetime.now(timezone.utc)


# ============================================================
# API
# ============================================================

def api_get(endpoint, params=None):
    global API_REQUESTS
    global ANALYSIS_LIMIT_REACHED

    if API_REQUESTS >= MAX_API_REQUESTS:
        ANALYSIS_LIMIT_REACHED = True
        return None

    if not API_KEY:
        print("ERRO: GOAL_API_KEY nao configurada.")
        return None

    API_REQUESTS += 1

    url = API_BASE + endpoint

    try:
        response = session.get(
            url,
            params=params or {},
            timeout=25
        )

        if response.status_code == 429:
            print("API: limite de pedidos atingido.")
            ANALYSIS_LIMIT_REACHED = True
            return None

        if response.status_code >= 400:
            print(
                f"API ERRO {response.status_code}: "
                f"{response.text[:300]}"
            )
            return None

        data = response.json()

        if isinstance(data, dict):
            if data.get("success") is False:
                print("API devolveu success=false.")
                return None

        return data

    except requests.RequestException as error:
        print(f"Erro de ligacao API: {error}")
        return None

    except ValueError:
        print("Resposta API nao e JSON valido.")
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
            print(f"Erro a ler estado: {error}")

    return {
        "sent": [],
        "history_cache": {}
    }


def save_local_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as file:
            json.dump(
                state,
                file,
                ensure_ascii=False,
                indent=2
            )

    except Exception as error:
        print(f"Erro a guardar estado local: {error}")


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
            "message": "Atualizar memoria ALL GREEN PRE-LIVE",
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
            print(
                "GitHub: nao foi possivel consultar o ficheiro:",
                existing.status_code
            )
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
                "Erro a guardar no GitHub:",
                result.status_code,
                result.text[:300]
            )

    except requests.RequestException as error:
        print(f"Erro GitHub: {error}")


def save_state(state):
    save_local_state(state)
    save_github_state(state)


def get_team_history(team_id, state):
    cache = state.setdefault("history_cache", {})
    cached = cache.get(str(team_id))

    now = time.time()

    if isinstance(cached, dict):
        saved_at = cached.get("timestamp", 0)

        if now - saved_at < CACHE_HOURS * 3600:
            matches = cached.get("matches", [])

            if isinstance(matches, list):
                return matches

    response = api_get(
        f"/teams/{team_id}/results",
        params={"limit": HISTORY_LIMIT}
    )

    if response is None:
        return []

    matches = extract_list(response)

    matches = [
        match for match in matches
        if isinstance(match, dict)
    ]

    cache[str(team_id)] = {
        "timestamp": now,
        "matches": matches
    }

    return matches


# ============================================================
# JOGOS DO DIA
# ============================================================

def get_fixtures():
    date = portugal_date()
    all_matches = []
    seen = set()

    # Consulta paginas sucessivas, quando suportadas.
    for page in range(1, 6):
        response = api_get(
            f"/fixtures/date/{date}",
            params={"page": page}
        )

        if response is None:
            break

        matches = extract_list(response)

        if not matches:
            break

        new_count = 0

        for match in matches:
            if not isinstance(match, dict):
                continue

            fixture_id = str(
                match.get("id")
                or match.get("fixtureId")
                or ""
            )

            if fixture_id and fixture_id in seen:
                continue

            if fixture_id:
                seen.add(fixture_id)

            all_matches.append(match)
            new_count += 1

        if new_count == 0:
            break

        pagination = response.get("pagination", {})
        if isinstance(pagination, dict):
            current = safe_int(
                pagination.get("currentPage")
                or pagination.get("page")
            )
            total = safe_int(
                pagination.get("totalPages")
                or pagination.get("lastPage")
            )

            if current is not None and total is not None:
                if current >= total:
                    break

        if len(matches) < 20:
            break

        if API_REQUESTS >= MAX_API_REQUESTS:
            break

    return all_matches


# ============================================================
# HISTORICO
# ============================================================

def prepare_team_matches(matches):
    prepared = []

    for match in matches:
        if not isinstance(match, dict):
            continue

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
# CANTOS - APENAS DADOS EXPLICITOS
# ============================================================

def find_corner_value(match, side):
    """
    Procura apenas campos explicitamente identificados
    como cantos/corners. Nunca estima cantos a partir
    de remates, posse ou outros indicadores.
    """

    direct_keys = (
        f"{side}Corners",
        f"{side}TeamCorners",
        f"{side}CornerKicks",
        f"{side}TeamCornerKicks"
    )

    for key in direct_keys:
        value = safe_int(match.get(key))
        if value is not None:
            return value

    team_id = get_team_id(match, side)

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
                    or obj.get("total")
                    or obj.get("count")
                )

                if value is not None:
                    associated_id = (
                        obj.get("teamId")
                        or obj.get("team_id")
                    )

                    if associated_id is None:
                        return value

                    if team_id and str(associated_id) == str(team_id):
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
# CALCULO DOS MERCADOS
# ============================================================

def market_probability(home_sample, away_sample):
    markets = {}

    combined = home_sample + away_sample

    if not home_sample or not away_sample:
        return markets

    # GOLOS
    markets["Mais de 1.5 golos"] = frequency([
        item["total"] >= 2 for item in combined
    ])

    markets["Mais de 2.5 golos"] = frequency([
        item["total"] >= 3 for item in combined
    ])

    markets["Menos de 3.5 golos"] = frequency([
        item["total"] <= 3 for item in combined
    ])

    # AMBAS MARCAM
    markets["Ambas marcam - SIM"] = frequency([
        item["home"] >= 1 and item["away"] >= 1
        for item in combined
    ])

    markets["Ambas marcam - NAO"] = frequency([
        item["home"] == 0 or item["away"] == 0
        for item in combined
    ])

    # RESULTADOS
    home_wins = frequency([
        item["home"] > item["away"]
        for item in home_sample
    ])

    home_draws = frequency([
        item["home"] == item["away"]
        for item in home_sample
    ])

    away_losses = frequency([
        item["away"] > item["home"]
        for item in away_sample
    ])

    away_draws = frequency([
        item["away"] == item["home"]
        for item in away_sample
    ])

    away_wins = frequency([
        item["away"] < item["home"]
        for item in away_sample
    ])

    home_not_lost = frequency([
        item["home"] >= item["away"]
        for item in home_sample
    ])

    away_not_won = frequency([
        item["away"] <= item["home"]
        for item in away_sample
    ])

    away_not_lost = frequency([
        item["away"] >= item["home"]
        for item in away_sample
    ])

    home_not_won = frequency([
        item["home"] <= item["away"]
        for item in home_sample
    ])

    markets["Vitoria casa"] = average_probability(
        home_wins, away_losses
    )

    markets["Empate"] = average_probability(
        home_draws, away_draws
    )

    markets["Vitoria visitante"] = average_probability(
        away_wins,
        frequency([
            item["home"] < item["away"]
            for item in home_sample
        ])
    )

    markets["1X"] = average_probability(
        home_not_lost, away_not_won
    )

    markets["X2"] = average_probability(
        away_not_lost, home_not_won
    )

    # CANTOS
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

    # So avaliamos cantos se existir uma amostra minima
    # de 5 jogos com dados explicitos.
    if len(corner_values) >= MIN_SAMPLE:
        for line in (7.5, 8.5, 9.5, 10.5):
            markets[f"Mais de {line} cantos"] = frequency([
                value > line for value in corner_values
            ])

    return markets


# ============================================================
# ANALISE DE CADA JOGO
# ============================================================

def analyse_fixture(fixture, state):
    fixture_id = str(
        fixture.get("id")
        or fixture.get("fixtureId")
        or ""
    )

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

    # Uma unica entrada por jogo: melhor mercado.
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
            kickoff.strftime("%H:%M")
            if kickoff else "Hora n/d"
        ),
        "market": market,
        "probability": round(probability, 1),
        "home_sample": len(home_sample),
        "away_sample": len(away_sample)
    }


# ============================================================
# RANKING TOP 10
# ============================================================

def rank_signals(signals):
    # Primeiro maior probabilidade.
    # Em empate, maior amostra historica total.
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


# ============================================================
# TELEGRAM
# ============================================================

def telegram_send(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram nao configurado.")
        return False

    url = (
        f"https://api.telegram.org/"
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
        print(f"Erro de envio Telegram: {error}")
        return False


def classification(probability):
    if probability >= 80:
        return "ELEVADA FREQUENCIA"

    if probability >= 75:
        return "FORTE"

    if probability >= 70:
        return "INTERESSANTE"

    return "MINIMO ELEGIVEL"


def format_signal(signal, position):
    home = html.escape(signal["home"])
    away = html.escape(signal["away"])
    market = html.escape(signal["market"])

    return (
        f"<b>#{position} | {home} - {away}</b>\n"
        f"Hora: {signal['kickoff']}\n"
        f"Mercado: <b>{market}</b>\n"
        f"Frequencia historica: "
        f"<b>{signal['probability']:.1f}%</b>\n"
        f"Classificacao: {classification(signal['probability'])}\n"
        f"Amostra: {signal['home_sample']} casa / "
        f"{signal['away_sample']} fora"
    )


def build_message_batches(signals, partial):
    if not signals:
        message = (
            "<b>ALL GREEN PRE-LIVE</b>\n"
            f"Data: {portugal_date()}\n\n"
            "Nao foram encontrados sinais que cumpram "
            f"os criterios minimos de {MIN_PROBABILITY:.0f}%."
        )

        if partial:
            message += (
                "\n\nAnalise parcial: foi atingido "
                "o limite interno de pedidos API."
            )

        return [message]

    batches = []
    current_entries = []

    for index, signal in enumerate(signals, start=1):
        entry = format_signal(signal, index)

        test_entries = current_entries + [entry]

        header = (
            "<b>ALL GREEN PRE-LIVE - TOP 10</b>\n"
            f"Data: {portugal_date()}\n"
            f"Probabilidade minima: {MIN_PROBABILITY:.0f}%\n\n"
        )

        footer = (
            "\n\n<i>Frequencias historicas, "
            "nao garantias de resultado.</i>"
        )

        candidate = header + "\n\n".join(test_entries) + footer

        if (
            len(candidate) > TELEGRAM_MAX_LENGTH
            and current_entries
        ):
            batches.append(current_entries)
            current_entries = [entry]
        else:
            current_entries = test_entries

    if current_entries:
        batches.append(current_entries)

    messages = []

    for batch_number, entries in enumerate(batches, start=1):
        header = (
            "<b>ALL GREEN PRE-LIVE - TOP 10</b>\n"
            f"Data: {portugal_date()}\n"
            f"Probabilidade minima: {MIN_PROBABILITY:.0f}%\n"
        )

        if len(batches) > 1:
            header += (
                f"Parte {batch_number}/{len(batches)}\n"
            )

        header += "\n"

        footer = (
            "\n\n<i>Frequencias historicas, "
            "nao garantias de resultado.</i>"
        )

        if partial and batch_number == len(batches):
            footer += (
                "\n\nAnalise parcial: limite de pedidos "
                "API atingido. Os sinais apresentados "
                "foram encontrados antes da interrupcao."
            )

        messages.append(
            header + "\n\n".join(entries) + footer
        )

    return messages


def send_signals(signals, state):
    sent = set(state.get("sent", []))

    new_signals = [
        signal for signal in signals
        if signal_key(signal) not in sent
    ]

    if not new_signals:
        print("Nao existem novos sinais para enviar.")
        return True

    messages = build_message_batches(
        new_signals,
        ANALYSIS_LIMIT_REACHED
    )

    # Apenas marcamos os sinais como enviados depois
    # de TODOS os blocos terem sido aceites pelo Telegram.
    for number, message in enumerate(messages, start=1):
        print(
            f"Telegram: a enviar mensagem "
            f"{number}/{len(messages)} "
            f"({len(message)} caracteres)"
        )

        if not telegram_send(message):
            print(
                "Falha no envio. Os sinais nao serao "
                "marcados como enviados."
            )
            return False

        time.sleep(1)

    for signal in new_signals:
        sent.add(signal_key(signal))

    state["sent"] = sorted(sent)

    print(
        f"Telegram: {len(new_signals)} sinais enviados."
    )

    return True


# ============================================================
# EXECUCAO PRINCIPAL
# ============================================================

def run_cycle():
    global API_REQUESTS
    global ANALYSIS_LIMIT_REACHED

    API_REQUESTS = 0
    ANALYSIS_LIMIT_REACHED = False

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
    print("=" * 58)

    state = load_state()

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
            print("Limite interno de pedidos API atingido.")
            break

        if ANALYSIS_LIMIT_REACHED:
            break

        home = get_team_name(fixture, "home")
        away = get_team_name(fixture, "away")

        print(
            f"\n[{index}/{len(upcoming)}] "
            f"{home} - {away}"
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

        # Guarda a cache regularmente, incluindo em analise parcial.
        if index % 5 == 0:
            save_state(state)

    # Ordenar todos os sinais encontrados e limitar aos 10 melhores.
    ranked_signals = rank_signals(signals)

    print("\n" + "=" * 58)
    print("RESUMO DA ANALISE")
    print("=" * 58)

    print(f"Jogos por iniciar: {len(upcoming)}")
    print(f"Jogos analisados: {analysed}")
    print(f"Sinais elegiveis encontrados: {len(signals)}")
    print(f"Sinais selecionados para TOP 10: {len(ranked_signals)}")
    print(f"Pedidos API: {API_REQUESTS}/{MAX_API_REQUESTS}")
    print(
        "Equipas em cache: "
        f"{len(state.get('history_cache', {}))}"
    )

    if ANALYSIS_LIMIT_REACHED:
        print(
            "AVISO: ANALISE PARCIAL - limite de pedidos API "
            "atingido."
        )

    print("\nRANKING FINAL:")

    for position, signal in enumerate(ranked_signals, start=1):
        print(
            f"{position}. {signal['home']} - {signal['away']} | "
            f"{signal['market']} | "
            f"{signal['probability']:.1f}%"
        )

    # Envio mesmo quando a analise foi parcial.
    # Os sinais encontrados continuam a ser considerados.
    send_signals(ranked_signals, state)

    # Guarda sempre o estado e a cache.
    save_state(state)

    print("\nALL GREEN PRE-LIVE - CICLO TERMINADO")
    print("=" * 58)


if __name__ == "__main__":
    run_cycle()
