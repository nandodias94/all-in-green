
import os
import re
import json
import html
import time
import base64
import unicodedata
import requests

from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from urllib.parse import quote

# ============================================================
# ALL GREEN PRE-LIVE - MOTOR ESTATISTICO
#
# MERCADOS:
#   - Mais de 1.5 golos
#   - Mais de 2.5 golos
#   - Menos de 3.5 golos
#   - Ambas marcam SIM / NAO
#   - Vitoria casa / Empate / Vitoria visitante
#   - Dupla hipotese 1X / X2
#   - Mais de 7.5 / 8.5 / 9.5 / 10.5 cantos
#
# FUNCIONAMENTO:
#   - Apenas jogos por iniciar
#   - Historico proprio da GOAL API
#   - Ultimos 10 jogos em casa / fora
#   - Minimo de 5 jogos por amostra
#   - Minimo estatistico de 65%
#   - Uma entrada por jogo
#   - Sem odds
#   - Sem apostas automaticas
#   - Um unico chat Telegram
#   - Cache persistente no GitHub
#   - Mensagens Telegram divididas automaticamente
# ============================================================


# ============================================================
# CONFIGURACAO GERAL
# ============================================================

BASE_URL = "https://api.goal-api.com/v1"
TIMEZONE = ZoneInfo("Europe/Lisbon")

MIN_PROBABILITY = 65.0

PAGE_LIMIT = 100
MAX_FIXTURES = 1000

MAX_API_REQUESTS = 55
MAX_HISTORY_MATCHES = 30

SAMPLE_SIZE = 10
MIN_SAMPLE = 5

CACHE_HOURS = 24
REQUEST_TIMEOUT = 30

STATE_FILE = "all_green_pre_live_state.json"

# Margem de seguranca abaixo do limite de 4096
# caracteres permitido pelo Telegram.
TELEGRAM_MAX_LENGTH = 3500

SESSION = requests.Session()
API_REQUESTS = 0


# ============================================================
# CREDENCIAIS
# ============================================================

API_KEY = (
    os.getenv("FOOTBALL_API_KEY", "").strip()
    or os.getenv("GOAL_API_KEY", "").strip()
)

TELEGRAM_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN", ""
).strip()

CHAT_ID = (
    os.getenv("TELEGRAM_CHAT_ID_NANDO", "").strip()
    or os.getenv("TELEGRAM_CHAT_ID_CHAT", "").strip()
    or os.getenv("TELEGRAM_CHAT_ID", "").strip()
)

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()

GITHUB_REPOSITORY = os.getenv(
    "GITHUB_REPOSITORY", ""
).strip()


# ============================================================
# LOG E UTILITARIOS
# ============================================================

def log(message):
    print(message, flush=True)


def normalize(value):
    value = str(value or "").lower()
    value = unicodedata.normalize("NFD", value)

    return "".join(
        char for char in value
        if unicodedata.category(char) != "Mn"
    ).strip()


def safe_float(value):
    try:
        if isinstance(value, str):
            value = value.strip().replace(",", ".")

        return float(value)

    except (ValueError, TypeError):
        return None


def safe_int(value):
    number = safe_float(value)

    if number is None:
        return None

    return int(number)


def utc_now():
    return datetime.now(timezone.utc)


def parse_datetime(value):
    if not value:
        return None

    try:
        value = str(value).replace("Z", "+00:00")
        result = datetime.fromisoformat(value)

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result

    except Exception:
        return None


# ============================================================
# ESTRUTURA DAS RESPOSTAS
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
# GOAL API
# ============================================================

