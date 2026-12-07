
import os
import re
import json
import html
import time
import unicodedata
import requests

from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import quote

# ============================================================
# ALL GREEN PRE-LIVE
#
# - Analisa apenas jogos ainda não iniciados
# - Analisa os jogos do dia em Portugal
# - Procura todos os mercados disponíveis nas previsões
# - Escolhe uma entrada por jogo: a de maior probabilidade
# - Probabilidade mínima: 65%
# - Envia tudo para um único chat Telegram
# - Sem apostas automáticas
# - Guarda histórico para evitar sinais repetidos
# ============================================================

BASE_URL = "https://api.goal-api.com/v1"
TIMEZONE = ZoneInfo("Europe/Lisbon")

MIN_PROBABILITY = 65.0

PAGE_LIMIT = 100
MAX_FIXTURES = 1000
MAX_API_REQUESTS = 55

STATE_FILE = "all_green_pre_live_state.json"

REQUEST_TIMEOUT = 30

# ============================================================
# CONFIGURAÇÃO
# ============================================================

API_KEY = (
    os.getenv("FOOTBALL_API_KEY", "").strip()
    or os.getenv("GOAL_API_KEY", "").strip()
)

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

# Os dois IDs podem estar definidos.
# Como indicou que apontam para o mesmo chat, usamos apenas um.
CHAT_ID = (
    os.getenv("TELEGRAM_CHAT_ID_NANDO", "").strip()
    or os.getenv("TELEGRAM_CHAT_ID_CHAT", "").strip()
    or os.getenv("TELEGRAM_CHAT_ID", "").strip()
)

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()

SESSION = requests.Session()

API_REQUESTS = 0


# ============================================================
# UTILITÁRIOS
# ============================================================

def log(message):
    print(message, flush=True)


def normalize(value):
    value = str(value or "").lower()
    value = unicodedata.normalize("NFD", value)
    value = "".join(
        char for char in value
        if unicodedata.category(char) != "Mn"
    )
    return value.strip()


def safe_float(value):
    try:
        if isinstance(value, str):
            value = value.strip().replace("%", "").replace(",", ".")
        return float(value)
    except (ValueError, TypeError):
        return None


def extract_list(payload):
    """
    Extrai listas de respostas da GOAL API.
    """

    if isinstance(payload, list):
        return payload

    if not isinstance(payload, dict):
        return []

    data = payload.get("data")

    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        for key in ("fixtures", "predictions", "matches", "items", "results"):
            value = data.get(key)
            if isinstance(value, list):
                return value

    for key in ("fixtures", "predictions", "matches", "items", "results"):
        value = payload.get(key)
        if isinstance(value, list):
            return value

    return []


def get_pagination(payload):
    if not isinstance(payload, dict):
        return {}

    pagination = payload.get("pagination")

    if isinstance(pagination, dict):
        return pagination

    return {}


# ============================================================
# GOAL API
# ============================================================

def api_get(endpoint, params=None):
    global API_REQUESTS

    if API_REQUESTS >= MAX_API_REQUESTS:
        raise RuntimeError(
            f"Limite interno de pedidos à API atingido: {MAX_API_REQUESTS}"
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

    try:
        return response.json()
    except ValueError:
        raise RuntimeError(
            "A GOAL API devolveu uma resposta que não é JSON."
        )


# ============================================================
# TELEGRAM
# ============================================================

def telegram_send(message):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        log("Telegram não configurado. Mensagem não enviada.")
        return False

    url = (
        f"https://api.telegram.org/"
        f"bot{TELEGRAM_TOKEN}/sendMessage"
    )

    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }

    response = requests.post(
        url,
        json=payload,
        timeout=REQUEST_TIMEOUT,
    )

    if response.status_code >= 400:
        log("ERRO TELEGRAM:")
        log(response.text[:1000])
        response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        log("Telegram devolveu erro: " + str(result))
        return False

    return True


# ============================================================
# MEMÓRIA / HISTÓRICO
# ============================================================

def load_state():
    if not os.path.exists(STATE_FILE):
        return {}

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)

        return data if isinstance(data, dict) else {}

    except Exception as error:
        log(f"Não foi possível ler o histórico: {error}")
        return {}


def save_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as file:
            json.dump(
                state,
                file,
                ensure_ascii=False,
                indent=2,
            )

        log("Histórico guardado localmente.")

    except Exception as error:
        log(f"Erro ao guardar histórico: {error}")

    save_state_github()


