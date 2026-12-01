import os
import json
import html
import re
import time
import unicodedata
import requests
from datetime import datetime, timezone, timedelta

# ==========================================================
# BOT PRESSAO - CANTOS + OVER GOLOS (LIVE)
# 1) CANTOS      -> mais 1 canto ate ao fim (62'-78'), equipa a pressionar
# 2) OVER GOLOS  -> mais 1 golo ate ao fim (30'-70'), jogo aberto + historico de golos
# Modo continuo (verifica a cada minuto) + validacao GREEN/RED com tempo ate ao GREEN
# GOAL API + TELEGRAM | SEM ODDS | SEM MULTIPLAS
# ==========================================================

BASE_URL = "https://api.goal-api.com/v1"
API_KEY = (os.getenv("FOOTBALL_API_KEY", "").strip() or os.getenv("GOAL_API_KEY", "").strip())
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
REQUEST_TIMEOUT = 20
STATE_FILE = "bot_pressao_state.json"


def env_num(name, default):
    try:
        return type(default)(os.getenv(name, "") or default)
    except ValueError:
        return default


# ---------------- MODO CONTINUO ----------------
# LOOP_MINUTES=0 -> corre uma vez e sai | LOOP_MINUTES=50 -> fica 50 min a verificar
LOOP_MINUTES = env_num("LOOP_MINUTES", 0)
LOOP_INTERVAL_SECONDS = env_num("LOOP_INTERVAL_SECONDS", 60)

# ---------------- MOTOR 1: CANTOS ----------------
CN_MIN_MINUTE = env_num("CN_MIN_MINUTE", 80)   # mais perto do fim: as casas ja tem a linha aberta
CN_MAX_MINUTE = env_num("CN_MAX_MINUTE", 88)
CN_MAX_GOAL_DIFF = 1              # empate ou diferenca de 1 golo
CN_MIN_TOTAL_CORNERS = 6          # jogo com ritmo de cantos
CN_MIN_TEAM_CORNERS = 4           # equipa pressionante
CN_MIN_TEAM_SHOTS = 10
CN_MIN_DA_PER_MINUTE = 0.45       # ataques perigosos por minuto da equipa pressionante
CN_LINE_OFFSET = env_num("CN_LINE_OFFSET", 0.5)   # 0.5 = mais 1 canto | 1.5 = mais 2

# ---------------- MOTOR 2: OVER GOLOS ----------------
OG_MIN_MINUTE, OG_MAX_MINUTE = 30, 70
OG_MAX_GOAL_DIFF = 1
OG_MAX_TOTAL_GOALS = 2            # jogo ainda com "espaco" para over
OG_MIN_COMBINED_ON_TARGET = 5     # remates a baliza das duas equipas
OG_MIN_TEAM_ON_TARGET = 3         # pelo menos uma equipa a criar muito
OG_MIN_COMBINED_DA_PER_MINUTE = 1.0
OG_RECENT_MATCHES = 10
OG_MIN_HISTORY_AVG_GOALS = 2.6    # media de golos por jogo (as duas equipas, ultimos 10)
OG_LINE_OFFSET = env_num("OG_LINE_OFFSET", 0.5)

# ---------------- ORCAMENTO DE PEDIDOS (por ciclo) ----------------
LIMITS = {"cn": 12, "og": 16, "resolve": 10}
counters = {"total": 0, "general": 0, "cn": 0, "og": 0, "resolve": 0}

SIGNAL_EXPIRY_HOURS = 6
FAST_GREEN_MINUTES = 3
HISTORY_CACHE_HOURS = 12

ENGINES = {"CN": "CANTOS", "OG": "OVER GOLOS"}

session = requests.Session()
session.headers.update({"Authorization": f"Bearer {API_KEY}", "Accept": "application/json"})


class BudgetExceeded(Exception):
    pass


# ==========================================================
# ESTADO
# ==========================================================
def empty_record():
    return {"green": 0, "red": 0, "void": 0, "fast_green": 0}


def load_state():
    defaults = {"sent": {"CN": [], "OG": []}, "pending": [], "history_cache": {},
                "record": {k: empty_record() for k in ENGINES}}
    if not os.path.exists(STATE_FILE):
        return defaults
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return defaults
    for k, v in defaults.items():
        state.setdefault(k, v)
    for k in ENGINES:
        state["sent"].setdefault(k, [])
        state["record"].setdefault(k, empty_record())
        for rk, rv in empty_record().items():
            state["record"][k].setdefault(rk, rv)
    return state