def api_get(endpoint, params=None):
    global API_REQUESTS

    if API_REQUESTS >= MAX_API_REQUESTS:
        raise RuntimeError(
            "Limite interno de pedidos GOAL API atingido."
        )

    API_REQUESTS += 1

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

    if response.status_code >= 400:
        log("")
        log("========== ERRO GOAL API ==========")
        log("URL: " + response.url)
        log("STATUS: " + str(response.status_code))
        log("RESPOSTA: " + response.text[:1500])
        log("===================================")
        log("")

        response.raise_for_status()

    payload = response.json()

    if isinstance(payload, dict):
        if payload.get("success") is False:
            raise RuntimeError(
                "GOAL API devolveu success=false: "
                + str(payload.get("error"))
            )

    return payload


# ============================================================
# TELEGRAM
# ============================================================

def split_telegram_message(message):
    """
    Divide a mensagem em partes sem ultrapassar
    o limite de seguranca definido.
    """

    blocks = message.split("\n\n")

    messages = []
    current = ""

    for block in blocks:

        candidate = (
            current + "\n\n" + block
            if current else block
        )

        if len(candidate) <= TELEGRAM_MAX_LENGTH:
            current = candidate
            continue

        if current:
            messages.append(current)
            current = ""

        # Se um bloco individual for demasiado grande,
        # divide-o em segmentos mais pequenos.
        while len(block) > TELEGRAM_MAX_LENGTH:
            cut = block.rfind(
                "\n",
                0,
                TELEGRAM_MAX_LENGTH,
            )

            if cut < 1:
                cut = TELEGRAM_MAX_LENGTH

            messages.append(block[:cut])
            block = block[cut:].lstrip()

        current = block

    if current:
        messages.append(current)

    return messages


def telegram_send(message):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        log("Telegram nao configurado.")
        return False

    url = (
        "https://api.telegram.org/"
        f"bot{TELEGRAM_TOKEN}/sendMessage"
    )

    messages = split_telegram_message(message)
    total = len(messages)

    log(
        f"Telegram: mensagem dividida em {total} parte(s)."
    )

    for index, part in enumerate(messages, start=1):

        header = ""

        if total > 1:
            header = (
                f"📨 <b>Parte {index}/{total}</b>\n\n"
            )

        payload = {
            "chat_id": CHAT_ID,
            "text": header + part,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        try:
            response = requests.post(
                url,
                json=payload,
                timeout=REQUEST_TIMEOUT,
            )

            if response.status_code >= 400:
                log(
                    f"Erro Telegram na parte "
                    f"{index}/{total}:"
                )
                log(response.text[:1000])
                return False

            result = response.json()

            if not result.get("ok"):
                log("Erro Telegram: " + str(result))
                return False

            log(
                f"Telegram: parte {index}/{total} enviada."
            )

        except Exception as error:
            log(f"Erro no envio Telegram: {error}")
            return False

    return True


# ============================================================
# MEMORIA LOCAL E GITHUB
# ============================================================

def empty_state():
    return {
        "sent": {},
        "team_cache": {},
    }


def load_state():
    if not os.path.exists(STATE_FILE):
        log("Memoria local: ficheiro ainda nao existe.")
        return empty_state()

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)

        if not isinstance(state, dict):
            state = empty_state()

        state.setdefault("sent", {})
        state.setdefault("team_cache", {})

        return state

    except Exception as error:
        log(f"Erro ao ler memoria: {error}")
        return empty_state()


