import os
import json
import html
import re
import unicodedata
import requests
from datetime import datetime, timezone, timedelta

# ==========================================================
# ALL GREEN - MOTOR TRIPLO
# 1) ALL GREEN 45-65
# 2) ALL GREEN OVER 0.5 HT
# 3) GOLO LIMITE (65' ate final)
# GOAL API + TELEGRAM | SEM ODDS | SEM MULTIPLAS
# ==========================================================

BASE_URL = "https://api.goal-api.com/v1"
API_KEY = (os.getenv("FOOTBALL_API_KEY", "").strip() or os.getenv("GOAL_API_KEY", "").strip())
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
REQUEST_TIMEOUT = 20

# MOTOR 1 - manter criterios originais
MIN_MINUTE, MAX_MINUTE = 45, 65
MIN_COMBINED_AVERAGE = 1.0
RECENT_MATCHES = 3
MAX_HISTORY_REQUESTS = 20

# MOTOR 2 - manter criterios originais
HT_MIN_MINUTE, HT_MAX_MINUTE = 14, 25
HT_RECENT_MATCHES = 10
HT_MIN_GOALS_AVERAGE = 0.70
HT_MIN_OVER_PROBABILITY = 70.0
MAX_OVER05_API_REQUESTS = 12

# MOTOR 3 - GOLO LIMITE novo
GL_MIN_MINUTE = 65
GL_MIN_SHOTS = 8
GL_MIN_SHOTS_ON_TARGET = 3
GL_MIN_DANGEROUS_ATTACKS = 25
GL_MIN_CORNERS = 2
MAX_GOLO_LIMITE_API_REQUESTS = 15
GOLO_LIMITE_CACHE_MINUTES = 3

CACHE_HOURS = 12
STATE_FILE = "all_green_45_state.json"

session = requests.Session()
session.headers.update({"Authorization": f"Bearer {API_KEY}", "Accept": "application/json", "Content-Type": "application/json"})
api_requests = legacy_history_requests = over05_api_requests = goal_limit_api_requests = 0


def load_state():
    defaults = {
        "sent_fixtures": [], "team_cache": {},
        "over05_sent_fixtures": [], "over05_team_cache": {}, "over05_events_cache": {},
        "goal_limit_sent_fixtures": [], "goal_limit_stats_cache": {}
    }
    if not os.path.exists(STATE_FILE):
        return defaults
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
        for k, v in defaults.items():
            state.setdefault(k, v)
        return state
    except (OSError, ValueError):
        return defaults


def save_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)


def goal_get(endpoint, params=None, budget="general"):
    global api_requests, legacy_history_requests, over05_api_requests, goal_limit_api_requests
    limits = {"legacy": (legacy_history_requests, MAX_HISTORY_REQUESTS),
              "over05": (over05_api_requests, MAX_OVER05_API_REQUESTS),
              "goal_limit": (goal_limit_api_requests, MAX_GOLO_LIMITE_API_REQUESTS)}
    if budget in limits and limits[budget][0] >= limits[budget][1]:
        raise Exception(f"Limite interno de pedidos {budget} atingido.")
    response = session.get(BASE_URL + endpoint, params=params, timeout=REQUEST_TIMEOUT)
    api_requests += 1
    if budget == "legacy": legacy_history_requests += 1
    elif budget == "over05": over05_api_requests += 1
    elif budget == "goal_limit": goal_limit_api_requests += 1
    if response.status_code == 401: raise Exception("GOAL API: chave invalida.")
    if response.status_code == 403: raise Exception("GOAL API: acesso recusado.")
    if response.status_code == 429: raise Exception("GOAL API: limite de pedidos atingido.")
    response.raise_for_status()
    result = response.json()
    if isinstance(result, dict):
        if result.get("success") is False: raise Exception(str(result))
        return result.get("data", result)
    return result


def get_list(data):
    if isinstance(data, list): return data
    if isinstance(data, dict):
        for key in ("results", "fixtures", "matches", "live", "items", "events"):
            if isinstance(data.get(key), list): return data[key]
    return []


def get_value(data, *keys):
    if not isinstance(data, dict): return None
    for key in keys:
        if data.get(key) is not None: return data[key]
    return None


