
import os
import re
import json
import html
import time
import unicodedata
import requests

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# ============================================================
# ALL GREEN PRE-LIVE
#
# OBJETIVO:
# Analisar todos os jogos ainda nao iniciados do dia.
# Escolher o mercado com maior probabilidade disponivel.
#
# MERCADOS:
# - Vitoria casa / empate / vitoria fora
# - Dupla possibilidade 1X / X2 / 12
# - Mais/Menos 0.5, 1.5, 2.5 e 3.5 golos
# - Ambas marcam SIM / NAO
# - Handicap asiatico, quando disponivel
#
# CANTOS:
# Sem previsao oficial disponivel na GOAL API.
# Nao inventar probabilidades.
#
# GOAL API + TELEGRAM + GITHUB ACTIONS
# SEM APOSTAS AUTOMATICAS
# ============================================================

BASE_URL = "https://api.goal-api.com/v1"

API_KEY = (
    os.getenv("FOOTBALL_API_KEY", "").strip()
    or os.getenv("GOAL_API_KEY", "").strip()
)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

# Os dois IDs podem apontar para o mesmo chat.
# Apenas um destino sera utilizado.
CHAT_ID = (
    os.getenv("TELEGRAM_CHAT_ID_NANDO", "").strip()
    or os.getenv("TELEGRAM_CHAT_ID_CHAT", "").strip()
    or os.getenv("TELEGRAM_CHAT_ID", "").strip()
)

STATE_FILE = "all_green_pre_live_state.json"

TIMEZONE = ZoneInfo("Europe/Lisbon")

REQUEST_TIMEOUT = 20

# Protecao contra excesso de pedidos.
MAX_API_REQUESTS = 55

# Limite de jogos a analisar.
MAX_FIXTURES = 1000

# Probabilidade minima para enviar sinal.
MIN_PROBABILITY = 65.0

# Apenas uma entrada por jogo.
ONE_SIGNAL_PER_MATCH = True

# ============================================================
# ESTADO GLOBAL
# ============================================================

API_COUNTER = 0
API_CACHE = {}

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


def now_local():
    return datetime.now(TIMEZONE)


def today_local():
    return now_local().date().isoformat()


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
        value = value.get(
            "probability",
            value.get("value", value.get("percentage"))
        )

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


def probability(value):
    value = number(value)

    if value is None:
        return None

    if 0 <= value <= 1:
        value *= 100

    if not 0 <= value <= 100:
        return None

    return round(value, 2)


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
        if isinstance(data.get("data"), list):
            return data["data"]

        for key in (
            "results", "fixtures", "matches",
            "predictions", "items", "events"
        ):
            if isinstance(data.get(key), list):
                return data[key]

    return []


def escape(value):
    return html.escape(str(value or ""))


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
        raise BudgetExceeded(
            "Limite interno de pedidos API atingido."
        )

    response = session.get(
        BASE_URL + endpoint,
        params=params,
        timeout=REQUEST_TIMEOUT
    )

    API_COUNTER += 1

    if response.status_code == 401:
        raise Exception("GOAL API: chave invalida.")

    if response.status_code == 403:
        raise Exception(
            "GOAL API: acesso recusado ou plano insuficiente."
        )

    if response.status_code == 429:
        raise BudgetExceeded(
            "GOAL API: limite 429 atingido."
        )

    response.raise_for_status()

    result = response.json()

    if isinstance(result, dict):
        if result.get("success") is False:
            raise Exception(str(result))

    API_CACHE[cache_key] = result

    return result


def api_data(result):
    if isinstance(result, dict):
        return result.get("data", result)

    return result


# ============================================================
# TELEGRAM
# ============================================================

