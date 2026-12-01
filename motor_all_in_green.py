import os
import json
import html
import re
import unicodedata
import requests
from datetime import datetime, timezone, timedelta

# ==========================================================
# BOT DUPLO - CANTO FINAL + AMBAS MARCAM LIVE
# A) CANTO FINAL  -> mais 0.5 cantos ate ao fim (70'-85')
# B) AMBAS MARCAM -> jogo 1-0/0-1, equipa a perder a pressionar (25'-65')
# + Validacao automatica GREEN/RED e placar por motor
# GOAL API + TELEGRAM | SEM ODDS | SEM MULTIPLAS
# ==========================================================

BASE_URL = "https://api.goal-api.com/v1"
API_KEY = (os.getenv("FOOTBALL_API_KEY", "").strip() or os.getenv("GOAL_API_KEY", "").strip())
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
REQUEST_TIMEOUT = 20
STATE_FILE = "bot_canto_ambas_state.json"

# MOTOR A - CANTO FINAL
CF_MIN_MINUTE, CF_MAX_MINUTE = 70, 85
CF_MAX_GOAL_DIFF = 1            # empate ou diferenca de 1 golo
CF_MIN_TOTAL_CORNERS = 6        # jogo com ritmo de cantos
CF_MIN_TEAM_CORNERS = 4         # equipa pressionante
CF_MIN_TEAM_SHOTS = 10
CF_MIN_DA_PER_MINUTE = 0.45     # ataques perigosos por minuto da equipa pressionante
MAX_CF_REQUESTS = 15

# MOTOR B - AMBAS MARCAM LIVE
AM_MIN_MINUTE, AM_MAX_MINUTE = 25, 65
AM_MIN_SHOTS_ON_TARGET = 3      # equipa a perder
AM_MIN_DANGEROUS_ATTACKS = 20   # equipa a perder
AM_RECENT_MATCHES = 10
AM_MIN_GAMES_SCORED = 7         # marcou em pelo menos 7 dos ultimos 10
MAX_AM_REQUESTS = 15

# VALIDACAO DE RESULTADOS
MAX_RESOLVE_REQUESTS = 12
SIGNAL_EXPIRY_HOURS = 6
STATS_CACHE_MINUTES = 3
HISTORY_CACHE_HOURS = 12

LIMITS = {"cf": MAX_CF_REQUESTS, "am": MAX_AM_REQUESTS, "resolve": MAX_RESOLVE_REQUESTS}
counters = {"total": 0, "general": 0, "cf": 0, "am": 0, "resolve": 0}

ENGINE_NAMES = {"CF": "CANTO FINAL", "AM": "AMBAS MARCAM"}

session = requests.Session()
session.headers.update({"Authorization": f"Bearer {API_KEY}", "Accept": "application/json"})


class BudgetExceeded(Exception):
    pass