def number(value):
    try: return float(str(value).replace("%", "").replace(",", "."))
    except (ValueError, TypeError): return 0.0


def get_team(match, side):
    team = match.get(side + "Team", {})
    return team if isinstance(team, dict) else {}


def get_team_id(match, side):
    return get_team(match, side).get("id") or get_team(match, side).get("teamId") or get_value(match, side + "TeamId", side + "_team_id")


def get_team_name(match, side):
    return get_team(match, side).get("name") or match.get(side + "TeamName") or "Desconhecida"


def get_score(match):
    h = get_value(match, "homeTeamScore", "homeScore", "home_score", "match_hometeam_score")
    a = get_value(match, "awayTeamScore", "awayScore", "away_score", "match_awayteam_score")
    score = match.get("score", {})
    if isinstance(score, dict):
        h = h if h is not None else score.get("home")
        a = a if a is not None else score.get("away")
    try: return (int(float(h)), int(float(a))) if h is not None and a is not None else (None, None)
    except (ValueError, TypeError): return None, None


def get_match_minute(match):
    minute = get_value(match, "matchMinute", "matchElapsed", "elapsed", "minute")
    if minute is None:
        clock = match.get("clock")
        minute = get_value(clock, "matchMinute", "matchElapsed", "elapsed", "minute") if isinstance(clock, dict) else clock
    if isinstance(minute, dict): minute = minute.get("value")
    if minute is None: return None
    try:
        text = str(minute).replace("'", "").strip()
        if "+" in text: text = text.split("+")[0]
        if ":" in text: text = text.split(":")[0]
        return int(float(text))
    except (ValueError, TypeError): return None


def get_period(match):
    period = match.get("matchPeriod", "")
    if not period and isinstance(match.get("clock"), dict): period = match["clock"].get("period", "")
    return str(period).upper().replace(" ", "_")


def is_first_half(match): return get_period(match) == "FIRST_HALF"


def is_second_half(match):
    period = get_period(match)
    status = str(match.get("matchStatus", "")).upper().replace(" ", "_")
    return period in {"SECOND_HALF", "2ND_HALF", "2H", "SECONDHALF"} or status in {"2H", "SECOND_HALF", "SECONDHALF"}


def get_live_matches(): return get_list(goal_get("/fixtures/live"))
def get_fixture_id(match):
    value = match.get("id") or match.get("fixtureId") or match.get("matchId")
    return str(value) if value else None

def get_match_date(match): return match.get("kickoffUtc") or match.get("matchDate") or match.get("date") or ""
def is_completed(match):
    status = str(match.get("matchStatus", "")).upper().replace(" ", "_")
    return not status or status in {"FT", "FINISHED", "FULL_TIME", "FINISHED_AET", "FINISHED_PEN", "AET", "PEN"}

# ---------------- MOTOR 1: historico ultimos 3 jogos ----------------
def get_team_history(team_id, state):
    team_id = str(team_id); now = datetime.now(timezone.utc); cached = state["team_cache"].get(team_id)
    if cached:
        try:
            if now - datetime.fromisoformat(cached["timestamp"]) < timedelta(hours=CACHE_HOURS): return cached["matches"]
        except (ValueError, KeyError, TypeError): pass
    if legacy_history_requests >= MAX_HISTORY_REQUESTS: return None
    data = goal_get(f"/teams/{team_id}/results", {"limit": 10}, "legacy")
    completed = []
    for m in get_list(data):
        if not isinstance(m, dict) or not is_completed(m): continue
        h, a = get_score(m)
        if h is not None: completed.append({"date": get_match_date(m), "home": h, "away": a, "total": h+a})
    completed.sort(key=lambda x: x["date"], reverse=True); recent = completed[:RECENT_MATCHES]
    if len(recent) < RECENT_MATCHES: return None
    state["team_cache"][team_id] = {"timestamp": now.isoformat(), "matches": recent}
    return recent


def analyse_team(team_id, state):
    history = get_team_history(team_id, state)
    if not history or any(m["total"] < 1 for m in history): return None
    goals = sum(m["total"] for m in history)
    return {"matches": history, "goals": goals, "average": goals / RECENT_MATCHES}