def send_telegram(message):
    if not BOT_TOKEN:
        raise Exception("TELEGRAM_BOT_TOKEN em falta.")

    if not CHAT_ID:
        raise Exception("ID do chat Telegram em falta.")

    url = (
        f"https://api.telegram.org/bot"
        f"{BOT_TOKEN}/sendMessage"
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

    return True


# ============================================================
# MEMORIA
# ============================================================

def default_state():
    return {
        "sent": {},
        "history": []
    }


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        state = default_state()

    if not isinstance(state, dict):
        state = default_state()

    state.setdefault("sent", {})
    state.setdefault("history", [])

    if not isinstance(state["sent"], dict):
        state["sent"] = {}

    if not isinstance(state["history"], list):
        state["history"] = []

    return state


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(
            state,
            f,
            ensure_ascii=False,
            indent=2
        )

    print("Memoria guardada.")


# ============================================================
# DADOS DOS JOGOS
# ============================================================

def fixture_id(match):
    value = get_value(
        match, "id", "fixtureId", "matchId", "match_id"
    )

    return str(value) if value is not None else None


def team_object(match, side):
    team = get_value(
        match,
        side + "Team",
        side + "_team"
    )

    return team if isinstance(team, dict) else {}


def team_name(match, side):
    team = team_object(match, side)

    return (
        team.get("name")
        or get_value(
            match,
            side + "TeamName",
            side + "_team_name"
        )
        or "Desconhecida"
    )


def team_id(match, side):
    team = team_object(match, side)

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

    if isinstance(league, dict):
        return (
            match.get("leagueName")
            or league.get("name")
            or "Competicao"
        )

    return match.get("leagueName") or "Competicao"


def kickoff_datetime(match):
    value = get_value(
        match,
        "kickoffUtc",
        "kickoff_utc",
        "dateTime",
        "datetime"
    )

    if value:
        try:
            dt = datetime.fromisoformat(
                str(value).replace("Z", "+00:00")
            )

            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)

            return dt.astimezone(timezone.utc)

        except Exception:
            pass

    # Fallback para os campos documentados pela API.
    match_date = match.get("matchDate")
    match_time = match.get("matchTime")

    if match_date and match_time:
        try:
            dt = datetime.fromisoformat(
                f"{match_date}T{match_time}:00"
            )

            return dt.replace(tzinfo=timezone.utc)

        except Exception:
            pass

    return None


def match_status(match):
    return norm(
        get_value(
            match,
            "matchStatus",
            "status",
            "match_status"
        ) or ""
    ).replace(" ", "_")


def is_not_started(match):
    status = match_status(match)

    excluded = (
        "1H", "2H", "LIVE", "IN_PLAY",
        "FIRST_HALF", "SECOND_HALF",
        "HALF_TIME", "HT", "FT",
        "FINISHED", "FULL_TIME",
        "AET", "PEN", "CANCELLED",
        "POSTPONED", "ABANDONED"
    )

    if status in excluded:
        return False

    clock = match.get("clock", {})

    if isinstance(clock, dict):
        period = norm(
            clock.get("period", "")
        ).replace(" ", "_")

        if period not in ("", "NOT_STARTED", "SCHEDULED"):
            return False

    kickoff = kickoff_datetime(match)

    if kickoff is None:
        return False

    return kickoff > now_utc()


def is_today_local(match):
    kickoff = kickoff_datetime(match)

    if kickoff is None:
        return False

    return (
        kickoff.astimezone(TIMEZONE).date().isoformat()
        == today_local()
    )


def match_title(match):
    return (
        f"{escape(team_name(match, 'home'))} "
        f"- "
        f"{escape(team_name(match, 'away'))}"
    )


# ============================================================
# IDENTIFICACAO DOS MERCADOS
# ============================================================

