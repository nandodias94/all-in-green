# -*- coding: utf-8 -*-
"""
ALL GREEN VALUE V1
Pre-live football statistics bot using Goal API + Telegram.

Markets:
- 1X2 (home win / draw / away win)
- Both Teams To Score (BTTS)
- Over 1.5 goals

No bookmaker odds, no odds comparison, no betting automation.
The former EV threshold is intentionally not used: EV cannot be calculated
without an offered price/odds.

Environment variables:
  GOAL_API_KEY (fallback FOOTBALL_API_KEY / API_KEY)
  TELEGRAM_BOT_TOKEN
  TELEGRAM_CHAT_ID_NANDO (preferred) / TELEGRAM_CHAT_ID_CHAT / TELEGRAM_CHAT_ID
Optional:
  TELEGRAM_CHAT_ID_EXTRA (comma-separated extra destinations)
  MIN_SIGNAL_PROBABILITY (default 55)
  MAX_API_REQUESTS (default 55)
  HISTORY_LIMIT (default 30)
  SAMPLE_SIZE (default 10)
  MIN_SAMPLE (default 5)
  GITHUB_TOKEN, GITHUB_REPOSITORY, GITHUB_BRANCH (default main)
  STATE_FILE (default all_green_value_state.json)
"""

import os
import re
import json
import time
import html
import base64
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Any, Dict, List, Optional, Tuple

import requests

# ----------------------------- CONFIG ---------------------------------

API_BASE = "https://api.goal-api.com/v1"
LISBON = ZoneInfo("Europe/Lisbon")
USER_AGENT = "ALL-GREEN-VALUE/1.0"

API_KEY = (os.getenv("GOAL_API_KEY") or os.getenv("FOOTBALL_API_KEY")
           or os.getenv("API_KEY") or "").strip().strip('"').strip("'")
BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip().strip('"').strip("'")

CHAT_ID = (
    os.getenv("TELEGRAM_CHAT_ID_NANDO")
    or os.getenv("TELEGRAM_CHAT_ID_CHAT")
    or os.getenv("TELEGRAM_CHAT_ID")
    or ""
).strip().strip('"').strip("'")

EXTRA_CHAT_IDS = [
    x.strip() for x in (os.getenv("TELEGRAM_CHAT_ID_EXTRA") or "").split(",")
    if x.strip()
]
CHAT_IDS = list(dict.fromkeys([x for x in [CHAT_ID] + EXTRA_CHAT_IDS if x]))

SAMPLE_SIZE = int(os.getenv("SAMPLE_SIZE", "10"))
HISTORY_LIMIT = int(os.getenv("HISTORY_LIMIT", "30"))
MIN_SAMPLE = int(os.getenv("MIN_SAMPLE", "5"))
MIN_SIGNAL_PROBABILITY = float(os.getenv("MIN_SIGNAL_PROBABILITY", "55"))
MAX_API_REQUESTS = int(os.getenv("MAX_API_REQUESTS", "55"))
REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "25"))
STATE_FILE = os.getenv("STATE_FILE", "all_green_value_state.json")

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(message)s"
)
log = logging.getLogger("ALL_GREEN_VALUE")

SESSION = requests.Session()
SESSION.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json",
    "Content-Type": "application/json",
    "User-Agent": USER_AGENT,
})

API_REQUESTS = 0
API_CACHE: Dict[str, Any] = {}

# ----------------------------- HELPERS --------------------------------

def now_lisbon() -> datetime:
    return datetime.now(timezone.utc).astimezone(LISBON)


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def as_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, str):
            value = value.replace("%", "").replace(",", ".").strip()
        return float(value)
    except (TypeError, ValueError):
        return None


def as_int(value: Any) -> Optional[int]:
    number = as_float(value)
    return int(number) if number is not None else None


def first_value(obj: Dict[str, Any], keys: List[str]) -> Any:
    for key in keys:
        if key in obj and obj[key] not in (None, ""):
            return obj[key]
    return None