def analyse_fixture_45(match, state):
    hid, aid = get_team_id(match, "home"), get_team_id(match, "away")
    if not hid or not aid: return None
    home, away = analyse_team(hid, state), analyse_team(aid, state)
    if not home or not away: return None
    avg = (home["goals"] + away["goals"]) / 6
    if avg < MIN_COMBINED_AVERAGE: return None
    return {"home": home, "away": away, "combined_average": avg}

# ---------------- MOTOR 2: historico casa/fora ----------------
def identify_team_side(match, team_id, team_name):
    if get_team_id(match, "home") and str(get_team_id(match, "home")) == str(team_id): return "home"
    if get_team_id(match, "away") and str(get_team_id(match, "away")) == str(team_id): return "away"
    target = str(team_name).strip().lower()
    if target and get_team_name(match, "home").strip().lower() == target: return "home"
    if target and get_team_name(match, "away").strip().lower() == target: return "away"
    return None


def get_context_history(team_id, team_name, venue, state):
    key = f"{team_id}_{venue}"; now = datetime.now(timezone.utc); cached = state["over05_team_cache"].get(key)
    if cached:
        try:
            if now - datetime.fromisoformat(cached["timestamp"]) < timedelta(hours=CACHE_HOURS): return cached["matches"]
        except (ValueError, KeyError, TypeError): pass
    data = goal_get(f"/teams/{team_id}/results", {"limit": 50}, "over05")
    games = []
    for m in get_list(data):
        if not isinstance(m, dict) or not is_completed(m) or identify_team_side(m, team_id, team_name) != venue: continue
        h, a = get_score(m)
        if h is None: continue
        gf, ga = (h, a) if venue == "home" else (a, h)
        pts = 3 if gf > ga else 1 if gf == ga else 0
        games.append({"fixture_id": get_fixture_id(m), "date": get_match_date(m), "goals_for": gf, "goals_against": ga, "points": pts, "total": h+a})
    games.sort(key=lambda x: x["date"], reverse=True); recent = games[:HT_RECENT_MATCHES]
    if len(recent) < HT_RECENT_MATCHES: return None
    state["over05_team_cache"][key] = {"timestamp": now.isoformat(), "matches": recent}
    return recent


def get_half_time_score(match):
    # Mantido para compatibilidade com os formatos da API; o motor usa eventos para validar golos HT.
    return None, None


def parse_event_minute(event):
    value = get_value(event, "time", "minute", "matchMinute", "elapsed")
    if isinstance(value, dict): value = value.get("value")
    if value is None: return None
    try:
        s = str(value).strip().replace("'", "")
        if "+" in s: s = s.split("+")[0]
        if ":" in s: s = s.split(":")[0]
        return int(float(s))
    except (ValueError, TypeError): return None


def is_goal_event(event):
    if not isinstance(event, dict): return False
    for field in ("homeScorer", "awayScorer", "homeScorerId", "awayScorerId", "scorer", "scorerName"):
        if event.get(field) not in (None, "", 0): return True
    text = " ".join(str(event.get(k, "")) for k in ("type", "eventType", "detail", "event", "description")).lower()
    return "goal" in text or "golo" in text


def get_over05_ht_from_events(fixture_id, final_total, state):
    fid = str(fixture_id); now = datetime.now(timezone.utc); cached = state["over05_events_cache"].get(fid)
    if cached:
        try:
            if now - datetime.fromisoformat(cached["timestamp"]) < timedelta(hours=CACHE_HOURS): return cached["over05_ht"]
        except (ValueError, KeyError, TypeError): pass
    events = get_list(goal_get(f"/fixtures/{fid}/events", budget="over05"))
    if not events: return False if final_total == 0 else None
    goals = [e for e in events if is_goal_event(e)]
    for event in goals:
        minute = parse_event_minute(event)
        if minute is None: return None
        if minute <= 45:
            state["over05_events_cache"][fid] = {"timestamp": now.isoformat(), "over05_ht": True}; return True
    if goals:
        state["over05_events_cache"][fid] = {"timestamp": now.isoformat(), "over05_ht": False}; return False
    if final_total == 0:
        state["over05_events_cache"][fid] = {"timestamp": now.isoformat(), "over05_ht": False}; return False
    return None


