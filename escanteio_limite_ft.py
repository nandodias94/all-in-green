import os
import re
import json
import time
import html
import hashlib
import logging
from datetime import datetime, timezone
from pathlib import Path

import requests

# ============================================================
# ESCANTEIO LIMITE FT
# Estratégia baseada no vídeo Cadu Tips:
# - Janela: 85-88
# - Mercado: mais 0.5 cantos até ao final
# - Barra de pressão substituída por índice próprio (0-100)
# - Ataques perigosos/minuto >= 1.00 por pelo menos uma equipa
# - Remates totais >= 8 por pelo menos uma equipa
# - Cantos totais >= 5 no jogo
#
# NOTA: o índice de pressão é uma aproximação experimental,
# não é a barra original da Soccer Pro.
# ============================================================

BASE_URL = os.getenv("GOAL_API_BASE_URL", "https://api.goal-api.com/v1").rstrip("/")
API_KEY = os.getenv("FOOTBALL_API_KEY") or os.getenv("GOAL_API_KEY", "")
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID_ESCANT") or os.getenv("TELEGRAM_CHAT_ID_CHAT") or os.getenv("TELEGRAM_CHAT_ID", "")

REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "20"))
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "60"))
MAX_RUNTIME_MINUTES = int(os.getenv("MAX_RUNTIME_MINUTES", "330"))
MAX_API_REQUESTS = int(os.getenv("MAX_API_REQUESTS", "350"))
MIN_MINUTE = int(os.getenv("MIN_MINUTE", "85"))
MAX_MINUTE = int(os.getenv("MAX_MINUTE", "88"))
MIN_PRESSURE = float(os.getenv("MIN_PRESSURE", "60"))
MIN_DANGEROUS_PER_MIN = float(os.getenv("MIN_DANGEROUS_PER_MIN", "1.0"))
MIN_TEAM_SHOTS = int(os.getenv("MIN_TEAM_SHOTS", "8"))
MIN_MATCH_CORNERS = int(os.getenv("MIN_MATCH_CORNERS", "5"))
MIN_ODDS_REFERENCE = float(os.getenv("MIN_ODDS_REFERENCE", "1.70"))

STATE_FILE = Path("escanteio_limite_state.json")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "")
STATE_PATH_IN_REPO = os.getenv("STATE_PATH_IN_REPO", "escanteio_limite_state.json")

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("ESCANTEIO-LIMITE")

session = requests.Session()
session.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json",
    "User-Agent": "Escanteio-Limite-FT/1.0",
})

api_requests = 0
stats_cache = {}
last_state_save = 0

EXCLUDED_COMPETITION_TERMS = (
    "women", "woman", "femin", "feminino", "feminina",
    "u15", "u16", "u17", "u18", "u19", "u20", "u21", "u23",
    "under 15", "under 16", "under 17", "under 18",
    "under 19", "under 20", "under 21", "under 23",
    "youth", "junior", "juniores", "juvenil", "reserves",
    "reserve", "sub-15", "sub-16", "sub-17", "sub-18",
    "sub-19", "sub-20", "sub-21", "sub-23",
    "friendly", "friendlies", "amistoso", "amistosos",
)

def now_utc():
    return datetime.now(timezone.utc).isoformat()

def safe_int(value, default=0):
    try:
        if value is None or value == "":
            return default
        if isinstance(value, bool):
            return int(value)
        return int(float(str(value).replace(",", ".")))
    except (TypeError, ValueError):
        return default

def safe_float(value, default=0.0):
    try:
        if value is None or value == "":
            return default
        return float(str(value).replace(",", ".").replace("%", "").strip())
    except (TypeError, ValueError):
        return default

def first_value(obj, *keys, default=None):
    if not isinstance(obj, dict):
        return default
    for key in keys:
        if key in obj and obj[key] is not None:
            return obj[key]
    return default

def unwrap_data(payload):
    if isinstance(payload, dict) and "data" in payload:
        return payload["data"]
    return payload

def as_list(payload):
    payload = unwrap_data(payload)
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("results", "fixtures", "matches", "live", "items", "events"):
            if isinstance(payload.get(key), list):
                return payload[key]
        # Some responses wrap a single fixture.
        if any(k in payload for k in ("fixture", "homeTeam", "home_team", "match")):
            return [payload]
    return []

