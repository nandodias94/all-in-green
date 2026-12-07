
import os
import json
import time
import html
import base64
import requests

from datetime import datetime, timezone, timedelta

# ============================================================
# ALL GREEN PRE-LIVE - TOP 10
# ============================================================

API_BASE = "https://api.goal-api.com/v1"

# Limpeza da chave: remove espacos e aspas acidentais.
API_KEY = (
    os.getenv("GOAL_API_KEY")
    or os.getenv("FOOTBALL_API_KEY")
    or os.getenv("API_KEY")
    or ""
).strip().strip('"').strip("'").strip()

TELEGRAM_TOKEN = (
    os.getenv("TELEGRAM_BOT_TOKEN") or ""
).strip()

TELEGRAM_CHAT_ID = (
    os.getenv("TELEGRAM_CHAT_ID_NANDO")
    or os.getenv("TELEGRAM_CHAT_ID_CHAT")
    or os.getenv("TELEGRAM_CHAT_ID")
    or ""
).strip()

GITHUB_TOKEN = (
    os.getenv("GITHUB_TOKEN") or ""
).strip()

GITHUB_REPOSITORY = (
    os.getenv("GITHUB_REPOSITORY") or ""
).strip()

GITHUB_BRANCH = (
    os.getenv("GITHUB_BRANCH") or "main"
).strip()

MIN_PROBABILITY = 65.0
MAX_SIGNALS = 10

HISTORY_LIMIT = 30
SAMPLE_SIZE = 10
MIN_SAMPLE = 5

MAX_API_REQUESTS = 55
TELEGRAM_MAX_LENGTH = 3500

CACHE_HOURS = 24
STATE_FILE = "all_green_duo_state.json"

API_REQUESTS = 0
ANALYSIS_LIMIT_REACHED = False

session = requests.Session()

if API_KEY:
    session.headers.update({
        "Authorization": f"Bearer {API_KEY}",
        "Accept": "application/json",
        "User-Agent": "ALL-GREEN-PRELIVE/2.1"
    })


# ============================================================
# DATA E UTILITARIOS
# ============================================================

def portugal_now():
    return datetime.now(timezone.utc)


def portugal_date():
    return portugal_now().strftime("%Y-%m-%d")


def safe_int(value):
    try:
        if value is None or isinstance(value, bool):
            return None
        return int(float(str(value).strip()))
    except (ValueError, TypeError):
        return None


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


def get_team_id(match, side):
    for key in (f"{side}TeamId", f"{side}Id"):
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
    for key in (f"{side}TeamName", f"{side}Name"):
        if match.get(key):
            return str(match[key])

    team = match.get(f"{side}Team")

    if isinstance(team, dict):
        return str(team.get("name") or "Desconhecido")

    return "Desconhecido"