def analyse_over05_team(history, state):
    scored = sum(g["goals_for"] for g in history); points = sum(g["points"] for g in history)
    over = unknown = 0
    for game in history:
        if not game["fixture_id"]: unknown += 1; continue
        result = get_over05_ht_from_events(game["fixture_id"], game["total"], state)
        if result is None: unknown += 1
        elif result: over += 1
    if unknown: return None
    return {"goals_average": scored / HT_RECENT_MATCHES, "points_average": points / HT_RECENT_MATCHES,
            "over05_count": over, "probability": over / HT_RECENT_MATCHES * 100}


def analyse_over05_fixture(match, state):
    hid, aid = get_team_id(match, "home"), get_team_id(match, "away")
    hn, an = get_team_name(match, "home"), get_team_name(match, "away")
    if not hid or not aid: return None
    hh = get_context_history(hid, hn, "home", state); ah = get_context_history(aid, an, "away", state)
    if not hh or not ah: return None
    hp = sum(g["points"] for g in hh) / 10; ap = sum(g["points"] for g in ah) / 10
    if hp == ap: return None
    if hp > ap: name, history, side = hn, hh, "CASA"
    else: name, history, side = an, ah, "FORA"
    data = analyse_over05_team(history, state)
    if not data or data["goals_average"] < HT_MIN_GOALS_AVERAGE or data["probability"] < HT_MIN_OVER_PROBABILITY: return None
    return {"favorite": name, "favorite_side": side, "home_points": hp, "away_points": ap, "favorite_data": data}

# ---------------- MOTOR 3: estatisticas live ----------------
def normalize_stat_name(value):
    s = str(value or "").strip().lower()
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def parse_stat_number(value):
    if isinstance(value, dict): value = value.get("value")
    if value is None: return None
    s = str(value).strip().replace("%", "").replace(",", ".")
    if not s or s.upper() in {"-", "--", "—", "N/A"}: return None
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


def extract_period_statistics(data, period="fullTime"):
    if isinstance(data, list): return data
    if not isinstance(data, dict): return []
    match_data = data.get("match")
    if isinstance(match_data, dict) and isinstance(match_data.get(period), list): return match_data[period]
    return data.get(period, []) if isinstance(data.get(period), list) else []


def get_stat_pair(stat):
    if not isinstance(stat, dict): return None, None
    h = parse_stat_number(get_value(stat, "home", "homeValue", "home_value"))
    a = parse_stat_number(get_value(stat, "away", "awayValue", "away_value"))
    return (h, a) if h is not None and a is not None else (None, None)


def collect_stat_pairs(stats, aliases):
    accepted = {normalize_stat_name(x) for x in aliases}; pairs = []
    for stat in stats:
        if isinstance(stat, dict) and normalize_stat_name(get_value(stat, "type", "name", "statType", "label", "title")) in accepted:
            pair = get_stat_pair(stat)
            if pair[0] is not None: pairs.append(pair)
    return pairs


def choose_pair(stats, aliases, strategy="last", first_half=None):
    pairs = collect_stat_pairs(stats, aliases)
    if not pairs: return None, None
    if strategy == "max": return max(p[0] for p in pairs), max(p[1] for p in pairs)
    if strategy == "possession" and first_half:
        refs = collect_stat_pairs(first_half, aliases)
        if refs: return min(pairs, key=lambda p: min(abs(p[0]-r[0])+abs(p[1]-r[1]) for r in refs))
    return pairs[-1]