# ---------------- estado ----------------
def load_state():
    defaults = {
        "cf_sent": [], "am_sent": [], "pending": [],
        "stats_cache": {}, "history_cache": {},
        "record": {"CF": {"green": 0, "red": 0, "void": 0}, "AM": {"green": 0, "red": 0, "void": 0}},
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


def now_utc():
    return datetime.now(timezone.utc)


def is_fresh(timestamp, delta):
    try:
        return now_utc() - datetime.fromisoformat(timestamp) < delta
    except (ValueError, TypeError):
        return False


# ---------------- API ----------------
def goal_get(endpoint, params=None, budget="general"):
    limit = LIMITS.get(budget)
    if limit is not None and counters[budget] >= limit:
        raise BudgetExceeded(f"Limite interno de pedidos '{budget}' atingido.")
    response = session.get(BASE_URL + endpoint, params=params, timeout=REQUEST_TIMEOUT)
    counters["total"] += 1
    counters[budget] = counters.get(budget, 0) + 1
    if response.status_code == 401: raise Exception("GOAL API: chave invalida.")
    if response.status_code == 403: raise Exception("GOAL API: acesso recusado.")
    if response.status_code == 429: raise Exception("GOAL API: limite de pedidos atingido (429).")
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


# ---------------- dados do jogo ----------------
def get_team(match, side):
    team = match.get(side + "Team", {})
    return team if isinstance(team, dict) else {}


def get_team_id(match, side):
    t = get_team(match, side)
    return t.get("id") or t.get("teamId") or get_value(match, side + "TeamId", side + "_team_id")


def get_team_name(match, side):
    return get_team(match, side).get("name") or match.get(side + "TeamName") or "Desconhecida"


def get_fixture_id(match):
    value = match.get("id") or match.get("fixtureId") or match.get("matchId")
    return str(value) if value else None


def get_match_date(match):
    return match.get("kickoffUtc") or match.get("matchDate") or match.get("date") or ""


def get_score(match):
    h = get_value(match, "homeTeamScore", "homeScore", "home_score", "match_hometeam_score")
    a = get_value(match, "awayTeamScore", "awayScore", "away_score", "match_awayteam_score")
    score = match.get("score", {})
    if isinstance(score, dict):
        h = h if h is not None else score.get("home")
        a = a if a is not None else score.get("away")
    try:
        return (int(float(h)), int(float(a))) if h is not None and a is not None else (None, None)
    except (ValueError, TypeError):
        return None, None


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
    except (ValueError, TypeError):
        return None


def get_period(match):
    period = match.get("matchPeriod", "")
    if not period and isinstance(match.get("clock"), dict): period = match["clock"].get("period", "")
    return str(period).upper().replace(" ", "_")


def get_status(match):
    return str(match.get("matchStatus", "")).upper().replace(" ", "_")


def is_second_half(match):
    return get_period(match) in {"SECOND_HALF", "2ND_HALF", "2H", "SECONDHALF"} or get_status(match) in {"2H", "SECOND_HALF", "SECONDHALF"}


def is_half_time(match):
    return get_period(match) in {"HALF_TIME", "HT", "HALFTIME"} or get_status(match) in {"HT", "HALF_TIME", "HALFTIME"}


def is_completed(match, allow_empty=False):
    if allow_empty and not get_status(match): return True  # /results pode vir sem estado
    return get_status(match) in {"FT", "FINISHED", "FULL_TIME", "FINISHED_AET", "FINISHED_PEN", "AET", "PEN"}


def league_name(match):
    league = match.get("league")
    return html.escape(str(match.get("leagueName") or (league.get("name") if isinstance(league, dict) else None) or "Competicao desconhecida"))


# ---------------- estatisticas live ----------------
SHOTS_ALIASES = ["Shots Total", "Total Shots", "Shots", "Total Attempts"]
ON_ALIASES = ["Shots On Goal", "Shots on Goal", "Shots on Target", "On Target"]
OFF_ALIASES = ["Shots Off Goal", "Shots Off Target", "Off Target"]
DA_ALIASES = ["Dangerous Attacks", "Dangerous Attack"]
CORNER_ALIASES = ["Corners", "Corner Kicks", "Corner"]


def normalize_stat_name(value):
    s = unicodedata.normalize("NFKD", str(value or "").strip().lower()).encode("ascii", "ignore").decode("ascii")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def parse_stat_number(value):
    if isinstance(value, dict): value = value.get("value")
    if value is None: return None
    s = str(value).strip().replace("%", "").replace(",", ".")
    if not s or s.upper() in {"-", "--", "N/A"}: return None
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


def extract_period_statistics(data, period="fullTime"):
    if isinstance(data, list): return data
    if not isinstance(data, dict): return []
    match_data = data.get("match")
    if isinstance(match_data, dict) and isinstance(match_data.get(period), list): return match_data[period]
    return data.get(period, []) if isinstance(data.get(period), list) else []


def choose_pair(stats, aliases, use_max=False):
    accepted = {normalize_stat_name(x) for x in aliases}
    pairs = []
    for stat in stats:
        if not isinstance(stat, dict): continue
        if normalize_stat_name(get_value(stat, "type", "name", "statType", "label", "title")) not in accepted: continue
        h = parse_stat_number(get_value(stat, "home", "homeValue", "home_value"))
        a = parse_stat_number(get_value(stat, "away", "awayValue", "away_value"))
        if h is not None and a is not None: pairs.append((h, a))
    if not pairs: return None, None
    if use_max: return max(p[0] for p in pairs), max(p[1] for p in pairs)
    return pairs[-1]


def get_live_stats(fixture_id, state, budget, use_cache=True):
    fid = str(fixture_id)
    cached = state["stats_cache"].get(fid)
    if use_cache and cached and is_fresh(cached.get("timestamp"), timedelta(minutes=STATS_CACHE_MINUTES)):
        return cached["statistics"]
    stats = extract_period_statistics(goal_get(f"/fixtures/{fid}/statistics", budget=budget), "fullTime")
    if not stats: return None
    shots = choose_pair(stats, SHOTS_ALIASES)
    on = choose_pair(stats, ON_ALIASES)
    off = choose_pair(stats, OFF_ALIASES)
    if shots[0] is None and on[0] is not None and off[0] is not None:
        shots = (on[0] + off[0], on[1] + off[1])
    da = choose_pair(stats, DA_ALIASES)
    corners = choose_pair(stats, CORNER_ALIASES, use_max=True)
    result = {side: {"shots": shots[i], "shots_on_target": on[i], "dangerous_attacks": da[i], "corners": corners[i]}
              for i, side in enumerate(("home", "away"))}
    state["stats_cache"][fid] = {"timestamp": now_utc().isoformat(), "statistics": result}
    return result


def total_corners(stats):
    if not stats: return None
    h, a = stats["home"]["corners"], stats["away"]["corners"]
    return None if h is None or a is None else h + a


# ---------------- historico (motor B) ----------------
def get_team_scoring_history(team_id, state):
    key = str(team_id)
    cached = state["history_cache"].get(key)
    if cached and is_fresh(cached.get("timestamp"), timedelta(hours=HISTORY_CACHE_HOURS)):
        return cached["goals_for"]
    data = goal_get(f"/teams/{key}/results", {"limit": 15}, "am")
    games = []
    for m in get_list(data):
        if not isinstance(m, dict) or not is_completed(m, allow_empty=True): continue
        h, a = get_score(m)
        if h is None: continue
        if str(get_team_id(m, "home")) == key: gf = h
        elif str(get_team_id(m, "away")) == key: gf = a
        else: continue
        games.append((get_match_date(m), gf))
    games.sort(key=lambda x: x[0], reverse=True)
    goals_for = [g[1] for g in games[:AM_RECENT_MATCHES]]
    if len(goals_for) < AM_RECENT_MATCHES: return None
    state["history_cache"][key] = {"timestamp": now_utc().isoformat(), "goals_for": goals_for}
    return goals_for


# ---------------- MOTOR A: CANTO FINAL ----------------
def analyse_corner_final(match, state):
    fid = get_fixture_id(match)
    h, a = get_score(match)
    minute = get_match_minute(match)
    stats = get_live_stats(fid, state, "cf")
    total = total_corners(stats)
    if total is None or total < CF_MIN_TOTAL_CORNERS: return None
    goals = {"home": (h, a), "away": (a, h)}
    candidates = []
    for side in ("home", "away"):
        own, opp = goals[side]
        if own > opp: continue  # equipa a ganhar tende a recuar, nao e a pressionante
        s = stats[side]
        if None in (s["shots"], s["dangerous_attacks"], s["corners"]): continue
        da_rate = s["dangerous_attacks"] / max(minute, 1)
        if s["shots"] >= CF_MIN_TEAM_SHOTS and s["corners"] >= CF_MIN_TEAM_CORNERS and da_rate >= CF_MIN_DA_PER_MINUTE:
            candidates.append((da_rate, side))
    if not candidates: return None
    da_rate, side = max(candidates)
    return {"side": side, "name": get_team_name(match, side), "stats": stats[side], "da_rate": da_rate,
            "total_corners": total, "line": total + 0.5, "score": (h, a), "minute": minute}


def build_message_cf(match, x):
    s = x["stats"]
    return "\n".join([
        "🚩 <b>CANTO FINAL</b>", "", "🔥 <b>PRESSÃO NO FECHO DO JOGO</b>", "",
        f"⚽ <b>{html.escape(get_team_name(match, 'home'))} - {html.escape(get_team_name(match, 'away'))}</b>",
        f"🏆 {league_name(match)}", "",
        f"Resultado: <b>{x['score'][0]}-{x['score'][1]}</b>", f"Minuto: <b>{x['minute']}'</b>",
        f"Cantos no jogo: <b>{x['total_corners']:.0f}</b>",
        f"🎯 Entrada: <b>Mais de {x['line']:.1f} cantos</b> (1 canto até ao fim)", "",
        f"📊 <b>{html.escape(x['name'])}</b>",
        f"• Remates: <b>{s['shots']:.0f}</b>", f"• Cantos: <b>{s['corners']:.0f}</b>",
        f"• Ataques perigosos: <b>{s['dangerous_attacks']:.0f}</b> ({x['da_rate']:.2f}/min)", "",
        "⚠️ Sinal estatístico. Sem garantia."])


def run_cf_engine(matches, state):
    print("\n===== MOTOR A: CANTO FINAL =====")
    eligible = []
    for m in matches:
        if not isinstance(m, dict) or not get_fixture_id(m): continue
        h, a = get_score(m); minute = get_match_minute(m)
        if h is None or minute is None or not is_second_half(m): continue
        if CF_MIN_MINUTE <= minute <= CF_MAX_MINUTE and abs(h - a) <= CF_MAX_GOAL_DIFF:
            eligible.append(m)
    sent = rejected = failed = 0
    for m in eligible:
        fid = get_fixture_id(m)
        if fid in state["cf_sent"]: continue
        try:
            x = analyse_corner_final(m, state); save_state(state)
            if not x: rejected += 1; continue
            send_telegram(build_message_cf(m, x))
            state["cf_sent"].append(fid)
            add_pending(state, "CF", m, baseline=x["total_corners"])
            sent += 1; save_state(state)
        except BudgetExceeded as e:
            print(e); break
        except Exception as e:
            failed += 1; print("ERRO CANTO FINAL:", e)
            if "429" in str(e): raise
    state["cf_sent"] = state["cf_sent"][-500:]
    print("CANTO FINAL | elegiveis:", len(eligible), "rejeitados:", rejected, "falhas:", failed, "enviados:", sent)


# ---------------- MOTOR B: AMBAS MARCAM ----------------
def analyse_btts(match, state):
    fid = get_fixture_id(match)
    h, a = get_score(match)
    losing = "away" if h > a else "home"
    stats = get_live_stats(fid, state, "am")
    if not stats: return None
    s = stats[losing]
    if s["shots_on_target"] is None or s["dangerous_attacks"] is None: return None
    if s["shots_on_target"] < AM_MIN_SHOTS_ON_TARGET or s["dangerous_attacks"] < AM_MIN_DANGEROUS_ATTACKS: return None
    team_id = get_team_id(match, losing)
    if not team_id: return None
    history = get_team_scoring_history(team_id, state)
    if not history: return None
    scored_games = sum(1 for g in history if g > 0)
    if scored_games < AM_MIN_GAMES_SCORED: return None
    return {"side": losing, "name": get_team_name(match, losing), "stats": s, "scored_games": scored_games,
            "avg_goals": sum(history) / len(history), "score": (h, a), "minute": get_match_minute(match)}


def build_message_am(match, x):
    s = x["stats"]
    return "\n".join([
        "🟢 <b>AMBAS MARCAM</b>", "", "🔥 <b>EQUIPA A PERDER COM PERIGO</b>", "",
        f"⚽ <b>{html.escape(get_team_name(match, 'home'))} - {html.escape(get_team_name(match, 'away'))}</b>",
        f"🏆 {league_name(match)}", "",
        f"Resultado: <b>{x['score'][0]}-{x['score'][1]}</b>", f"Minuto: <b>{x['minute']}'</b>",
        "🎯 Entrada: <b>Ambas Marcam - Sim</b>", "",
        f"📊 <b>{html.escape(x['name'])}</b> (a perder)",
        f"• Remates à baliza: <b>{s['shots_on_target']:.0f}</b>",
        f"• Ataques perigosos: <b>{s['dangerous_attacks']:.0f}</b>",
        f"• Marcou em <b>{x['scored_games']}/{AM_RECENT_MATCHES}</b> dos últimos jogos",
        f"• Média de golos marcados: <b>{x['avg_goals']:.2f}</b>", "",
        "⚠️ Sinal estatístico. Sem garantia."])


def run_am_engine(matches, state):
    print("\n===== MOTOR B: AMBAS MARCAM =====")
    eligible = []
    for m in matches:
        if not isinstance(m, dict) or not get_fixture_id(m) or is_half_time(m): continue
        if get_score(m) not in {(1, 0), (0, 1)}: continue
        minute = get_match_minute(m)
        if minute is not None and AM_MIN_MINUTE <= minute <= AM_MAX_MINUTE:
            eligible.append(m)
    sent = rejected = failed = 0
    for m in eligible:
        fid = get_fixture_id(m)
        if fid in state["am_sent"]: continue
        try:
            x = analyse_btts(m, state); save_state(state)
            if not x: rejected += 1; continue
            send_telegram(build_message_am(m, x))
            state["am_sent"].append(fid)
            add_pending(state, "AM", m)
            sent += 1; save_state(state)
        except BudgetExceeded as e:
            print(e); break
        except Exception as e:
            failed += 1; print("ERRO AMBAS MARCAM:", e)
            if "429" in str(e): raise
    state["am_sent"] = state["am_sent"][-500:]
    print("AMBAS MARCAM | elegiveis:", len(eligible), "rejeitados:", rejected, "falhas:", failed, "enviados:", sent)


# ---------------- VALIDACAO GREEN / RED ----------------
def add_pending(state, engine, match, baseline=None):
    state["pending"].append({
        "engine": engine, "fid": get_fixture_id(match), "home_id": str(get_team_id(match, "home") or ""),
        "home": get_team_name(match, "home"), "away": get_team_name(match, "away"),
        "sent_at": now_utc().isoformat(), "baseline": baseline})


def find_final_score(sig):
    if not sig["home_id"]: return None
    data = goal_get(f"/teams/{sig['home_id']}/results", {"limit": 5}, "resolve")
    for m in get_list(data):
        if isinstance(m, dict) and get_fixture_id(m) == sig["fid"] and is_completed(m, allow_empty=True):
            h, a = get_score(m)
            return (h, a) if h is not None else None
    return None


def check_signal(sig, live_match, state):
    """Devolve 'green', 'red' ou None (ainda pendente)."""
    if sig["engine"] == "AM":
        if live_match:
            h, a = get_score(live_match)
            return "green" if h and a else None
        final = find_final_score(sig)
        if not final: return None
        return "green" if final[0] > 0 and final[1] > 0 else "red"

    # CF
    if live_match:
        total = total_corners(get_live_stats(sig["fid"], state, "resolve"))
        return "green" if total is not None and total > sig["baseline"] else None
    if not find_final_score(sig): return None  # confirma que acabou mesmo
    total = total_corners(get_live_stats(sig["fid"], state, "resolve", use_cache=False))
    if total is None: return None
    return "green" if total > sig["baseline"] else "red"


def build_result_message(sig, outcome, state):
    r = state["record"][sig["engine"]]
    decided = r["green"] + r["red"]
    rate = f"{r['green'] / decided * 100:.0f}%" if decided else "-"
    icon = {"green": "✅ GREEN", "red": "❌ RED", "void": "⚪ SEM DADOS"}[outcome]
    return "\n".join([
        f"{icon} | <b>{ENGINE_NAMES[sig['engine']]}</b>",
        f"⚽ {html.escape(sig['home'])} - {html.escape(sig['away'])}", "",
        f"📈 Placar do motor: <b>{r['green']}G / {r['red']}R</b> ({rate})"])


def resolve_signals(matches, state):
    print("\n===== VALIDACAO DE SINAIS =====")
    live = {get_fixture_id(m): m for m in matches if isinstance(m, dict) and get_fixture_id(m)}
    still_pending = []
    for i, sig in enumerate(state["pending"]):
        try:
            outcome = check_signal(sig, live.get(sig["fid"]), state)
        except BudgetExceeded as e:
            print(e); still_pending.extend(state["pending"][i:]); break
        except Exception as e:
            print("ERRO VALIDACAO:", e); outcome = None
            if "429" in str(e):
                still_pending.extend(state["pending"][i:]); break
        if outcome is None and not is_fresh(sig["sent_at"], timedelta(hours=SIGNAL_EXPIRY_HOURS)):
            outcome = "void"
        if outcome is None:
            still_pending.append(sig); continue
        state["record"][sig["engine"]][outcome] += 1
        try:
            send_telegram(build_result_message(sig, outcome, state))
        except Exception as e:
            print("ERRO TELEGRAM RESULTADO:", e)
        print("Resolvido:", sig["engine"], sig["home"], "-", sig["away"], "->", outcome)
    state["pending"] = still_pending
    save_state(state)
    print("Pendentes:", len(still_pending))


# ---------------- Telegram ----------------
def send_telegram(message):
    response = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML", "disable_web_page_preview": True},
        timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    if not response.json().get("ok"): raise Exception(response.text)
    print("Telegram: mensagem enviada.")


def prune_caches(state):
    for name, delta in (("stats_cache", timedelta(hours=2)), ("history_cache", timedelta(hours=HISTORY_CACHE_HOURS))):
        state[name] = {k: v for k, v in state[name].items() if is_fresh(v.get("timestamp"), delta)}


# ---------------- main ----------------
def main():
    print("=" * 55); print("BOT DUPLO: CANTO FINAL + AMBAS MARCAM"); print("=" * 55)
    if not API_KEY: raise Exception("GOAL API KEY em falta.")
    if not BOT_TOKEN: raise Exception("TELEGRAM BOT TOKEN em falta.")
    if not CHAT_ID: raise Exception("TELEGRAM CHAT ID em falta.")
    state = load_state()
    prune_caches(state)
    matches = get_list(goal_get("/fixtures/live"))
    print("Jogos recebidos:", len(matches))
    for name, func in (("VALIDACAO", resolve_signals), ("CANTO FINAL", run_cf_engine), ("AMBAS MARCAM", run_am_engine)):
        try: func(matches, state)
        except Exception as e: print("ERRO NO MOTOR", name, ":", e)
    save_state(state)
    print("\n===== RESUMO =====")
    print("Pedidos API:", counters)
    for eng, r in state["record"].items():
        print(f"{ENGINE_NAMES[eng]}: {r['green']}G / {r['red']}R / {r['void']} sem dados")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("ERRO GERAL:", error)
        raise