def api_get(path):
    global api_requests
    if api_requests >= MAX_API_REQUESTS:
        raise RuntimeError(f"Limite interno de {MAX_API_REQUESTS} pedidos por execução atingido.")
    if not API_KEY:
        raise RuntimeError("Falta FOOTBALL_API_KEY ou GOAL_API_KEY nas Secrets do GitHub.")
    url = f"{BASE_URL}/{path.lstrip('/')}"
    response = session.get(url, timeout=REQUEST_TIMEOUT)
    api_requests += 1

    if response.status_code == 429:
        raise RuntimeError("GOAL API respondeu 429: limite/quota atingido.")
    if response.status_code in (401, 403):
        raise RuntimeError(f"GOAL API rejeitou a chave ({response.status_code}).")
    response.raise_for_status()
    try:
        return response.json()
    except ValueError:
        raise RuntimeError(f"Resposta não JSON da Goal API em {path}")

def get_live_fixtures():
    return as_list(api_get("/fixtures/live"))

def get_fixture_stats(fixture_id):
    key = str(fixture_id)
    if key not in stats_cache:
        stats_cache[key] = unwrap_data(api_get(f"/fixtures/{key}/statistics"))
    return stats_cache[key]

def get_fixture_details(fixture_id):
    return unwrap_data(api_get(f"/fixtures/{fixture_id}"))

def normalize_name(value):
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())

def fixture_parts(fixture):
    fixture = fixture if isinstance(fixture, dict) else {}
    home = first_value(fixture, "homeTeam", "home_team", "home", default={})
    away = first_value(fixture, "awayTeam", "away_team", "away", default={})
    if not isinstance(home, dict):
        home = {"name": str(home)}
    if not isinstance(away, dict):
        away = {"name": str(away)}

    league = first_value(fixture, "league", "competition", "tournament", default={})
    if not isinstance(league, dict):
        league = {"name": str(league)}

    fid = first_value(fixture, "id", "fixtureId", "fixture_id", "matchId", "match_id")
    home_name = first_value(home, "name", "teamName", "shortName", default="Casa")
    away_name = first_value(away, "name", "teamName", "shortName", default="Fora")
    league_name = first_value(league, "name", "leagueName", "competitionName", default="Competição não identificada")
    country = first_value(league, "country", "countryName", default="")
    if isinstance(country, dict):
        country = first_value(country, "name", default="")
    return fid, str(home_name), str(away_name), str(league_name), str(country), league

def competition_allowed(fixture, league):
    # Exclusão por metadados explícitos, quando fornecidos.
    for obj in (fixture, league):
        if not isinstance(obj, dict):
            continue
        for key in ("gender", "category", "type", "kind"):
            val = str(obj.get(key, "")).lower()
            if any(term in val for term in ("women", "female", "femin", "youth", "junior", "friendly")):
                return False
        for key in ("isWomen", "women", "isYouth", "youth", "isFriendly", "friendly", "isAmateur", "amateur"):
            if obj.get(key) is True:
                return False
        for key in ("isProfessional", "professional"):
            if obj.get(key) is False:
                return False

    _, _, _, league_name, country, _ = fixture_parts(fixture)
    text = f"{league_name} {country}".lower()
    return not any(term in text for term in EXCLUDED_COMPETITION_TERMS)

def parse_minute(fixture):
    candidates = [
        first_value(fixture, "matchElapsed", "elapsed", "minute", "matchMinute"),
        first_value(fixture, "time", "clock", default=None),
        first_value(fixture, "status", "matchStatus", "match_status", default=None),
    ]
    for candidate in candidates:
        if isinstance(candidate, dict):
            candidate = first_value(candidate, "elapsed", "minute", "display", "label")
        if candidate is None:
            continue
        match = re.search(r"(\d+)", str(candidate))
        if match:
            return int(match.group(1))
    return None

