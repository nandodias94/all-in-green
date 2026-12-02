
import os
import re
import json
import time
import base64
import html
import unicodedata
import requests

from datetime import datetime, timezone

# ============================================================
# ALL GREEN ULTIMATE - NOVA VERSAO
#
# ALL GREEN CHAT:
#   1. MOTOR UNICO - PRESSAO + MOMENTUM + CONTEXTO
#
# ALL GREEN NANDO:
#   2. CANTOS
#   3. OVER GOLOS
#
# GOAL API | DOIS TELEGRAMS | UMA EXECUCAO
# SEM ODDS | SEM MULTIPLAS | SEM APOSTAS AUTOMATICAS
# ============================================================

BASE_URL = "https://api.goal-api.com/v1"

API_KEY = (
    os.getenv("FOOTBALL_API_KEY", "").strip()
    or os.getenv("GOAL_API_KEY", "").strip()
)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

CHAT_CHAT = (
    os.getenv("TELEGRAM_CHAT_ID_CHAT", "").strip()
    or os.getenv("TELEGRAM_CHAT_ID", "").strip()
)

CHAT_NANDO = os.getenv("TELEGRAM_CHAT_ID_NANDO", "").strip()

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()

STATE_FILE = "all_green_ultimate_state.json"

REQUEST_TIMEOUT = 20
MAX_API_REQUESTS = 55
MAX_LIVE_MATCHES = 100

LOOP_MINUTES = int(os.getenv("LOOP_MINUTES", "0"))
LOOP_INTERVAL_SECONDS = int(os.getenv("LOOP_INTERVAL_SECONDS", "300"))

# ============================================================
# NOVO MOTOR CHAT - PRESSAO E MOMENTUM
# ============================================================

CHAT_MIN_MINUTE = 12
CHAT_MAX_MINUTE = 88

CHAT_MIN_QUALITY = 7
CHAT_MIN_MOMENTUM_INDICATORS = 2

CHAT_MIN_TOTAL_SHOTS = 9
CHAT_MIN_TOTAL_TARGET = 3
CHAT_MIN_TOTAL_DANGEROUS = 30
CHAT_MIN_TOTAL_CORNERS = 3

CHAT_DELTA_SHOTS = 2
CHAT_DELTA_TARGET = 1
CHAT_DELTA_DANGEROUS = 7
CHAT_DELTA_CORNERS = 1

CHAT_MAX_GOAL_DIFF = 2

# ============================================================
# ALL GREEN NANDO - CANTOS
# ============================================================

CN_MIN_MINUTE = int(os.getenv("CN_MIN_MINUTE", "80"))
CN_MAX_MINUTE = int(os.getenv("CN_MAX_MINUTE", "88"))

CN_MAX_GOAL_DIFF = 1
CN_MIN_TOTAL_CORNERS = 6
CN_MIN_TEAM_CORNERS = 4
CN_MIN_TEAM_SHOTS = 10
CN_MIN_DA_PER_MINUTE = 0.45
CN_LINE_OFFSET = 0.5

# ============================================================
# ALL GREEN NANDO - OVER GOLOS
# ============================================================

OG_MIN_MINUTE = 30
OG_MAX_MINUTE = 70
OG_MAX_GOAL_DIFF = 1
OG_MAX_TOTAL_GOALS = 2
OG_MIN_COMBINED_ON_TARGET = 5
OG_MIN_TEAM_ON_TARGET = 3
OG_MIN_COMBINED_DA_PER_MINUTE = 1.0

OG_RECENT_MATCHES = 10
OG_MIN_HISTORY_AVG_GOALS = 2.6
OG_LINE_OFFSET = 0.5

# ============================================================
# PROTECAO API
# ============================================================

API_COUNTER = 0
API_CACHE = {}
STATS_CACHE = {}

HISTORY_CACHE_HOURS = 12
SIGNAL_EXPIRY_HOURS = 6
FAST_GREEN_MINUTES = 3

ENGINES = {
    "CHAT": {
        "name": "ALL GREEN CHAT - PRESSAO",
        "destination": "CHAT"
    },
    "CN": {
        "name": "CANTOS",
        "destination": "NANDO"
    },
    "OG": {
        "name": "OVER GOLOS",
        "destination": "NANDO"
    }
}

session = requests.Session()
session.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json",
    "Content-Type": "application/json"
})


class BudgetExceeded(Exception):
    pass


# ============================================================
# UTILITARIOS
# ============================================================

def now_utc():
    return datetime.now(timezone.utc)


def timestamp():
    return now_utc().isoformat()


def norm(value):
    value = unicodedata.normalize(
        "NFKD", str(value or "").lower()
    ).encode("ascii", "ignore").decode("ascii")

    return " ".join(
        re.sub(r"[^a-z0-9]+", " ", value).split()
    )


def number(value):
    if isinstance(value, dict):
        value = value.get("value")

    if value is None or isinstance(value, bool):
        return None

    match = re.search(
        r"-?\d+(?:[.,]\d+)?",
        str(value).replace("%", "")
    )

    if not match:
        return None

    try:
        return float(match.group().replace(",", "."))
    except ValueError:
        return None


def get_value(data, *keys):
    if not isinstance(data, dict):
        return None

    for key in keys:
        if data.get(key) is not None:
            return data[key]

    return None


