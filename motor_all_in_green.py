
import os
import json
import html
import requests

from datetime import datetime, timezone, timedelta

# ==========================================================
# ALL GREEN 45
# MOTOR DE DETECAO DE GOLOS NA SEGUNDA PARTE
# GOAL API + TELEGRAM
# SEM ODDS | SEM RANKING | SEM MULTIPLAS
# ==========================================================

BASE_URL = "https://api.goal-api.com/v1"

API_KEY = (
    os.getenv("FOOTBALL_API_KEY", "").strip()
    or os.getenv("GOAL_API_KEY", "").strip()
)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

REQUEST_TIMEOUT = 20

# ==========================================================
# CRITERIOS
# ==========================================================

MIN_COMBINED_AVERAGE = 1.0

RECENT_MATCHES = 3

# Cache de historicos
CACHE_HOURS = 12

# Limite de pedidos de historico por execucao
MAX_HISTORY_REQUESTS = 20

STATE_FILE = "all_green_45_state.json"

# ==========================================================
# SESSAO API
# ==========================================================

session = requests.Session()

session.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json",
    "Content-Type": "application/json"
})

api_requests = 0


# ==========================================================
# ESTADO
# ==========================================================

def load_state():

    if not os.path.exists(STATE_FILE):
        return {
            "sent_fixtures": [],
            "team_cache": {}
        }

    try:

        with open(STATE_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)

        state.setdefault("sent_fixtures", [])
        state.setdefault("team_cache", {})

        return state

    except (OSError, ValueError):
        return {
            "sent_fixtures": [],
            "team_cache": {}
        }


def save_state(state):

    temporary = STATE_FILE + ".tmp"

    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temporary, STATE_FILE)


# ==========================================================
# PEDIDOS API
# ==========================================================

def goal_get(endpoint, params=None):

    global api_requests

    url = BASE_URL + endpoint

    response = session.get(
        url,
        params=params,
        timeout=REQUEST_TIMEOUT
    )

    api_requests += 1

    if response.status_code == 401:
        raise Exception("GOAL API: chave invalida.")

    if response.status_code == 403:
        raise Exception("GOAL API: acesso recusado.")

    if response.status_code == 429:
        raise Exception("GOAL API: limite de pedidos atingido.")

    response.raise_for_status()

    result = response.json()

    if isinstance(result, dict):

        if result.get("success") is False:
            raise Exception(str(result))

        return result.get("data", result)

    return result


# ==========================================================
# NORMALIZACAO DE RESPOSTAS
# ==========================================================

def get_list(data):

    if isinstance(data, list):
        return data

    if isinstance(data, dict):

        for key in (
            "results",
            "fixtures",
            "matches",
            "live",
            "items"
        ):

            value = data.get(key)

            if isinstance(value, list):
                return value

    return []


def number(value):

    if isinstance(value, dict):
        value = value.get("value", 0)

    try:
        return float(str(value).replace(",", "."))
    except (ValueError, TypeError):
        return 0.0


def get_value(data, *keys):

    if not isinstance(data, dict):
        return None

    for key in keys:

        value = data.get(key)

        if value is not None:
            return value

    return None


# ==========================================================
# EQUIPAS
# ==========================================================

def get_team(match, side):

    return match.get(side + "Team", {})


def get_team_id(match, side):

    team = get_team(match, side)

    if not isinstance(team, dict):
        team = {}

    return (
        team.get("id")
        or team.get("teamId")
        or get_value(
            match,
            side + "TeamId",
            side + "_team_id"
        )
    )


def get_team_name(match, side):

    team = get_team(match, side)

    if not isinstance(team, dict):
        team = {}

    return (
        team.get("name")
        or match.get(side + "TeamName")
        or "Desconhecida"
    )


# ==========================================================
# RESULTADOS
# ==========================================================