def recursive_lists(obj: Any, keys: Tuple[str, ...]) -> List[dict]:
    """Find likely list containers in different Goal API response envelopes."""
    found: List[dict] = []
    if isinstance(obj, list):
        return [x for x in obj if isinstance(x, dict)]
    if isinstance(obj, dict):
        for key in keys:
            value = obj.get(key)
            if isinstance(value, list):
                found.extend(x for x in value if isinstance(x, dict))
        for value in obj.values():
            if isinstance(value, (dict, list)):
                nested = recursive_lists(value, keys)
                if nested:
                    found.extend(nested)
    # preserve order and remove duplicate object references by serialized value
    unique, seen = [], set()
    for item in found:
        marker = json.dumps(item, sort_keys=True, default=str)
        if marker not in seen:
            seen.add(marker)
            unique.append(item)
    return unique


def unwrap_data(payload: Any) -> Any:
    if isinstance(payload, dict) and "data" in payload:
        return payload["data"]
    return payload


def api_get(path: str, params: Optional[dict] = None) -> Any:
    global API_REQUESTS
    url = API_BASE.rstrip("/") + "/" + path.lstrip("/")
    cache_key = url + "?" + json.dumps(params or {}, sort_keys=True)
    if cache_key in API_CACHE:
        return API_CACHE[cache_key]

    if API_REQUESTS >= MAX_API_REQUESTS:
        log.warning("Limite de pedidos API atingido (%s).", MAX_API_REQUESTS)
        return None

    API_REQUESTS += 1
    try:
        response = SESSION.get(url, params=params, timeout=REQUEST_TIMEOUT)
        if response.status_code == 429:
            log.warning("Goal API respondeu 429 (rate limit).")
            return None
        response.raise_for_status()
        data = response.json()
        API_CACHE[cache_key] = data
        return data
    except requests.RequestException as exc:
        log.error("Erro API %s: %s", path, exc)
    except ValueError:
        log.error("Resposta JSON inválida em %s", path)
    return None


def extract_fixtures(payload: Any) -> List[dict]:
    data = unwrap_data(payload)
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    return recursive_lists(data, ("fixtures", "matches", "results", "items", "data"))


def get_team_info(fixture: dict, side: str) -> Tuple[Optional[int], str]:
    candidates = [
        fixture.get(side),
        fixture.get(f"{side}Team"),
        fixture.get(f"{side}_team"),
        fixture.get(f"{side}TeamInfo"),
    ]
    for item in candidates:
        if isinstance(item, dict):
            tid = as_int(first_value(item, ["id", "teamId", "team_id", "idTeam"]))
            name = clean_text(first_value(item, ["name", "teamName", "shortName", "title"]))
            if tid or name:
                return tid, name or f"Equipa {tid or '?'}"

    tid = as_int(first_value(fixture, [
        f"{side}Id", f"{side}_id", f"{side}TeamId", f"{side}_team_id"
    ]))
    name = clean_text(first_value(fixture, [
        f"{side}Name", f"{side}_name", f"{side}TeamName"
    ]))
    return tid, name or (f"Equipa {tid}" if tid else "Desconhecida")


def fixture_id(fixture: dict) -> Optional[int]:
    return as_int(first_value(fixture, ["id", "fixtureId", "fixture_id", "matchId", "gameId"]))


def fixture_status(fixture: dict) -> str:
    value = first_value(fixture, ["status", "fixtureStatus", "state", "matchStatus"])
    if isinstance(value, dict):
        value = first_value(value, ["short", "long", "name", "status"])
    return clean_text(value).lower()


def is_not_started(fixture: dict) -> bool:
    status = fixture_status(fixture)
    if any(x in status for x in ["live", "finished", "ft", "half", "in_play", "in play"]):
        return False
    if any(x in status for x in ["not_started", "not started", "scheduled", "ns", "pending", "timed"]):
        return True
    # If API has no status, use kickoff time where possible.
    kickoff = first_value(fixture, ["date", "datetime", "startTime", "start_time", "kickoff"])
    if kickoff:
        try:
            dt = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt > datetime.now(timezone.utc)
        except ValueError:
            pass
    return False


def kickoff_text(fixture: dict) -> str:
    raw = first_value(fixture, ["date", "datetime", "startTime", "start_time", "kickoff"])
    if not raw:
        return "Hora por confirmar"
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(LISBON).strftime("%H:%M")
    except ValueError:
        return clean_text(raw)[:16]


