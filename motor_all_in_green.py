
import os
import json
import re
import html
import base64
import time
import itertools
import requests

from datetime import datetime, timezone
from math import floor

# ==================================================
# ALL GREEN POWER
# MOTOR UNICO - FUTEBOL AO VIVO
# MAXIMO 3 JOGOS
# ODD TOTAL 1.50 - 2.20
# ==================================================

BASE_URL = "https://api.goal-api.com/v1"

API_KEY = (
    os.getenv("FOOTBALL_API_KEY")
    or os.getenv("GOAL_API_KEY", "")
).strip()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()
REPOSITORY = os.getenv("GITHUB_REPOSITORY", "").strip()
BRANCH = os.getenv("GITHUB_REF_NAME", "main").strip()

STATE_FILE = "all_green_power_state.json"

HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json"
}

# ==================================================
# CONFIGURACAO PRINCIPAL
# ==================================================

MIN_COMBINED_ODD = 1.50
MAX_COMBINED_ODD = 2.20

MAX_GAMES = 3

MAX_MATCHES_TO_ANALYZE = 8

MIN_MINUTE = 20
MAX_MINUTE = 80

MIN_QUALITY_SCORE = 4

# Evitar jogos com grande diferenca no resultado
MAX_SCORE_DIFFERENCE = 1

# Estatisticas minimas
MIN_DANGEROUS_ATTACKS = 25
MIN_SHOTS_TARGET = 2
MIN_TOTAL_SHOTS = 8

# Intervalo entre analises
REQUEST_TIMEOUT = 20

# ==================================================
# TEMPO
# ==================================================

def now_utc():
    return datetime.now(timezone.utc)


def now_iso():
    return now_utc().isoformat()


# ==================================================
# API GOAL
# ==================================================

def goal_get(endpoint):

    url = f"{BASE_URL}{endpoint}"

    response = requests.get(
        url,
        headers=HEADERS,
        timeout=REQUEST_TIMEOUT
    )

    if response.status_code == 401:
        raise Exception("GOAL API: chave invalida.")

    if response.status_code == 403:
        raise Exception(
            "GOAL API: acesso recusado. "
            "Verifica o plano e as permissoes das odds."
        )

    if response.status_code == 429:
        raise Exception("GOAL API: limite de pedidos atingido.")

    response.raise_for_status()

    result = response.json()

    if result.get("success") is False:
        raise Exception(str(result))

    return result.get("data", [])


# ==================================================
# HISTORICO LOCAL / GITHUB
# ==================================================

def load_history():

    history = {}

    if GITHUB_TOKEN and REPOSITORY:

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
            timeout=REQUEST_TIMEOUT
        )

        if response.status_code == 200:

            data = response.json()

            content = base64.b64decode(
                data["content"]
            ).decode("utf-8")

            history = json.loads(content)

        elif response.status_code == 404:

            print("Historico novo inicializado.")

        else:
            response.raise_for_status()

    elif os.path.exists(STATE_FILE):

        with open(STATE_FILE, "r", encoding="utf-8") as file:
            history = json.load(file)

    history.setdefault("sent_tickets", [])
    history.setdefault("used_fixtures", [])
    history.setdefault("updated", None)

    return history