def get_score(match):

    home = get_value(
        match,
        "homeTeamScore",
        "homeScore",
        "home_score",
        "match_hometeam_score"
    )

    away = get_value(
        match,
        "awayTeamScore",
        "awayScore",
        "away_score",
        "match_awayteam_score"
    )

    # Formato alternativo
    if home is None or away is None:

        score = match.get("score", {})

        if isinstance(score, dict):

            home = home if home is not None else score.get("home")
            away = away if away is not None else score.get("away")

    if home is None or away is None:
        return None, None

    try:
        return int(float(home)), int(float(away))
    except (ValueError, TypeError):
        return None, None


# ==========================================================
# IDENTIFICACAO DO INTERVALO
# ==========================================================

def is_half_time(match):

    period = str(
        match.get("matchPeriod", "")
    ).upper().replace(" ", "_")

    status = str(
        match.get("matchStatus", "")
    ).upper().replace(" ", "_")

    # O periodo oficial de intervalo e o indicador principal.
    if period in ("HALF_TIME", "HALFTIME"):
        return True

    # Estados alternativos de intervalo.
    if status in ("HT", "HALF_TIME", "HALFTIME"):
        return True

    # Nao aceitar simplesmente o minuto 45:
    # 45' pode ainda ser primeira parte ou compensacao.
    return False


# ==========================================================
# JOGOS AO VIVO
# ==========================================================

def get_live_matches():

    data = goal_get("/fixtures/live")

    return get_list(data)


# ==========================================================
# HISTORICO DAS EQUIPAS
# ==========================================================

def get_match_date(match):

    return (
        match.get("kickoffUtc")
        or match.get("matchDate")
        or match.get("date")
        or ""
    )


def is_completed(match):

    status = str(
        match.get("matchStatus", "")
    ).upper()

    if not status:
        # O endpoint /teams/{id}/results
        # devolve resultados, nao jogos em direto.
        return True

    completed_statuses = {
        "FT",
        "FINISHED",
        "FULL_TIME",
        "FINISHED_AET",
        "FINISHED_PEN",
        "AET",
        "PEN"
    }

    return status in completed_statuses


def get_team_history(team_id, state):

    global api_requests

    team_id = str(team_id)

    now = datetime.now(timezone.utc)

    # ------------------------------------------------------
    # CONSULTAR CACHE
    # ------------------------------------------------------

    cached = state["team_cache"].get(team_id)

    if cached:

        try:

            cached_at = datetime.fromisoformat(
                cached["timestamp"]
            )

            if now - cached_at < timedelta(hours=CACHE_HOURS):

                print("Historico em cache:", team_id)

                return cached["matches"]

        except (ValueError, KeyError, TypeError):
            pass

    # ------------------------------------------------------
    # LIMITAR PEDIDOS
    # ------------------------------------------------------

    if api_requests >= 1 + MAX_HISTORY_REQUESTS:

        print("Limite interno de pedidos de historico.")
        return None

    # ------------------------------------------------------
    # CONSULTAR API
    # ------------------------------------------------------

    print("A consultar historico:", team_id)

    data = goal_get(
        f"/teams/{team_id}/results",
        params={"limit": 10}
    )

    matches = get_list(data)

    if not matches:
        print("Sem resultados para a equipa:", team_id)
        return None

    completed = []

    for match in matches:

        if not isinstance(match, dict):
            continue

        if not is_completed(match):
            continue

        home, away = get_score(match)

        if home is None or away is None:
            continue

        completed.append({
            "date": get_match_date(match),
            "home": home,
            "away": away,
            "total": home + away
        })

    # Mais recentes primeiro
    completed.sort(
        key=lambda item: item["date"],
        reverse=True
    )

    recent = completed[:RECENT_MATCHES]

    if len(recent) < RECENT_MATCHES:

        print("Historico insuficiente:", team_id)
        return None

    # Guardar cache
    state["team_cache"][team_id] = {
        "timestamp": now.isoformat(),
        "matches": recent
    }

    return recent


# ==========================================================
# ANALISE DE CADA EQUIPA
# ==========================================================