def market_from_path(path):
    """
    Converte nomes de campos da API em mercados.
    A leitura e feita de forma flexivel para aceitar
    diferentes estruturas de resposta.
    """

    p = norm(path)

    # Ambas marcam.
    if any(x in p for x in (
        "both teams to score",
        "bothteamstoscore",
        "btts"
    )):
        if any(x in p for x in (
            "no", "false", "not", "under"
        )):
            return "Ambas marcam - NAO"

        if any(x in p for x in (
            "yes", "true", "over"
        )):
            return "Ambas marcam - SIM"

    # Dupla possibilidade.
    if any(x in p for x in (
        "home or draw", "homeordraw",
        "double chance 1x", "doublechance1x",
        "1x"
    )):
        return "Dupla possibilidade 1X"

    if any(x in p for x in (
        "draw or away", "draworaway",
        "double chance x2", "doublechancex2",
        "x2"
    )):
        return "Dupla possibilidade X2"

    if any(x in p for x in (
        "home or away", "homeoraway",
        "double chance 12", "doublechance12"
    )):
        return "Dupla possibilidade 12"

    # Golos.
    for line in ("0.5", "1.5", "2.5", "3.5"):
        compact = line.replace(".", " ")
        compact_alt = line.replace(".", "_")

        if (
            line in p
            or compact in p
            or compact_alt in p
        ):
            if "over" in p or "more" in p:
                return f"Mais de {line} golos"

            if "under" in p or "less" in p:
                return f"Menos de {line} golos"

    # Resultado 1X2.
    if any(x in p for x in (
        "home win", "homewin",
        "home victory", "homevictory",
        "1x2 home"
    )):
        return "Vitoria da equipa da casa"

    if any(x in p for x in (
        "draw", "drawprobability",
        "1x2 draw", "tie"
    )):
        return "Empate"

    if any(x in p for x in (
        "away win", "awaywin",
        "away victory", "awayvictory",
        "1x2 away"
    )):
        return "Vitoria da equipa visitante"

    # Handicap asiatico.
    if "handicap" in p or "asian" in p:
        return "Handicap asiatico"

    return None


# ============================================================
# EXTRACAO DAS PROBABILIDADES
# ============================================================

def extract_probability_values(data):
    """
    Percorre a resposta da API e procura probabilidades.
    Aceita valores decimais 0-1 ou percentagens 0-100.
    """

    found = []

    def walk(obj, path="", context=""):
        if isinstance(obj, dict):

            local_context = " ".join([
                context,
                str(obj.get("market", "")),
                str(obj.get("type", "")),
                str(obj.get("name", "")),
                str(obj.get("label", "")),
                str(obj.get("outcome", "")),
                str(obj.get("selection", ""))
            ])

            for key, value in obj.items():
                new_path = f"{path} {key}"

                if key.lower() in (
                    "probability",
                    "prob",
                    "percentage",
                    "percent",
                    "probabilitypercentage"
                ):
                    p = probability(value)

                    market = market_from_path(
                        new_path + " " + local_context
                    )

                    if p is not None and market:
                        found.append({
                            "market": market,
                            "probability": p
                        })

                elif isinstance(value, (dict, list)):
                    walk(
                        value,
                        new_path,
                        local_context
                    )

                elif isinstance(value, (int, float, str)):
                    # Tambem suporta campos como homeWin: 0.65.
                    p = probability(value)

                    market = market_from_path(
                        new_path + " " + local_context
                    )

                    if p is not None and market:
                        found.append({
                            "market": market,
                            "probability": p
                        })

        elif isinstance(obj, list):
            for index, item in enumerate(obj):
                walk(
                    item,
                    f"{path} {index}",
                    context
                )

    walk(data)

    # Eliminar duplicados e conservar maior probabilidade.
    unique = {}

    for item in found:
        market = item["market"]

        if (
            market not in unique
            or item["probability"] > unique[market]["probability"]
        ):
            unique[market] = item

    return list(unique.values())


def best_market(prediction_data):
    candidates = extract_probability_values(
        prediction_data
    )

    if not candidates:
        return None

    candidates.sort(
        key=lambda x: x["probability"],
        reverse=True
    )

    return candidates[0]


# ============================================================
# ASSOCIACAO PREVISAO / JOGO
# ============================================================

def prediction_fixture_id(prediction):
    return str(
        get_value(
            prediction,
            "matchId",
            "match_id",
            "fixtureId",
            "fixture_id",
            "id"
        ) or ""
    )


def get_global_predictions():
    try:
        raw = api_get(
            "/predictions",
            {
                "limit": 1000,
                "offset": 0
            }
        )

        return get_list(api_data(raw))

    except BudgetExceeded:
        raise

    except Exception as e:
        print("Aviso: previsoes globais indisponiveis:", e)
        return []