def save_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)


def now_utc():
    return datetime.now(timezone.utc)


def minutes_since(timestamp):
    try:
        return (now_utc() - datetime.fromisoformat(timestamp)).total_seconds() / 60
    except (ValueError, TypeError):
        return None


# ==========================================================
# API
# ==========================================================
def goal_get(endpoint, params=None, budget="general"):
    limit = LIMITS.get(budget)
    if limit is not None and counters[budget] >= limit:
        raise BudgetExceeded(f"Limite de pedidos '{budget}' neste ciclo.")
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


# ==========================================================
# DADOS DO JOGO
# ==========================================================
def get_team(match, side):
    team = match.get(side + "Team", {})
    return team if isinstance(team, dict) else {}


def get_team_id(match, side):
    t = get_team(match, side)
    return t.get("id") or t.get("teamId") or get_value(match, side + "TeamId", side + "_team_id")


def team_name(match, side):
    return get_team(match, side).get("name") or match.get(side + "TeamName") or "Desconhecida"


def fixture_id(match):
    value = match.get("id") or match.get("fixtureId") or match.get("matchId")
    return str(value) if value else None


def match_date(match):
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


def get_minute(match):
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


def is_half_time(match):
    return get_period(match) in {"HALF_TIME", "HT", "HALFTIME"} or get_status(match) in {"HT", "HALF_TIME", "HALFTIME"}


def is_second_half(match):
    return get_period(match) in {"SECOND_HALF", "2ND_HALF", "2H", "SECONDHALF"} or get_status(match) in {"2H", "SECOND_HALF", "SECONDHALF"}


def is_completed(match, allow_empty=False):
    status = get_status(match)
    if allow_empty and not status: return True  # /results pode vir sem estado
    return status in {"FT", "FINISHED", "FULL_TIME", "FINISHED_AET", "FINISHED_PEN", "AET", "PEN"}


def league_name(match):
    league = match.get("league")
    return html.escape(str(match.get("leagueName") or (league.get("name") if isinstance(league, dict) else None) or "Competicao desconhecida"))


# ==========================================================
# ESTATISTICAS LIVE
# ==========================================================
SHOTS_ALIASES = ["Shots Total", "Total Shots", "Shots", "Total Attempts"]
ON_ALIASES = ["Shots On Goal", "Shots on Goal", "Shots on Target", "On Target"]
OFF_ALIASES = ["Shots Off Goal", "Shots Off Target", "Off Target"]
DA_ALIASES = ["Dangerous Attacks", "Dangerous Attack"]
CORNER_ALIASES = ["Corners", "Corner Kicks", "Corner"]


def norm(value):
    s = unicodedata.normalize("NFKD", str(value or "").strip().lower()).encode("ascii", "ignore").decode("ascii")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def stat_number(value):
    if isinstance(value, dict): value = value.get("value")
    if value is None: return None
    s = str(value).strip().replace("%", "").replace(",", ".")
    if not s or s.upper() in {"-", "--", "N/A"}: return None
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


def full_time_stats(data):
    if isinstance(data, list): return data
    if not isinstance(data, dict): return []
    inner = data.get("match")
    if isinstance(inner, dict) and isinstance(inner.get("fullTime"), list): return inner["fullTime"]
    return data.get("fullTime", []) if isinstance(data.get("fullTime"), list) else []


def pick(stats, aliases, use_max=False):
    accepted = {norm(x) for x in aliases}
    pairs = []
    for stat in stats:
        if not isinstance(stat, dict): continue
        if norm(get_value(stat, "type", "name", "statType", "label", "title")) not in accepted: continue
        h = stat_number(get_value(stat, "home", "homeValue", "home_value"))
        a = stat_number(get_value(stat, "away", "awayValue", "away_value"))
        if h is not None and a is not None: pairs.append((h, a))
    if not pairs: return None, None
    if use_max: return max(p[0] for p in pairs), max(p[1] for p in pairs)
    return pairs[-1]


def live_stats(fid, budget):
    """Sempre dados frescos: o atraso e o que estraga as entradas live."""
    stats = full_time_stats(goal_get(f"/fixtures/{fid}/statistics", budget=budget))
    if not stats: return None
    shots, on, off = pick(stats, SHOTS_ALIASES), pick(stats, ON_ALIASES), pick(stats, OFF_ALIASES)
    if shots[0] is None and on[0] is not None and off[0] is not None:
        shots = (on[0] + off[0], on[1] + off[1])
    da = pick(stats, DA_ALIASES)
    corners = pick(stats, CORNER_ALIASES, use_max=True)
    return {side: {"shots": shots[i], "on_target": on[i], "dangerous": da[i], "corners": corners[i]}
            for i, side in enumerate(("home", "away"))}


