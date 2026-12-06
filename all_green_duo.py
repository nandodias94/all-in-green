
import os
import re
import json
import html
import time
import unicodedata
import requests

from datetime import datetime, timezone

# ============================================================
# ALL GREEN DUO
#
# MOTOR 1: CANTOS
#   - Primeira parte: 40-45
#   - Segunda parte: 85-90
#   - Mercado: Mais de X.5 cantos
#   - Uma entrada por jogo
#
# MOTOR 2: GOLOS
#   - Minutos 70-90+
#   - Mercado: Mais de X.5 golos
#   - Uma entrada por jogo
#
# GOAL API + TELEGRAM + GITHUB ACTIONS
# SEM ODDS | SEM APOSTAS AUTOMATICAS
# ============================================================

BASE_URL = "https://api.goal-api.com/v1"

API_KEY = (
    os.getenv("FOOTBALL_API_KEY", "").strip()
    or os.getenv("GOAL_API_KEY", "").strip()
)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

CHAT_CANTOS = (
    os.getenv("TELEGRAM_CHAT_ID_NANDO", "").strip()
    or os.getenv("TELEGRAM_CHAT_ID", "").strip()
)

CHAT_GOLOS = os.getenv("TELEGRAM_CHAT_ID_CHAT", "").strip()

STATE_FILE = "all_green_duo_state.json"

REQUEST_TIMEOUT = 20
MAX_API_REQUESTS = 55
MAX_LIVE_MATCHES = 100
SIGNAL_EXPIRY_HOURS = 48

# ============================================================
# CONFIGURACAO DOS MOTORES
# ============================================================

# CANTOS - PRIMEIRA PARTE
CN_1H_MIN = 40
CN_1H_MAX = 45

# CANTOS - SEGUNDA PARTE
CN_2H_MIN = 85
CN_2H_MAX = 90

# CANTOS - CRITERIOS PRIMEIRA PARTE
CN_1H_MIN_TOTAL_CORNERS = 4
CN_1H_MIN_TEAM_CORNERS = 2
CN_1H_MIN_TEAM_SHOTS = 5
CN_1H_MIN_TEAM_DANGEROUS = 18
CN_1H_MIN_TOTAL_SHOTS = 8

# CANTOS - CRITERIOS SEGUNDA PARTE
CN_2H_MIN_TOTAL_CORNERS = 7
CN_2H_MIN_TEAM_CORNERS = 4
CN_2H_MIN_TEAM_SHOTS = 8
CN_2H_MIN_TEAM_DANGEROUS = 30
CN_2H_MIN_TOTAL_SHOTS = 13

# GOLOS
OG_MIN_MINUTE = 70
OG_MAX_MINUTE = 90

OG_MAX_GOAL_DIFF = 2
OG_MIN_TOTAL_SHOTS = 14
OG_MIN_TOTAL_ON_TARGET = 5
OG_MIN_TEAM_ON_TARGET = 3
OG_MIN_TOTAL_DANGEROUS = 60

# ============================================================
# ESTADO GLOBAL
# ============================================================

API_COUNTER = 0
API_CACHE = {}
STATS_CACHE = {}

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


def safe_int(value, default=0):
    try:
        return int(value)
    except Exception:
        return default


def minutes_since(value):
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return (now_utc() - dt).total_seconds() / 60

    except Exception:
        return None


# ============================================================
# API
# ============================================================

def api_get(endpoint, params=None):
    global API_COUNTER

    cache_key = endpoint + "|" + json.dumps(
        params or {}, sort_keys=True
    )

    if cache_key in API_CACHE:
        return API_CACHE[cache_key]

    if API_COUNTER >= MAX_API_REQUESTS:
        raise BudgetExceeded("Limite interno da API atingido.")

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
# TELEGRAM
# ============================================================

def send_telegram(engine, message):
    if engine == "CANTOS":
        chat_id = CHAT_CANTOS
    else:
        chat_id = CHAT_GOLOS

    if not BOT_TOKEN:
        raise Exception("Token Telegram em falta.")

    if not chat_id:
        raise Exception(f"Chat Telegram em falta: {engine}")

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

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
# MEMORIA
# ============================================================