def get_list(data):
    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        for key in (
            "results", "fixtures", "matches",
            "live", "items", "events", "data"
        ):
            if isinstance(data.get(key), list):
                return data[key]

    return []


def minutes_since(value):
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (now_utc() - dt).total_seconds() / 60
    except Exception:
        return None


def safe_int(value, default=0):
    try:
        return int(value)
    except Exception:
        return default


# ============================================================
# API - CONTROLO GLOBAL DE PEDIDOS
# ============================================================

def api_get(endpoint, params=None):
    global API_COUNTER

    cache_key = endpoint + "|" + json.dumps(
        params or {}, sort_keys=True
    )

    if cache_key in API_CACHE:
        return API_CACHE[cache_key]

    if API_COUNTER >= MAX_API_REQUESTS:
        raise BudgetExceeded(
            "Limite interno de pedidos por ciclo atingido."
        )

    response = session.get(
        BASE_URL + endpoint,
        params=params,
        timeout=REQUEST_TIMEOUT
    )

    API_COUNTER += 1

    if response.status_code == 401:
        raise Exception("Goal API: chave invalida.")

    if response.status_code == 403:
        raise Exception("Goal API: acesso recusado.")

    if response.status_code == 429:
        raise BudgetExceeded("Goal API: limite 429.")

    response.raise_for_status()

    result = response.json()

    if isinstance(result, dict):
        if result.get("success") is False:
            raise Exception(str(result))

        result = result.get("data", result)

    API_CACHE[cache_key] = result
    return result


# ============================================================
# TELEGRAM - DOIS DESTINOS
# ============================================================