def total_corners(stats):
    if not stats: return None
    h, a = stats["home"]["corners"], stats["away"]["corners"]
    return None if h is None or a is None else h + a


# ==========================================================
# HISTORICO DE GOLOS (motor 2)
# ==========================================================
def team_goal_history(team_id, state):
    """Total de golos nos ultimos 10 jogos da equipa (cache 12h)."""
    key = str(team_id)
    cached = state["history_cache"].get(key)
    age = minutes_since(cached.get("timestamp")) if cached else None
    if age is not None and age < HISTORY_CACHE_HOURS * 60:
        return cached["totals"]
    games = []
    for m in get_list(goal_get(f"/teams/{key}/results", {"limit": 15}, "og")):
        if not isinstance(m, dict) or not is_completed(m, allow_empty=True): continue
        h, a = get_score(m)
        if h is not None: games.append((match_date(m), h + a))
    games.sort(key=lambda g: g[0], reverse=True)
    totals = [g[1] for g in games[:OG_RECENT_MATCHES]]
    if len(totals) < OG_RECENT_MATCHES: return None
    state["history_cache"][key] = {"timestamp": now_utc().isoformat(), "totals": totals}
    return totals


# ==========================================================
# MOTOR 1: CANTOS
# ==========================================================
def cn_prefilter(m):
    h, a = get_score(m); minute = get_minute(m)
    return (h is not None and minute is not None and is_second_half(m)
            and CN_MIN_MINUTE <= minute <= CN_MAX_MINUTE and abs(h - a) <= CN_MAX_GOAL_DIFF)


def cn_analyse(m, state):
    h, a = get_score(m); minute = get_minute(m)
    stats = live_stats(fixture_id(m), "cn")
    total = total_corners(stats)
    if total is None or total < CN_MIN_TOTAL_CORNERS: return None
    best = None
    for side, own, opp in (("home", h, a), ("away", a, h)):
        if own > opp: continue  # quem ganha recua; queremos quem precisa de atacar
        s = stats[side]
        if None in (s["shots"], s["dangerous"], s["corners"]): continue
        rate = s["dangerous"] / max(minute, 1)
        if s["shots"] >= CN_MIN_TEAM_SHOTS and s["corners"] >= CN_MIN_TEAM_CORNERS and rate >= CN_MIN_DA_PER_MINUTE:
            if not best or rate > best[0]: best = (rate, side)
    if not best: return None
    rate, side = best
    s = stats[side]
    return {"baseline": total, "line": total + CN_LINE_OFFSET, "minute": minute, "score": (h, a),
            "lines": [f"📊 <b>{html.escape(team_name(m, side))}</b> a pressionar",
                      f"• Remates: <b>{s['shots']:.0f}</b>", f"• Cantos: <b>{s['corners']:.0f}</b>",
                      f"• Ataques perigosos: <b>{s['dangerous']:.0f}</b> ({rate:.2f}/min)"],
            "what": "cantos", "current_label": f"Cantos no jogo: <b>{total:.0f}</b>"}


# ==========================================================
# MOTOR 2: OVER GOLOS
# ==========================================================
def og_prefilter(m):
    h, a = get_score(m); minute = get_minute(m)
    return (h is not None and minute is not None and not is_half_time(m)
            and OG_MIN_MINUTE <= minute <= OG_MAX_MINUTE
            and abs(h - a) <= OG_MAX_GOAL_DIFF and h + a <= OG_MAX_TOTAL_GOALS)