def parse_status(fixture):
    raw = " ".join(str(first_value(fixture, key, default="")) for key in
                   ("status", "matchStatus", "match_status", "matchPeriod", "match_period")).lower()
    if any(x in raw for x in ("cancel", "abandon", "postpon", "suspend")):
        return "void"
    if any(x in raw for x in ("finished", "full time", "fulltime", "ft", "ended", "complete")):
        return "finished"
    if any(x in raw for x in ("half time", "halftime", "ht")):
        return "halftime"
    return "live"

def flatten_stat_entries(data):
    """Normaliza vários formatos: lista de estatísticas, home/away ou dicionários aninhados."""
    data = unwrap_data(data)
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []

    for key in ("statistics", "stats", "fullTime", "full_time", "matchStatistics"):
        if isinstance(data.get(key), (list, dict)):
            nested = data[key]
            if isinstance(nested, list):
                return nested
            if isinstance(nested, dict):
                # formato {home: [...], away: [...]}
                home = first_value(nested, "home", "local", "team1")
                away = first_value(nested, "away", "visitor", "team2")
                if isinstance(home, list) or isinstance(away, list):
                    return [{"team": "home", "statistics": home or []},
                            {"team": "away", "statistics": away or []}]
                # formato com pares de valores por chave
                return [{"name": k, "value": v} for k, v in nested.items()]
    home = first_value(data, "home", "homeTeam", "home_team")
    away = first_value(data, "away", "awayTeam", "away_team")
    if isinstance(home, (dict, list)) or isinstance(away, (dict, list)):
        return [{"team": "home", "statistics": home or []},
                {"team": "away", "statistics": away or []}]
    return [{"name": k, "value": v} for k, v in data.items()]

def stat_key(text):
    s = normalize_name(text)
    aliases = {
        "shots": ("totalshots", "shots", "totalshots", "rematestotais", "chutestotais", "totalremates"),
        "ontarget": ("shotsongoal", "shotsontarget", "ontarget", "shotsongoal", "rematesenquadrados", "chutesaogol", "shotsongoal"),
        "offtarget": ("shotsoffgoal", "shotsofftarget", "offtarget", "rematesforaalvo", "chutesparafora"),
        "dangerous": ("dangerousattacks", "dangerousattack", "ataquesperigosos", "ataquesperigosos"),
        "corners": ("corners", "cornerkicks", "corner", "escanteios", "cantos"),
        "possession": ("ballpossession", "possession", "possedebola"),
    }
    for canonical, names in aliases.items():
        if s in names:
            return canonical
    # Contains checks cover provider labels with units/extra words.
    if "dangerousattack" in s or "ataquesperigosos" in s:
        return "dangerous"
    if "corner" in s or "escanteio" in s or "canto" in s:
        return "corners"
    if "ontarget" in s or "shotsongoal" in s or "enquadrado" in s or "aogol" in s:
        return "ontarget"
    if "offtarget" in s or "foraalvo" in s or "parafora" in s:
        return "offtarget"
    if "shot" in s or "remate" in s or "chute" in s:
        return "shots"
    if "possession" in s or "possedebola" in s:
        return "possession"
    return None

def number_from_stat(value):
    if isinstance(value, dict):
        value = first_value(value, "value", "total", "count", "home", default=0)
    if isinstance(value, str):
        value = value.replace("%", "").strip()
    return safe_float(value, 0.0)

