
import os
import json
import re
import html
import base64
import requests
from datetime import datetime, timezone, timedelta

# =============================================
# ALL IN GREEN V2 - MOTOR PRINCIPAL + DUPLAS
# =============================================

BASE_URL = "https://api.goal-api.com/v1"

API_KEY = os.getenv("FOOTBALL_API_KEY", "").strip()
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
BRANCH = os.getenv("GITHUB_REF_NAME", "main").strip()

STATE_FILE = "all_in_green_state.json"

HEADERS = {
    "Authorization": f"Bearer {API_KEY}"
}

MAX_STATS_REQUESTS = 10

# =============================================
# CONFIGURACAO DAS DUPLAS
# =============================================

MIN_COMBINED_ODD = 1.50
MAX_COMBINED_ODD = 1.70

CANDIDATE_VALIDITY_MINUTES = 30
PENDING_VALIDITY_MINUTES = 30

# =============================================
# CRITERIOS DE ANALISE - MANTIDOS
# =============================================

FIRST_HALF = {
    "min": 20,
    "max": 45,
    "dangerous": 22,
    "target": 2,
    "shots": 6
}

SECOND_HALF = {
    "min": 60,
    "max": 80,
    "dangerous": 38,
    "target": 4,
    "shots": 9
}


# =============================================
# TEMPO
# =============================================

def now_utc():
    return datetime.now(timezone.utc)


def parse_datetime(value):
    try:
        result = datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result

    except (ValueError, TypeError):
        return None


# =============================================
# HISTORICO
# =============================================

def load_history():

    if not GITHUB_TOKEN or not REPOSITORY:

        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, "r") as f:
                history = json.load(f)
        else:
            history = {}

    else:

        url = (
            f"https://api.github.com/repos/{REPOSITORY}"
            f"/contents/{STATE_FILE}"
        )

        headers = {
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json"
        }

        response = requests.get(
            url,
            headers=headers,
            params={"ref": BRANCH},
            timeout=20
        )

        if response.status_code == 404:
            print("Primeira execucao: historico inicializado.")
            history = {}

        else:
            response.raise_for_status()

            data = response.json()

            content = base64.b64decode(
                data["content"]
            ).decode("utf-8")

            history = json.loads(content)

    # Compatibilidade com o historico V2 anterior
    history.setdefault("alerts", [])
    history.setdefault("double_candidates", [])
    history.setdefault("pending_double", None)
    history.setdefault("accepted_doubles", [])
    history.setdefault("telegram_update_offset", 0)

    return history


def save_history(history):

    if not GITHUB_TOKEN or not REPOSITORY:

        with open(STATE_FILE, "w") as f:
            json.dump(history, f, indent=2, ensure_ascii=False)

        return

    url = (
        f"https://api.github.com/repos/{REPOSITORY}"
        f"/contents/{STATE_FILE}"
    )

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json"
    }

    encoded = base64.b64encode(
        json.dumps(
            history,
            indent=2,
            ensure_ascii=False
        ).encode("utf-8")
    ).decode("utf-8")

    payload = {
        "message": "Atualizar historico ALL IN GREEN V2",
        "content": encoded,
        "branch": BRANCH
    }

    check = requests.get(
        url,
        headers=headers,
        params={"ref": BRANCH},
        timeout=20
    )

    if check.status_code == 200:
        payload["sha"] = check.json()["sha"]

    elif check.status_code != 404:
        check.raise_for_status()

    response = requests.put(
        url,
        headers=headers,
        json=payload,
        timeout=20
    )

    response.raise_for_status()

    print("Historico guardado no GitHub.")


# =============================================
# TELEGRAM
# =============================================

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
            "parse_mode": "HTML"
        },
        timeout=20
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        raise Exception("Erro no envio Telegram")

    print("Mensagem enviada para Telegram.")


# =============================================
# RECEBER RESPOSTAS DO TELEGRAM
# =============================================