def og_analyse(m, state):
    h, a = get_score(m); minute = get_minute(m)
    stats = live_stats(fixture_id(m), "og")
    if not stats: return None
    hs, as_ = stats["home"], stats["away"]
    if None in (hs["on_target"], as_["on_target"], hs["dangerous"], as_["dangerous"]): return None
    on_total = hs["on_target"] + as_["on_target"]
    da_rate = (hs["dangerous"] + as_["dangerous"]) / max(minute, 1)
    if on_total < OG_MIN_COMBINED_ON_TARGET: return None
    if max(hs["on_target"], as_["on_target"]) < OG_MIN_TEAM_ON_TARGET: return None
    if da_rate < OG_MIN_COMBINED_DA_PER_MINUTE: return None
    hid, aid = get_team_id(m, "home"), get_team_id(m, "away")
    if not hid or not aid: return None
    hh = team_goal_history(hid, state)
    ah = team_goal_history(aid, state) if hh else None
    if not hh or not ah: return None
    avg = (sum(hh) + sum(ah)) / (len(hh) + len(ah))
    if avg < OG_MIN_HISTORY_AVG_GOALS: return None
    goals = h + a
    return {"baseline": goals, "line": goals + OG_LINE_OFFSET, "minute": minute, "score": (h, a),
            "lines": ["📊 <b>JOGO ABERTO</b>",
                      f"• Remates à baliza: <b>{hs['on_target']:.0f}</b> x <b>{as_['on_target']:.0f}</b>",
                      f"• Ataques perigosos: <b>{da_rate:.2f}/min</b> (as duas equipas)",
                      f"• Média de golos (últimos {OG_RECENT_MATCHES}): <b>{avg:.2f}</b> por jogo"],
            "what": "golos", "current_label": f"Golos no jogo: <b>{goals}</b>"}


# ==========================================================
# SINAIS
# ==========================================================
def build_signal(engine, m, x):
    icon = "🚩" if engine == "CN" else "⚽"
    return "\n".join([
        f"{icon} <b>{ENGINES[engine]}</b>", "",
        f"<b>{html.escape(team_name(m, 'home'))} - {html.escape(team_name(m, 'away'))}</b>",
        f"🏆 {league_name(m)}", "",
        f"Resultado: <b>{x['score'][0]}-{x['score'][1]}</b> | Minuto: <b>{x['minute']}'</b>",
        x["current_label"],
        f"🎯 Entrada: <b>Mais de {x['line']:.1f} {x['what']}</b>",
        f"⏱️ Sinal às <b>{datetime.now().strftime('%H:%M:%S')}</b>",
        f"⛔ Se já não estiverem {x['baseline']:.0f} {x['what']} no jogo, a entrada passou.", "",
        *x["lines"], "",
        "⚠️ Sinal estatístico. Sem garantia."])


ENGINE_FUNCS = {"CN": (cn_prefilter, cn_analyse), "OG": (og_prefilter, og_analyse)}


def run_engine(engine, matches, state):
    prefilter, analyse = ENGINE_FUNCS[engine]
    sent_list = state["sent"][engine]
    eligible = [m for m in matches if isinstance(m, dict) and fixture_id(m)
                and fixture_id(m) not in sent_list and prefilter(m)]
    sent = rejected = failed = 0
    for m in eligible:
        fid = fixture_id(m)
        try:
            x = analyse(m, state)
            if not x: rejected += 1; continue
            send_telegram(build_signal(engine, m, x))
            sent_list.append(fid)
            state["pending"].append({"engine": engine, "fid": fid,
                "home_id": str(get_team_id(m, "home") or ""),
                "home": team_name(m, "home"), "away": team_name(m, "away"),
                "sent_at": now_utc().isoformat(), "baseline": x["baseline"]})
            sent += 1
            save_state(state)
        except BudgetExceeded as e:
            print(e); break
        except Exception as e:
            failed += 1; print(f"ERRO {ENGINES[engine]}:", e)
            if "429" in str(e): raise
    state["sent"][engine] = sent_list[-500:]
    print(f"{ENGINES[engine]} | novos elegiveis: {len(eligible)} | rejeitados: {rejected} | falhas: {failed} | enviados: {sent}")


# ==========================================================
# VALIDACAO GREEN / RED
# ==========================================================
def final_score(sig):
    if not sig["home_id"]: return None
    for m in get_list(goal_get(f"/teams/{sig['home_id']}/results", {"limit": 5}, "resolve")):
        if isinstance(m, dict) and fixture_id(m) == sig["fid"] and is_completed(m, allow_empty=True):
            h, a = get_score(m)
            return (h, a) if h is not None else None
    return None


def check_signal(sig, live):
    """'green', 'red' ou None (ainda pendente)."""
    if sig["engine"] == "OG":
        if live:
            h, a = get_score(live)
            return "green" if h is not None and h + a > sig["baseline"] else None
        fs = final_score(sig)
        if not fs: return None
        return "green" if sum(fs) > sig["baseline"] else "red"
    # CN
    if live:
        total = total_corners(live_stats(sig["fid"], "resolve"))
        return "green" if total is not None and total > sig["baseline"] else None
    if not final_score(sig): return None
    total = total_corners(live_stats(sig["fid"], "resolve"))
    if total is None: return None
    return "green" if total > sig["baseline"] else "red"