def save_state_github():
    """
    Guarda o ficheiro de estado diretamente no repositório GitHub.
    Requer GITHUB_TOKEN com permissões de escrita no repositório.
    """

    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        log("GitHub: persistência remota não configurada.")
        return

    if not os.path.exists(STATE_FILE):
        return

    try:
        with open(STATE_FILE, "rb") as file:
            content = file.read()

        import base64

        encoded = base64.b64encode(content).decode("utf-8")

        path = quote(STATE_FILE)
        url = (
            f"https://api.github.com/repos/"
            f"{GITHUB_REPOSITORY}/contents/{path}"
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
            log("GitHub: não foi possível consultar o estado.")
            log(check.text[:500])
            return

        payload = {
            "message": "Atualizar histórico ALL GREEN PRE-LIVE",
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
            log("Histórico atualizado no GitHub.")
        else:
            log("Erro ao atualizar histórico no GitHub:")
            log(result.text[:1000])

    except Exception as error:
        log(f"Erro na persistência GitHub: {error}")


# ============================================================
# FIXTURES
# ============================================================

def get_fixtures_for_today(day):
    """
    Obtém os jogos do dia.
    Usa paginação de 100 registos por pedido.
    """

    fixtures = []
    offset = 0

    while len(fixtures) < MAX_FIXTURES:
        params = {
            "limit": PAGE_LIMIT,
            "offset": offset,
        }

        log(
            f"A obter jogos: página com offset {offset}..."
        )

        payload = api_get(
            f"/fixtures/date/{day}",
            params,
        )

        page = extract_list(payload)

        if not page:
            break

        fixtures.extend(page)

        pagination = get_pagination(payload)

        has_more = pagination.get("hasMore")

        if has_more is False:
            break

        if len(page) < PAGE_LIMIT:
            break

        offset += PAGE_LIMIT

    log(f"Jogos recebidos: {len(fixtures)}")

    return fixtures[:MAX_FIXTURES]


# ============================================================
# IDENTIFICAÇÃO DE JOGOS
# ============================================================

def get_fixture_id(fixture):
    for key in (
        "id",
        "fixtureId",
        "matchId",
        "fixture_id",
        "match_id",
    ):
        value = fixture.get(key)

        if value is not None:
            return str(value)

    return None


def get_team_name(fixture, side):
    possible_keys = (
        "homeTeam" if side == "home" else "awayTeam",
        "home_team" if side == "home" else "away_team",
    )

    for key in possible_keys:
        value = fixture.get(key)

        if isinstance(value, dict):
            return (
                value.get("name")
                or value.get("teamName")
                or value.get("shortName")
                or "Desconhecido"
            )

        if isinstance(value, str):
            return value

    alternatives = (
        ("homeTeamName", "home_team_name", "match_hometeam_name")
        if side == "home"
        else ("awayTeamName", "away_team_name", "match_awayteam_name")
    )

    for key in alternatives:
        if fixture.get(key):
            return str(fixture[key])

    return "Desconhecido"


def get_league_name(fixture):
    league = fixture.get("league")

    if isinstance(league, dict):
        return (
            league.get("name")
            or league.get("leagueName")
            or "Competição desconhecida"
        )

    return (
        fixture.get("leagueName")
        or fixture.get("league_name")
        or "Competição desconhecida"
    )


def is_not_started(fixture):
    """
    Confirma que o jogo ainda não começou.
    Dá prioridade ao período/estado do jogo.
    """

    status_values = []

    for key in (
        "status",
        "matchStatus",
        "match_status",
        "shortStatus",
        "matchPeriod",
    ):
        value = fixture.get(key)

        if isinstance(value, dict):
            value = (
                value.get("short")
                or value.get("long")
                or value.get("name")
            )

        if value is not None:
            status_values.append(normalize(value))

    for status in status_values:
        if any(word in status for word in (
            "finished",
            "live",
            "in play",
            "first half",
            "second half",
            "half time",
            "extra time",
            "penalty",
            "cancelled",
            "postponed",
            "abandoned",
        )):
            return False

    period = normalize(fixture.get("matchPeriod"))

    if period and period not in (
        "not_started",
        "scheduled",
        "ns",
        "not started",
    ):
        return False

    # Se existir kickoff, confirma que ainda está no futuro.
    kickoff = (
        fixture.get("kickoffUtc")
        or fixture.get("kickoff")
        or fixture.get("date")
        or fixture.get("matchDateTime")
    )

    if kickoff:
        try:
            kickoff = str(kickoff).replace("Z", "+00:00")

            match_time = datetime.fromisoformat(kickoff)

            if match_time.tzinfo is None:
                from datetime import timezone
                match_time = match_time.replace(tzinfo=timezone.utc)

            now = datetime.now(ZoneInfo("UTC"))

            if match_time <= now:
                return False

        except Exception:
            pass

    # Verifica também os campos de período.
    if normalize(fixture.get("matchPeriod")) in (
        "not_started",
        "scheduled",
        "ns",
    ):
        return True

    # Se o estado não indicar que começou e o jogo tem hora futura,
    # pode ser considerado pré-live.
    return True


# ============================================================
# PREVISÕES
# ============================================================

def get_global_predictions():
    """
    Obtém previsões globais usando páginas de 100.
    """

    predictions = []
    offset = 0

    while API_REQUESTS < MAX_API_REQUESTS:
        params = {
            "limit": PAGE_LIMIT,
            "offset": offset,
        }

        log(
            f"A obter previsões: página com offset {offset}..."
        )

        payload = api_get("/predictions", params)

        page = extract_list(payload)

        if not page:
            break

        predictions.extend(page)

        pagination = get_pagination(payload)

        if pagination.get("hasMore") is False:
            break

        if len(page) < PAGE_LIMIT:
            break

        offset += PAGE_LIMIT

    log(f"Registos de previsões recebidos: {len(predictions)}")

    return predictions


def get_prediction_fixture_id(prediction):
    """
    Tenta encontrar o ID do jogo dentro de uma previsão.
    """

    direct_keys = (
        "matchId",
        "fixtureId",
        "match_id",
        "fixture_id",
    )

    for key in direct_keys:
        value = prediction.get(key)

        if value is not None:
            return str(value)

    for key in ("fixture", "match"):
        nested = prediction.get(key)

        if isinstance(nested, dict):
            for id_key in ("id", "matchId", "fixtureId"):
                value = nested.get(id_key)

                if value is not None:
                    return str(value)

    return None


def probability_from_value(value):
    """
    As probabilidades da GOAL API são normalmente devolvidas
    entre 0.00 e 1.00.
    Também aceita valores percentuais.
    """

    number = safe_float(value)

    if number is None:
        return None

    if number < 0:
        return None

    if number <= 1:
        number *= 100

    if number > 100:
        return None

    return number


def market_label(path):
    """
    Converte os nomes dos campos da API em mercados legíveis.
    """

    key = normalize(path)

    # Dupla hipótese
    if "doublechance" in key or "double_chance" in key:
        if "home" in key and "draw" in key:
            return "1X"
        if "away" in key and "draw" in key:
            return "X2"
        if "home" in key and "away" in key:
            return "12"

    # Ambas marcam
    if (
        "bothteamstoscore" in key
        or "both_teams_to_score" in key
        or "btts" in key
        or "both teams" in key
    ):
        if any(x in key for x in ("no", "false", "under")):
            return "Ambas marcam - NÃO"

        if any(x in key for x in ("yes", "true", "over")):
            return "Ambas marcam - SIM"

        return "Ambas marcam"

    # Over / Under
    if "over" in key or "under" in key or "overunder" in key:
        line_match = re.search(r"(\d+(?:\.\d+)?)", key)

        line = line_match.group(1) if line_match else ""

        if "under" in key:
            return f"Menos de {line} golos".strip()

        return f"Mais de {line} golos".strip()

    # Resultado final
    if "homewin" in key or "home_win" in key:
        return "Vitória da equipa da casa (1)"

    if "awaywin" in key or "away_win" in key:
        return "Vitória da equipa visitante (2)"

    if "draw" in key or "tie" in key:
        return "Empate (X)"

    if "1x2" in key:
        return "Resultado 1X2"

    # Handicap asiático
    if "asianhandicap" in key or "asian_handicap" in key:
        return "Handicap asiático"

    # Não utilizar campos genéricos sem identificação de mercado.
    return None


def extract_probability_candidates(obj, path=""):
    """
    Percorre recursivamente os dados das previsões.
    Só aceita campos com indicação de mercado.
    """

    candidates = []

    if isinstance(obj, dict):
        for key, value in obj.items():
            new_path = f"{path}.{key}" if path else str(key)

            if isinstance(value, (dict, list)):
                candidates.extend(
                    extract_probability_candidates(value, new_path)
                )
                continue

            probability = probability_from_value(value)

            if probability is None:
                continue

            label = market_label(new_path)

            if not label:
                continue

            candidates.append({
                "market": label,
                "probability": probability,
                "source": new_path,
            })

    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            candidates.extend(
                extract_probability_candidates(
                    value,
                    f"{path}.{index}",
                )
            )

    return candidates


def get_best_prediction(prediction):
    candidates = extract_probability_candidates(prediction)

    if not candidates:
        return None

    # Evita duplicar o mesmo mercado com o mesmo valor.
    unique = {}

    for candidate in candidates:
        key = (
            candidate["market"],
            round(candidate["probability"], 2),
        )

        unique[key] = candidate

    candidates = list(unique.values())

    candidates.sort(
        key=lambda item: item["probability"],
        reverse=True,
    )

    best = candidates[0]

    if best["probability"] < MIN_PROBABILITY:
        return None

    return best


# ============================================================
# ASSOCIAÇÃO JOGOS / PREVISÕES
# ============================================================

def build_prediction_index(predictions):
    index = {}

    for prediction in predictions:
        if not isinstance(prediction, dict):
            continue

        fixture_id = get_prediction_fixture_id(prediction)

        if not fixture_id:
            continue

        index.setdefault(fixture_id, []).append(prediction)

    return index


def analyse_fixture(fixture, prediction_index):
    fixture_id = get_fixture_id(fixture)

    if not fixture_id:
        return None

    if not is_not_started(fixture):
        return None

    fixture_predictions = prediction_index.get(fixture_id, [])

    if not fixture_predictions:
        return None

    candidates = []

    for prediction in fixture_predictions:
        best = get_best_prediction(prediction)

        if best:
            candidates.append(best)

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: item["probability"],
        reverse=True,
    )

    best = candidates[0]

    return {
        "fixture_id": fixture_id,
        "home": get_team_name(fixture, "home"),
        "away": get_team_name(fixture, "away"),
        "league": get_league_name(fixture),
        "market": best["market"],
        "probability": best["probability"],
        "kickoff": (
            fixture.get("kickoffUtc")
            or fixture.get("kickoff")
            or fixture.get("date")
            or fixture.get("matchTime")
            or "Hora não disponível"
        ),
    }


# ============================================================
# FORMATAÇÃO TELEGRAM
# ============================================================

def format_signal(signal, number):
    probability = signal["probability"]

    return (
        f"<b>{number}. {html.escape(signal['home'])} "
        f"vs {html.escape(signal['away'])}</b>\n"
        f"🏆 {html.escape(signal['league'])}\n"
        f"🎯 Mercado: <b>{html.escape(signal['market'])}</b>\n"
        f"📊 Probabilidade: <b>{probability:.1f}%</b>\n"
        f"🆔 Jogo: <code>{html.escape(signal['fixture_id'])}</code>"
    )


def format_telegram_message(day, signals, total_fixtures):
    now = datetime.now(TIMEZONE).strftime("%H:%M")

    lines = [
        "🟢 <b>ALL GREEN PRE-LIVE</b>",
        "",
        f"📅 Data: <b>{day}</b>",
        f"🕒 Análise: {now}",
        "",
        f"⚽ Jogos analisados: <b>{total_fixtures}</b>",
        f"🎯 Probabilidade mínima: <b>{MIN_PROBABILITY:.0f}%</b>",
        "📌 Uma entrada por jogo",
        "🔒 Apenas jogos por iniciar",
        "",
    ]

    if not signals:
        lines.extend([
            "ℹ️ <b>Não foram encontradas entradas.</b>",
            "",
            "Nenhum jogo reuniu os critérios definidos "
            "ou não existem previsões disponíveis para os jogos de hoje.",
        ])

        return "\n".join(lines)

    lines.append(
        f"✅ <b>{len(signals)} entradas encontradas</b>"
    )
    lines.append("")

    for index, signal in enumerate(signals, start=1):
        lines.append(format_signal(signal, index))
        lines.append("")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        "ℹ️ Sinais baseados nas previsões disponibilizadas pela GOAL API.",
        "⚠️ Probabilidades não garantem resultados.",
        "🚫 Apostas automáticas desativadas.",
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
    log("                 ALL GREEN PRE-LIVE")
    log("============================================================")
    log(f"Data Portugal: {day}")
    log(f"Probabilidade mínima: {MIN_PROBABILITY}%")
    log("Uma entrada por jogo: SIM")
    log("Mercados: TODOS OS DISPONÍVEIS NAS PREVISÕES")
    log("Análise: APENAS JOGOS NÃO INICIADOS")
    log("Odds automáticas: DESATIVADAS")
    log("Apostas automáticas: DESATIVADAS")
    log("Destino: UM ÚNICO CHAT TELEGRAM")
    log("Limite por página: 100")
    log("============================================================")
    log("")

    if not API_KEY:
        raise RuntimeError(
            "Falta FOOTBALL_API_KEY ou GOAL_API_KEY nos Secrets."
        )

    if not TELEGRAM_TOKEN:
        raise RuntimeError(
            "Falta TELEGRAM_BOT_TOKEN nos Secrets."
        )

    if not CHAT_ID:
        raise RuntimeError(
            "Falta o ID do chat Telegram."
        )

    # 1. Obter jogos
    fixtures = get_fixtures_for_today(day)

    # 2. Filtrar jogos ainda não iniciados
    upcoming = [
        fixture for fixture in fixtures
        if isinstance(fixture, dict) and is_not_started(fixture)
    ]

    log(f"Jogos ainda não iniciados: {len(upcoming)}")

    # 3. Obter previsões
    predictions = get_global_predictions()

    # 4. Criar índice de previsões por jogo
    prediction_index = build_prediction_index(predictions)

    log(
        f"Jogos com previsões associadas: "
        f"{len(prediction_index)}"
    )

    # 5. Analisar jogos
    signals = []

    for fixture in upcoming:
        if API_REQUESTS >= MAX_API_REQUESTS:
            log("Limite de pedidos atingido durante a análise.")
            break

        signal = analyse_fixture(
            fixture,
            prediction_index,
        )

        if signal:
            signals.append(signal)

    # 6. Uma entrada por jogo, maior probabilidade primeiro
    signals.sort(
        key=lambda item: item["probability"],
        reverse=True,
    )

    # 7. Histórico para evitar duplicações
    state = load_state()

    if state.get("date") != day:
        state = {
            "date": day,
            "sent": [],
        }

    sent_ids = set(state.get("sent", []))

    new_signals = [
        signal for signal in signals
        if signal["fixture_id"] not in sent_ids
    ]

    log("")
    log("=============== RESULTADO ===============")
    log(f"Jogos recebidos: {len(fixtures)}")
    log(f"Jogos por iniciar: {len(upcoming)}")
    log(f"Previsões recebidas: {len(predictions)}")
    log(f"Sinais elegíveis: {len(signals)}")
    log(f"Novos sinais: {len(new_signals)}")
    log(f"Pedidos API utilizados: {API_REQUESTS}")
    log("=========================================")
    log("")

    # 8. Enviar apenas novos sinais.
    # Se não existirem novos sinais, não envia mensagem repetida.
    if new_signals:
        message = format_telegram_message(
            day,
            new_signals,
            len(upcoming),
        )

        if telegram_send(message):
            for signal in new_signals:
                sent_ids.add(signal["fixture_id"])

            state["sent"] = sorted(sent_ids)
            save_state(state)

            log("Sinais enviados com sucesso para o Telegram.")

    else:
        log("Não existem novos sinais para enviar.")

        # Guarda a data mesmo quando não há sinais.
        state["sent"] = sorted(sent_ids)
        save_state(state)

    log("")
    log("ALL GREEN PRE-LIVE - CICLO CONCLUÍDO")
    log("")


# ============================================================
# EXECUÇÃO
# ============================================================

if __name__ == "__main__":
    try:
        run_cycle()

    except requests.exceptions.HTTPError as error:
        log("")
        log("ERRO HTTP NA GOAL API:")
        log(str(error))
        log("Verifica o STATUS e a RESPOSTA apresentados acima.")

        raise

    except requests.exceptions.RequestException as error:
        log("")
        log("ERRO DE LIGAÇÃO:")
        log(str(error))
        raise

    except Exception as error:
        log("")
        log("ERRO GERAL:")
        log(str(error))
        raise