def extract_team_stats(stats_payload, home_name, away_name):
    """
    Devolve {home:{shots,...}, away:{...}}.
    Suporta pares home/away e listas de estatísticas por equipa.
    """
    result = {
        "home": {"shots": 0, "ontarget": 0, "offtarget": 0, "dangerous": 0, "corners": 0, "possession": 0},
        "away": {"shots": 0, "ontarget": 0, "offtarget": 0, "dangerous": 0, "corners": 0, "possession": 0},
    }

    def assign(side, label, value):
        key = stat_key(label)
        if key:
            result[side][key] = number_from_stat(value)

    data = unwrap_data(stats_payload)
    if isinstance(data, dict):
        # Estrutura home/away com dicionários ou listas.
        for side, aliases in (("home", ("home", "homeTeam", "home_team", "local")),
                              ("away", ("away", "awayTeam", "away_team", "visitor"))):
            team_block = first_value(data, *aliases)
            if isinstance(team_block, dict):
                nested = first_value(team_block, "statistics", "stats", default=team_block)
                if isinstance(nested, dict):
                    for k, v in nested.items():
                        assign(side, k, v)
                elif isinstance(nested, list):
                    for item in nested:
                        if isinstance(item, dict):
                            assign(side, first_value(item, "type", "name", "label", "stat", default=""), first_value(item, "value", "total", default=0))
        # Pares em forma {shots: {home: 5, away: 3}}
        for k, v in data.items():
            key = stat_key(k)
            if key and isinstance(v, dict):
                result["home"][key] = number_from_stat(first_value(v, "home", "local", "homeValue", default=0))
                result["away"][key] = number_from_stat(first_value(v, "away", "visitor", "awayValue", default=0))

    entries = flatten_stat_entries(data)
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        team_label = first_value(entry, "team", "teamName", "side", "participant", default="")
        team_id = first_value(entry, "teamId", "team_id", default=None)
        if isinstance(team_label, dict):
            team_label = first_value(team_label, "name", "id", default="")
        team_norm = normalize_name(team_label)
        home_norm, away_norm = normalize_name(home_name), normalize_name(away_name)

        side = None
        if team_norm in ("home", "local", "1", "team1") or (team_norm and team_norm == home_norm):
            side = "home"
        elif team_norm in ("away", "visitor", "2", "team2") or (team_norm and team_norm == away_norm):
            side = "away"

        nested = first_value(entry, "statistics", "stats", default=None)
        if side and isinstance(nested, list):
            for item in nested:
                if isinstance(item, dict):
                    assign(side, first_value(item, "type", "name", "label", "stat", default=""), first_value(item, "value", "total", default=0))
            continue
        if side and isinstance(nested, dict):
            for k, v in nested.items():
                assign(side, k, v)
            continue

        label = first_value(entry, "type", "name", "label", "stat", "key", default="")
        # Typical array shape: {type:"Total Shots", home:7, away:5}
        if any(k in entry for k in ("home", "away", "homeValue", "awayValue")):
            key = stat_key(label)
            if key:
                result["home"][key] = number_from_stat(first_value(entry, "home", "homeValue", default=0))
                result["away"][key] = number_from_stat(first_value(entry, "away", "awayValue", default=0))
            continue
        value = first_value(entry, "value", "total", "count", default=None)
        if value is None:
            continue
        if side:
            assign(side, label, value)

    # If total shots are absent but on/off target are present, reconstruct them.
    for side in ("home", "away"):
        if result[side]["shots"] <= 0:
            result[side]["shots"] = result[side]["ontarget"] + result[side]["offtarget"]
    return result

def make_pressure_index(team_stats, minute, previous=None):
    """
    Índice experimental 0-100 por equipa:
      30 pts: ataques perigosos/minuto (satura em 1.50)
      25 pts: remates totais (satura em 12)
      20 pts: remates enquadrados (satura em 5)
      15 pts: cantos da equipa (satura em 5)
      10 pts: evolução desde a última leitura (remates + ataques perigosos)
    """
    dangerous_rate = team_stats["dangerous"] / max(minute, 1)
    danger_points = min(dangerous_rate / 1.5, 1.0) * 30
    shot_points = min(team_stats["shots"] / 12.0, 1.0) * 25
    target_points = min(team_stats["ontarget"] / 5.0, 1.0) * 20
    corner_points = min(team_stats["corners"] / 5.0, 1.0) * 15

    momentum_points = 0.0
    if previous:
        delta_shots = max(0, team_stats["shots"] - previous.get("shots", 0))
        delta_danger = max(0, team_stats["dangerous"] - previous.get("dangerous", 0))
        momentum_points = min((delta_shots / 2.0) + (delta_danger / 6.0), 1.0) * 10

    score = round(danger_points + shot_points + target_points + corner_points + momentum_points)
    return max(0, min(100, score))

def match_score(fixture):
    home = first_value(fixture, "homeScore", "home_score", "scoreHome", default=None)
    away = first_value(fixture, "awayScore", "away_score", "scoreAway", default=None)
    score_obj = first_value(fixture, "score", "scores", default={})
    if isinstance(score_obj, dict):
        home = home if home is not None else first_value(score_obj, "home", "homeScore")
        away = away if away is not None else first_value(score_obj, "away", "awayScore")
    return f"{safe_int(home)}-{safe_int(away)}"