def get_fixture_prediction(fid):
    try:
        raw = api_get(
            f"/fixtures/{fid}/predictions"
        )

        return api_data(raw)

    except BudgetExceeded:
        raise

    except Exception as e:
        print(
            "Sem previsao individual:",
            fid,
            str(e)[:150]
        )

        return None


# ============================================================
# MENSAGEM TELEGRAM
# ============================================================

def build_message(match, data, position):
    kickoff = kickoff_datetime(match)

    local_time = (
        kickoff.astimezone(TIMEZONE).strftime("%H:%M")
        if kickoff else "N/D"
    )

    probability_value = data["probability"]

    if probability_value >= 80:
        confidence = "MUITO ELEVADA"
    elif probability_value >= 70:
        confidence = "ELEVADA"
    else:
        confidence = "MODERADA"

    return (
        f"🟢 <b>ALL GREEN PRE-LIVE</b>\n\n"
        f"⚽ <b>{match_title(match)}</b>\n"
        f"🏆 {escape(league_name(match))}\n"
        f"📅 {today_local()}\n"
        f"⏰ Inicio: <b>{local_time} (Portugal)</b>\n\n"
        f"🎯 <b>MERCADO SELECIONADO</b>\n"
        f"{escape(data['market'])}\n\n"
        f"📊 Probabilidade estimada: "
        f"<b>{probability_value:.1f}%</b>\n"
        f"📈 Nivel: <b>{confidence}</b>\n"
        f"🏅 Selecao: <b>#{position}</b>\n\n"
        f"🤖 Fonte: GOAL API - previsao pre-live\n"
        f"⚠️ Probabilidade do modelo, nao garantia "
        f"de resultado.\n"
        f"⚠️ Confirmar mercado e cotacao antes "
        f"de qualquer decisao."
    )


# ============================================================
# REGISTO E ENVIO
# ============================================================

def register_signal(match, data, state, position):
    fid = fixture_id(match)

    if not fid:
        return False

    day = today_local()

    sent_today = state["sent"].setdefault(day, [])

    if fid in sent_today:
        print("Jogo ja enviado:", fid)
        return False

    message = build_message(
        match,
        data,
        position
    )

    send_telegram(message)

    sent_today.append(fid)

    state["history"].append({
        "date": day,
        "fixture_id": fid,
        "home": team_name(match, "home"),
        "away": team_name(match, "away"),
        "market": data["market"],
        "probability": data["probability"],
        "sent_at": timestamp()
    })

    state["history"] = state["history"][-2000:]

    save_state(state)

    print(
        "ENTRADA ENVIADA:",
        team_name(match, "home"),
        "-",
        team_name(match, "away"),
        "|",
        data["market"],
        "|",
        data["probability"]
    )

    return True


# ============================================================
# ANALISE PRE-LIVE
# ============================================================

def analyse_fixtures(fixtures, state):
    global_predictions = get_global_predictions()

    predictions_by_id = {}

    for prediction in global_predictions:
        if not isinstance(prediction, dict):
            continue

        fid = prediction_fixture_id(prediction)

        if fid:
            predictions_by_id[fid] = prediction

    eligible = []

    for match in fixtures:
        if not isinstance(match, dict):
            continue

        fid = fixture_id(match)

        if not fid:
            continue

        if not is_today_local(match):
            continue

        if not is_not_started(match):
            continue

        if fid in state["sent"].get(today_local(), []):
            continue

        eligible.append(match)

    print("Jogos agendados para hoje:", len(fixtures))
    print("Jogos ainda por iniciar:", len(eligible))
    print("Previsoes globais recebidas:", len(global_predictions))

    selected = []

    for index, match in enumerate(eligible):
        fid = fixture_id(match)

        try:
            prediction = predictions_by_id.get(fid)

            # Fallback: consultar previsao individual.
            if prediction is None:
                prediction = get_fixture_prediction(fid)

            if prediction is None:
                print(
                    "Sem previsao:",
                    team_name(match, "home"),
                    "-",
                    team_name(match, "away")
                )
                continue

            best = best_market(prediction)

            if not best:
                print(
                    "Nao foi possivel interpretar mercados:",
                    fid
                )
                continue

            if best["probability"] < MIN_PROBABILITY:
                print(
                    "Abaixo do minimo:",
                    fid,
                    best["probability"]
                )
                continue

            selected.append({
                "match": match,
                "data": best
            })

        except BudgetExceeded:
            print("Protecao de quota ativada.")
            break

        except Exception as e:
            print(
                "Erro na analise:",
                fid,
                str(e)[:200]
            )

    # Ordenar do maior para o menor grau de confianca.
    selected.sort(
        key=lambda x: x["data"]["probability"],
        reverse=True
    )

    print("-" * 60)
    print("Sinais elegiveis:", len(selected))

    sent_count = 0

    for position, item in enumerate(selected, start=1):
        try:
            if register_signal(
                item["match"],
                item["data"],
                state,
                position
            ):
                sent_count += 1

        except Exception as e:
            print(
                "Erro no envio Telegram:",
                str(e)[:200]
            )

    return len(eligible), len(selected), sent_count