def save_history(history):

    history["updated"] = now_iso()

    history["sent_tickets"] = history["sent_tickets"][-200:]
    history["used_fixtures"] = history["used_fixtures"][-500:]

    if not GITHUB_TOKEN or not REPOSITORY:

        with open(STATE_FILE, "w", encoding="utf-8") as file:

            json.dump(
                history,
                file,
                indent=2,
                ensure_ascii=False
            )

        print("Historico local guardado.")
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
        "message": "Atualizar historico ALL GREEN POWER",
        "content": encoded,
        "branch": BRANCH
    }

    check = requests.get(
        url,
        headers=headers,
        params={"ref": BRANCH},
        timeout=REQUEST_TIMEOUT
    )

    if check.status_code == 200:
        payload["sha"] = check.json()["sha"]

    elif check.status_code != 404:
        check.raise_for_status()

    response = requests.put(
        url,
        headers=headers,
        json=payload,
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()

    print("Historico guardado no GitHub.")


# ==================================================
# TELEGRAM
# ==================================================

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


# ==================================================
# CONVERSAO DE NUMEROS
# ==================================================

def number(value):

    if isinstance(value, dict):
        value = value.get("value", 0)

    if value is None:
        return 0

    try:
        return float(
            str(value).replace("%", "").strip()
        )

    except (ValueError, TypeError):
        return 0


def get_score(match):

    home = number(
        match.get(
            "homeTeamScore",
            match.get("home_score", 0)
        )
    )

    away = number(
        match.get(
            "awayTeamScore",
            match.get("away_score", 0)
        )
    )

    return int(home), int(away)


# ==================================================
# DADOS DO JOGO
# ==================================================

def get_match_minute(match):

    for field in [
        "matchMinute",
        "matchElapsed",
        "minute"
    ]:

        value = match.get(field)

        if value is None:
            continue

        found = re.search(r"\d+", str(value))

        if found:
            return int(found.group())

    clock = match.get("clock", {})

    if isinstance(clock, dict):
        return int(number(clock.get("elapsed")))

    return None


def get_match_period(match):

    return str(
        match.get("matchPeriod", "")
    ).upper()


def get_team_names(match):

    home = match.get("homeTeam", {})
    away = match.get("awayTeam", {})

    if isinstance(home, dict):
        home = home.get("name", "Casa")

    if isinstance(away, dict):
        away = away.get("name", "Fora")

    home = home or match.get("homeTeamName", "Casa")
    away = away or match.get("awayTeamName", "Fora")

    return str(home), str(away)


# ==================================================
# JOGOS AO VIVO
# ==================================================

def get_live_matches():

    data = goal_get("/fixtures/live")

    if isinstance(data, dict):

        for key in ["fixtures", "matches", "live"]:
            if isinstance(data.get(key), list):
                return data[key]

        return []

    return data if isinstance(data, list) else []


# ==================================================
# ESTATISTICAS
# ==================================================

def normalize_stat_name(value):

    return re.sub(
        r"[^a-z]",
        "",
        str(value).lower()
    )


def extract_statistics(data):

    # Formato utilizado nas respostas antigas da API
    if isinstance(data, dict):

        match_data = data.get("match", {})

        if isinstance(match_data, dict):

            stats = match_data.get("fullTime")

            if isinstance(stats, list):
                return stats

        stats = data.get("fullTime")

        if isinstance(stats, list):
            return stats

    # Fallback para estruturas alternativas
    found = []

    def walk(node):

        if isinstance(node, dict):

            stat_name = (
                node.get("type")
                or node.get("name")
                or node.get("statistic")
            )

            if stat_name is not None:

                if (
                    "home" in node
                    or "away" in node
                    or "homeValue" in node
                    or "awayValue" in node
                ):
                    found.append(node)

            for value in node.values():
                walk(value)

        elif isinstance(node, list):

            for item in node:
                walk(item)

    walk(data)

    return found


def get_statistics(fixture_id):

    data = goal_get(
        f"/fixtures/{fixture_id}/statistics"
    )

    stats_list = extract_statistics(data)

    if not stats_list:
        return None

    dangerous = 0
    target = 0
    off_target = 0
    total_shots = 0

    for item in stats_list:

        name = normalize_stat_name(
            item.get(
                "type",
                item.get("name", "")
            )
        )

        home = number(
            item.get(
                "home",
                item.get("homeValue", 0)
            )
        )

        away = number(
            item.get(
                "away",
                item.get("awayValue", 0)
            )
        )

        total = home + away

        if "dangerousattack" in name:
            dangerous = total

        elif (
            "shotsontarget" in name
            or "shotsongoal" in name
        ):
            target = total

        elif "shotsofftarget" in name:
            off_target = total

        elif name in ["totalshots", "shots"]:
            total_shots = total

    if total_shots == 0:
        total_shots = target + off_target

    return {
        "dangerous": dangerous,
        "target": target,
        "shots": total_shots
    }


# ==================================================
# QUALIDADE DO JOGO
# ==================================================

def analyze_quality(match, stats):

    minute = get_match_minute(match)

    if minute is None:
        return None

    if not MIN_MINUTE <= minute <= MAX_MINUTE:
        return None

    period = get_match_period(match)

    if any(
        word in period
        for word in [
            "EXTRA",
            "PENALTY",
            "FINISHED",
            "HALF_TIME"
        ]
    ):
        return None

    home_score, away_score = get_score(match)

    if abs(home_score - away_score) > MAX_SCORE_DIFFERENCE:
        return None

    if stats["target"] < MIN_SHOTS_TARGET:
        return None

    score = 0
    reasons = []

    if stats["dangerous"] >= MIN_DANGEROUS_ATTACKS:
        score += 1
        reasons.append("Ataques perigosos")

    if stats["target"] >= 3:
        score += 2
        reasons.append("Remates enquadrados")

    if stats["shots"] >= MIN_TOTAL_SHOTS:
        score += 1
        reasons.append("Volume de remates")

    if 20 <= minute <= 75:
        score += 1
        reasons.append("Janela temporal")

    if abs(home_score - away_score) <= 1:
        score += 1
        reasons.append("Resultado equilibrado")

    if score < MIN_QUALITY_SCORE:
        return None

    return {
        "score": score,
        "minute": minute,
        "home_score": home_score,
        "away_score": away_score,
        "reasons": reasons
    }


# ==================================================
# ODDS AO VIVO
# ==================================================

def extract_bookmakers(data):

    if isinstance(data, list):
        return data

    if isinstance(data, dict):

        for key in [
            "bookmakers",
            "odds",
            "liveOdds",
            "data"
        ]:

            if isinstance(data.get(key), list):
                return data[key]

        if "bookmaker" in data:
            return [data]

    return []


def valid_odd(value):

    odd = number(value)

    if not 1.01 <= odd <= MAX_COMBINED_ODD:
        return None

    return round(odd, 3)


def extract_market_candidates(
    fixture_id,
    match,
    quality,
    bookmakers
):

    candidates = []

    home_score = quality["home_score"]
    away_score = quality["away_score"]

    total_goals = home_score + away_score

    home_name, away_name = get_team_names(match)

    for book in bookmakers:

        bookmaker = str(
            book.get("bookmaker", "Desconhecido")
        )

        # ------------------------------------------
        # OVER / UNDER
        # ------------------------------------------

        over_under = book.get("overUnder", {})

        if isinstance(over_under, dict):

            for market, value in over_under.items():

                key = str(market).lower()

                if not key.startswith("o+"):
                    continue

                line_match = re.search(
                    r"(\d+(?:\.\d+)?)",
                    key
                )

                if not line_match:
                    continue

                line = float(line_match.group(1))

                # O mercado tem de precisar de exatamente
                # mais um golo para ser vencedor.
                if total_goals != floor(line):
                    continue

                odd = valid_odd(value)

                if odd is None:
                    continue

                candidates.append({
                    "fixture_id": str(fixture_id),
                    "name": f"{home_name} - {away_name}",
                    "market": f"Mais de {line} golos",
                    "odd": odd,
                    "bookmaker": bookmaker,
                    "quality": quality["score"],
                    "minute": quality["minute"],
                    "score": f"{home_score}-{away_score}",
                    "type": "OVER"
                })

        # ------------------------------------------
        # AMBAS MARCAM - SIM
        # ------------------------------------------

        if (
            (home_score > 0 and away_score == 0)
            or
            (away_score > 0 and home_score == 0)
        ):

            odd = valid_odd(
                book.get("btsYes")
            )

            if odd is not None:

                candidates.append({
                    "fixture_id": str(fixture_id),
                    "name": f"{home_name} - {away_name}",
                    "market": "Ambas marcam - SIM",
                    "odd": odd,
                    "bookmaker": bookmaker,
                    "quality": quality["score"],
                    "minute": quality["minute"],
                    "score": f"{home_score}-{away_score}",
                    "type": "BTTS"
                })

    return candidates


# ==================================================
# ESCOLHER MELHOR CANDIDATO POR JOGO
# ==================================================

def best_candidates_per_match(candidates):

    grouped = {}

    for candidate in candidates:

        fixture_id = candidate["fixture_id"]

        if fixture_id not in grouped:
            grouped[fixture_id] = []

        grouped[fixture_id].append(candidate)

    best = []

    for fixture_id, options in grouped.items():

        # Uma única seleção por jogo
        selected = max(
            options,
            key=lambda item: (
                item["quality"],
                -item["odd"]
            )
        )

        best.append(selected)

    return best


# ==================================================
# CONSTRUIR BOLETIM
# ==================================================

def create_ticket(candidates):

    possible_tickets = []

    for size in range(1, MAX_GAMES + 1):

        for combination in itertools.combinations(
            candidates,
            size
        ):

            combined_odd = 1.0

            for selection in combination:
                combined_odd *= selection["odd"]

            combined_odd = round(combined_odd, 3)

            if not (
                MIN_COMBINED_ODD
                <= combined_odd
                <= MAX_COMBINED_ODD
            ):
                continue

            quality_total = sum(
                selection["quality"]
                for selection in combination
            )

            possible_tickets.append({
                "selections": list(combination),
                "odd": combined_odd,
                "quality": quality_total,
                "games": size
            })

    if not possible_tickets:
        return None

    # Primeiro qualidade, depois menor numero de jogos.
    # Em igualdade, privilegia a odd mais próxima de 1.50.
    possible_tickets.sort(
        key=lambda ticket: (
            ticket["quality"],
            -ticket["games"],
            -abs(ticket["odd"] - MIN_COMBINED_ODD)
        ),
        reverse=True
    )

    return possible_tickets[0]


# ==================================================
# PREVENIR REPETICOES
# ==================================================

def is_ticket_new(ticket, history):

    used = set(
        history.get("used_fixtures", [])
    )

    for selection in ticket["selections"]:

        if selection["fixture_id"] in used:
            return False

    return True


# ==================================================
# MENSAGEM TELEGRAM
# ==================================================

def build_message(ticket):

    lines = [
        "🟢 <b>ALL GREEN POWER</b>",
        "",
        "🔥 <b>RASPADINHA LIVE</b>",
        "",
        "📊 Seleções aprovadas pelo motor estatístico:",
        ""
    ]

    for index, selection in enumerate(
        ticket["selections"],
        start=1
    ):

        lines.extend([
            f"⚽ <b>JOGO {index}</b>",
            html.escape(selection["name"]),
            f"Resultado: {selection['score']}",
            f"Minuto: {selection['minute']}'",
            f"Mercado: {html.escape(selection['market'])}",
            f"Odd: <b>{selection['odd']:.2f}</b>",
            f"Casa de apostas: {html.escape(selection['bookmaker'])}",
            f"Indicadores: {selection['quality']}/6",
            ""
        ])

    lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        f"🎯 <b>ODD TOTAL: {ticket['odd']:.3f}</b>",
        f"🎮 Jogos: {ticket['games']}/3",
        "━━━━━━━━━━━━━━━━━━",
        "",
        "🧠 ALL GREEN POWER",
        "Seleção automática por critérios estatísticos.",
        "",
        "⚠️ A odd e a probabilidade real podem divergir.",
        "Não existe garantia de acerto. Confirma sempre as odds antes de apostar."
    ])

    return "\n".join(lines)