def build_result(sig, outcome, state, delay):
    r = state["record"][sig["engine"]]
    decided = r["green"] + r["red"]
    rate = f"{r['green'] / decided * 100:.0f}%" if decided else "-"
    icon = {"green": "✅ GREEN", "red": "❌ RED", "void": "⚪ SEM DADOS"}[outcome]
    lines = [f"{icon} | <b>{ENGINES[sig['engine']]}</b>",
             f"{html.escape(sig['home'])} - {html.escape(sig['away'])}"]
    if outcome == "green" and delay is not None:
        lines.append(f"⏱️ ~{delay:.0f} min após o sinal" + (" (rápido demais para entrar)" if delay < FAST_GREEN_MINUTES else ""))
    lines += ["", f"📈 {ENGINES[sig['engine']]}: <b>{r['green']}G / {r['red']}R</b> ({rate})"]
    if r["fast_green"]:
        lines.append(f"⚡ GREENs em menos de {FAST_GREEN_MINUTES} min: {r['fast_green']}")
    return "\n".join(lines)


def resolve_signals(matches, state):
    live = {fixture_id(m): m for m in matches if isinstance(m, dict) and fixture_id(m)}
    still = []
    pending = state["pending"]
    for i, sig in enumerate(pending):
        try:
            outcome = check_signal(sig, live.get(sig["fid"]))
        except BudgetExceeded:
            still.extend(pending[i:]); break
        except Exception as e:
            print("ERRO VALIDACAO:", e)
            if "429" in str(e):
                still.extend(pending[i:]); break
            outcome = None
        delay = minutes_since(sig["sent_at"])
        if outcome is None and delay is not None and delay > SIGNAL_EXPIRY_HOURS * 60:
            outcome = "void"
        if outcome is None:
            still.append(sig); continue
        r = state["record"][sig["engine"]]
        r[outcome] += 1
        if outcome == "green" and delay is not None and delay < FAST_GREEN_MINUTES:
            r["fast_green"] += 1
        try:
            send_telegram(build_result(sig, outcome, state, delay))
        except Exception as e:
            print("ERRO TELEGRAM RESULTADO:", e)
    state["pending"] = still
    print("Sinais pendentes:", len(still))


# ==========================================================
# TELEGRAM
# ==========================================================
def send_telegram(message):
    response = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json={"chat_id": CHAT_ID, "text": message, "parse_mode": "HTML", "disable_web_page_preview": True},
        timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    if not response.json().get("ok"): raise Exception(response.text)


# ==========================================================
# EXECUCAO
# ==========================================================
def run_cycle():
    for k in counters: counters[k] = 0
    state = load_state()
    matches = get_list(goal_get("/fixtures/live"))
    print(f"[{datetime.now().strftime('%H:%M:%S')}] Jogos ao vivo: {len(matches)}")
    for name, func in (("VALIDACAO", lambda: resolve_signals(matches, state)),
                       ("CANTOS", lambda: run_engine("CN", matches, state)),
                       ("OVER GOLOS", lambda: run_engine("OG", matches, state))):
        try:
            func()
        except Exception as e:
            print("ERRO NO MOTOR", name, ":", e)
            if "429" in str(e): save_state(state); raise
    save_state(state)
    print("Pedidos API neste ciclo:", counters)


def main():
    print("=" * 55); print("BOT PRESSAO: CANTOS + OVER GOLOS"); print("=" * 55)
    if not API_KEY: raise Exception("GOAL API KEY em falta.")
    if not BOT_TOKEN: raise Exception("TELEGRAM BOT TOKEN em falta.")
    if not CHAT_ID: raise Exception("TELEGRAM CHAT ID em falta.")
    if LOOP_MINUTES <= 0:
        run_cycle(); return
    end = time.time() + LOOP_MINUTES * 60
    print(f"Modo continuo: {LOOP_MINUTES} min, a cada {LOOP_INTERVAL_SECONDS}s")
    while time.time() < end:
        start = time.time()
        try:
            run_cycle()
        except Exception as e:
            print("ERRO NO CICLO:", e)
            if "429" in str(e): time.sleep(120)
        time.sleep(max(0, LOOP_INTERVAL_SECONDS - (time.time() - start)))


if __name__ == "__main__":
    main()