def get_goal_limit_statistics(fixture_id, state):
    fid = str(fixture_id); now = datetime.now(timezone.utc); cached = state["goal_limit_stats_cache"].get(fid)
    if cached:
        try:
            if now - datetime.fromisoformat(cached["timestamp"]) < timedelta(minutes=GOLO_LIMITE_CACHE_MINUTES): return cached["statistics"]
        except (ValueError, KeyError, TypeError): pass
    data = goal_get(f"/fixtures/{fid}/statistics", budget="goal_limit")
    stats = extract_period_statistics(data, "fullTime")
    first = extract_period_statistics(data, "firstHalf")
    if not stats: print("GOLO LIMITE: API sem fullTime."); return None
    shots = choose_pair(stats, ["Shots Total", "Total Shots", "Shots", "Total Attempts"])
    on = choose_pair(stats, ["Shots On Goal", "Shots on Goal", "Shots on Target", "On Target"])
    off = choose_pair(stats, ["Shots Off Goal", "Shots Off Target", "Off Target"])
    if shots[0] is None and on[0] is not None and off[0] is not None:
        # Limite inferior: soma apenas confirma o minimo se ambas as categorias existem.
        shots = (on[0] + off[0], on[1] + off[1])
    dangerous = choose_pair(stats, ["Dangerous Attacks", "Dangerous Attack"])
    corners = choose_pair(stats, ["Corners", "Corner Kicks", "Corner"], strategy="max")
    result = {
        "home": {"shots": shots[0], "shots_on_target": on[0], "dangerous_attacks": dangerous[0], "corners": corners[0]},
        "away": {"shots": shots[1], "shots_on_target": on[1], "dangerous_attacks": dangerous[1], "corners": corners[1]}
    }
    for side in ("home", "away"):
        if any(v is None for v in result[side].values()):
            print("GOLO LIMITE: estatisticas insuficientes/incompletas.", side); return None
    state["goal_limit_stats_cache"][fid] = {"timestamp": now.isoformat(), "statistics": result}
    print("Indicadores GOLO LIMITE:", json.dumps(result, ensure_ascii=False))
    return result


def analyse_goal_limit_fixture(match, state):
    fid = get_fixture_id(match); h, a = get_score(match)
    if not fid or h is None or a is None or abs(h-a) > 1: return None
    stats = get_goal_limit_statistics(fid, state)
    if not stats: return None
    candidates = []
    for side in ("home", "away"):
        s = stats[side]
        if (s["shots"] >= GL_MIN_SHOTS and s["shots_on_target"] >= GL_MIN_SHOTS_ON_TARGET
            and s["dangerous_attacks"] >= GL_MIN_DANGEROUS_ATTACKS and s["corners"] >= GL_MIN_CORNERS):
            candidates.append((s["shots"] + s["shots_on_target"] + s["dangerous_attacks"] + s["corners"], side))
    if not candidates: return None
    _, side = max(candidates)
    return {"pressing_side": side, "pressing_name": get_team_name(match, side), "statistics": stats[side], "home_score": h, "away_score": a}

# ---------------- mensagens Telegram ----------------
def league_name(match):
    league = match.get("league")
    return html.escape(str(match.get("leagueName") or (league.get("name") if isinstance(league, dict) else None) or "Competicao desconhecida"))


def send_telegram(message):
    response = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=REQUEST_TIMEOUT)
    response.raise_for_status(); result = response.json()
    if not result.get("ok"): raise Exception(str(result))
    print("Telegram: mensagem enviada.")


def build_message_45(match, x):
    lines = ["🟢 <b>ALL GREEN 45-65</b>", "", "🔥 <b>OPORTUNIDADE DETETADA</b>", "",
        f"⚽ <b>{html.escape(get_team_name(match,'home'))} - {html.escape(get_team_name(match,'away'))}</b>", f"🏆 {league_name(match)}", "",
        "Resultado atual: <b>0-0</b>", f"Momento: <b>{get_match_minute(match)}'</b>", f"Media combinada: <b>{x['combined_average']:.2f}</b>", "",
        "🏠 <b>ULTIMOS 3 JOGOS - CASA</b>"]
    lines += [f"• {g['home']}-{g['away']}" for g in x["home"]["matches"]]
    lines += ["", "✈️ <b>ULTIMOS 3 JOGOS - VISITANTE</b>"]
    lines += [f"• {g['home']}-{g['away']}" for g in x["away"]["matches"]]
    lines += ["", "🟢 <b>TODOS OS CRITERIOS APROVADOS</b>", "• Resultado 0-0", "• Segunda parte entre 45 e 65 minutos", "• Media combinada >= 1", "• Ultimos 3 jogos de cada equipa com golos", "", "⚠️ Sinal estatistico. Sem garantia de golo."]
    return "\n".join(lines)