def parse_score(fixture: dict) -> Tuple[Optional[int], Optional[int]]:
    # Direct score fields
    home = as_int(first_value(fixture, [
        "homeScore", "home_score", "scoreHome", "goalsHome", "localScore"
    ]))
    away = as_int(first_value(fixture, [
        "awayScore", "away_score", "scoreAway", "goalsAway", "visitorScore"
    ]))
    score = fixture.get("score")
    if isinstance(score, dict):
        if home is None:
            home = as_int(first_value(score, ["home", "homeScore", "local"]))
        if away is None:
            away = as_int(first_value(score, ["away", "awayScore", "visitor"]))
        full = score.get("fullTime") or score.get("fulltime")
        if isinstance(full, dict):
            home = home if home is not None else as_int(first_value(full, ["home", "homeScore"]))
            away = away if away is not None else as_int(first_value(full, ["away", "awayScore"]))
    elif isinstance(score, (list, tuple)) and len(score) >= 2:
        home = home if home is not None else as_int(score[0])
        away = away if away is not None else as_int(score[1])

    goals = fixture.get("goals")
    if isinstance(goals, dict):
        home = home if home is not None else as_int(goals.get("home"))
        away = away if away is not None else as_int(goals.get("away"))

    return home, away


def match_team_goals(match: dict, team_id: int) -> Tuple[Optional[int], Optional[int]]:
    hid, _ = get_team_info(match, "home")
    aid, _ = get_team_info(match, "away")
    hg, ag = parse_score(match)
    if hg is None or ag is None:
        return None, None
    if hid == team_id:
        return hg, ag
    if aid == team_id:
        return ag, hg
    # Fallback if results endpoint returns team-centric score.
    own = as_int(first_value(match, ["teamScore", "goalsFor", "scored", "goals"]))
    against = as_int(first_value(match, ["opponentScore", "goalsAgainst", "conceded"]))
    if own is not None and against is not None:
        return own, against
    return None, None


def get_statistics_container(match: dict) -> dict:
    for key in ("statistics", "stats", "matchStatistics", "teamStatistics"):
        value = match.get(key)
        if isinstance(value, dict):
            return value
    return {}


def find_stat_value(obj: Any, aliases: List[str]) -> Optional[float]:
    wanted = {re.sub(r"[^a-z0-9]", "", x.lower()) for x in aliases}
    if isinstance(obj, dict):
        for key, value in obj.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if normalized in wanted:
                if isinstance(value, dict):
                    value = first_value(value, ["total", "value", "count"])
                number = as_float(value)
                if number is not None:
                    return number
        for value in obj.values():
            result = find_stat_value(value, aliases)
            if result is not None:
                return result
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                name = clean_text(first_value(item, ["type", "name", "key", "label"]))
                normalized = re.sub(r"[^a-z0-9]", "", name.lower())
                if normalized in wanted:
                    number = as_float(first_value(item, ["value", "total", "count"]))
                    if number is not None:
                        return number
                result = find_stat_value(item, aliases)
                if result is not None:
                    return result
    return None


def match_shots_on_target(match: dict, team_id: int) -> Optional[float]:
    stats = get_statistics_container(match)
    if not stats:
        return None

    # Common team-keyed structures
    for key, value in stats.items():
        if isinstance(value, dict):
            tid = as_int(first_value(value, ["teamId", "team_id", "id"]))
            if tid == team_id:
                result = find_stat_value(value, [
                    "shots on target", "shotsOnTarget", "on target", "shots_on_goal",
                    "remates enquadrados", "total shots on target"
                ])
                if result is not None:
                    return result

    # List form with team identity and stat arrays
    if isinstance(stats, list):
        for item in stats:
            if not isinstance(item, dict):
                continue
            tid = as_int(first_value(item, ["teamId", "team_id", "id"]))
            if tid == team_id:
                result = find_stat_value(item, [
                    "shots on target", "shotsOnTarget", "on target",
                    "remates enquadrados", "shots_on_goal"
                ])
                if result is not None:
                    return result

    # Some endpoints provide home/away arrays or values.
    side = None
    hid, _ = get_team_info(match, "home")
    aid, _ = get_team_info(match, "away")
    if hid == team_id:
        side = "home"
    elif aid == team_id:
        side = "away"
    if side:
        for key in (side, f"{side}Team", f"{side}_team"):
            value = stats.get(key) if isinstance(stats, dict) else None
            if isinstance(value, dict):
                result = find_stat_value(value, [
                    "shots on target", "shotsOnTarget", "on target",
                    "remates enquadrados", "shots_on_goal"
                ])
                if result is not None:
                    return result
    return None