def fixture_id(fixture):
    fid, *_ = fixture_parts(fixture)
    return str(fid) if fid is not None else ""

def state_default():
    return {"sent": {}, "snapshots": {}, "updated_at": now_utc()}

def load_state():
    # Primeiro tenta recuperar do ficheiro local.
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    # Depois tenta recuperar do repositório GitHub.
    if GITHUB_TOKEN and GITHUB_REPOSITORY:
        try:
            url = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/{STATE_PATH_IN_REPO}"
            r = requests.get(url, headers={"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"}, timeout=15)
            if r.status_code == 200:
                import base64
                content = base64.b64decode(r.json()["content"]).decode("utf-8")
                return json.loads(content)
        except Exception as exc:
            log.warning("Não foi possível recuperar estado do GitHub: %s", exc)
    return state_default()

def save_state(state):
    state["updated_at"] = now_utc()
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    if not (GITHUB_TOKEN and GITHUB_REPOSITORY):
        return
    try:
        import base64
        url = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/{STATE_PATH_IN_REPO}"
        headers = {"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"}
        old = requests.get(url, headers=headers, timeout=15)
        payload = {
            "message": "Atualiza estado ESCANTEIO LIMITE FT",
            "content": base64.b64encode(STATE_FILE.read_bytes()).decode("ascii"),
        }
        if old.status_code == 200:
            payload["sha"] = old.json().get("sha")
        elif old.status_code not in (404,):
            log.warning("GitHub state GET: HTTP %s", old.status_code)
            return
        put = requests.put(url, headers=headers, json=payload, timeout=20)
        if put.status_code not in (200, 201):
            log.warning("GitHub state PUT: HTTP %s - %s", put.status_code, put.text[:200])
    except Exception as exc:
        log.warning("Falha ao guardar estado no GitHub: %s", exc)

def telegram_send(text):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log.warning("Telegram não configurado; alerta não enviado.")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        r = requests.post(url, json=payload, timeout=15)
        if r.status_code != 200:
            log.error("Telegram HTTP %s: %s", r.status_code, r.text[:300])
            return False
        return True
    except requests.RequestException as exc:
        log.error("Telegram falhou: %s", exc)
        return False

def build_alert(fixture, stats, minute, pressure, dangerous_rate):
    fid, home, away, league, country, _ = fixture_parts(fixture)
    corners = stats["home"]["corners"] + stats["away"]["corners"]
    shots = stats["home"]["shots"] + stats["away"]["shots"]
    on_target = stats["home"]["ontarget"] + stats["away"]["ontarget"]
    comp = f"{league} ({country})" if country else league
    return (
        "🟢 <b>ESCANTEIO LIMITE FT</b>\n\n"
        f"⚽ <b>{html.escape(home)} - {html.escape(away)}</b>\n"
        f"🏆 {html.escape(comp)}\n"
        f"📊 Resultado: <b>{html.escape(match_score(fixture))}</b>\n"
        f"⏱️ Minuto: <b>{minute}'</b>\n\n"
        "🎯 <b>Mercado:</b> Mais 0.5 cantos até ao final\n"
        f"📈 Pressão calculada: <b>{pressure}/100</b>\n"
        f"⚠️ Ataques perigosos/minuto (melhor equipa): <b>{dangerous_rate:.2f}</b>\n"
        f"🥅 Remates totais: <b>{shots}</b> (equipa mais ativa: {max(stats['home']['shots'], stats['away']['shots'])})\n"
        f"🎯 Remates enquadrados: <b>{on_target}</b>\n"
        f"🚩 Cantos totais: <b>{corners}</b>\n\n"
        f"💶 Odd mínima de referência: <b>{MIN_ODDS_REFERENCE:.2f}</b>\n"
        "⚠️ Confirmar manualmente a cotação no mercado antes de qualquer decisão.\n"
        "ℹ️ Índice de pressão experimental; não corresponde à barra da Soccer Pro."
    )