# ============================================================
# RESUMO FINAL
# ============================================================

def send_daily_summary(eligible, analysed, sent):
    message = (
        f"📊 <b>RESUMO ALL GREEN PRE-LIVE</b>\n\n"
        f"📅 Data: <b>{today_local()}</b>\n"
        f"⚽ Jogos ainda por iniciar: <b>{eligible}</b>\n"
        f"🔎 Jogos com previsao valida: <b>{analysed}</b>\n"
        f"🟢 Entradas enviadas: <b>{sent}</b>\n"
        f"📈 Probabilidade minima: <b>"
        f"{MIN_PROBABILITY:.0f}%</b>\n\n"
        f"⚠️ Os jogos sem previsao ou abaixo "
        f"do minimo foram excluidos.\n"
        f"Sem apostas automaticas."
    )

    send_telegram(message)


# ============================================================
# CICLO PRINCIPAL
# ============================================================

def run_cycle():
    global API_COUNTER, API_CACHE

    API_COUNTER = 0
    API_CACHE = {}

    state = load_state()

    day = today_local()

    print("\n" + "=" * 60)
    print("             ALL GREEN PRE-LIVE")
    print("=" * 60)

    print("Data Portugal:", day)
    print("Probabilidade minima:", MIN_PROBABILITY, "%")
    print("Uma entrada por jogo:", ONE_SIGNAL_PER_MATCH)
    print("Mercados: TODOS OS DISPONIVEIS NAS PREVISOES")
    print("Analise: APENAS JOGOS NAO INICIADOS")
    print("Odds automaticas: DESATIVADAS")
    print("Apostas automaticas: DESATIVADAS")

    # Obter jogos da data atual.
    raw = api_get(
        f"/fixtures/date/{day}",
        {
            "limit": MAX_FIXTURES,
            "offset": 0
        }
    )

    fixtures = get_list(api_data(raw))

    print("Jogos recebidos:", len(fixtures))

    eligible, analysed, sent = analyse_fixtures(
        fixtures,
        state
    )

    # Limpar memoria antiga.
    state["sent"] = {
        date: ids
        for date, ids in state["sent"].items()
        if date >= day
    }

    save_state(state)

    # Resumo Telegram.
    try:
        send_daily_summary(
            eligible,
            analysed,
            sent
        )
    except Exception as e:
        print("Erro no resumo Telegram:", e)

    print("-" * 60)
    print("Jogos por iniciar:", eligible)
    print("Sinais elegiveis:", analysed)
    print("Entradas enviadas:", sent)
    print("Pedidos API:", API_COUNTER)
    print("=" * 60)


# ============================================================
# INICIO
# ============================================================

def main():
    if not API_KEY:
        raise Exception("FOOTBALL_API_KEY em falta.")

    if not BOT_TOKEN:
        raise Exception("TELEGRAM_BOT_TOKEN em falta.")

    if not CHAT_ID:
        raise Exception("ID Telegram em falta.")

    print("ALL GREEN PRE-LIVE - INICIADO")

    try:
        run_cycle()

    except BudgetExceeded as e:
        print("QUOTA API ATINGIDA:", e)

    except Exception as e:
        print("ERRO GERAL:", e)
        raise


if __name__ == "__main__":
    main()