# -------------------------- HISTORY / MODEL ----------------------------

def load_team_history(team_id: int) -> List[dict]:
    payload = api_get(f"/teams/{team_id}/results", {"limit": HISTORY_LIMIT})
    matches = extract_fixtures(payload)
    finished = []
    for match in matches:
        gf, ga = match_team_goals(match, team_id)
        if gf is None or ga is None:
            continue
        finished.append({
            "gf": gf,
            "ga": ga,
            "btts": int(gf > 0 and ga > 0),
            "over15": int(gf + ga >= 2),
            "shots_on_target": match_shots_on_target(match, team_id),
        })
    return finished[:SAMPLE_SIZE]


def pct(values: List[int]) -> Optional[float]:
    return (sum(values) / len(values) * 100.0) if values else None


def conversion_rate(history: List[dict]) -> Optional[float]:
    goals = sum(x["gf"] for x in history)
    shots = sum(x["shots_on_target"] for x in history
                if x["shots_on_target"] is not None)
    if shots <= 0:
        return None
    # Keep denominator restricted to games with a known shots-on-target value.
    known = [x for x in history if x["shots_on_target"] is not None]
    known_goals = sum(x["gf"] for x in known)
    return (known_goals / shots * 100.0) if shots else None


def conversion_label(rate: Optional[float]) -> str:
    if rate is None:
        return "Sem dados suficientes"
    if rate < 10:
        return "Fraca"
    if rate < 20:
        return "Média"
    if rate <= 30:
        return "Boa"
    return "Excelente"


def team_form(history: List[dict]) -> dict:
    wins = draws = losses = 0
    for item in history:
        if item["gf"] > item["ga"]:
            wins += 1
        elif item["gf"] == item["ga"]:
            draws += 1
        else:
            losses += 1
    n = len(history)
    return {
        "n": n,
        "wins": wins,
        "draws": draws,
        "losses": losses,
        "win_pct": wins / n * 100 if n else 0,
        "draw_pct": draws / n * 100 if n else 0,
        "loss_pct": losses / n * 100 if n else 0,
        "avg_gf": sum(x["gf"] for x in history) / n if n else 0,
        "avg_ga": sum(x["ga"] for x in history) / n if n else 0,
        "btts_pct": pct([x["btts"] for x in history]),
        "over15_pct": pct([x["over15"] for x in history]),
        "conversion": conversion_rate(history),
    }


def estimate_probabilities(home: dict, away: dict) -> dict:
    # Video methodology: average of the home team's W/D/L and opponent's
    # corresponding L/D/W rates. These three values sum to 100%.
    p_home = (home["win_pct"] + away["loss_pct"]) / 2
    p_draw = (home["draw_pct"] + away["draw_pct"]) / 2
    p_away = (away["win_pct"] + home["loss_pct"]) / 2

    # BTTS: estimate each side's scoring probability from its scoring rate
    # and the opponent's conceding rate, then combine with independence.
    home_scored = sum(1 for x in home["_history"] if x["gf"] > 0) / home["n"] if home["n"] else 0
    away_conceded = sum(1 for x in away["_history"] if x["ga"] > 0) / away["n"] if away["n"] else 0
    away_scored = sum(1 for x in away["_history"] if x["gf"] > 0) / away["n"] if away["n"] else 0
    home_conceded = sum(1 for x in home["_history"] if x["ga"] > 0) / home["n"] if home["n"] else 0
    p_home_scores = (home_scored + away_conceded) / 2
    p_away_scores = (away_scored + home_conceded) / 2
    p_btts = p_home_scores * p_away_scores * 100

    # Over 1.5: average of both teams' historical frequency of 2+ total goals.
    p_over15 = ((home["over15_pct"] or 0) + (away["over15_pct"] or 0)) / 2

    return {
        "home": max(0, min(100, p_home)),
        "draw": max(0, min(100, p_draw)),
        "away": max(0, min(100, p_away)),
        "btts": max(0, min(100, p_btts)),
        "over15": max(0, min(100, p_over15)),
        "home_scores": p_home_scores * 100,
        "away_scores": p_away_scores * 100,
    }