def process_fixture(fixture, state):
    fid, home, away, league, country, league_obj = fixture_parts(fixture)
    if not fid:
        return
    minute = parse_minute(fixture)
    if minute is None or minute < MIN_MINUTE - 1 or minute > MAX_MINUTE:
        return
    if parse_status(fixture) != "live":
        return
    if not competition_allowed(fixture, league_obj):
        return

    # Uma leitura por fixture por ciclo; estatísticas só são pedidas perto da janela.
    stats_payload = get_fixture_stats(fid)
    teams = extract_team_stats(stats_payload, home, away)
    home_s, away_s = teams["home"], teams["away"]

    total_corners = home_s["corners"] + away_s["corners"]
    best_danger_rate = max(home_s["dangerous"], away_s["dangerous"]) / max(minute, 1)
    best_shots = max(home_s["shots"], away_s["shots"])

    previous = state.setdefault("snapshots", {}).get(fid, {})
    pressure_home = make_pressure_index(home_s, minute, previous.get("home"))
    pressure_away = make_pressure_index(away_s, minute, previous.get("away"))
    pressure = max(pressure_home, pressure_away)

    # Guardar snapshot atual para calcular momentum na próxima consulta.
    state["snapshots"][fid] = {
        "minute": minute,
        "home": {k: home_s[k] for k in ("shots", "dangerous", "ontarget", "corners")},
        "away": {k: away_s[k] for k in ("shots", "dangerous", "ontarget", "corners")},
        "updated_at": now_utc(),
    }

    log.info(
        "%s x %s | %s' | pressão casa/fora=%s/%s | AP/min=%.2f | remates equipa max=%s | cantos=%s",
        home, away, minute, pressure_home, pressure_away, best_danger_rate, best_shots, total_corners
    )

    # Critérios originais cumulativos, com pressão calculada a substituir a barra Soccer Pro.
    if minute < MIN_MINUTE or minute > MAX_MINUTE:
        return
    if pressure < MIN_PRESSURE:
        return
    if best_danger_rate < MIN_DANGEROUS_PER_MIN:
        return
    if best_shots < MIN_TEAM_SHOTS:
        return
    if total_corners < MIN_MATCH_CORNERS:
        return

    # Não repetir alertas para o mesmo jogo/mercado.
    signal_key = f"{fid}:corner_over_0_5_ft"
    if signal_key in state.setdefault("sent", {}):
        return

    message = build_alert(fixture, teams, minute, pressure, best_danger_rate)
    if telegram_send(message):
        state["sent"][signal_key] = {
            "fixture_id": fid,
            "minute": minute,
            "sent_at": now_utc(),
            "home": home,
            "away": away,
            "status": "PENDING",
            "market": "Mais 0.5 cantos até final",
            "pressure": pressure,
            "corners_at_signal": total_corners,
            "next_check": 0,
        }
        log.info("ALERTA ENVIADO: %s - %s", home, away)

def settle_pending(state):
    """Liquida sinais pendentes como GREEN/RED/VOID depois do fim do jogo."""
    sent = state.setdefault("sent", {})
    now_ts = time.time()
    for signal_key, signal in list(sent.items()):
        if signal.get("status") != "PENDING":
            continue
        if safe_float(signal.get("next_check", 0)) > now_ts:
            continue
        fid = str(signal.get("fixture_id", ""))
        if not fid:
            continue
        try:
            details = get_fixture_details(fid)
            if isinstance(details, dict) and isinstance(details.get("fixture"), dict):
                details = details["fixture"]
            status = parse_status(details if isinstance(details, dict) else {})
            if status == "void":
                signal["status"] = "VOID"
                signal["settled_at"] = now_utc()
                telegram_send(
                    "⚪ <b>ESCANTEIO LIMITE FT - VOID</b>\n\n"
                    f"{html.escape(signal.get('home', 'Casa'))} - {html.escape(signal.get('away', 'Fora'))}\n"
                    "Jogo cancelado, abandonado ou suspenso."
                )
                continue
            if status == "finished":
                stats_payload = get_fixture_stats(fid)
                final_stats = extract_team_stats(
                    stats_payload, signal.get("home", "Casa"), signal.get("away", "Fora")
                )
                final_corners = final_stats["home"]["corners"] + final_stats["away"]["corners"]
                corners_at_signal = safe_float(signal.get("corners_at_signal", 0))
                result = "GREEN" if final_corners >= corners_at_signal + 1 else "RED"
                signal["status"] = result
                signal["final_corners"] = final_corners
                signal["settled_at"] = now_utc()
                emoji = "🟢" if result == "GREEN" else "🔴"
                telegram_send(
                    f"{emoji} <b>ESCANTEIO LIMITE FT - {result}</b>\n\n"
                    f"{html.escape(signal.get('home', 'Casa'))} - {html.escape(signal.get('away', 'Fora'))}\n"
                    f"Cantos no alerta: <b>{corners_at_signal:g}</b>\n"
                    f"Cantos finais: <b>{final_corners:g}</b>"
                )
                log.info("SINAL LIQUIDADO: %s | %s cantos no alerta -> %s finais", result, corners_at_signal, final_corners)
            else:
                signal["next_check"] = now_ts + 300
        except RuntimeError as exc:
            log.warning("Não foi possível liquidar %s: %s", fid, exc)
            signal["next_check"] = now_ts + 600
        except requests.RequestException as exc:
            log.warning("Erro HTTP ao liquidar %s: %s", fid, exc)
            signal["next_check"] = now_ts + 600
        except Exception:
            log.exception("Erro inesperado ao liquidar %s", fid)
            signal["next_check"] = now_ts + 600


