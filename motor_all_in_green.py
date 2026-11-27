
import os
import json
import re
import html
import base64
import requests

from datetime import datetime, timezone

# ==================================================
# ALL GREEN POWER
# FUTEBOL AO VIVO
# ANALISA TODOS OS JOGOS ELEGIVEIS
# SELECIONA OS 3 MELHORES
# SEM CONSULTA DE ODDS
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

MAX_GAMES = 3

MIN_MINUTE = 20
MAX_MINUTE = 80

MIN_QUALITY_SCORE = 4

MAX_SCORE_DIFFERENCE = 1

MIN_DANGEROUS_ATTACKS = 25
MIN_SHOTS_TARGET = 2
MIN_TOTAL_SHOTS = 8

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
        raise Exception("GOAL API: acesso recusado ao endpoint.")

    if response.status_code == 429:
        raise Exception("GOAL API: limite de pedidos atingido.")

    response.raise_for_status()

    result = response.json()

    if isinstance(result, dict):

        if result.get("success") is False:
            raise Exception(str(result))

        return result.get("data", [])

    return result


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

    if isinstance(data, dict):

        match_data = data.get("match", {})

        if isinstance(match_data, dict):

            stats = match_data.get("fullTime")

            if isinstance(stats, list):
                return stats

        stats = data.get("fullTime")

        if isinstance(stats, list):
            return stats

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
# MERCADOS SUGERIDOS
# SEM CONSULTAR ODDS
# ==================================================

def suggest_markets(quality):

    markets = []

    home_score = quality["home_score"]
    away_score = quality["away_score"]

    total_goals = home_score + away_score

    over_line = total_goals + 0.5

    markets.append(
        f"Mais de {over_line:.1f} golos"
    )

    if (
        (home_score > 0 and away_score == 0)
        or
        (away_score > 0 and home_score == 0)
    ):

        markets.append(
            "Ambas marcam - SIM"
        )

    return markets


# ==================================================
# CRIAR CANDIDATOS
# ==================================================

def create_candidate(fixture_id, match, quality, stats):

    home_name, away_name = get_team_names(match)

    markets = suggest_markets(quality)

    return {
        "fixture_id": str(fixture_id),
        "name": f"{home_name} - {away_name}",
        "markets": markets,
        "quality": quality["score"],
        "minute": quality["minute"],
        "score": (
            f"{quality['home_score']}-"
            f"{quality['away_score']}"
        ),
        "dangerous": stats["dangerous"],
        "target": stats["target"],
        "shots": stats["shots"],
        "reasons": quality["reasons"]
    }


# ==================================================
# ESCOLHER OS MELHORES JOGOS
# ==================================================

def candidate_ranking(item):

    return (
        item["quality"],
        item["target"],
        item["dangerous"],
        item["shots"]
    )


def select_best_candidates(candidates):

    candidates.sort(
        key=candidate_ranking,
        reverse=True
    )

    return candidates[:MAX_GAMES]


# ==================================================
# ESCOLHER O MELHOR MERCADO DE CADA JOGO
# ==================================================

def select_best_market(candidate):

    markets = candidate.get("markets", [])

    if not markets:
        return None

    for market in markets:

        if market.startswith("Mais de"):
            return market

    return markets[0]


def explain_best_choice(candidate):

    reasons = []

    reasons.append(
        f"Qualidade estatistica de {candidate['quality']}/6"
    )

    reasons.append(
        f"{candidate['target']:.0f} remates enquadrados"
    )

    reasons.append(
        f"{candidate['dangerous']:.0f} ataques perigosos"
    )

    reasons.append(
        f"{candidate['shots']:.0f} remates totais"
    )

    return reasons


# ==================================================
# TOP 3 MELHORES ESCOLHAS
# ==================================================

def get_top_selections(candidates):

    ranked = sorted(
        candidates,
        key=candidate_ranking,
        reverse=True
    )

    top_selections = []

    for candidate in ranked[:MAX_GAMES]:

        market = select_best_market(candidate)

        if not market:
            continue

        top_selections.append({
            "fixture_id": candidate["fixture_id"],
            "name": candidate["name"],
            "market": market,
            "quality": candidate["quality"],
            "minute": candidate["minute"],
            "score": candidate["score"],
            "reasons": explain_best_choice(candidate),
            "target": candidate["target"],
            "dangerous": candidate["dangerous"],
            "shots": candidate["shots"]
        })

    return top_selections


# ==================================================
# PREVENIR REPETICOES
# ==================================================

def is_ticket_new(candidates, history):

    used = set(
        history.get("used_fixtures", [])
    )

    for candidate in candidates:

        if candidate["fixture_id"] in used:
            return False

    return True


# ==================================================
# MENSAGEM TELEGRAM
# ==================================================

