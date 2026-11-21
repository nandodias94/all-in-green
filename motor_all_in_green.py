
import os
import json
import base64
import requests
from datetime import datetime, timezone

# ==================================================
# ALL IN GREEN - MOTOR PRINCIPAL
# PRIMEIRA E SEGUNDA PARTE
# ==================================================

BASE_URL = "https://api.goal-api.com/v1"

API_KEY = os.getenv("FOOTBALL_API_KEY", "").strip()
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
GITHUB_REF_NAME = os.getenv("GITHUB_REF_NAME", "main").strip()

STATE_FILE = "all_in_green_state.json"
MAX_STATS_REQUESTS = 10

# CRITERIOS DA PRIMEIRA PARTE
FIRST_HALF = {
    "min": 20,
    "max": 45,
    "dangerous": 22,
    "target": 2,
    "shots": 6
}

# CRITERIOS DA SEGUNDA PARTE
SECOND_HALF = {
    "min": 60,
    "max": 82,
    "dangerous": 38,
    "target": 4,
    "shots": 9
}

HEADERS = {
    "Authorization": f"Bearer {API_KEY}"
}

session = requests.Session()
session.headers.update(HEADERS)


def get_json(url):
    response = session.get(url, timeout=25)
    response.raise_for_status()
    return response.json()


def get_live_matches():
    data = get_json(f"{BASE_URL}/fixtures/live")

    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        content = data.get("data", data)

        if isinstance(content, dict):
            return content.get("fixtures", [])

        if isinstance(content, list):
            return content

    return []


def get_match_minute(match):
    for key in ("minute", "elapsed", "matchMinute"):
        value = match.get(key)

        if value is not None:
            try:
                return int(str(value).replace("'", "").strip())
            except (ValueError, TypeError):
                pass

    return None


def get_match_score(match):
    home = match.get("homeScore")
    away = match.get("awayScore")

    if isinstance(home, dict):
        home = home.get("current", home.get("total"))

    if isinstance(away, dict):
        away = away.get("current", away.get("total"))

    if home is None or away is None:
        score = match.get("score", {})

        if isinstance(score, dict):
            home = score.get("home", home)
            away = score.get("away", away)

    try:
        return int(home), int(away)
    except (ValueError, TypeError):
        return None, None


def get_fixture_id(match):
    return (
        match.get("id")
        or match.get("fixtureId")
        or match.get("fixture_id")
    )


def get_team_names(match):
    home = match.get("homeTeam", match.get("home", {}))
    away = match.get("awayTeam", match.get("away", {}))

    if isinstance(home, dict):
        home = home.get("name", "Casa")

    if isinstance(away, dict):
        away = away.get("name", "Fora")

    return str(home), str(away)


def get_statistics(fixture_id):
    data = get_json(
        f"{BASE_URL}/fixtures/{fixture_id}/statistics"
    )

    if isinstance(data, dict):
        data = data.get("data", data)

    if isinstance(data, dict):
        match_data = data.get("match", data)
        return match_data.get("fullTime", [])

    return []


def extract_stat_value(stat, team):
    value = stat.get(team)

    if isinstance(value, dict):
        value = value.get("value", value.get("total"))

    try:
        return int(str(value).replace("%", "").strip())
    except (ValueError, TypeError):
        return 0


def analyse_statistics(statistics):
    dangerous = 0
    target = 0
    shots = 0

    for stat in statistics:
        if not isinstance(stat, dict):
            continue

        stat_type = str(
            stat.get("type", stat.get("name", ""))
        ).lower()

        home = extract_stat_value(stat, "home")
        away = extract_stat_value(stat, "away")
        total = home + away

        if "dangerous attack" in stat_type:
            dangerous = total

        elif "on target" in stat_type:
            target = total

        elif "off target" in stat_type:
            shots = total

    return dangerous, target, shots


def load_history():
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        print("AVISO: historico sem configuracao GitHub.")
        return {}

    url = (
        f"https://api.github.com/repos/"
        f"{GITHUB_REPOSITORY}/contents/{STATE_FILE}"
    )

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json"
    }

    response = requests.get(url, headers=headers, timeout=20)

    if response.status_code == 404:
        print("Primeira execucao: historico inicializado.")
        return {}

    response.raise_for_status()

    content = response.json().get("content", "")
    decoded = base64.b64decode(content).decode("utf-8")

    return json.loads(decoded)