def get_telegram_updates(offset):

    url = (
        f"https://api.telegram.org/bot{BOT_TOKEN}"
        "/getUpdates"
    )

    response = requests.get(
        url,
        params={
            "offset": offset,
            "timeout": 0,
            "allowed_updates": json.dumps(["message"])
        },
        timeout=20
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("ok"):
        raise Exception("Erro ao consultar mensagens Telegram")

    return result.get("result", [])


def process_telegram_replies(history):

    pending = history.get("pending_double")

    offset = int(
        history.get("telegram_update_offset", 0)
    )

    try:
        updates = get_telegram_updates(offset)

    except Exception as e:
        print("Erro ao consultar respostas Telegram:", str(e))
        return

    for update in updates:

        update_id = update.get("update_id")

        if update_id is not None:
            history["telegram_update_offset"] = update_id + 1

        message = update.get("message", {})

        if not message:
            continue

        chat = message.get("chat", {})
        received_chat_id = str(chat.get("id", ""))

        # Ignorar mensagens de outras conversas
        if received_chat_id != str(CHAT_ID):
            continue

        text = str(message.get("text", "")).strip()

        if not text:
            continue

        pending = history.get("pending_double")

        if not pending:
            continue

        # Aceitar duas odds, por exemplo: 1.25 1.30
        match_odds = re.fullmatch(
            r"\s*(\d+(?:[.,]\d+)?)\s+(\d+(?:[.,]\d+)?)\s*",
            text
        )

        if not match_odds:

            send_telegram(
                "⚠️ <b>FORMATO INCORRETO</b>\n\n"
                "Envia apenas as duas odds separadas por espaço.\n\n"
                "Exemplo: <code>1.25 1.30</code>"
            )

            continue

        odd_1 = float(
            match_odds.group(1).replace(",", ".")
        )

        odd_2 = float(
            match_odds.group(2).replace(",", ".")
        )

        if odd_1 <= 1.0 or odd_2 <= 1.0:

            send_telegram(
                "⚠️ As duas odds têm de ser superiores a 1.00."
            )

            continue

        combined_odd = round(odd_1 * odd_2, 3)

        if not MIN_COMBINED_ODD <= combined_odd <= MAX_COMBINED_ODD:

            send_telegram(
                "🔴 <b>DUPLA FORA DO INTERVALO</b>\n\n"
                f"Odd 1: {odd_1:.2f}\n"
                f"Odd 2: {odd_2:.2f}\n"
                f"Odd combinada: <b>{combined_odd:.3f}</b>\n\n"
                "Intervalo pretendido: <b>1.50 a 1.70</b>\n\n"
                "Envia outras duas odds."
            )

            continue

        accepted = {
            "date": now_utc().isoformat(),
            "match_1": pending["match_1"],
            "match_2": pending["match_2"],
            "odd_1": odd_1,
            "odd_2": odd_2,
            "combined_odd": combined_odd,
            "status": "VALIDADA"
        }

        history["accepted_doubles"].append(accepted)

        # Manter apenas os ultimos 100 registos
        history["accepted_doubles"] = (
            history["accepted_doubles"][-100:]
        )

        used_ids = {
            pending["match_1"]["fixture_id"],
            pending["match_2"]["fixture_id"]
        }

        history["double_candidates"] = [
            candidate
            for candidate in history["double_candidates"]
            if candidate.get("fixture_id") not in used_ids
        ]

        history["pending_double"] = None

        send_telegram(
            "🟢 <b>DUPLA VALIDADA</b>\n\n"
            f"{html.escape(pending['match_1']['name'])}\n"
            f"Odd: {odd_1:.2f}\n\n"
            f"{html.escape(pending['match_2']['name'])}\n"
            f"Odd: {odd_2:.2f}\n\n"
            f"🎯 Odd combinada: <b>{combined_odd:.3f}</b>\n"
            "✅ Dentro do intervalo 1.50–1.70\n\n"
            "📁 Dupla guardada no historico."
        )

        print("Dupla validada:", combined_odd)

    history["pending_double"] = pending


# =============================================
# LIMPEZA DE CANDIDATOS E DUPLAS PENDENTES
# =============================================

def clean_double_state(history):

    now = now_utc()

    valid_candidates = []

    for candidate in history.get("double_candidates", []):

        created = parse_datetime(candidate.get("created_at"))

        if created is None:
            continue

        age = now - created

        if age <= timedelta(minutes=CANDIDATE_VALIDITY_MINUTES):
            valid_candidates.append(candidate)

    history["double_candidates"] = valid_candidates

    pending = history.get("pending_double")

    if pending:

        created = parse_datetime(pending.get("created_at"))

        if created is None or (
            now - created
        ) > timedelta(minutes=PENDING_VALIDITY_MINUTES):

            send_telegram(
                "⌛ <b>PROPOSTA DE DUPLA EXPIRADA</b>\n\n"
                "Os jogos já não estão dentro do período de validade.\n"
                "O bot irá procurar novos candidatos."
            )

            history["pending_double"] = None


# =============================================
# CRIAR CANDIDATOS
# =============================================

def add_double_candidate(history, candidate):

    candidates = history.get("double_candidates", [])

    fixture_id = str(candidate["fixture_id"])

    # Não repetir o mesmo jogo
    for existing in candidates:

        if str(existing.get("fixture_id")) == fixture_id:
            return

    candidates.append(candidate)

    history["double_candidates"] = candidates


# =============================================
# PROCURAR E ENVIAR DUPLA
# =============================================

def create_double_proposal(history):

    if history.get("pending_double"):
        return

    candidates = history.get("double_candidates", [])

    if len(candidates) < 2:
        print("A aguardar segundo jogo candidato.")
        return

    first = candidates[0]

    second = None

    for candidate in candidates[1:]:

        if candidate["fixture_id"] != first["fixture_id"]:
            second = candidate
            break

    if second is None:
        return

    pending = {
        "created_at": now_utc().isoformat(),
        "match_1": first,
        "match_2": second
    }

    message = (
        "🟡 <b>ALL IN GREEN - DUPLA CANDIDATA</b>\n\n"
        "Foram encontrados dois jogos com os critérios estatísticos V2.\n\n"
        "⚽ <b>JOGO 1</b>\n"
        f"{html.escape(first['name'])}\n"
        f"Resultado: {first['score']}\n"
        f"Minuto: {first['minute']}\n"
        f"Indicadores: {first['points']}/3\n\n"
        "⚽ <b>JOGO 2</b>\n"
        f"{html.escape(second['name'])}\n"
        f"Resultado: {second['score']}\n"
        f"Minuto: {second['minute']}\n"
        f"Indicadores: {second['points']}/3\n\n"
        "📩 <b>ENVIA AS DUAS ODDS</b>\n"
        "Exemplo: <code>1.25 1.30</code>\n\n"
        "O bot calcula a odd combinada e verifica se fica entre 1.50 e 1.70.\n"
        "⏳ Proposta válida durante 30 minutos."
    )

    send_telegram(message)

    history["pending_double"] = pending

    print("Proposta de dupla enviada.")


# =============================================
# API - JOGOS EM DIRETO
# =============================================

def get_live_matches():

    url = f"{BASE_URL}/fixtures/live"

    response = requests.get(
        url,
        headers=HEADERS,
        timeout=25
    )

    if response.status_code == 401:
        raise Exception(
            "GOAL API: chave invalida ou autenticacao recusada."
        )

    response.raise_for_status()

    result = response.json()

    data = result.get("data", [])

    if isinstance(data, dict):

        matches = (
            data.get("fixtures")
            or data.get("matches")
            or data.get("live")
            or []
        )

    else:
        matches = data

    return matches


# =============================================
# MINUTO DO JOGO
# =============================================

def get_minute(match):

    for field in [
        "matchMinute",
        "matchElapsed"
    ]:

        value = match.get(field)

        if value is not None:

            found = re.search(
                r"\d+",
                str(value)
            )

            if found:
                return int(found.group())

    return None


# =============================================
# CONVERSAO DE ESTATISTICAS
# =============================================

def number(value):

    if isinstance(value, dict):
        value = value.get("value", 0)

    if isinstance(value, str):
        value = value.replace("%", "").strip()

    try:
        return int(float(value))

    except (ValueError, TypeError):
        return 0


def get_stat_pair(item):

    home = item.get(
        "home",
        item.get("homeValue", 0)
    )

    away = item.get(
        "away",
        item.get("awayValue", 0)
    )

    return number(home), number(away)


# =============================================
# ESTATISTICAS DO JOGO
# =============================================

def get_statistics(fixture_id):

    url = (
        f"{BASE_URL}/fixtures/"
        f"{fixture_id}/statistics"
    )

    response = requests.get(
        url,
        headers=HEADERS,
        timeout=25
    )

    response.raise_for_status()

    result = response.json()

    if not result.get("success", False):
        return None

    data = result.get("data", {})

    match_data = data.get("match", {})

    if not match_data:
        return None

    stats = match_data.get("fullTime", [])

    if not isinstance(stats, list):
        return None

    dangerous = 0
    on_target = 0
    off_target = 0

    for item in stats:

        stat_type = str(
            item.get(
                "type",
                item.get("name", "")
            )
        ).lower()

        home, away = get_stat_pair(item)

        total = home + away

        if "dangerous attack" in stat_type:
            dangerous = total

        elif "on target" in stat_type:
            on_target = total

        elif "off target" in stat_type:
            off_target = total

    return {
        "dangerous": dangerous,
        "target": on_target,
        "shots": on_target + off_target
    }


# =============================================
# ANALISE DO JOGO
# =============================================

def analyze_match(match):

    minute = get_minute(match)

    if minute is None:
        return None

    if minute < 20 or minute > 80:
        return None

    home_score = number(
        match.get("homeTeamScore", 0)
    )

    away_score = number(
        match.get("awayTeamScore", 0)
    )

    period = str(
        match.get("matchPeriod", "")
    ).upper()

    if "FIRST" in period:

        if not FIRST_HALF["min"] <= minute <= FIRST_HALF["max"]:
            return None

        criteria = FIRST_HALF
        phase = "PRIMEIRA PARTE"

    elif "SECOND" in period:

        if not SECOND_HALF["min"] <= minute <= SECOND_HALF["max"]:
            return None

        criteria = SECOND_HALF
        phase = "SEGUNDA PARTE"

    else:

        if minute <= 45:
            criteria = FIRST_HALF
            phase = "PRIMEIRA PARTE"

        elif minute >= 60:
            criteria = SECOND_HALF
            phase = "SEGUNDA PARTE"

        else:
            return None

    return {
        "minute": minute,
        "criteria": criteria,
        "phase": phase,
        "home_score": home_score,
        "away_score": away_score
    }


# =============================================
# MOTOR PRINCIPAL
# =============================================

def main():

    print("=============================================")
    print("ALL IN GREEN V2 - MOTOR + DUPLAS")
    print("=============================================")

    if not API_KEY:
        raise Exception("FOOTBALL_API_KEY nao configurada.")

    if not BOT_TOKEN:
        raise Exception("TELEGRAM_BOT_TOKEN nao configurado.")

    if not CHAT_ID:
        raise Exception("TELEGRAM_CHAT_ID nao configurado.")

    history = load_history()

    # Primeiro, receber eventuais odds enviadas
    process_telegram_replies(history)

    # Limpar candidatos e propostas antigas
    clean_double_state(history)

    alerts = set(history.get("alerts", []))

    matches = get_live_matches()

    print("Jogos em direto:", len(matches))

    eligible = []

    for match in matches:

        analysis = analyze_match(match)

        if analysis is None:
            continue

        fixture_id = str(match.get("id"))

        if fixture_id == "None":
            continue

        phase_key = (
            fixture_id + "_" + analysis["phase"]
        )

        if phase_key in alerts:
            continue

        eligible.append(
            (match, analysis, phase_key)
        )

    print("Jogos elegiveis:", len(eligible))

    requests_made = 0

    for match, analysis, phase_key in eligible:

        if requests_made >= MAX_STATS_REQUESTS:
            print("Limite de consultas atingido.")
            break

        fixture_id = str(match.get("id"))

        try:

            stats = get_statistics(fixture_id)

            requests_made += 1

            if stats is None:
                print("Estatisticas indisponiveis:", fixture_id)
                continue

            criteria = analysis["criteria"]

            dangerous_ok = (
                stats["dangerous"] >= criteria["dangerous"]
            )

            target_ok = (
                stats["target"] >= criteria["target"]
            )

            shots_ok = (
                stats["shots"] >= criteria["shots"]
            )

            points = sum([
                dangerous_ok,
                target_ok,
                shots_ok
            ])

            # Remates a baliza obrigatorios
            if not target_ok or points < 2:
                continue

            home_name = str(
                match.get("homeTeamName", "Casa")
            )

            away_name = str(
                match.get("awayTeamName", "Fora")
            )

            home = html.escape(home_name)
            away = html.escape(away_name)

            score = (
                f"{analysis['home_score']}"
                f" - "
                f"{analysis['away_score']}"
            )

            # ALERTA INDIVIDUAL - MANTIDO
            message = (
                "🟢 <b>ALL IN GREEN V2</b>\n\n"
                f"⚽ <b>RESULTADO: {score}</b>\n"
                f"{home} - {away}\n\n"
                f"⏱ Minuto: {analysis['minute']}\n"
                f"📊 {analysis['phase']}\n\n"
                "📈 <b>ESTATISTICAS</b>\n"
                f"🔥 Ataques perigosos: {stats['dangerous']}\n"
                f"🎯 Remates a baliza: {stats['target']}\n"
                f"⚽ Remates totais: {stats['shots']}\n\n"
                f"✅ Indicadores cumpridos: {points}/3\n\n"
                "🟢 <b>OBJETIVO: MAIS UM GOLO</b>"
            )

            send_telegram(message)

            alerts.add(phase_key)

            history["alerts"] = list(alerts)

            # Guardar tambem como candidato a dupla
            candidate = {
                "fixture_id": fixture_id,
                "name": f"{home_name} - {away_name}",
                "score": score,
                "minute": analysis["minute"],
                "phase": analysis["phase"],
                "points": points,
                "created_at": now_utc().isoformat()
            }

            add_double_candidate(history, candidate)

            print(
                "Candidato a dupla guardado:",
                candidate["name"]
            )

        except Exception as e:

            print(
                "ERRO NO JOGO:",
                fixture_id,
                str(e)
            )

    # Procurar dois candidatos para formar uma dupla
    create_double_proposal(history)

    history["updated"] = now_utc().isoformat()

    # Guardar todo o estado numa unica atualizacao
    save_history(history)

    print("\nANALISE CONCLUIDA.")


# =============================================
# EXECUCAO
# =============================================

if __name__ == "__main__":

    try:
        main()

    except Exception as e:

        print("ERRO GERAL:", str(e))

        raise