def save_state_github():
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        log("GitHub: persistencia remota nao configurada.")
        return

    if not os.path.exists(STATE_FILE):
        return

    try:
        with open(STATE_FILE, "rb") as file:
            content = file.read()

        encoded = base64.b64encode(
            content
        ).decode("utf-8")

        url = (
            "https://api.github.com/repos/"
            f"{GITHUB_REPOSITORY}/contents/"
            f"{quote(STATE_FILE)}"
        )

        headers = {
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        check = requests.get(
            url,
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )

        sha = None

        if check.status_code == 200:
            sha = check.json().get("sha")

        elif check.status_code != 404:
            log("Erro a consultar ficheiro no GitHub.")
            log(check.text[:500])
            return

        payload = {
            "message": "Atualizar memoria ALL GREEN PRE-LIVE",
            "content": encoded,
        }

        if sha:
            payload["sha"] = sha

        result = requests.put(
            url,
            headers=headers,
            json=payload,
            timeout=REQUEST_TIMEOUT,
        )

        if result.status_code in (200, 201):
            log("Memoria guardada no GitHub.")

        else:
            log("Erro ao guardar memoria no GitHub.")
            log(result.text[:1000])

    except Exception as error:
        log(f"Erro GitHub: {error}")


def save_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as file:
            json.dump(
                state,
                file,
                ensure_ascii=False,
                indent=2,
            )

        log("Memoria local guardada.")

    except Exception as error:
        log(f"Erro ao guardar memoria: {error}")
        return

    save_state_github()


# ============================================================
# FIXTURES DO DIA
# ============================================================

def get_fixtures(day):
    fixtures = []
    offset = 0

    while len(fixtures) < MAX_FIXTURES:

        log(f"A obter jogos: offset {offset}")

        payload = api_get(
            f"/fixtures/date/{day}",
            {
                "limit": PAGE_LIMIT,
                "offset": offset,
            },
        )

        page = extract_list(payload)

        if not page:
            break

        fixtures.extend(page)

        pagination = (
            payload.get("pagination", {})
            if isinstance(payload, dict)
            else {}
        )

        if isinstance(pagination, dict):
            if pagination.get("hasMore") is False:
                break

        if len(page) < PAGE_LIMIT:
            break

        offset += PAGE_LIMIT

    return fixtures[:MAX_FIXTURES]


# ============================================================
# DADOS DOS JOGOS
# ============================================================

def get_fixture_id(fixture):
    for key in ("id", "fixtureId", "matchId"):
        value = fixture.get(key)

        if value is not None:
            return str(value)

    return None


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

    for key in ("id", "teamId", "team_id"):
        value = team.get(key)

        if value is not None:
            return str(value)

    alternatives = (
        (
            "homeTeamId",
            "home_team_id",
            "homeId",
        )
        if side == "home"
        else (
            "awayTeamId",
            "away_team_id",
            "awayId",
        )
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

    keys = (
        ("homeTeamName", "home_team_name")
        if side == "home"
        else ("awayTeamName", "away_team_name")
    )

    for key in keys:
        if fixture.get(key):
            return str(fixture[key])

    return "Desconhecido"


def get_league_name(fixture):
    league = fixture.get("league")

    if isinstance(league, dict):
        return str(
            league.get("name", "Competicao desconhecida")
        )

    return str(
        fixture.get(
            "leagueName",
            "Competicao desconhecida",
        )
    )


def is_not_started(fixture):
    status = normalize(
        fixture.get("matchStatus")
        or fixture.get("status")
        or fixture.get("shortStatus")
        or ""
    )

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

    period = normalize(fixture.get("matchPeriod", ""))

    if period in (
        "first_half",
        "second_half",
        "half_time",
        "extra_time",
        "penalties",
        "finished",
    ):
        return False

    kickoff = parse_datetime(
        fixture.get("kickoffUtc")
    )

    if kickoff is None:
        return False

    if kickoff <= utc_now():
        return False

    return True


# ============================================================
# CACHE HISTORICA
# ============================================================

def cache_is_valid(cache_item):
    if not isinstance(cache_item, dict):
        return False

    updated = parse_datetime(
        cache_item.get("updated")
    )

    if updated is None:
        return False

    age = (
        utc_now() - updated
    ).total_seconds() / 3600

    return 0 <= age < CACHE_HOURS


def get_team_history(team_id, state):
    team_id = str(team_id)

    cache = state.setdefault("team_cache", {})
    existing = cache.get(team_id)

    if cache_is_valid(existing):
        matches = existing.get("matches", [])

        log(
            f"Historico em cache: equipa {team_id} "
            f"({len(matches)} jogos)"
        )

        return matches

    if API_REQUESTS >= MAX_API_REQUESTS:
        log("Limite API: sem espaco para novo historico.")
        return []

    log(f"A obter historico da equipa {team_id}")

    try:
        payload = api_get(
            f"/teams/{quote(team_id)}/results",
            {
                "limit": MAX_HISTORY_MATCHES,
                "offset": 0,
            },
        )

        matches = extract_list(payload)

        log(
            f"Historico recebido: {len(matches)} jogos "
            f"para {team_id}"
        )

        cache[team_id] = {
            "updated": utc_now().isoformat(),
            "matches": matches,
        }

        return matches

    except requests.exceptions.HTTPError as error:
        log(
            f"Erro no historico da equipa {team_id}: {error}"
        )
        return []

    except Exception as error:
        log(
            f"Historico indisponivel para {team_id}: {error}"
        )
        return []


# ============================================================
# RESULTADOS HISTORICOS
# ============================================================

def get_score(match):
    home_score = None
    away_score = None

    score = match.get("score")

    if isinstance(score, dict):
        for key in ("home", "homeScore", "homeGoals"):
            if score.get(key) is not None:
                home_score = score[key]
                break

        for key in ("away", "awayScore", "awayGoals"):
            if score.get(key) is not None:
                away_score = score[key]
                break

    if home_score is None:
        for key in (
            "homeTeamScore",
            "homeTeamFtScore",
            "homeScore",
            "homeGoals",
            "match_hometeam_score",
            "home_score",
        ):
            if match.get(key) is not None:
                home_score = match[key]
                break

    if away_score is None:
        for key in (
            "awayTeamScore",
            "awayTeamFtScore",
            "awayScore",
            "awayGoals",
            "match_awayteam_score",
            "away_score",
        ):
            if match.get(key) is not None:
                away_score = match[key]
                break

    home_score = safe_int(home_score)
    away_score = safe_int(away_score)

    if home_score is None or away_score is None:
        return None

    if home_score < 0 or away_score < 0:
        return None

    return home_score, away_score


def match_team_ids(match):
    home = get_team_id(match, "home")
    away = get_team_id(match, "away")

    return home, away


def match_is_finished(match):
    status = normalize(
        match.get("matchStatus")
        or match.get("status")
        or match.get("shortStatus")
        or ""
    )

    if status:
        return (
            "finished" in status
            or status in ("ft", "full time")
        )

    return get_score(match) is not None


# ============================================================
# ESTATISTICAS DE CANTOS
# ============================================================

def extract_corner_pair(obj):
    found = []

    def walk(value):
        if isinstance(value, dict):

            name = normalize(
                value.get("type")
                or value.get("name")
                or value.get("statistic")
                or value.get("label")
                or ""
            )

            if "corner" in name:
                home = None
                away = None

                for key in (
                    "home",
                    "homeValue",
                    "home_value",
                ):
                    if value.get(key) is not None:
                        home = safe_int(value[key])
                        break

                for key in (
                    "away",
                    "awayValue",
                    "away_value",
                ):
                    if value.get(key) is not None:
                        away = safe_int(value[key])
                        break

                if (
                    home is not None
                    and away is not None
                    and home >= 0
                    and away >= 0
                ):
                    found.append((home, away))

            for key, child in value.items():
                key_norm = normalize(key)

                if (
                    "corner" in key_norm
                    and isinstance(child, dict)
                ):
                    home = (
                        child.get("home")
                        or child.get("homeValue")
                        or child.get("home_value")
                    )

                    away = (
                        child.get("away")
                        or child.get("awayValue")
                        or child.get("away_value")
                    )

                    home = safe_int(home)
                    away = safe_int(away)

                    if (
                        home is not None
                        and away is not None
                        and home >= 0
                        and away >= 0
                    ):
                        found.append((home, away))

                if isinstance(child, (dict, list)):
                    walk(child)

        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(obj)

    if not found:
        return None

    return found[0]


# ============================================================
# NORMALIZAR HISTORICO POR EQUIPA
# ============================================================

def prepare_team_matches(matches, team_id):
    prepared = []

    for match in matches:
        if not isinstance(match, dict):
            continue

        if not match_is_finished(match):
            continue

        home_id, away_id = match_team_ids(match)

        if home_id is None or away_id is None:
            continue

        if str(team_id) == str(home_id):
            venue = "home"

        elif str(team_id) == str(away_id):
            venue = "away"

        else:
            continue

        score = get_score(match)

        if score is None:
            continue

        home_goals, away_goals = score

        if venue == "home":
            scored = home_goals
            conceded = away_goals
        else:
            scored = away_goals
            conceded = home_goals

        if scored > conceded:
            result = "W"
        elif scored == conceded:
            result = "D"
        else:
            result = "L"

        corners = extract_corner_pair(match)

        total_corners = None

        if corners is not None:
            total_corners = corners[0] + corners[1]

        prepared.append({
            "venue": venue,
            "scored": scored,
            "conceded": conceded,
            "total_goals": home_goals + away_goals,
            "btts": (
                home_goals > 0 and away_goals > 0
            ),
            "result": result,
            "total_corners": total_corners,
            "kickoff": match.get("kickoffUtc", ""),
        })

    # Os resultados da API normalmente ja estao do mais
    # recente para o mais antigo. Se houver datas, ordenar.
    prepared.sort(
        key=lambda item: item.get("kickoff") or "",
        reverse=True,
    )

    return prepared


def select_venue_sample(matches, venue):
    selected = [
        match for match in matches
        if match["venue"] == venue
    ]

    return selected[:SAMPLE_SIZE]


# ============================================================
# CALCULOS ESTATISTICOS
# ============================================================

def frequency(values, condition):
    valid = [
        value for value in values
        if value is not None
    ]

    if not valid:
        return None

    successes = sum(
        1 for value in valid
        if condition(value)
    )

    return 100.0 * successes / len(valid)


def average_probability(probabilities):
    valid = [
        value for value in probabilities
        if value is not None
    ]

    if not valid:
        return None

    return sum(valid) / len(valid)


def evaluate_markets(home_sample, away_sample):
    if (
        len(home_sample) < MIN_SAMPLE
        or len(away_sample) < MIN_SAMPLE
    ):
        return []

    home_goals = [
        match["total_goals"]
        for match in home_sample
    ]

    away_goals = [
        match["total_goals"]
        for match in away_sample
    ]

    home_btts = [
        match["btts"]
        for match in home_sample
    ]

    away_btts = [
        match["btts"]
        for match in away_sample
    ]

    home_results = [
        match["result"]
        for match in home_sample
    ]

    away_results = [
        match["result"]
        for match in away_sample
    ]

    candidates = []

    def add_market(name, home_rate, away_rate):
        probability = average_probability(
            [home_rate, away_rate]
        )

        if probability is None:
            return

        candidates.append({
            "market": name,
            "probability": probability,
        })

    # GOLOS

    add_market(
        "Mais de 1.5 golos",
        frequency(home_goals, lambda x: x >= 2),
        frequency(away_goals, lambda x: x >= 2),
    )

    add_market(
        "Mais de 2.5 golos",
        frequency(home_goals, lambda x: x >= 3),
        frequency(away_goals, lambda x: x >= 3),
    )

    add_market(
        "Menos de 3.5 golos",
        frequency(home_goals, lambda x: x <= 3),
        frequency(away_goals, lambda x: x <= 3),
    )

    # AMBAS MARCAM

    add_market(
        "Ambas marcam - SIM",
        frequency(home_btts, bool),
        frequency(away_btts, bool),
    )

    add_market(
        "Ambas marcam - NAO",
        frequency(home_btts, lambda x: not x),
        frequency(away_btts, lambda x: not x),
    )

    # RESULTADOS

    add_market(
        "Vitoria da casa (1)",
        frequency(home_results, lambda x: x == "W"),
        frequency(away_results, lambda x: x == "L"),
    )

    add_market(
        "Empate (X)",
        frequency(home_results, lambda x: x == "D"),
        frequency(away_results, lambda x: x == "D"),
    )

    add_market(
        "Vitoria visitante (2)",
        frequency(home_results, lambda x: x == "L"),
        frequency(away_results, lambda x: x == "W"),
    )

    add_market(
        "Dupla hipotese 1X",
        frequency(
            home_results,
            lambda x: x in ("W", "D"),
        ),
        frequency(
            away_results,
            lambda x: x in ("L", "D"),
        ),
    )

    add_market(
        "Dupla hipotese X2",
        frequency(
            home_results,
            lambda x: x in ("L", "D"),
        ),
        frequency(
            away_results,
            lambda x: x in ("W", "D"),
        ),
    )

    # CANTOS
    # So entram quando existem dados explicitos
    # suficientes nas duas amostras.

    home_corners = [
        match["total_corners"]
        for match in home_sample
    ]

    away_corners = [
        match["total_corners"]
        for match in away_sample
    ]

    for line in (7.5, 8.5, 9.5, 10.5):

        home_rate = frequency(
            home_corners,
            lambda x: x > line,
        )

        away_rate = frequency(
            away_corners,
            lambda x: x > line,
        )

        if (
            home_rate is not None
            and away_rate is not None
        ):
            add_market(
                f"Mais de {line} cantos",
                home_rate,
                away_rate,
            )

    return candidates


# ============================================================
# ANALISE DE UM JOGO
# ============================================================

def analyse_fixture(fixture, state):
    fixture_id = get_fixture_id(fixture)

    home_id = get_team_id(fixture, "home")
    away_id = get_team_id(fixture, "away")

    if not fixture_id or not home_id or not away_id:
        log("  Jogo ignorado: falta ID de equipa ou jogo.")
        return None

    home_history = get_team_history(
        home_id,
        state,
    )

    if API_REQUESTS >= MAX_API_REQUESTS:
        log("  Limite API atingido antes do historico visitante.")
        return None

    away_history = get_team_history(
        away_id,
        state,
    )

    home_matches = prepare_team_matches(
        home_history,
        home_id,
    )

    away_matches = prepare_team_matches(
        away_history,
        away_id,
    )

    home_sample = select_venue_sample(
        home_matches,
        "home",
    )

    away_sample = select_venue_sample(
        away_matches,
        "away",
    )

    log(
        f"  Amostra casa: {len(home_sample)} | "
        f"Amostra fora: {len(away_sample)}"
    )

    if (
        len(home_sample) < MIN_SAMPLE
        or len(away_sample) < MIN_SAMPLE
    ):
        log("  Sem amostra suficiente.")
        return None

    candidates = evaluate_markets(
        home_sample,
        away_sample,
    )

    eligible = [
        item for item in candidates
        if item["probability"] >= MIN_PROBABILITY
    ]

    if not eligible:
        return None

    eligible.sort(
        key=lambda item: item["probability"],
        reverse=True,
    )

    best = eligible[0]

    home_corner_count = sum(
        1 for match in home_sample
        if match["total_corners"] is not None
    )

    away_corner_count = sum(
        1 for match in away_sample
        if match["total_corners"] is not None
    )

    return {
        "fixture_id": fixture_id,
        "home": get_team_name(fixture, "home"),
        "away": get_team_name(fixture, "away"),
        "league": get_league_name(fixture),
        "kickoff": fixture.get("kickoffUtc", ""),
        "market": best["market"],
        "probability": best["probability"],
        "home_sample": len(home_sample),
        "away_sample": len(away_sample),
        "home_corner_sample": home_corner_count,
        "away_corner_sample": away_corner_count,
    }


# ============================================================
# FORMATACAO TELEGRAM
# ============================================================

def format_signal(signal, number):
    probability = signal["probability"]

    return (
        f"<b>{number}. "
        f"{html.escape(signal['home'])} vs "
        f"{html.escape(signal['away'])}</b>\n"
        f"🏆 {html.escape(signal['league'])}\n"
        f"🎯 Mercado: <b>{html.escape(signal['market'])}</b>\n"
        f"📊 Estimativa estatistica: "
        f"<b>{probability:.1f}%</b>\n"
        f"📚 Amostra: "
        f"{signal['home_sample']} jogos casa / "
        f"{signal['away_sample']} jogos fora\n"
        f"🆔 <code>{html.escape(signal['fixture_id'])}</code>"
    )


def format_message(day, signals, fixture_count):
    now = datetime.now(TIMEZONE).strftime("%H:%M")

    lines = [
        "🟢 <b>ALL GREEN PRE-LIVE</b>",
        "",
        f"📅 Data: <b>{day}</b>",
        f"🕒 Analise: {now}",
        "",
        f"⚽ Jogos por iniciar: <b>{fixture_count}</b>",
        f"🎯 Minimo estatistico: <b>{MIN_PROBABILITY:.0f}%</b>",
        "📌 Uma entrada por jogo",
        "📊 Motor estatistico proprio",
        "",
    ]

    if not signals:
        lines.extend([
            "ℹ️ <b>Nao foram encontradas entradas.</b>",
            "",
            "Nenhum jogo reuniu os criterios ou "
            "nao existiam amostras historicas suficientes.",
        ])

    else:
        lines.append(
            f"✅ <b>{len(signals)} entradas encontradas</b>"
        )
        lines.append("")

        for number, signal in enumerate(signals, start=1):
            lines.append(
                format_signal(signal, number)
            )
            lines.append("")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        "ℹ️ Estimativas baseadas em frequencias historicas.",
        "⚠️ Nao representam probabilidades oficiais.",
        "⚠️ Resultados passados nao garantem resultados futuros.",
        "🚫 Odds e apostas automaticas desativadas.",
    ])

    return "\n".join(lines)