# ------------------------------ STATE ----------------------------------

def load_state() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
            if isinstance(data, dict):
                return data
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return {"sent": {}, "history_cache": {}}


def save_state(state: dict) -> None:
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as file:
            json.dump(state, file, ensure_ascii=False, indent=2)
    except OSError as exc:
        log.warning("Não foi possível guardar estado local: %s", exc)

    token = (os.getenv("GITHUB_TOKEN") or "").strip()
    repo = (os.getenv("GITHUB_REPOSITORY") or "").strip()
    branch = (os.getenv("GITHUB_BRANCH") or "main").strip()
    if not token or not repo:
        return
    try:
        url = f"https://api.github.com/repos/{repo}/contents/{STATE_FILE}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        get = requests.get(url, headers=headers, params={"ref": branch}, timeout=20)
        payload = {
            "message": "Update ALL GREEN VALUE state",
            "content": base64.b64encode(
                json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8")
            ).decode("ascii"),
            "branch": branch,
        }
        if get.status_code == 200:
            payload["sha"] = get.json().get("sha")
        elif get.status_code not in (404,):
            log.warning("GitHub state GET: HTTP %s", get.status_code)
            return
        put = requests.put(url, headers=headers, json=payload, timeout=20)
        if put.status_code not in (200, 201):
            log.warning("GitHub state PUT: HTTP %s - %s", put.status_code, put.text[:300])
    except requests.RequestException as exc:
        log.warning("Erro ao sincronizar estado GitHub: %s", exc)


# ----------------------------- TELEGRAM --------------------------------

def telegram_send(text: str) -> bool:
    if not BOT_TOKEN or not CHAT_IDS:
        log.warning("Telegram não configurado; mensagem não enviada.")
        return False
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    success = True
    for chat_id in CHAT_IDS:
        try:
            response = requests.post(url, data={
                "chat_id": chat_id,
                "text": text[:3900],
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }, timeout=20)
            if response.status_code != 200:
                success = False
                log.error("Telegram HTTP %s: %s", response.status_code, response.text[:300])
        except requests.RequestException as exc:
            success = False
            log.error("Erro Telegram: %s", exc)
    return success


def safe(value: Any) -> str:
    return html.escape(clean_text(value), quote=False)


def build_signal_message(fixture: dict, home_name: str, away_name: str,
                         home: dict, away: dict, probs: dict,
                         signals: List[Tuple[str, float]]) -> str:
    lines = [
        "🟢 <b>ALL GREEN VALUE V1</b>",
        f"⚽ <b>{safe(home_name)} – {safe(away_name)}</b>",
        f"🕒 Início: {safe(kickoff_text(fixture))} (Portugal)",
        "",
        "📊 <b>PROBABILIDADES ESTIMADAS</b>",
        f"🏠 Vitória casa: <b>{probs['home']:.1f}%</b>",
        f"🤝 Empate: <b>{probs['draw']:.1f}%</b>",
        f"✈️ Vitória visitante: <b>{probs['away']:.1f}%</b>",
        f"🥅 Ambas marcam: <b>{probs['btts']:.1f}%</b>",
        f"⚽ Mais de 1.5 golos: <b>{probs['over15']:.1f}%</b>",
        "",
        "🎯 <b>SINAIS (filtro inicial)</b>",
    ]
    for market, probability in signals:
        lines.append(f"✅ {safe(market)} — <b>{probability:.1f}%</b>")

    lines += [
        "",
        "📈 <b>FORMA — ÚLTIMOS JOGOS</b>",
        f"{safe(home_name)}: {home['wins']}V / {home['draws']}E / {home['losses']}D | "
        f"Golos marcados {home['avg_gf']:.2f}/j",
        f"Conversão: {home['conversion']:.1f}% ({conversion_label(home['conversion'])})"
        if home["conversion"] is not None else "Conversão: sem dados de remates enquadrados",
        f"{safe(away_name)}: {away['wins']}V / {away['draws']}E / {away['losses']}D | "
        f"Golos marcados {away['avg_gf']:.2f}/j",
        f"Conversão: {away['conversion']:.1f}% ({conversion_label(away['conversion'])})"
        if away["conversion"] is not None else "Conversão: sem dados de remates enquadrados",
        "",
        f"📚 Amostra: {home['n']} jogos por equipa",
        "ℹ️ Estimativas estatísticas; sem odds e sem cálculo de EV.",
    ]
    return "\n".join(lines)