# ==================================================
# MOTOR PRINCIPAL
# ==================================================

def main():

    print("==============================================")
    print("             ALL GREEN POWER")
    print("==============================================")
    print("Mercado: Futebol ao vivo")
    print("Odd total: 1.50 - 2.20")
    print("Maximo de jogos: 3")
    print("==============================================")

    if not API_KEY:
        raise Exception("FOOTBALL_API_KEY/GOAL_API_KEY em falta.")

    if not BOT_TOKEN:
        raise Exception("TELEGRAM_BOT_TOKEN em falta.")

    if not CHAT_ID:
        raise Exception("TELEGRAM_CHAT_ID em falta.")

    history = load_history()

    # ----------------------------------------------
    # OBTER JOGOS
    # ----------------------------------------------

    matches = get_live_matches()

    print("Jogos ao vivo:", len(matches))

    if not matches:
        print("Sem jogos ao vivo.")
        save_history(history)
        return

    used = set(
        history.get("used_fixtures", [])
    )

    eligible = []

    for match in matches:

        fixture_id = str(match.get("id", ""))

        if not fixture_id or fixture_id == "None":
            continue

        if fixture_id in used:
            continue

        minute = get_match_minute(match)

        if minute is None:
            continue

        if not MIN_MINUTE <= minute <= MAX_MINUTE:
            continue

        period = get_match_period(match)

        if any(
            word in period
            for word in [
                "EXTRA",
                "PENALTY",
                "FINISHED",
                "HALF_TIME"
            ]
        ):
            continue

        eligible.append(match)

    print("Jogos elegiveis:", len(eligible))

    if not eligible:
        print("Nenhum jogo elegivel.")
        save_history(history)
        return

    # ----------------------------------------------
    # ANALISAR ESTATISTICAS E ODDS
    # ----------------------------------------------

    all_candidates = []

    analyzed = 0

    for match in eligible:

        if analyzed >= MAX_MATCHES_TO_ANALYZE:
            break

        fixture_id = str(match["id"])

        home, away = get_team_names(match)

        print(
            "\nA analisar:",
            home,
            "-",
            away
        )

        try:

            stats = get_statistics(fixture_id)

            if stats is None:

                print("Sem estatisticas validas.")
                continue

            quality = analyze_quality(
                match,
                stats
            )

            if quality is None:

                print("Qualidade insuficiente.")

                print("Estatisticas:", stats)

                continue

            print(
                "Qualidade:",
                quality["score"],
                "/6"
            )

            # Consultar odds reais em direto
            odds_data = goal_get(
                f"/fixtures/{fixture_id}/live-odds"
            )

            bookmakers = extract_bookmakers(
                odds_data
            )

            if not bookmakers:

                print("Sem odds ao vivo disponiveis.")
                continue

            candidates = extract_market_candidates(
                fixture_id,
                match,
                quality,
                bookmakers
            )

            if candidates:

                all_candidates.extend(candidates)

                print(
                    "Mercados elegiveis:",
                    len(candidates)
                )

            else:

                print(
                    "Nenhum mercado compativel "
                    "com os criterios."
                )

            analyzed += 1

        except Exception as error:

            print(
                "Erro no jogo:",
                fixture_id,
                str(error)
            )

            # Erros de autenticacao ou acesso às odds
            # devem impedir a emissão de boletins.
            if (
                "403" in str(error)
                or "401" in str(error)
                or "limite de pedidos" in str(error).lower()
            ):
                raise

            continue

    # ----------------------------------------------
    # ESCOLHER MELHORES CANDIDATOS
    # ----------------------------------------------

    candidates = best_candidates_per_match(
        all_candidates
    )

    print("\nCandidatos finais:", len(candidates))

    if not candidates:

        print("Sem selecoes com qualidade suficiente.")
        save_history(history)
        return

    # ----------------------------------------------
    # CONSTRUIR RASPADINHA
    # ----------------------------------------------

    ticket = create_ticket(candidates)

    if ticket is None:

        print(
            "Nenhuma combinacao atinge "
            "a odd total pretendida."
        )

        save_history(history)
        return

    if not is_ticket_new(ticket, history):

        print("Boletim com jogos ja utilizados.")

        save_history(history)
        return

    print("\n==============================================")
    print("BOLETIM ENCONTRADO")
    print("Jogos:", ticket["games"])
    print("Odd total:", ticket["odd"])
    print("Qualidade:", ticket["quality"])
    print("==============================================")

    # ----------------------------------------------
    # ENVIAR PARA TELEGRAM
    # ----------------------------------------------

    message = build_message(ticket)

    send_telegram(message)

    # Só guardar como enviado depois de confirmar
    # que o Telegram aceitou a mensagem.

    for selection in ticket["selections"]:

        history["used_fixtures"].append(
            selection["fixture_id"]
        )

    history["sent_tickets"].append({
        "date": now_iso(),
        "odd": ticket["odd"],
        "games": ticket["games"],
        "quality": ticket["quality"],
        "selections": ticket["selections"],
        "status": "ENVIADO"
    })

    save_history(history)

    print("\nBOLETIM ENVIADO COM SUCESSO.")


# ==================================================
# EXECUCAO
# ==================================================

if __name__ == "__main__":

    try:

        main()

    except Exception as error:

        print("\nERRO GERAL ALL GREEN POWER:")
        print(str(error))

        raise