def save_history(history):
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        return

    url = (
        f"https://api.github.com/repos/"
        f"{GITHUB_REPOSITORY}/contents/{STATE_FILE}"
    )

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json"
    }

    response = requests.get(url, headers=headers, timeout=20)

    sha = None

    if response.status_code == 200:
        sha = response.json().get("sha")
    elif response.status_code != 404:
        response.raise_for_status()

    content = base64.b64encode(
        json.dumps(
            history,
            ensure_ascii=False,
            indent=2
        ).encode("utf-8")
    ).decode("utf-8")

    payload = {
        "message": "Atualizar historico ALL IN GREEN",
        "content": content,
        "branch": GITHUB_REF_NAME
    }

    if sha:
        payload["sha"] = sha

    response = requests.put(
        url,
        headers=headers,
        json=payload,
        timeout=20
    )

    response.raise_for_status()

    print("Historico guardado no GitHub.")


def send_telegram(message):
    url = (
        f"https://api.telegram.org/"
        f"bot{BOT_TOKEN}/sendMessage"
    )

    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }

    response = requests.post(
        url,
        json=payload,
        timeout=20
    )

    response.raise_for_status()


def get_phase(minute):
    if FIRST_HALF["min"] <= minute <= FIRST_HALF["max"]:
        return "FIRST_HALF", FIRST_HALF

    if SECOND_HALF["min"] <= minute <= SECOND_HALF["max"]:
        return "SECOND_HALF", SECOND_HALF

    return None, None


def main():
    print("=============================================")
    print("ALL IN GREEN - MOTOR PRINCIPAL")
    print("PRIMEIRA E SEGUNDA PARTE")
    print("=============================================")

    if not API_KEY or not BOT_TOKEN or not CHAT_ID:
        raise ValueError(
            "Faltam secrets da API ou Telegram."
        )

    history = load_history()

    matches = get_live_matches()

    print(f"Jogos em direto: {len(matches)}")

    eligible = []

    for match in matches:
        minute = get_match_minute(match)

        if minute is None:
            continue

        phase, criteria = get_phase(minute)

        if phase is None:
            continue

        home_score, away_score = get_match_score(match)

        if home_score != 0 or away_score != 0:
            continue

        fixture_id = get_fixture_id(match)

        if not fixture_id:
            continue

        alert_key = f"{fixture_id}_{phase}"

        if alert_key in history:
            continue

        eligible.append((match, phase, criteria))

    print(f"Jogos elegiveis: {len(eligible)}")

    requests_count = 0

    for match, phase, criteria in eligible:

        if requests_count >= MAX_STATS_REQUESTS:
            print("Limite de consultas atingido.")
            break

        fixture_id = get_fixture_id(match)
        minute = get_match_minute(match)
        home, away = get_team_names(match)

        try:
            statistics = get_statistics(fixture_id)
            requests_count += 1

            dangerous, target, shots = analyse_statistics(
                statistics
            )

            dangerous_ok = dangerous >= criteria["dangerous"]
            target_ok = target >= criteria["target"]
            shots_ok = shots >= criteria["shots"]

            indicators = sum([
                dangerous_ok,
                target_ok,
                shots_ok
            ])

            if target_ok and indicators >= 2:

                phase_name = (
                    "PRIMEIRA PARTE"
                    if phase == "FIRST_HALF"
                    else "SEGUNDA PARTE"
                )

                message = (
                    "🟢 <b>ALL IN GREEN</b>\n\n"
                    f"⚽ <b>{home} - {away}</b>\n"
                    f"⏱ Minuto: {minute}'\n"
                    "📊 Resultado: 0-0\n"
                    f"📍 {phase_name}\n\n"
                    f"🔥 Ataques perigosos: {dangerous}\n"
                    f"🎯 Remates à baliza: {target}\n"
                    f"🥅 Remates fora: {shots}\n\n"
                    "📌 <b>Entrada elegível</b>"
                )

                send_telegram(message)

                history[f"{fixture_id}_{phase}"] = {
                    "fixture_id": fixture_id,
                    "home": home,
                    "away": away,
                    "minute": minute,
                    "phase": phase,
                    "dangerous": dangerous,
                    "target": target,
                    "shots": shots,
                    "date": datetime.now(
                        timezone.utc
                    ).isoformat()
                }

                print(
                    f"ALERTA ENVIADO: {home} - {away} "
                    f"({phase_name})"
                )

        except Exception as error:
            print(f"ERRO NO JOGO: {fixture_id} {error}")

    save_history(history)

    print("\nANALISE CONCLUIDA.")


if __name__ == "__main__":
    main()