def main():
    if not API_KEY:
        raise SystemExit("ERRO: configurar FOOTBALL_API_KEY ou GOAL_API_KEY.")
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log.warning("Telegram sem configuração completa; o bot pode analisar, mas não envia alertas.")

    state = load_state()
    started = time.time()
    last_save = 0

    log.info("=" * 58)
    log.info("ESCANTEIO LIMITE FT - INICIADO")
    log.info("Janela: %s-%s | Pressão >= %s | AP/min >= %.2f | Remates/equipa >= %s | Cantos >= %s",
             MIN_MINUTE, MAX_MINUTE, MIN_PRESSURE, MIN_DANGEROUS_PER_MIN, MIN_TEAM_SHOTS, MIN_MATCH_CORNERS)
    log.info("Polling: %ss | Runtime máximo: %s min | Limite API/run: %s",
             POLL_SECONDS, MAX_RUNTIME_MINUTES, MAX_API_REQUESTS)
    log.info("Odds não são validadas automaticamente; confirmar >= %.2f manualmente.", MIN_ODDS_REFERENCE)
    log.info("=" * 58)

    cycle = 0
    while (time.time() - started) < MAX_RUNTIME_MINUTES * 60:
        cycle += 1
        stats_cache.clear()
        try:
            fixtures = get_live_fixtures()
            log.info("Ciclo %s | Jogos em direto: %s | Pedidos API: %s", cycle, len(fixtures), api_requests)
            for fixture in fixtures:
                if api_requests >= MAX_API_REQUESTS:
                    log.warning("Limite interno de pedidos API atingido.")
                    break
                try:
                    process_fixture(fixture, state)
                except RuntimeError as exc:
                    if "429" in str(exc):
                        log.error("%s Pausa de 5 minutos para proteger a quota.", exc)
                        save_state(state)
                        time.sleep(300)
                        break
                    log.warning("Erro ao analisar jogo: %s", exc)
                except requests.RequestException as exc:
                    log.warning("Erro HTTP ao analisar jogo: %s", exc)
                except Exception:
                    log.exception("Erro inesperado ao analisar fixture.")
            if api_requests < MAX_API_REQUESTS:
                settle_pending(state)
            if time.time() - last_save >= 300:
                save_state(state)
                last_save = time.time()
        except RuntimeError as exc:
            log.error("Erro de API: %s", exc)
            if "429" in str(exc):
                log.error("Quota atingida; termina a execução para evitar pedidos repetidos.")
                break
        except requests.RequestException as exc:
            log.error("Falha de comunicação com Goal API: %s", exc)

        elapsed = time.time() - started
        if elapsed < MAX_RUNTIME_MINUTES * 60:
            time.sleep(max(5, POLL_SECONDS))

    save_state(state)
    log.info("ESCANTEIO LIMITE FT - TERMINADO | ciclos=%s | pedidos API=%s", cycle, api_requests)

if __name__ == "__main__":
    main()