def build_message(candidates):

    top = get_top_selections(candidates)

    lines = [
        "🟢 <b>ALL GREEN POWER</b>",
        "",
        "🔥 <b>BOLETIM LIVE</b>",
        "",
        "📊 Jogos aprovados pelo motor estatistico:",
        ""
    ]

    # BOLETIM COMPLETO

    for index, selection in enumerate(
        candidates,
        start=1
    ):

        lines.extend([
            f"⚽ <b>JOGO {index}</b>",
            html.escape(selection["name"]),
            f"Resultado: {selection['score']}",
            f"Minuto: {selection['minute']}'",
            "Mercados sugeridos:"
        ])

        for market in selection["markets"]:

            lines.append(
                f"• {html.escape(market)}"
            )

        lines.extend([
            f"Indicadores: <b>{selection['quality']}/6</b>",
            f"Ataques perigosos: {selection['dangerous']:.0f}",
            f"Remates enquadrados: {selection['target']:.0f}",
            f"Total de remates: {selection['shots']:.0f}",
            ""
        ])

    # TOP 3 MELHORES ESCOLHAS

    lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        "🏆 <b>TOP 3 MELHORES ESCOLHAS</b>",
        "━━━━━━━━━━━━━━━━━━",
        ""
    ])

    for index, selection in enumerate(
        top,
        start=1
    ):

        lines.extend([
            f"🎯 <b>{index}.ª ESCOLHA</b>",
            html.escape(selection["name"]),
            f"Resultado: {selection['score']}",
            f"Minuto: {selection['minute']}'",
            f"Mercado escolhido: <b>{html.escape(selection['market'])}</b>",
            f"Qualidade: <b>{selection['quality']}/6</b>",
            "",
            "🧠 <b>Porque foi selecionada:</b>"
        ])

        for reason in selection["reasons"]:

            lines.append(
                f"• {html.escape(reason)}"
            )

        lines.append("")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        f"🎮 <b>Jogos no boletim: {len(candidates)}/3</b>",
        f"🏆 <b>Melhores escolhas: {len(top)}/3</b>",
        "━━━━━━━━━━━━━━━━━━",
        "",
        "🧠 ALL GREEN POWER",
        "Selecao automatica por criterios estatisticos.",
        "",
        "ℹ️ As odds nao sao consultadas pelo bot.",
        "Confirma as odds e avalia o risco antes de apostar.",
        "⚠️ Nao existe garantia de acerto.",
        "",
        "Nota: a classificacao reflete os indicadores observados,",
        "nao uma probabilidade de acerto comprovada."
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
    print("Consulta de odds: DESATIVADA")
    print("Analise: TODOS OS JOGOS ELEGIVEIS")
    print("Maximo de jogos no boletim:", MAX_GAMES)
    print("Qualidade minima:", MIN_QUALITY_SCORE, "/6")
    print("Melhores escolhas: TOP 3")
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

    print("Jogos ao vivo recebidos pela API:", len(matches))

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
    # ANALISAR TODOS OS JOGOS ELEGIVEIS
    # ----------------------------------------------

    all_candidates = []
    analyzed = 0
    failed = 0

    for match in eligible:

        fixture_id = str(match["id"])

        home, away = get_team_names(match)

        print(
            f"\nA analisar jogo {analyzed + 1}/{len(eligible)}:",
            home,
            "-",
            away
        )

        try:

            stats = get_statistics(fixture_id)

            if stats is None:

                print("Sem estatisticas validas.")
                analyzed += 1
                failed += 1
                continue

            quality = analyze_quality(
                match,
                stats
            )

            if quality is None:

                print("Qualidade insuficiente.")
                print("Estatisticas:", stats)

                analyzed += 1
                continue

            print(
                "Qualidade:",
                quality["score"],
                "/6"
            )

            candidate = create_candidate(
                fixture_id,
                match,
                quality,
                stats
            )

            all_candidates.append(candidate)

            print(
                "Mercados sugeridos:",
                candidate["markets"]
            )

            analyzed += 1

        except Exception as error:

            print(
                "Erro no jogo:",
                fixture_id,
                str(error)
            )

            analyzed += 1
            failed += 1
            continue

    # ----------------------------------------------
    # RESUMO DA ANALISE
    # ----------------------------------------------

    print("\n==============================================")
    print("RESUMO DA ANALISE")
    print("==============================================")
    print("Jogos elegiveis:", len(eligible))
    print("Jogos analisados:", analyzed)
    print("Falhas/sem estatisticas:", failed)
    print("Jogos aprovados:", len(all_candidates))
    print("==============================================")

    # ----------------------------------------------
    # ESCOLHER OS 3 MELHORES
    # ----------------------------------------------

    candidates = select_best_candidates(
        all_candidates
    )

    print(
        "\nJogos selecionados para o boletim:",
        len(candidates)
    )

    if not candidates:

        print("Sem selecoes com qualidade suficiente.")
        save_history(history)
        return

    # ----------------------------------------------
    # IDENTIFICAR TOP 3
    # ----------------------------------------------

    top = get_top_selections(candidates)

    print("\nTOP 3 MELHORES ESCOLHAS:")

    for index, selection in enumerate(
        top,
        start=1
    ):

        print(
            f"{index}.",
            selection["name"],
            "|",
            selection["market"],
            "|",
            selection["quality"],
            "/6"
        )

    # ----------------------------------------------
    # PREVENIR REPETICOES
    # ----------------------------------------------

    if not is_ticket_new(candidates, history):

        print("Boletim com jogos ja utilizados.")
        save_history(history)
        return

    print("\n==============================================")
    print("BOLETIM ENCONTRADO")
    print("Jogos:", len(candidates))
    print("TOP escolhas:", len(top))
    print("==============================================")

    # ----------------------------------------------
    # ENVIAR PARA TELEGRAM
    # ----------------------------------------------

    message = build_message(candidates)

    send_telegram(message)

    # Guardar apenas depois do envio confirmado.

    for selection in candidates:

        history["used_fixtures"].append(
            selection["fixture_id"]
        )

    history["sent_tickets"].append({
        "date": now_iso(),
        "games": len(candidates),
        "eligible_games": len(eligible),
        "analyzed_games": analyzed,
        "top_selections": top,
        "selections": candidates,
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