def analyse_team(team_id, state):

    history = get_team_history(team_id, state)

    if not history:
        return None

    # TODOS os ultimos 3 jogos precisam de ter golos.
    for match in history:

        if match["total"] < 1:

            print(
                "REJEITADA: equipa teve um 0-0 "
                "nos ultimos 3 jogos."
            )

            return None

    total_goals = sum(
        match["total"] for match in history
    )

    average = total_goals / RECENT_MATCHES

    return {
        "matches": history,
        "goals": total_goals,
        "average": average
    }


# ==========================================================
# ANALISE COMPLETA DO JOGO
# ==========================================================

def analyse_fixture(match, state):

    home_id = get_team_id(match, "home")
    away_id = get_team_id(match, "away")

    if not home_id or not away_id:

        print("IDs das equipas em falta.")
        return None

    home_data = analyse_team(home_id, state)

    if not home_data:
        return None

    away_data = analyse_team(away_id, state)

    if not away_data:
        return None

    # MEDIA COMBINADA DOS 6 JOGOS
    total_goals = (
        home_data["goals"]
        + away_data["goals"]
    )

    combined_average = total_goals / 6

    print(
        "Media combinada:",
        round(combined_average, 2)
    )

    if combined_average < MIN_COMBINED_AVERAGE:

        print("REJEITADO: media inferior a 1.")
        return None

    return {
        "home": home_data,
        "away": away_data,
        "combined_average": combined_average
    }


# ==========================================================
# TELEGRAM
# ==========================================================