def send_telegram(engine, message):
    if not BOT_TOKEN:
        raise Exception("Token Telegram em falta.")

    destination = ENGINES[engine]["destination"]

    chat_id = (
        CHAT_CHAT if destination == "CHAT"
        else CHAT_NANDO
    )

    if not chat_id:
        raise Exception(
            f"Chat Telegram em falta para {destination}."
        )

    url = (
        f"https://api.telegram.org/bot"
        f"{BOT_TOKEN}/sendMessage"
    )

    response = requests.post(
        url,
        json={
            "chat_id": chat_id,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        },
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()
    data = response.json()

    if not data.get("ok"):
        raise Exception(str(data))

    return True


# ============================================================
# MEMORIA CENTRAL
# ============================================================

def empty_record():
    return {
        "green": 0,
        "red": 0,
        "void": 0,
        "fast_green": 0
    }


def default_state():
    return {
        "sent": {engine: [] for engine in ENGINES},
        "pending": [],
        "history_cache": {},
        "record": {
            engine: empty_record()
            for engine in ENGINES
        },
        "live_snapshots": {}
    }


def load_state():
    defaults = default_state()
    state = None

    if GITHUB_TOKEN and GITHUB_REPOSITORY:
        try:
            url = (
                f"https://api.github.com/repos/"
                f"{GITHUB_REPOSITORY}/contents/{STATE_FILE}"
            )

            response = requests.get(
                url,
                headers={
                    "Authorization": f"Bearer {GITHUB_TOKEN}",
                    "Accept": "application/vnd.github+json"
                },
                timeout=15
            )

            if response.status_code == 200:
                data = response.json()
                content = base64.b64decode(
                    data["content"]
                ).decode("utf-8")

                state = json.loads(content)
                state["_sha"] = data["sha"]

        except Exception as e:
            print("Erro memoria GitHub:", e)

    if state is None:
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            state = defaults

    # Migracao segura da memoria antiga.
    for key, value in defaults.items():
        state.setdefault(key, value)

    for engine in ENGINES:
        state["sent"].setdefault(engine, [])
        state["record"].setdefault(engine, empty_record())

        for key, value in empty_record().items():
            state["record"][engine].setdefault(key, value)

    # Eliminar pendentes de motores antigos que ja nao existem.
    state["pending"] = [
        item for item in state["pending"]
        if item.get("engine") in ENGINES
    ]

    return state


def save_state(state):
    clean = {
        "sent": state["sent"],
        "pending": state["pending"],
        "history_cache": state["history_cache"],
        "record": state["record"],
        "live_snapshots": state["live_snapshots"]
    }

    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(
                clean,
                f,
                ensure_ascii=False,
                indent=2
            )
    except Exception as e:
        print("Erro a guardar estado local:", e)

    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        return

    try:
        url = (
            f"https://api.github.com/repos/"
            f"{GITHUB_REPOSITORY}/contents/{STATE_FILE}"
        )

        payload = {
            "message": "ALL GREEN - atualizar memoria",
            "content": base64.b64encode(
                json.dumps(
                    clean,
                    ensure_ascii=False,
                    indent=2
                ).encode("utf-8")
            ).decode("utf-8")
        }

        if state.get("_sha"):
            payload["sha"] = state["_sha"]

        response = requests.put(
            url,
            headers={
                "Authorization": f"Bearer {GITHUB_TOKEN}",
                "Accept": "application/vnd.github+json"
            },
            json=payload,
            timeout=20
        )

        if response.status_code in (200, 201):
            state["_sha"] = response.json()["content"]["sha"]
            print("Memoria guardada no GitHub.")
        else:
            print(
                "Erro GitHub ao guardar memoria:",
                response.status_code,
                response.text[:200]
            )

    except Exception as e:
        print("Erro a persistir estado:", e)


# ============================================================
# DADOS DOS JOGOS
# ============================================================

def fixture_id(match):
    value = get_value(
        match, "id", "fixtureId", "matchId"
    )
    return str(value) if value else None


def get_team(match, side):
    team = match.get(side + "Team", {})
    return team if isinstance(team, dict) else {}


def team_name(match, side):
    return (
        get_team(match, side).get("name")
        or match.get(side + "TeamName")
        or match.get(side + "_team_name")
        or "Desconhecida"
    )


def team_id(match, side):
    team = get_team(match, side)

    return (
        team.get("id")
        or team.get("teamId")
        or get_value(
            match,
            side + "TeamId",
            side + "_team_id"
        )
    )


def league_name(match):
    league = match.get("league")
    name = league.get("name") if isinstance(league, dict) else None

    return html.escape(
        str(match.get("leagueName") or name or "Competicao")
    )


def get_score(match):
    home = get_value(
        match,
        "homeTeamScore", "homeScore",
        "home_score", "match_hometeam_score"
    )

    away = get_value(
        match,
        "awayTeamScore", "awayScore",
        "away_score", "match_awayteam_score"
    )

    score = match.get("score", {})

    if isinstance(score, dict):
        home = home if home is not None else score.get("home")
        away = away if away is not None else score.get("away")

    home = number(home)
    away = number(away)

    if home is None or away is None:
        return None, None

    return int(home), int(away)


def get_minute(match):
    value = get_value(
        match,
        "matchMinute", "matchElapsed",
        "elapsed", "minute"
    )

    if value is None:
        clock = match.get("clock")
        if isinstance(clock, dict):
            value = get_value(
                clock,
                "matchMinute", "matchElapsed",
                "elapsed", "minute"
            )

    if value is None:
        return None

    text = str(value).replace("'", "").strip()

    if "+" in text:
        text = text.split("+")[0]

    if ":" in text:
        text = text.split(":")[0]

    try:
        return int(float(text))
    except Exception:
        return None


def get_period(match):
    period = get_value(
        match, "matchPeriod", "period"
    ) or ""

    if not period and isinstance(match.get("clock"), dict):
        period = match["clock"].get("period", "")

    return norm(period).replace(" ", "_").upper()


def get_status(match):
    return norm(
        get_value(match, "matchStatus", "status") or ""
    ).replace(" ", "_").upper()


def is_half_time(match):
    return (
        get_period(match) in {
            "HALF_TIME", "HT", "HALFTIME"
        }
        or get_status(match) in {
            "HT", "HALF_TIME", "HALFTIME"
        }
    )


def is_second_half(match):
    return (
        get_period(match) in {
            "SECOND_HALF", "2ND_HALF", "2H", "SECONDHALF"
        }
        or get_status(match) in {
            "2H", "SECOND_HALF", "SECONDHALF"
        }
    )


def is_completed(match, allow_empty=False):
    status = get_status(match)

    if allow_empty and not status:
        return True

    return status in {
        "FT", "FINISHED", "FULL_TIME",
        "FINISHED_AET", "FINISHED_PEN",
        "AET", "PEN"
    }


# ============================================================
# ESTATISTICAS LIVE
# ============================================================

ALIASES = {
    "shots": [
        "shots total", "total shots", "shots",
        "total attempts", "remates", "total de remates"
    ],
    "on_target": [
        "shots on goal", "shots on target",
        "on target", "remates enquadrados",
        "remates a baliza"
    ],
    "off_target": [
        "shots off goal", "shots off target",
        "off target"
    ],
    "dangerous": [
        "dangerous attacks", "dangerous attack",
        "ataques perigosos"
    ],
    "corners": [
        "corners", "corner kicks", "corner", "cantos"
    ],
    "red_cards": [
        "red cards", "red card", "cartoes vermelhos"
    ]
}


def extract_stat_list(data):
    if isinstance(data, list):
        return data

    if not isinstance(data, dict):
        return []

    match = data.get("match")

    if isinstance(match, dict):
        full = match.get("fullTime")
        if isinstance(full, list):
            return full

    for key in ("fullTime", "statistics", "stats"):
        if isinstance(data.get(key), list):
            return data[key]

    for key in ("data", "results"):
        if isinstance(data.get(key), dict):
            result = extract_stat_list(data[key])
            if result:
                return result

    return []


def extract_pair(stats, aliases, use_max=False):
    accepted = {norm(x) for x in aliases}
    pairs = []

    for stat in stats:
        if not isinstance(stat, dict):
            continue

        name = get_value(
            stat, "type", "name", "statType",
            "label", "title", "key"
        )

        if norm(name) not in accepted:
            continue

        home = number(get_value(
            stat, "home", "homeValue", "home_value"
        ))

        away = number(get_value(
            stat, "away", "awayValue", "away_value"
        ))

        if home is None or away is None:
            values = stat.get("values")
            if isinstance(values, list) and len(values) >= 2:
                home = number(values[0])
                away = number(values[1])

        if home is not None and away is not None:
            pairs.append((home, away))

    if not pairs:
        return None, None

    if use_max:
        return (
            max(p[0] for p in pairs),
            max(p[1] for p in pairs)
        )

    return pairs[-1]


def live_stats(fid):
    if fid in STATS_CACHE:
        return STATS_CACHE[fid]

    raw = api_get(f"/fixtures/{fid}/statistics")
    rows = extract_stat_list(raw)

    if not rows:
        STATS_CACHE[fid] = None
        return None

    result = {}

    for name, aliases in ALIASES.items():
        result[name] = extract_pair(
            rows,
            aliases,
            use_max=(name == "corners")
        )

    shots = result["shots"]
    on = result["on_target"]
    off = result["off_target"]

    if (
        shots[0] is None
        and on[0] is not None
        and off[0] is not None
    ):
        result["shots"] = (
            on[0] + off[0],
            on[1] + off[1]
        )

    result["home"] = {
        name: pair[0]
        for name, pair in result.items()
        if isinstance(pair, tuple)
    }

    result["away"] = {
        name: pair[1]
        for name, pair in result.items()
        if isinstance(pair, tuple)
    }

    STATS_CACHE[fid] = result
    return result


def total_stat(stats, name):
    if not stats or name not in stats:
        return None

    pair = stats[name]

    if not isinstance(pair, tuple):
        return None

    h, a = pair

    if h is None or a is None:
        return None

    return h + a


def total_corners(stats):
    return total_stat(stats, "corners")


def has_red_card(stats):
    if not stats:
        return False

    pair = stats.get("red_cards", (None, None))
    return any(x is not None and x > 0 for x in pair)


# ============================================================
# NOVO MOTOR CHAT - MEMORIA DE MOMENTUM
# ============================================================

def current_snapshot(stats, match):
    home, away = get_score(match)

    return {
        "minute": get_minute(match),
        "home_score": home,
        "away_score": away,
        "shots": total_stat(stats, "shots"),
        "on_target": total_stat(stats, "on_target"),
        "dangerous": total_stat(stats, "dangerous"),
        "corners": total_stat(stats, "corners"),
        "timestamp": timestamp()
    }


def calculate_delta(current, previous):
    result = {}

    for key in (
        "shots", "on_target", "dangerous", "corners"
    ):
        now_value = current.get(key)
        old_value = previous.get(key)

        if now_value is None or old_value is None:
            result[key] = None
        else:
            # Protecao contra correcao de estatisticas da API.
            result[key] = max(0, now_value - old_value)

    return result


def update_and_get_momentum(fid, stats, match, state):
    current = current_snapshot(stats, match)
    previous = state["live_snapshots"].get(fid)

    # Primeira observacao: guardar base, ainda sem momentum.
    if not previous:
        state["live_snapshots"][fid] = current
        return None, None

    old_minute = previous.get("minute")
    new_minute = current.get("minute")

    # Se o jogo recuou de minuto ou houve reinicio,
    # atualizar a base sem calcular um delta incorreto.
    if (
        old_minute is None
        or new_minute is None
        or new_minute <= old_minute
    ):
        state["live_snapshots"][fid] = current
        return None, None

    delta = calculate_delta(current, previous)

    # Atualizar sempre a memoria para a proxima execucao.
    state["live_snapshots"][fid] = current

    return delta, previous


def analyse_new_chat(match, stats, state):
    fid = fixture_id(match)
    minute = get_minute(match)
    home, away = get_score(match)

    if not fid or minute is None or home is None or away is None:
        return None

    if not CHAT_MIN_MINUTE <= minute <= CHAT_MAX_MINUTE:
        return None

    if abs(home - away) > CHAT_MAX_GOAL_DIFF:
        return None

    if is_half_time(match) or is_completed(match):
        return None

    if has_red_card(stats):
        return None

    shots = total_stat(stats, "shots")
    target = total_stat(stats, "on_target")
    dangerous = total_stat(stats, "dangerous")
    corners = total_stat(stats, "corners")

    # Estatisticas essenciais em falta: nao inventar.
    if shots is None or target is None or dangerous is None:
        return None

    if (
        shots < CHAT_MIN_TOTAL_SHOTS
        or target < CHAT_MIN_TOTAL_TARGET
        or dangerous < CHAT_MIN_TOTAL_DANGEROUS
    ):
        return None

    delta, previous = update_and_get_momentum(
        fid, stats, match, state
    )

    if delta is None:
        return None

    momentum_hits = 0
    reasons = []

    if delta.get("shots") is not None:
        if delta["shots"] >= CHAT_DELTA_SHOTS:
            momentum_hits += 1
            reasons.append(
                f"+{delta['shots']:.0f} remates desde a observacao anterior"
            )

    if delta.get("on_target") is not None:
        if delta["on_target"] >= CHAT_DELTA_TARGET:
            momentum_hits += 1
            reasons.append(
                f"+{delta['on_target']:.0f} remates enquadrados"
            )

    if delta.get("dangerous") is not None:
        if delta["dangerous"] >= CHAT_DELTA_DANGEROUS:
            momentum_hits += 1
            reasons.append(
                f"+{delta['dangerous']:.0f} ataques perigosos"
            )

    if delta.get("corners") is not None:
        if delta["corners"] >= CHAT_DELTA_CORNERS:
            momentum_hits += 1
            reasons.append(
                f"+{delta['corners']:.0f} cantos"
            )

    if momentum_hits < CHAT_MIN_MOMENTUM_INDICATORS:
        return None

    quality = 0
    indicators = []

    # Volume total.
    if shots >= 15:
        quality += 2
        indicators.append("Volume elevado de remates")
    elif shots >= 11:
        quality += 1
        indicators.append("Bom volume de remates")

    if target >= 6:
        quality += 2
        indicators.append("6+ remates enquadrados")
    elif target >= 4:
        quality += 1
        indicators.append("4+ remates enquadrados")

    if dangerous >= 55:
        quality += 2
        indicators.append("55+ ataques perigosos")
    elif dangerous >= 40:
        quality += 1
        indicators.append("40+ ataques perigosos")

    if corners is not None:
        if corners >= 8:
            quality += 1
            indicators.append("Pressao traduzida em cantos")
        elif corners >= 5:
            quality += 0.5

    # Momentum recente.
    quality += min(momentum_hits, 3)

    if delta.get("on_target") is not None and delta["on_target"] >= 2:
        quality += 1
        indicators.append("Aumento recente de remates enquadrados")

    # Jogo empatado ou equipa em desvantagem pode manter
    # incentivo ofensivo; nao e por si so uma aprovacao.
    if home == away:
        indicators.append("Resultado empatado")

    quality = min(10, round(quality))

    if quality < CHAT_MIN_QUALITY:
        return None

    if not reasons:
        return None

    return {
        "score": quality,
        "minute": minute,
        "home_score": home,
        "away_score": away,
        "baseline": home + away,
        "what": "goals",
        "shots": shots,
        "target": target,
        "dangerous": dangerous,
        "corners": corners,
        "momentum_hits": momentum_hits,
        "reasons": reasons,
        "indicators": indicators
    }


# ============================================================
# HISTORICO DE GOLOS - OVER GOLOS NANDO
# ============================================================

def team_goal_history(team, state):
    key = str(team)

    cached = state["history_cache"].get(key)
    age = minutes_since(cached.get("timestamp")) if cached else None

    if age is not None and age < HISTORY_CACHE_HOURS * 60:
        return cached.get("totals")

    data = api_get(
        f"/teams/{key}/results",
        {"limit": 15}
    )

    games = []

    for match in get_list(data):
        if not isinstance(match, dict):
            continue

        if not is_completed(match, allow_empty=True):
            continue

        home, away = get_score(match)

        if home is None:
            continue

        date = (
            match.get("kickoffUtc")
            or match.get("matchDate")
            or match.get("date")
            or ""
        )

        games.append((str(date), home + away))

    games.sort(key=lambda x: x[0], reverse=True)

    totals = [
        item[1] for item in games[:OG_RECENT_MATCHES]
    ]

    if len(totals) < OG_RECENT_MATCHES:
        return None

    state["history_cache"][key] = {
        "timestamp": timestamp(),
        "totals": totals
    }

    return totals


# ============================================================
# MOTOR CANTOS - ALL GREEN NANDO
# ============================================================

def analyse_corners(match, stats):
    home, away = get_score(match)
    minute = get_minute(match)

    if home is None or away is None or minute is None:
        return None

    if not is_second_half(match):
        return None

    if not CN_MIN_MINUTE <= minute <= CN_MAX_MINUTE:
        return None

    if abs(home - away) > CN_MAX_GOAL_DIFF:
        return None

    if has_red_card(stats):
        return None

    total = total_corners(stats)

    if total is None or total < CN_MIN_TOTAL_CORNERS:
        return None

    best = None

    for side, own, opponent in (
        ("home", home, away),
        ("away", away, home)
    ):
        if own > opponent:
            continue

        s = stats[side]

        shots = s.get("shots")
        dangerous = s.get("dangerous")
        corners = s.get("corners")

        if None in (shots, dangerous, corners):
            continue

        rate = dangerous / max(minute, 1)

        if (
            shots >= CN_MIN_TEAM_SHOTS
            and corners >= CN_MIN_TEAM_CORNERS
            and rate >= CN_MIN_DA_PER_MINUTE
        ):
            if best is None or rate > best[0]:
                best = (rate, side)

    if not best:
        return None

    rate, side = best
    team = team_name(match, side)
    s = stats[side]

    return {
        "minute": minute,
        "score": (home, away),
        "baseline": total,
        "line": total + CN_LINE_OFFSET,
        "what": "cantos",
        "team": team,
        "rate": rate,
        "lines": [
            f"Equipa pressionante: <b>{html.escape(team)}</b>",
            f"Remates: <b>{s['shots']:.0f}</b>",
            f"Cantos da equipa: <b>{s['corners']:.0f}</b>",
            f"Ataques perigosos: <b>{s['dangerous']:.0f}</b>",
            f"Ataques perigosos/min: <b>{rate:.2f}</b>"
        ]
    }


# ============================================================
# MOTOR OVER GOLOS - ALL GREEN NANDO
# ============================================================

def analyse_over_goals(match, stats, state):
    home, away = get_score(match)
    minute = get_minute(match)

    if home is None or away is None or minute is None:
        return None

    if not OG_MIN_MINUTE <= minute <= OG_MAX_MINUTE:
        return None

    if is_half_time(match):
        return None

    if abs(home - away) > OG_MAX_GOAL_DIFF:
        return None

    if home + away > OG_MAX_TOTAL_GOALS:
        return None

    if has_red_card(stats):
        return None

    hs = stats["home"]
    aws = stats["away"]

    if None in (
        hs.get("on_target"),
        aws.get("on_target"),
        hs.get("dangerous"),
        aws.get("dangerous")
    ):
        return None

    on_total = hs["on_target"] + aws["on_target"]

    da_rate = (
        hs["dangerous"] + aws["dangerous"]
    ) / max(minute, 1)

    if on_total < OG_MIN_COMBINED_ON_TARGET:
        return None

    if max(
        hs["on_target"],
        aws["on_target"]
    ) < OG_MIN_TEAM_ON_TARGET:
        return None

    if da_rate < OG_MIN_COMBINED_DA_PER_MINUTE:
        return None

    home_id = team_id(match, "home")
    away_id = team_id(match, "away")

    if not home_id or not away_id:
        return None

    home_history = team_goal_history(home_id, state)
    if not home_history:
        return None

    away_history = team_goal_history(away_id, state)
    if not away_history:
        return None

    average = (
        sum(home_history) + sum(away_history)
    ) / (
        len(home_history) + len(away_history)
    )

    if average < OG_MIN_HISTORY_AVG_GOALS:
        return None

    return {
        "minute": minute,
        "score": (home, away),
        "baseline": home + away,
        "line": home + away + OG_LINE_OFFSET,
        "what": "golos",
        "average": average,
        "on_target": on_total,
        "da_rate": da_rate,
        "lines": [
            "Jogo aberto",
            f"Remates enquadrados: <b>{hs['on_target']:.0f} x {aws['on_target']:.0f}</b>",
            f"Ataques perigosos/min: <b>{da_rate:.2f}</b>",
            f"Media historica de golos: <b>{average:.2f}</b>"
        ]
    }


# ============================================================
# MENSAGENS
# ============================================================

def match_title(match):
    return (
        f"{html.escape(team_name(match, 'home'))} - "
        f"{html.escape(team_name(match, 'away'))}"
    )


def build_chat_message(match, data):
    reasons = "\n".join(
        "• " + html.escape(x)
        for x in data["reasons"]
    )

    indicators = "\n".join(
        "• " + html.escape(x)
        for x in data["indicators"]
    )

    corners = (
        f"{data['corners']:.0f}"
        if data["corners"] is not None else "N/D"
    )

    return (
        f"🟢 <b>ALL GREEN CHAT</b>\n"
        f"🔥 <b>MOTOR PRESSAO E MOMENTUM</b>\n\n"
        f"⚽ <b>{match_title(match)}</b>\n"
        f"🏆 {league_name(match)}\n"
        f"📊 Resultado: <b>{data['home_score']}-{data['away_score']}</b>\n"
        f"⏱ Minuto: <b>{data['minute']}'</b>\n\n"
        f"🎯 <b>QUALIDADE: {data['score']}/10</b>\n"
        f"📈 Indicadores de momentum: <b>{data['momentum_hits']}</b>\n\n"
        f"<b>Evolucao desde a observacao anterior:</b>\n"
        f"{reasons}\n\n"
        f"<b>Volume total do jogo:</b>\n"
        f"Remates: <b>{data['shots']:.0f}</b>\n"
        f"Enquadrados: <b>{data['target']:.0f}</b>\n"
        f"Ataques perigosos: <b>{data['dangerous']:.0f}</b>\n"
        f"Cantos: <b>{corners}</b>\n\n"
        f"<b>Leitura estatistica:</b>\n"
        f"{indicators}\n\n"
        f"🎯 Mercado em observacao: <b>Mais um golo no jogo</b>\n"
        f"⚠️ Sinal estatistico, nao garantia de golo."
    )


def build_nando_message(engine, match, data):
    name = ENGINES[engine]["name"]

    if engine == "CN":
        icon = "🚩"
        market = f"Mais de {data['line']:.1f} cantos"
        current = f"Cantos no jogo: <b>{data['baseline']:.0f}</b>"
    else:
        icon = "⚽"
        market = f"Mais de {data['line']:.1f} golos"
        current = f"Golos no jogo: <b>{data['baseline']}</b>"

    lines = "\n".join(
        "• " + x for x in data["lines"]
    )

    return (
        f"🟢 <b>ALL GREEN NANDO</b>\n"
        f"{icon} <b>{name}</b>\n\n"
        f"⚽ <b>{match_title(match)}</b>\n"
        f"🏆 {league_name(match)}\n"
        f"📊 Resultado: <b>{data['score'][0]}-{data['score'][1]}</b>\n"
        f"⏱ Minuto: <b>{data['minute']}'</b>\n"
        f"{current}\n\n"
        f"🎯 Indicador de mercado: <b>{market}</b>\n\n"
        f"{lines}\n\n"
        f"⚠️ Sinal estatistico. Sem garantia."
    )


# ============================================================
# REGISTO DE SINAIS E RESULTADOS
# ============================================================

def register_signal(engine, match, data, state):
    fid = fixture_id(match)

    if not fid:
        return False

    if fid in state["sent"][engine]:
        return False

    if engine == "CHAT":
        message = build_chat_message(match, data)
    else:
        message = build_nando_message(engine, match, data)

    # Primeiro enviar; so depois marcar como enviado.
    send_telegram(engine, message)

    home_id = team_id(match, "home")

    pending = {
        "engine": engine,
        "fid": fid,
        "home_id": str(home_id or ""),
        "home": team_name(match, "home"),
        "away": team_name(match, "away"),
        "sent_at": timestamp(),
        "baseline": data["baseline"],
        "market": data["what"]
    }

    state["sent"][engine].append(fid)
    state["sent"][engine] = state["sent"][engine][-500:]
    state["pending"].append(pending)

    print(
        "ALERTA ENVIADO:",
        engine,
        team_name(match, "home"),
        "-",
        team_name(match, "away")
    )

    return True


def final_score(signal):
    if not signal.get("home_id"):
        return None

    data = api_get(
        f"/teams/{signal['home_id']}/results",
        {"limit": 15}
    )

    for match in get_list(data):
        if not isinstance(match, dict):
            continue

        if fixture_id(match) != signal["fid"]:
            continue

        if not is_completed(match, allow_empty=True):
            continue

        home, away = get_score(match)

        if home is not None:
            return home, away

    return None


def evaluate_signal(signal, live_match):
    engine = signal["engine"]
    fid = signal["fid"]

    if live_match:
        if engine == "CN":
            stats = live_stats(fid)
            total = total_corners(stats)

            if total is not None and total > signal["baseline"]:
                return "green"

            return None

        home, away = get_score(live_match)

        if home is not None and home + away > signal["baseline"]:
            return "green"

        return None

    score = final_score(signal)

    if score is None:
        return None

    if engine == "CN":
        stats = live_stats(fid)
        total = total_corners(stats)

        if total is None:
            return None

        return "green" if total > signal["baseline"] else "red"

    return (
        "green"
        if sum(score) > signal["baseline"]
        else "red"
    )


def build_result_message(signal, outcome, state, delay):
    engine = signal["engine"]
    record = state["record"][engine]

    decided = record["green"] + record["red"]

    rate = (
        f"{record['green'] / decided * 100:.1f}%"
        if decided else "N/D"
    )

    icon = {
        "green": "✅ GREEN",
        "red": "❌ RED",
        "void": "⚪ SEM DADOS"
    }[outcome]

    lines = [
        f"{icon} | <b>{ENGINES[engine]['name']}</b>",
        f"{html.escape(signal['home'])} - {html.escape(signal['away'])}"
    ]

    if outcome == "green" and delay is not None:
        lines.append(
            f"⏱ Tempo ate ao GREEN: ~{delay:.0f} minutos"
        )

    lines += [
        "",
        f"📊 Registo: <b>{record['green']} GREEN / {record['red']} RED</b>",
        f"📈 Aproveitamento: <b>{rate}</b>"
    ]

    if record["fast_green"]:
        lines.append(
            f"⚡ GREENs em menos de {FAST_GREEN_MINUTES} minutos: "
            f"{record['fast_green']}"
        )

    return "\n".join(lines)


def resolve_pending(matches, state):
    live = {
        fixture_id(match): match
        for match in matches
        if isinstance(match, dict) and fixture_id(match)
    }

    remaining = []

    for index, signal in enumerate(state["pending"]):
        try:
            outcome = evaluate_signal(
                signal,
                live.get(signal["fid"])
            )

        except BudgetExceeded:
            remaining.extend(state["pending"][index:])
            break

        except Exception as e:
            print("Erro validacao:", e)
            remaining.append(signal)
            continue

        delay = minutes_since(signal["sent_at"])

        if (
            outcome is None
            and delay is not None
            and delay > SIGNAL_EXPIRY_HOURS * 60
        ):
            outcome = "void"

        if outcome is None:
            remaining.append(signal)
            continue

        record = state["record"][signal["engine"]]
        record[outcome] += 1

        if (
            outcome == "green"
            and delay is not None
            and delay < FAST_GREEN_MINUTES
        ):
            record["fast_green"] += 1

        try:
            message = build_result_message(
                signal,
                outcome,
                state,
                delay
            )
            send_telegram(signal["engine"], message)

        except Exception as e:
            print("Erro a enviar resultado:", e)

    state["pending"] = remaining
    print("Sinais pendentes:", len(remaining))


# ============================================================
# ANALISE CENTRAL - TRES MOTORES
# ============================================================

def analyse_all(match, state):
    fid = fixture_id(match)

    if not fid:
        return

    minute = get_minute(match)
    home, away = get_score(match)

    if minute is None or home is None or away is None:
        return

    candidates = []

    # Novo motor CHAT: elegibilidade dinamica.
    if (
        CHAT_MIN_MINUTE <= minute <= CHAT_MAX_MINUTE
        and abs(home - away) <= CHAT_MAX_GOAL_DIFF
        and not is_half_time(match)
    ):
        if fid not in state["sent"]["CHAT"]:
            candidates.append("CHAT")

    # Motores NANDO: criterios mantidos.
    if (
        CN_MIN_MINUTE <= minute <= CN_MAX_MINUTE
        and is_second_half(match)
        and abs(home - away) <= CN_MAX_GOAL_DIFF
    ):
        if fid not in state["sent"]["CN"]:
            candidates.append("CN")

    if (
        OG_MIN_MINUTE <= minute <= OG_MAX_MINUTE
        and abs(home - away) <= OG_MAX_GOAL_DIFF
        and home + away <= OG_MAX_TOTAL_GOALS
        and not is_half_time(match)
    ):
        if fid not in state["sent"]["OG"]:
            candidates.append("OG")

    if not candidates:
        return

    stats = live_stats(fid)

    if not stats:
        return

    for engine in candidates:
        try:
            if engine == "CHAT":
                data = analyse_new_chat(
                    match,
                    stats,
                    state
                )

            elif engine == "CN":
                data = analyse_corners(match, stats)

            else:
                data = analyse_over_goals(
                    match,
                    stats,
                    state
                )

            if data:
                register_signal(
                    engine,
                    match,
                    data,
                    state
                )
                save_state(state)

        except BudgetExceeded:
            raise

        except Exception as e:
            print(
                "Erro motor",
                engine,
                fid,
                str(e)[:200]
            )


# ============================================================
# LIMPEZA DA MEMORIA
# ============================================================

def clean_state(state, live_ids):
    for engine in ENGINES:
        state["sent"][engine] = state["sent"][engine][-500:]

    for key, value in list(state["history_cache"].items()):
        age = minutes_since(value.get("timestamp"))

        if age is None or age > HISTORY_CACHE_HOURS * 60:
            del state["history_cache"][key]

    # Guardar snapshots apenas dos jogos recentes.
    # Evita crescimento infinito do ficheiro de estado.
    for fid in list(state["live_snapshots"]):
        if fid not in live_ids:
            del state["live_snapshots"][fid]

    if len(state["live_snapshots"]) > 300:
        ordered = sorted(
            state["live_snapshots"].items(),
            key=lambda item: item[1].get("timestamp", ""),
            reverse=True
        )
        state["live_snapshots"] = dict(ordered[:300])


# ============================================================
# CICLO PRINCIPAL
# ============================================================

def run_cycle():
    global API_COUNTER, API_CACHE, STATS_CACHE

    API_COUNTER = 0
    API_CACHE = {}
    STATS_CACHE = {}

    state = load_state()

    print("\n" + "=" * 60)
    print("             ALL GREEN ULTIMATE")
    print("=" * 60)

    print("ALL GREEN CHAT: 1 motor novo - PRESSAO/MOMENTUM")
    print("ALL GREEN NANDO: CANTOS + OVER GOLOS")
    print("Odds: DESATIVADAS")
    print("Apostas automaticas: DESATIVADAS")

    matches_data = api_get("/fixtures/live")
    matches = get_list(matches_data)

    print("Jogos live:", len(matches))

    try:
        resolve_pending(matches, state)
    except BudgetExceeded as e:
        print("Quota de validacao:", e)

    analysed = 0

    for match in matches[:MAX_LIVE_MATCHES]:
        if not isinstance(match, dict):
            continue

        if is_completed(match):
            continue

        try:
            analyse_all(match, state)
            analysed += 1

        except BudgetExceeded as e:
            print("Protecao API:", e)
            break

        except Exception as e:
            print(
                "Erro no jogo",
                fixture_id(match),
                str(e)[:200]
            )

    live_ids = {
        fixture_id(match)
        for match in matches
        if isinstance(match, dict) and fixture_id(match)
    }

    clean_state(state, live_ids)
    save_state(state)

    print("-" * 60)
    print("Jogos analisados:", analysed)
    print("Pedidos API:", API_COUNTER)
    print("Sinais pendentes:", len(state["pending"]))

    for engine in ENGINES:
        record = state["record"][engine]

        print(
            ENGINES[engine]["name"],
            "| GREEN:", record["green"],
            "| RED:", record["red"],
            "| VOID:", record["void"]
        )

    print("=" * 60)


# ============================================================
# INICIO
# ============================================================

def main():
    if not API_KEY:
        raise Exception("FOOTBALL_API_KEY em falta.")

    if not BOT_TOKEN:
        raise Exception("TELEGRAM_BOT_TOKEN em falta.")

    if not CHAT_CHAT:
        raise Exception("TELEGRAM_CHAT_ID_CHAT em falta.")

    if not CHAT_NANDO:
        raise Exception("TELEGRAM_CHAT_ID_NANDO em falta.")

    print("ALL GREEN ULTIMATE - INICIADO")

    if LOOP_MINUTES <= 0:
        run_cycle()
        return

    end_time = time.time() + LOOP_MINUTES * 60

    print(
        f"Modo continuo: {LOOP_MINUTES} minutos | "
        f"Intervalo: {LOOP_INTERVAL_SECONDS}s"
    )

    while time.time() < end_time:
        started = time.time()

        try:
            run_cycle()

        except BudgetExceeded as e:
            print("Limite API:", e)
            time.sleep(120)

        except Exception as e:
            print("Erro no ciclo:", e)

            if "429" in str(e):
                time.sleep(120)

        remaining = (
            LOOP_INTERVAL_SECONDS - (time.time() - started)
        )

        if remaining > 0:
            time.sleep(remaining)


if __name__ == "__main__":
    main()