def build_message_over05(match, x):
    d = x["favorite_data"]
    return "\n".join(["🟢 <b>ALL GREEN OVER 0.5 HT</b>", "", "🔥 <b>OPORTUNIDADE DETETADA</b>", "",
        f"⚽ <b>{html.escape(get_team_name(match,'home'))} - {html.escape(get_team_name(match,'away'))}</b>", f"🏆 {league_name(match)}", "",
        "Resultado atual: <b>0-0</b>", f"Momento: <b>{get_match_minute(match)}'</b>", f"⭐ Favorito: <b>{html.escape(x['favorite'])}</b>",
        f"Contexto: <b>{x['favorite_side']}</b>", f"Media pontos casa: {x['home_points']:.2f}", f"Media pontos fora: {x['away_points']:.2f}",
        f"Media golos marcados: <b>{d['goals_average']:.2f}</b>", f"Over 0.5 HT: <b>{d['over05_count']}/10 ({d['probability']:.0f}%)</b>", "",
        "🟢 <b>TODOS OS CRITERIOS APROVADOS</b>", "• Jogo 0-0", "• Minuto entre 14 e 25", "• Favorito estatistico", "• Media de golos >= 0.70", "• Over 0.5 HT em pelo menos 7/10", "",
        "⚠️ Sinal estatistico. Sem garantia de golo."])


def build_message_goal_limit(match, x):
    s = x["statistics"]
    return "\n".join(["🟢 <b>GOLO LIMITE</b>", "", "🔥 <b>PRESSÃO OFENSIVA DETETADA</b>", "",
        f"⚽ <b>{html.escape(get_team_name(match,'home'))} - {html.escape(get_team_name(match,'away'))}</b>", f"🏆 {league_name(match)}", "",
        f"Resultado: <b>{x['home_score']}-{x['away_score']}</b>", f"Minuto: <b>{get_match_minute(match)}'</b>",
        f"Equipa pressionante: <b>{html.escape(x['pressing_name'])}</b>", "", "📊 <b>INDICADORES</b>",
        f"• Remates: <b>{s['shots']:.0f}</b>", f"• Remates à baliza: <b>{s['shots_on_target']:.0f}</b>",
        f"• Ataques perigosos: <b>{s['dangerous_attacks']:.0f}</b>", f"• Cantos: <b>{s['corners']:.0f}</b>", "",
        "🟢 <b>CRITÉRIOS APROVADOS</b>", "• A partir dos 65 minutos", "• Resultado empatado ou diferença máxima de 1 golo",
        "• Pelo menos 8 remates", "• Pelo menos 3 remates à baliza", "• Pelo menos 25 ataques perigosos", "• Pelo menos 2 cantos", "",
        "⚠️ Sinal estatístico. Não garante a ocorrência de golo."])

# ---------------- execução dos motores ----------------
def run_engine_45(matches, state):
    print("\n===== MOTOR ALL GREEN 45-65 =====")
    eligible = [m for m in matches if isinstance(m, dict) and get_fixture_id(m) and get_score(m) == (0,0)
                and get_match_minute(m) is not None and MIN_MINUTE <= get_match_minute(m) <= MAX_MINUTE and is_second_half(m)]
    sent = rejected = failed = 0
    for m in eligible:
        fid = get_fixture_id(m)
        if fid in state["sent_fixtures"]: continue
        try:
            x = analyse_fixture_45(m, state); save_state(state)
            if not x: rejected += 1; continue
            send_telegram(build_message_45(m, x)); state["sent_fixtures"].append(fid); sent += 1; save_state(state)
        except Exception as e:
            failed += 1; print("ERRO MOTOR 45-65:", e)
            if "429" in str(e) or "limite de pedidos" in str(e).lower(): raise
    state["sent_fixtures"] = state["sent_fixtures"][-500:]; save_state(state)
    print("45-65 | elegiveis:", len(eligible), "rejeitados:", rejected, "falhas:", failed, "enviados:", sent)