# ------------------------------- MAIN ----------------------------------

def run() -> None:
    if not API_KEY:
        raise SystemExit("Falta GOAL_API_KEY (ou FOOTBALL_API_KEY / API_KEY).")
    if not BOT_TOKEN or not CHAT_IDS:
        raise SystemExit("Faltam TELEGRAM_BOT_TOKEN e um TELEGRAM_CHAT_ID.")

    today = now_lisbon().strftime("%Y-%m-%d")
    log.info("=" * 58)
    log.info("ALL GREEN VALUE V1 | %s", now_lisbon().strftime("%d/%m/%Y %H:%M:%S"))
    log.info("Mercados: 1X2 | Ambas marcam | Mais de 1.5 golos")
    log.info("Histórico: últimos %s | mínimo: %s", SAMPLE_SIZE, MIN_SAMPLE)
    log.info("Probabilidade mínima de sinal: %.1f%%", MIN_SIGNAL_PROBABILITY)
    log.info("Odds: DESATIVADAS | EV: NÃO CALCULADO",)
    log.info("=" * 58)

    payload = api_get(f"/fixtures/date/{today}")
    fixtures = extract_fixtures(payload)
    log.info("Jogos recebidos: %s", len(fixtures))

    state = load_state()
    sent = state.setdefault("sent", {})
    candidates = 0
    sent_count = 0

    for fixture in fixtures:
        if not is_not_started(fixture):
            continue
        fid = fixture_id(fixture)
        home_id, home_name = get_team_info(fixture, "home")
        away_id, away_name = get_team_info(fixture, "away")
        if not home_id or not away_id:
            log.info("Jogo ignorado: IDs das equipas indisponíveis.")
            continue

        key = f"{today}:{fid or home_id + '-' + away_id}"
        if key in sent:
            continue

        candidates += 1
        home_history = load_team_history(home_id)
        away_history = load_team_history(away_id)
        if len(home_history) < MIN_SAMPLE or len(away_history) < MIN_SAMPLE:
            log.info("Sem amostra suficiente: %s - %s (%s/%s)",
                     home_name, away_name, len(home_history), len(away_history))
            continue

        home = team_form(home_history)
        away = team_form(away_history)
        home["_history"] = home_history
        away["_history"] = away_history
        probs = estimate_probabilities(home, away)

        markets = [
            ("Vitória casa", probs["home"]),
            ("Empate", probs["draw"]),
            ("Vitória visitante", probs["away"]),
            ("Ambas marcam", probs["btts"]),
            ("Mais de 1.5 golos", probs["over15"]),
        ]
        signals = [(name, value) for name, value in markets
                   if value >= MIN_SIGNAL_PROBABILITY]

        # Send only fixtures with at least one market passing the configured
        # probability floor. The floor is a reporting filter, NOT an EV filter.
        if not signals:
            continue

        message = build_signal_message(
            fixture, home_name, away_name, home, away, probs, signals
        )
        if telegram_send(message):
            sent[key] = {
                "sent_at": now_lisbon().isoformat(),
                "fixture_id": fid,
                "home": home_name,
                "away": away_name,
                "signals": [x[0] for x in signals],
            }
            sent_count += 1
            log.info("Sinal enviado: %s - %s", home_name, away_name)

    # Keep state bounded.
    if len(sent) > 1500:
        state["sent"] = dict(list(sent.items())[-1000:])
    save_state(state)

    log.info("Jogos elegíveis: %s | Sinais enviados: %s | Pedidos API: %s",
             candidates, sent_count, API_REQUESTS)
    log.info("Fim ALL GREEN VALUE V1.")


if __name__ == "__main__":
    run()