def send_telegram(message):

    url = (
        f"https://api.telegram.org/bot{BOT_TOKEN}"
        "/sendMessage"
    )

    response = requests.post(
        url,
        json={
            "chat_id": CHAT_ID,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        },
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        raise Exception(str(result))

    print("Telegram: mensagem enviada.")


# ==========================================================
# MENSAGEM TELEGRAM
# ==========================================================

def build_message(match, analysis):

    home = html.escape(
        get_team_name(match, "home")
    )

    away = html.escape(
        get_team_name(match, "away")
    )

    league = html.escape(
        str(
            match.get("leagueName")
            or (
                match.get("league", {}).get("name")
                if isinstance(match.get("league"), dict)
                else None
            )
            or "Competicao desconhecida"
        )
    )

    home_history = analysis["home"]["matches"]
    away_history = analysis["away"]["matches"]

    average = analysis["combined_average"]

    lines = [
        "🟢 <b>ALL GREEN 45</b>",
        "",
        "🔥 <b>OPORTUNIDADE DETETADA</b>",
        "",
        f"⚽ <b>{home} - {away}</b>",
        f"🏆 {league}",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "📊 <b>ANALISE ESTATISTICA</b>",
        "",
        "Resultado atual: <b>0-0</b>",
        "Momento: <b>Intervalo (45')</b>",
        f"Media combinada: <b>{average:.2f}</b>",
        "",
        "🏠 <b>ULTIMOS 3 JOGOS - CASA</b>"
    ]

    for game in home_history:

        lines.append(
            f"• {game['home']}-{game['away']}"
        )

    lines.extend([
        "",
        "✈️ <b>ULTIMOS 3 JOGOS - VISITANTE</b>"
    ])

    for game in away_history:

        lines.append(
            f"• {game['home']}-{game['away']}"
        )

    lines.extend([
        "",
        "━━━━━━━━━━━━━━━━━━",
        "🟢 <b>TODOS OS CRITERIOS APROVADOS</b>",
        "",
        "• Jogo 0-0 ao intervalo",
        "• Media combinada igual ou superior a 1",
        "• Ultimos 3 jogos de cada equipa com golos",
        "",
        "⚠️ Sinal estatistico. Sem garantia de golo.",
        "",
        "🟢 <b>ALL GREEN 45</b>"
    ])

    return "\n".join(lines)


# ==========================================================
# MOTOR PRINCIPAL
# ==========================================================

def main():

    print("=" * 50)
    print("             ALL GREEN 45")
    print("=" * 50)

    print("Mercado: Futebol ao vivo")
    print("Resultado obrigatorio: 0-0")
    print("Momento: Intervalo")
    print("Media combinada minima:", MIN_COMBINED_AVERAGE)
    print("Historico por equipa:", RECENT_MATCHES)
    print("Competicoes: TODAS")
    print("Odds: DESATIVADAS")
    print("Ranking: DESATIVADO")
    print("=" * 50)

    if not API_KEY:
        raise Exception("GOAL API KEY em falta.")

    if not BOT_TOKEN:
        raise Exception("TELEGRAM BOT TOKEN em falta.")

    if not CHAT_ID:
        raise Exception("TELEGRAM CHAT ID em falta.")

    state = load_state()

    # ------------------------------------------------------
    # JOGOS AO VIVO
    # ------------------------------------------------------

    print("\nA consultar jogos ao vivo...")

    matches = get_live_matches()

    print("Jogos recebidos:", len(matches))

    # ------------------------------------------------------
    # FILTRO 0-0 AO INTERVALO
    # ------------------------------------------------------

    eligible = []

    for match in matches:

        if not isinstance(match, dict):
            continue

        fixture_id = str(match.get("id") or "")

        if not fixture_id:
            continue

        home_score, away_score = get_score(match)

        if home_score != 0 or away_score != 0:
            continue

        if not is_half_time(match):
            continue

        eligible.append(match)

    print(
        "Jogos 0-0 ao intervalo:",
        len(eligible)
    )

    # ------------------------------------------------------
    # ANALISE DOS JOGOS
    # ------------------------------------------------------

    sent = 0
    rejected = 0
    failed = 0

    for index, match in enumerate(eligible, start=1):

        fixture_id = str(match["id"])

        home = get_team_name(match, "home")
        away = get_team_name(match, "away")

        print("\n" + "-" * 45)

        print(
            f"Jogo {index}/{len(eligible)}:",
            home,
            "-",
            away
        )

        # Evitar notificacoes repetidas
        if fixture_id in state["sent_fixtures"]:

            print("Sinal ja enviado anteriormente.")
            continue

        try:

            analysis = analyse_fixture(
                match,
                state
            )

            # Guardar cache mesmo que o jogo
            # nao tenha sido aprovado.
            save_state(state)

            if not analysis:

                rejected += 1
                continue

            message = build_message(
                match,
                analysis
            )

            send_telegram(message)

            state["sent_fixtures"].append(fixture_id)

            sent += 1

            save_state(state)

            print("JOGO APROVADO E ENVIADO!")

        except Exception as error:

            failed += 1

            print(
                "ERRO NO JOGO:",
                fixture_id,
                str(error)
            )

            # Se o limite da API for atingido,
            # nao continuar a fazer pedidos.
            if "429" in str(error) or "limite de pedidos" in str(error).lower():
                raise

    # ------------------------------------------------------
    # GUARDAR ESTADO
    # ------------------------------------------------------

    state["sent_fixtures"] = (
        state["sent_fixtures"][-500:]
    )

    save_state(state)

    # ------------------------------------------------------
    # RESUMO
    # ------------------------------------------------------

    print("\n" + "=" * 50)
    print("RESUMO ALL GREEN 45")
    print("=" * 50)

    print("Jogos recebidos:", len(matches))
    print("Jogos 0-0 ao intervalo:", len(eligible))
    print("Jogos rejeitados:", rejected)
    print("Falhas:", failed)
    print("Sinais enviados:", sent)
    print("Pedidos API:", api_requests)

    print("=" * 50)


# ==========================================================
# EXECUCAO
# ==========================================================

if __name__ == "__main__":

    try:
        main()

    except Exception as error:

        print("\nERRO GERAL ALL GREEN 45:")
        print(str(error))

        raise