def run_over05_engine(matches, state):
    print("\n===== MOTOR ALL GREEN OVER 0.5 HT =====")
    eligible = [m for m in matches if isinstance(m, dict) and get_fixture_id(m) and get_score(m) == (0,0)
                and get_match_minute(m) is not None and HT_MIN_MINUTE <= get_match_minute(m) <= HT_MAX_MINUTE and is_first_half(m)]
    sent = rejected = failed = 0
    for m in eligible:
        fid = get_fixture_id(m)
        if fid in state["over05_sent_fixtures"]: continue
        try:
            x = analyse_over05_fixture(m, state); save_state(state)
            if not x: rejected += 1; continue
            send_telegram(build_message_over05(m, x)); state["over05_sent_fixtures"].append(fid); sent += 1; save_state(state)
        except Exception as e:
            failed += 1; print("ERRO MOTOR OVER HT:", e)
            if "429" in str(e) or "limite de pedidos" in str(e).lower(): raise
    state["over05_sent_fixtures"] = state["over05_sent_fixtures"][-500:]; save_state(state)
    print("OVER HT | elegiveis:", len(eligible), "rejeitados:", rejected, "falhas:", failed, "enviados:", sent)


def run_goal_limit_engine(matches, state):
    print("\n===== MOTOR GOLO LIMITE (65' ATE FINAL) =====")
    eligible = []
    for m in matches:
        if not isinstance(m, dict) or not get_fixture_id(m): continue
        h, a = get_score(m); minute = get_match_minute(m)
        if h is None or a is None or abs(h-a) > 1 or minute is None or minute < GL_MIN_MINUTE or not is_second_half(m): continue
        eligible.append(m)
    sent = rejected = failed = 0
    for m in eligible:
        fid = get_fixture_id(m)
        if fid in state["goal_limit_sent_fixtures"]: continue
        try:
            x = analyse_goal_limit_fixture(m, state); save_state(state)
            if not x: rejected += 1; continue
            send_telegram(build_message_goal_limit(m, x)); state["goal_limit_sent_fixtures"].append(fid); sent += 1; save_state(state)
        except Exception as e:
            failed += 1; print("ERRO MOTOR GOLO LIMITE:", e)
            if "429" in str(e) or "limite de pedidos" in str(e).lower(): raise
    state["goal_limit_sent_fixtures"] = state["goal_limit_sent_fixtures"][-500:]; save_state(state)
    print("GOLO LIMITE | elegiveis:", len(eligible), "rejeitados:", rejected, "falhas:", failed, "enviados:", sent)


def main():
    global api_requests
    print("="*55); print("ALL GREEN - MOTOR TRIPLO"); print("1: ALL GREEN 45-65 | 2: OVER 0.5 HT | 3: GOLO LIMITE"); print("Odds e multiplas desativadas"); print("="*55)
    if not API_KEY: raise Exception("GOAL API KEY em falta.")
    if not BOT_TOKEN: raise Exception("TELEGRAM BOT TOKEN em falta.")
    if not CHAT_ID: raise Exception("TELEGRAM CHAT ID em falta.")
    state = load_state(); matches = get_live_matches(); print("Jogos recebidos:", len(matches))
    for name, func in (("45-65", run_engine_45), ("OVER HT", run_over05_engine), ("GOLO LIMITE", run_goal_limit_engine)):
        try: func(matches, state)
        except Exception as e: print("ERRO NO MOTOR", name, ":", e)
    save_state(state)
    print("\n===== RESUMO GERAL =====")
    print("Pedidos API totais:", api_requests)
    print("Pedidos historico 45-65:", legacy_history_requests)
    print("Pedidos OVER HT:", over05_api_requests)
    print("Pedidos GOLO LIMITE:", goal_limit_api_requests)
    print("Sinais guardados:", len(state["sent_fixtures"]), len(state["over05_sent_fixtures"]), len(state["goal_limit_sent_fixtures"]))


if __name__ == "__main__":
    try: main()
    except Exception as error:
        print("ERRO GERAL ALL GREEN:", error)
        raise
