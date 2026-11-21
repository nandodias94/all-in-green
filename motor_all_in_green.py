
import os
import json
import re
import html
import requests
from datetime import datetime, timezone

# =============================================
# ALL IN GREEN - MOTOR PRINCIPAL
# =============================================

BASE_URL = "https://api.goal-api.com/v1"

API_KEY = os.getenv("FOOTBALL_API_KEY")
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
REPOSITORY = os.getenv("GITHUB_REPOSITORY")
BRANCH = os.getenv("GITHUB_REF_NAME", "main")

STATE_FILE = "all_in_green_state.json"

HEADERS = {
    "Authorization": f"Bearer {API_KEY}"
}

# Limite de consultas de estatísticas por execução
MAX_STATS_REQUESTS = 10

# =============================================
# CRITÉRIOS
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
    "max": 82,
    "dangerous": 38,
    "target": 4,
    "shots": 9
}


# =============================================
# HISTÓRICO
# =============================================

def load_history():

    if not GITHUB_TOKEN or not REPOSITORY:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, "r") as f:
                return json.load(f)
        return {"alerts": []}

    url = (
        f"https://api.github.com/repos/{REPOSITORY}"
        f"/contents/{STATE_FILE}"
    )

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json"
    }

    try:
        response = requests.get(
            url,
            headers=headers,
            params={"ref": BRANCH},
            timeout=20
        )

        if response.status_code == 200:
            import base64
            content = base64.b64decode(
                response.json()["content"]
            ).decode("utf-8")

            return json.loads(content)

    except Exception as e:
        print("Erro ao carregar histórico:", e)

    return {"alerts": []}


def save_history(history):

    if not GITHUB_TOKEN or not REPOSITORY:
        with open(STATE_FILE, "w") as f:
            json.dump(history, f, indent=2)
        return

    import base64

    url = (
        f"https://api.github.com/repos/{REPOSITORY}"
        f"/contents/{STATE_FILE}"
    )

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json"
    }

    encoded = base64.b64encode(
        json.dumps(history, indent=2).encode()
    ).decode()

    payload = {
        "message": "Atualizar historico ALL IN GREEN",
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

    if not response.json().get("ok"):
        raise Exception("Erro no envio Telegram")

    print("ALERTA ENVIADO!")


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
# MINUTO
# =============================================

def get_minute(match):

    for field in ["matchMinute", "matchElapsed"]:
        value = match.get(field)

        if value is not None:
            found = re.search(r"\d+", str(value))

            if found:
                return int(found.group())

    return None


# =============================================
# ESTATÍSTICAS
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

    home = item.get("home", item.get("homeValue", 0))
    away = item.get("away", item.get("awayValue", 0))

    return number(home), number(away)


def get_statistics(fixture_id):

    url = f"{BASE_URL}/fixtures/{fixture_id}/statistics"

    response = requests.get(
        url,
        headers=HEADERS,
        timeout=25
    )

    response.raise_for_status()

    result = response.json()

    match_data = result.get("data", {}).get("match", {})

    if not result.get("success", False):
        return None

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
            item.get("type", item.get("name", ""))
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
# ANÁLISE
# =============================================

def analyze_match(match):

    minute = get_minute(match)

    if minute is None:
        return None

    if minute > 82 or minute < 20:
        return None

    home_score = number(match.get("homeTeamScore", 0))
    away_score = number(match.get("awayTeamScore", 0))

    # OBRIGATORIAMENTE 0-0
    if home_score != 0 or away_score != 0:
        return None

    period = str(match.get("matchPeriod", "")).upper()

    if "FIRST" in period or minute <= 45:

        if not FIRST_HALF["min"] <= minute <= FIRST_HALF["max"]:
            return None

        criteria = FIRST_HALF
        phase = "PRIMEIRA PARTE"

    elif "SECOND" in period or minute >= 60:

        if not SECOND_HALF["min"] <= minute <= SECOND_HALF["max"]:
            return None

        criteria = SECOND_HALF
        phase = "SEGUNDA PARTE"

    else:
        return None

    return {
        "minute": minute,
        "criteria": criteria,
        "phase": phase
    }


# =============================================
# MOTOR PRINCIPAL
# =============================================

def main():

    print("=============================================")
    print("ALL IN GREEN - MOTOR PRINCIPAL")
    print("=============================================")

    if not API_KEY or not BOT_TOKEN or not CHAT_ID:
        raise Exception("Faltam Secrets obrigatorios!")

    history = load_history()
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

        fixture_id = match.get("id")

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

            # Remates à baliza obrigatórios
            if not target_ok or points < 2:
                continue

            home = html.escape(
                str(match.get("homeTeamName", "Casa"))
            )

            away = html.escape(
                str(match.get("awayTeamName", "Fora"))
            )

            message = (
                "🟢 <b>ALL IN GREEN</b>\n\n"
                "⚽ <b>JOGO 0-0</b>\n"
                f"{home} - {away}\n\n"
                f"⏱ Minuto: {analysis['minute']}\n"
                f"📊 {analysis['phase']}\n\n"
                "📈 <b>ESTATÍSTICAS</b>\n"
                f"🔥 Ataques perigosos: {stats['dangerous']}\n"
                f"🎯 Remates à baliza: {stats['target']}\n"
                f"⚽ Remates totais: {stats['shots']}\n\n"
                f"✅ Indicadores cumpridos: {points}/3\n"
                "\n🟢 ALL IN GREEN"
            )

            send_telegram(message)

            alerts.add(phase_key)

            history["alerts"] = list(alerts)
            history["updated"] = datetime.now(
                timezone.utc
            ).isoformat()

            save_history(history)

        except Exception as e:
            print("ERRO NO JOGO:", fixture_id, e)

    print("\nANALISE CONCLUIDA.")


if __name__ == "__main__":
    main()