def default_state():
    return {
        "sent": {
            "CANTOS": [],
            "GOLOS": []
        },
        "pending": [],
        "record": {
            "CANTOS": {"green": 0, "red": 0, "void": 0},
            "GOLOS": {"green": 0, "red": 0, "void": 0}
        }
    }


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        state = default_state()

    defaults = default_state()

    for key, value in defaults.items():
        state.setdefault(key, value)

    for engine in ("CANTOS", "GOLOS"):
        state["sent"].setdefault(engine, [])
        state["record"].setdefault(
            engine, {"green": 0, "red": 0, "void": 0}
        )

    state["pending"] = [
        item for item in state["pending"]
        if item.get("engine") in ("CANTOS", "GOLOS")
    ]

    return state


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(
            state,
            f,
            ensure_ascii=False,
            indent=2
        )

    print("Memoria local guardada.")


# ============================================================
# DADOS DOS JOGOS
# ============================================================

def fixture_id(match):
    value = get_value(match, "id", "fixtureId", "matchId")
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
    league = match.get("league", {})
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

    if value is None and isinstance(match.get("clock"), dict):
        value = get_value(
            match["clock"],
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
    period = get_value(match, "matchPeriod", "period") or ""

    if not period and isinstance(match.get("clock"), dict):
        period = match["clock"].get("period", "")

    return norm(period).replace(" ", "_").upper()


def get_status(match):
    return norm(
        get_value(match, "matchStatus", "status") or ""
    ).replace(" ", "_").upper()


def is_first_half(match):
    period = get_period(match)
    status = get_status(match)

    return (
        period in ("FIRST_HALF", "1ST_HALF", "1H", "FIRSTHALF")
        or status in ("1H", "FIRST_HALF", "FIRSTHALF")
    )


def is_second_half(match):
    period = get_period(match)
    status = get_status(match)

    return (
        period in ("SECOND_HALF", "2ND_HALF", "2H", "SECONDHALF")
        or status in ("2H", "SECOND_HALF", "SECONDHALF")
    )


def is_completed(match):
    return get_status(match) in {
        "FT", "FINISHED", "FULL_TIME",
        "FINISHED_AET", "FINISHED_PEN",
        "AET", "PEN"
    }


def match_title(match):
    return (
        f"{html.escape(team_name(match, 'home'))} - "
        f"{html.escape(team_name(match, 'away'))}"
    )


# ============================================================
# ESTATISTICAS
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


def extract_pair(rows, aliases):
    accepted = {norm(x) for x in aliases}
    pairs = []

    for stat in rows:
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

    return pairs[-1] if pairs else (None, None)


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
        result[name] = extract_pair(rows, aliases)

    # Calcular remates se a API nao fornecer total.
    sh, sa = result["shots"]
    oh, oa = result["on_target"]
    fh, fa = result["off_target"]

    if sh is None and oh is not None and fh is not None:
        result["shots"] = (oh + fh, oa + fa)

    result["home"] = {
        key: pair[0] for key, pair in result.items()
        if isinstance(pair, tuple)
    }

    result["away"] = {
        key: pair[1] for key, pair in result.items()
        if isinstance(pair, tuple)
    }

    STATS_CACHE[fid] = result
    return result


def total_stat(stats, name):
    if not stats:
        return None

    pair = stats.get(name)

    if not isinstance(pair, tuple):
        return None

    if pair[0] is None or pair[1] is None:
        return None

    return pair[0] + pair[1]


def has_red_card(stats):
    pair = stats.get("red_cards", (None, None))

    return any(
        value is not None and value > 0
        for value in pair
    )


# ============================================================
# MOTOR 1 - CANTOS
# ============================================================

def analyse_corners(match, stats):
    minute = get_minute(match)
    home, away = get_score(match)

    if minute is None or home is None or away is None:
        return None

    if has_red_card(stats):
        return None

    first_half = (
        is_first_half(match)
        and CN_1H_MIN <= minute <= CN_1H_MAX
    )

    second_half = (
        is_second_half(match)
        and CN_2H_MIN <= minute <= CN_2H_MAX
    )

    if not first_half and not second_half:
        return None

    total_corners = total_stat(stats, "corners")
    total_shots = total_stat(stats, "shots")

    if total_corners is None or total_shots is None:
        return None

    if first_half:
        min_total = CN_1H_MIN_TOTAL_CORNERS
        min_team_corners = CN_1H_MIN_TEAM_CORNERS
        min_team_shots = CN_1H_MIN_TEAM_SHOTS
        min_dangerous = CN_1H_MIN_TEAM_DANGEROUS
        min_shots = CN_1H_MIN_TOTAL_SHOTS
        period_name = "PRIMEIRA PARTE"

    else:
        min_total = CN_2H_MIN_TOTAL_CORNERS
        min_team_corners = CN_2H_MIN_TEAM_CORNERS
        min_team_shots = CN_2H_MIN_TEAM_SHOTS
        min_dangerous = CN_2H_MIN_TEAM_DANGEROUS
        min_shots = CN_2H_MIN_TOTAL_SHOTS
        period_name = "SEGUNDA PARTE"

    if total_corners < min_total or total_shots < min_shots:
        return None

    best = None

    for side in ("home", "away"):
        team = stats[side]

        corners = team.get("corners")
        shots = team.get("shots")
        dangerous = team.get("dangerous")

        if None in (corners, shots, dangerous):
            continue

        if (
            corners >= min_team_corners
            and shots >= min_team_shots
            and dangerous >= min_dangerous
        ):
            pressure = (
                corners * 2
                + shots
                + dangerous / 10
            )

            if best is None or pressure > best[0]:
                best = (pressure, side)

    if best is None:
        return None

    team_side = best[1]
    pressure_team = team_name(match, team_side)

    team_stats = stats[team_side]

    return {
        "minute": minute,
        "score": (home, away),
        "baseline": int(total_corners),
        "line": total_corners + 0.5,
        "period": period_name,
        "team": pressure_team,
        "shots": total_shots,
        "team_corners": team_stats["corners"],
        "team_shots": team_stats["shots"],
        "dangerous": team_stats["dangerous"]
    }


# ============================================================
# MOTOR 2 - GOLOS
# ============================================================

def analyse_goals(match, stats):
    minute = get_minute(match)
    home, away = get_score(match)

    if minute is None or home is None or away is None:
        return None

    if not OG_MIN_MINUTE <= minute <= OG_MAX_MINUTE:
        return None

    if is_completed(match):
        return None

    if abs(home - away) > OG_MAX_GOAL_DIFF:
        return None

    if has_red_card(stats):
        return None

    shots = total_stat(stats, "shots")
    on_target = total_stat(stats, "on_target")
    dangerous = total_stat(stats, "dangerous")

    if None in (shots, on_target, dangerous):
        return None

    if shots < OG_MIN_TOTAL_SHOTS:
        return None

    if on_target < OG_MIN_TOTAL_ON_TARGET:
        return None

    if dangerous < OG_MIN_TOTAL_DANGEROUS:
        return None

    home_target = stats["home"].get("on_target")
    away_target = stats["away"].get("on_target")

    if home_target is None or away_target is None:
        return None

    if max(home_target, away_target) < OG_MIN_TEAM_ON_TARGET:
        return None

    return {
        "minute": minute,
        "score": (home, away),
        "baseline": home + away,
        "line": home + away + 0.5,
        "shots": shots,
        "on_target": on_target,
        "dangerous": dangerous,
        "home_target": home_target,
        "away_target": away_target
    }


# ============================================================
# MENSAGENS
# ============================================================

def build_corners_message(match, data):
    return (
        f"🟢 <b>ALL GREEN DUO - CANTOS</b>\n\n"
        f"⚽ <b>{match_title(match)}</b>\n"
        f"🏆 {league_name(match)}\n"
        f"⏱ Minuto: <b>{data['minute']}'</b>\n"
        f"📍 Periodo: <b>{data['period']}</b>\n"
        f"📊 Resultado: <b>{data['score'][0]}-{data['score'][1]}</b>\n\n"
        f"🚩 Cantos atuais: <b>{data['baseline']}</b>\n"
        f"🎯 Mercado: <b>Mais de {data['line']:.1f} cantos</b>\n\n"
        f"🔥 Equipa com maior pressao: "
        f"<b>{html.escape(data['team'])}</b>\n"
        f"Remates totais: <b>{data['shots']:.0f}</b>\n"
        f"Cantos da equipa: <b>{data['team_corners']:.0f}</b>\n"
        f"Remates da equipa: <b>{data['team_shots']:.0f}</b>\n"
        f"Ataques perigosos: <b>{data['dangerous']:.0f}</b>\n\n"
        f"⚠️ Sinal estatistico. Sem garantia de GREEN."
    )


def build_goals_message(match, data):
    return (
        f"🟢 <b>ALL GREEN DUO - GOLOS</b>\n\n"
        f"⚽ <b>{match_title(match)}</b>\n"
        f"🏆 {league_name(match)}\n"
        f"⏱ Minuto: <b>{data['minute']}'</b>\n"
        f"📊 Resultado: <b>{data['score'][0]}-{data['score'][1]}</b>\n\n"
        f"🎯 Mercado: <b>Mais de {data['line']:.1f} golos</b>\n"
        f"⚽ Golos atuais: <b>{data['baseline']}</b>\n\n"
        f"📈 Remates totais: <b>{data['shots']:.0f}</b>\n"
        f"🎯 Remates enquadrados: <b>{data['on_target']:.0f}</b>\n"
        f"🔥 Ataques perigosos: <b>{data['dangerous']:.0f}</b>\n"
        f"Enquadrados casa/fora: "
        f"<b>{data['home_target']:.0f} / {data['away_target']:.0f}</b>\n\n"
        f"⚠️ Sinal estatistico. Sem garantia de GREEN."
    )


# ============================================================
# REGISTO DE ENTRADAS
# ============================================================

def register_signal(engine, match, data, state):
    fid = fixture_id(match)

    if not fid:
        return False

    # Uma entrada por jogo em cada motor.
    if fid in state["sent"][engine]:
        return False

    if engine == "CANTOS":
        message = build_corners_message(match, data)
    else:
        message = build_goals_message(match, data)

    # Enviar primeiro. So guardar depois do envio confirmado.
    send_telegram(engine, message)

    pending = {
        "engine": engine,
        "fid": fid,
        "home_id": str(team_id(match, "home") or ""),
        "home": team_name(match, "home"),
        "away": team_name(match, "away"),
        "sent_at": timestamp(),
        "baseline": data["baseline"],
        "market": engine
    }

    state["sent"][engine].append(fid)
    state["sent"][engine] = state["sent"][engine][-1000:]
    state["pending"].append(pending)

    print(
        "ENTRADA ENVIADA:",
        engine,
        team_name(match, "home"),
        "-",
        team_name(match, "away")
    )

    save_state(state)
    return True


# ============================================================
# VALIDACAO DE RESULTADOS
# ============================================================

def final_match_data(signal):
    home_id = signal.get("home_id")

    if not home_id:
        return None, None

    data = api_get(
        f"/teams/{home_id}/results",
        {"limit": 30}
    )

    for match in get_list(data):
        if not isinstance(match, dict):
            continue

        if fixture_id(match) != signal["fid"]:
            continue

        if not is_completed(match):
            continue

        return match, None

    return None, None


def evaluate_signal(signal, live_match):
    engine = signal["engine"]
    fid = signal["fid"]
    baseline = signal["baseline"]

    # Se o jogo continua live, verificar se o mercado ja foi atingido.
    if live_match:
        if engine == "GOLOS":
            home, away = get_score(live_match)

            if home is not None and home + away > baseline:
                return "green"

        else:
            stats = live_stats(fid)
            corners = total_stat(stats, "corners")

            if corners is not None and corners > baseline:
                return "green"

        return None

    # Jogo deixou de estar live: procurar resultado final.
    final, _ = final_match_data(signal)

    if final is None:
        return None

    if engine == "GOLOS":
        home, away = get_score(final)

        if home is None or away is None:
            return None

        return "green" if home + away > baseline else "red"

    stats = live_stats(fid)
    corners = total_stat(stats, "corners")

    if corners is None:
        return None

    return "green" if corners > baseline else "red"


def send_result(signal, outcome, state):
    engine = signal["engine"]
    record = state["record"][engine]

    record[outcome] += 1

    decided = record["green"] + record["red"]

    rate = (
        f"{record['green'] / decided * 100:.1f}%"
        if decided else "N/D"
    )

    icon = {
        "green": "✅ GREEN",
        "red": "❌ RED",
        "void": "⚪ VOID"
    }[outcome]

    message = (
        f"{icon} | <b>ALL GREEN DUO - {engine}</b>\n\n"
        f"⚽ {html.escape(signal['home'])} - "
        f"{html.escape(signal['away'])}\n\n"
        f"📊 Registo: <b>{record['green']} GREEN / "
        f"{record['red']} RED / {record['void']} VOID</b>\n"
        f"📈 Aproveitamento: <b>{rate}</b>"
    )

    send_telegram(engine, message)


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
            print("Erro a validar sinal:", e)
            remaining.append(signal)
            continue

        age = minutes_since(signal["sent_at"])

        if (
            outcome is None
            and age is not None
            and age > SIGNAL_EXPIRY_HOURS * 60
        ):
            outcome = "void"

        if outcome is None:
            remaining.append(signal)
            continue

        try:
            send_result(signal, outcome, state)
            print("RESULTADO:", signal["engine"], outcome)

        except Exception as e:
            print("Erro a enviar resultado:", e)
            remaining.append(signal)

    state["pending"] = remaining


# ============================================================
# ANALISE DOS JOGOS
# ============================================================

def analyse_match(match, state):
    fid = fixture_id(match)

    if not fid or is_completed(match):
        return

    minute = get_minute(match)

    if minute is None:
        return

    candidates = []

    # CANTOS: uma entrada por jogo, independentemente do periodo.
    if fid not in state["sent"]["CANTOS"]:
        if (
            (is_first_half(match) and CN_1H_MIN <= minute <= CN_1H_MAX)
            or
            (is_second_half(match) and CN_2H_MIN <= minute <= CN_2H_MAX)
        ):
            candidates.append("CANTOS")

    # GOLOS: uma entrada por jogo.
    if (
        fid not in state["sent"]["GOLOS"]
        and OG_MIN_MINUTE <= minute <= OG_MAX_MINUTE
    ):
        candidates.append("GOLOS")

    if not candidates:
        return

    stats = live_stats(fid)

    if not stats:
        print("Sem estatisticas:", fid)
        return

    for engine in candidates:
        try:
            if engine == "CANTOS":
                data = analyse_corners(match, stats)
            else:
                data = analyse_goals(match, stats)

            if data:
                register_signal(
                    engine,
                    match,
                    data,
                    state
                )

        except BudgetExceeded:
            raise

        except Exception as e:
            print("Erro motor", engine, fid, str(e)[:200])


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
    print("              ALL GREEN DUO")
    print("=" * 60)

    print("MOTOR 1: CANTOS - 40-45 / 85-90")
    print("MOTOR 2: GOLOS - 70-90+")
    print("Uma entrada por jogo e por motor.")
    print("Odds desativadas.")
    print("Apostas automaticas desativadas.")

    matches = get_list(api_get("/fixtures/live"))

    print("Jogos live:", len(matches))

    try:
        resolve_pending(matches, state)
    except BudgetExceeded as e:
        print("Limite durante validacao:", e)

    analysed = 0

    for match in matches[:MAX_LIVE_MATCHES]:
        if not isinstance(match, dict):
            continue

        try:
            analyse_match(match, state)
            analysed += 1

        except BudgetExceeded as e:
            print("Protecao API:", e)
            break

        except Exception as e:
            print(
                "Erro no jogo:",
                fixture_id(match),
                str(e)[:200]
            )

    save_state(state)

    print("-" * 60)
    print("Jogos analisados:", analysed)
    print("Pedidos API:", API_COUNTER)
    print("Sinais pendentes:", len(state["pending"]))

    for engine in ("CANTOS", "GOLOS"):
        record = state["record"][engine]

        print(
            engine,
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

    if not CHAT_CANTOS:
        raise Exception("TELEGRAM_CHAT_ID_NANDO em falta.")

    if not CHAT_GOLOS:
        raise Exception("TELEGRAM_CHAT_ID_CHAT em falta.")

    print("ALL GREEN DUO - INICIADO")

    try:
        run_cycle()

    except BudgetExceeded as e:
        print("QUOTA API ATINGIDA:", e)

    except Exception as e:
        print("ERRO GERAL:", e)
        raise


if __name__ == "__main__":
    main()