# ============================================================
# CICLO PRINCIPAL
# ============================================================

def run_cycle():
    global API_REQUESTS

    API_REQUESTS = 0

    now = datetime.now(TIMEZONE)
    day = now.strftime("%Y-%m-%d")

    log("")
    log("============================================================")
    log("        ALL GREEN PRE-LIVE - MOTOR ESTATISTICO")
    log("============================================================")
    log(f"Data Portugal: {day}")
    log(f"Probabilidade minima: {MIN_PROBABILITY}%")
    log(f"Historico consultado: ate {MAX_HISTORY_MATCHES} jogos")
    log(f"Amostra pretendida: ultimos {SAMPLE_SIZE} casa/fora")
    log(f"Amostra minima: {MIN_SAMPLE}")
    log("Mercados: GOLOS + RESULTADOS + AMBAS MARCAM + CANTOS")
    log("Uma entrada por jogo: SIM")
    log("Apenas jogos nao iniciados: SIM")
    log("Endpoint predictions: DESATIVADO")
    log("Odds: DESATIVADAS")
    log("Apostas automaticas: DESATIVADAS")
    log(f"Limite API: {MAX_API_REQUESTS} pedidos")
    log("============================================================")
    log("")

    if not API_KEY:
        raise RuntimeError(
            "Falta FOOTBALL_API_KEY ou GOAL_API_KEY."
        )

    if not TELEGRAM_TOKEN:
        raise RuntimeError(
            "Falta TELEGRAM_BOT_TOKEN."
        )

    if not CHAT_ID:
        raise RuntimeError(
            "Falta o ID do chat Telegram."
        )

    state = load_state()

    # --------------------------------------------------------
    # 1. JOGOS DO DIA
    # --------------------------------------------------------

    fixtures = get_fixtures(day)

    upcoming = [
        fixture for fixture in fixtures
        if isinstance(fixture, dict)
        and is_not_started(fixture)
    ]

    upcoming.sort(
        key=lambda item: item.get("kickoffUtc", "")
    )

    log(f"Jogos recebidos: {len(fixtures)}")
    log(f"Jogos ainda nao iniciados: {len(upcoming)}")
    log("")

    # --------------------------------------------------------
    # 2. ANALISE ESTATISTICA
    # --------------------------------------------------------

    signals = []

    for index, fixture in enumerate(upcoming, start=1):

        home = get_team_name(fixture, "home")
        away = get_team_name(fixture, "away")

        log(
            f"[{index}/{len(upcoming)}] "
            f"{home} vs {away}"
        )

        # Se ja nao houver pedidos disponiveis,
        # termina a analise sem interromper o envio.
        if API_REQUESTS >= MAX_API_REQUESTS:
            log(
                "Limite de pedidos atingido. "
                "Analise interrompida."
            )
            break

        try:
            signal = analyse_fixture(
                fixture,
                state,
            )

            if signal:
                signals.append(signal)

                log(
                    f"  SINAL: {signal['market']} "
                    f"- {signal['probability']:.1f}%"
                )

            else:
                log("  Sem sinal elegivel.")

        except RuntimeError as error:
            log(f"  Analise interrompida: {error}")
            break

        except Exception as error:
            log(f"  Erro neste jogo: {error}")
            continue

    # --------------------------------------------------------
    # 3. ORDENAR SINAIS
    # --------------------------------------------------------

    signals.sort(
        key=lambda item: item["probability"],
        reverse=True,
    )

    # --------------------------------------------------------
    # 4. EVITAR REPETICOES
    # --------------------------------------------------------

    sent_by_date = state.setdefault("sent", {})
    sent_ids = set(sent_by_date.get(day, []))

    new_signals = [
        signal for signal in signals
        if signal["fixture_id"] not in sent_ids
    ]

    # --------------------------------------------------------
    # 5. RESUMO
    # --------------------------------------------------------

    log("")
    log("================ RESULTADO ================")
    log(f"Jogos recebidos: {len(fixtures)}")
    log(f"Jogos por iniciar: {len(upcoming)}")
    log(f"Jogos com sinal elegivel: {len(signals)}")
    log(f"Novos sinais: {len(new_signals)}")
    log(f"Pedidos API: {API_REQUESTS}/{MAX_API_REQUESTS}")
    log(
        f"Equipas em cache: "
        f"{len(state.get('team_cache', {}))}"
    )
    log("===========================================")
    log("")

    # --------------------------------------------------------
    # 6. TELEGRAM
    # --------------------------------------------------------

    if new_signals:

        message = format_message(
            day,
            new_signals,
            len(upcoming),
        )

        if telegram_send(message):

            for signal in new_signals:
                sent_ids.add(signal["fixture_id"])

            sent_by_date[day] = sorted(sent_ids)

            log(
                "Telegram: todos os sinais foram enviados."
            )

        else:
            log(
                "Telegram: envio incompleto. "
                "Os sinais nao foram marcados como enviados."
            )

    else:
        log("Nao existem novos sinais para enviar.")

    # --------------------------------------------------------
    # 7. GUARDAR MEMORIA
    # --------------------------------------------------------

    state["sent"] = sent_by_date

    # Manter apenas os ultimos 7 dias de sinais.
    dates = sorted(state["sent"].keys())

    for old_date in dates[:-7]:
        state["sent"].pop(old_date, None)

    save_state(state)

    log("")
    log("ALL GREEN PRE-LIVE - CICLO CONCLUIDO")
    log("")


# ============================================================
# EXECUCAO
# ============================================================

if __name__ == "__main__":

    try:
        run_cycle()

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