def get_score(match):
    home = None
    away = None

    for key in (
        "homeTeamScore",
        "homeScore",
        "homeGoals",
        "scoreHome"
    ):
        if match.get(key) is not None:
            home = safe_int(match[key])
            break

    for key in (
        "awayTeamScore",
        "awayScore",
        "awayGoals",
        "scoreAway"
    ):
        if match.get(key) is not None:
            away = safe_int(match[key])
            break

    score = match.get("score")

    if isinstance(score, dict):
        if home is None:
            home = safe_int(
                score.get("home")
                if score.get("home") is not None
                else score.get("homeScore")
            )

        if away is None:
            away = safe_int(
                score.get("away")
                if score.get("away") is not None
                else score.get("awayScore")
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

    excluded = (
        "FINISHED", "FT", "AET", "PEN",
        "LIVE", "INPLAY", "IN_PLAY",
        "HALFTIME", "HT", "1H", "2H",
        "POSTPONED", "CANCELLED", "ABANDONED"
    )

    if any(item in status for item in excluded):
        return False

    dt = kickoff_datetime(match)

    if dt is None:
        return False

    return dt > datetime.now(timezone.utc)


# ============================================================
# VALIDACAO DA API
# ============================================================

def validate_configuration():
    print("\nVERIFICACAO DA CONFIGURACAO")

    if not API_KEY:
        print("ERRO: GOAL_API_KEY nao configurada.")
        return False

    if any(char in API_KEY for char in ("\n", "\r", "\t")):
        print("ERRO: a chave contem caracteres de controlo.")
        return False

    if API_KEY.startswith("Bearer "):
        print(
            "ERRO: coloca apenas a chave no secret, "
            "sem o prefixo Bearer."
        )
        return False

    print("GOAL API KEY: configurada.")
    print("Chave ocultada por seguranca.")

    if not TELEGRAM_TOKEN:
        print("AVISO: Telegram bot token nao configurado.")

    if not TELEGRAM_CHAT_ID:
        print("AVISO: Telegram chat ID nao configurado.")

    return True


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

        if response.status_code == 401:
            print("API ERRO 401: chave nao autorizada.")
            return None

        if response.status_code == 403:
            print(
                "API ERRO 403: endpoint nao disponivel "
                "no plano ou sem permissao."
            )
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
                print("API devolveu success=false.")
                return None

        return data

    except requests.RequestException as error:
        print(f"Erro de ligacao API: {error}")
        return None

    except ValueError:
        print("API devolveu resposta JSON invalida.")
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
            print(f"Erro ao ler estado: {error}")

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
        print(f"Erro ao guardar estado local: {error}")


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
                "GitHub: erro ao consultar estado:",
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
                "Erro GitHub:",
                result.status_code,
                result.text[:250]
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
# FIXTURES
# ============================================================

def get_fixtures():
    date = portugal_date()

    response = api_get(f"/fixtures/date/{date}")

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
# CANTOS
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
                    if obj.get("value") is not None
                    else obj.get("total")
                )

                if value is None:
                    value = safe_int(obj.get("count"))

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
# MERCADOS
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
# ANALISE DO JOGO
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
# TOP 10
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
        f'Classificacao: '
        f'{classification(signal["probability"])}\n'
        f'Amostra: {signal["home_sample"]} casa / '
        f'{signal["away_sample"]} fora'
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
        print(f"Erro Telegram: {error}")
        return False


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
                "\n\nAnalise parcial: limite de pedidos API atingido."
            )

        return [message]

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

        candidate = header + "\n\n".join(current + [entry]) + footer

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

    for number, message in enumerate(messages, start=1):
        print(
            f"Telegram: mensagem {number}/{len(messages)} "
            f"({len(message)} caracteres)"
        )

        if not telegram_send(message):
            print("Envio incompleto. Sinais nao marcados como enviados.")
            return False

        time.sleep(1)

    for signal in new_signals:
        sent.add(signal_key(signal))

    state["sent"] = sorted(sent)

    print(f"Telegram: {len(new_signals)} sinais enviados.")

    return True


# ============================================================
# EXECUCAO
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

    if not validate_configuration():
        print("\nExecucao interrompida por configuracao invalida.")
        raise SystemExit(1)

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

    print("\n" + "=" * 58)
    print("RESUMO DA ANALISE")
    print("=" * 58)

    print(f"Jogos por iniciar: {len(upcoming)}")
    print(f"Jogos analisados: {analysed}")
    print(f"Sinais elegiveis encontrados: {len(signals)}")
    print(f"Sinais selecionados para TOP 10: {len(ranked)}")
    print(f"Pedidos API: {API_REQUESTS}/{MAX_API_REQUESTS}")
    print(
        f"Equipas em cache: "
        f"{len(state.get('history_cache', {}))}"
    )

    if ANALYSIS_LIMIT_REACHED:
        print("AVISO: ANALISE PARCIAL.")

    print("\nRANKING FINAL:")

    for position, signal in enumerate(ranked, start=1):
        print(
            f"{position}. {signal['home']} - {signal['away']} | "
            f"{signal['market']} | {signal['probability']:.1f}%"
        )

    send_signals(ranked, state)

    save_state(state)

    print("\nALL GREEN PRE-LIVE - CICLO TERMINADO")
    print("=" * 58)


if __name__ == "__main__":
    run_cycle()
