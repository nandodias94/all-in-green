
import os
import re
import html
import requests

from datetime import datetime, timezone

# ==================================================
# ALL GREEN - RANKING LIVE
# FUTEBOL AO VIVO
# POTENCIAL DE MAIS UM GOLO
# SEM BOLETINS, MULTIPLAS OU ODDS
# ==================================================

BASE_URL = "https://api.goal-api.com/v1"

API_KEY = (
    os.getenv("FOOTBALL_API_KEY")
    or os.getenv("GOAL_API_KEY", "")
).strip()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

REQUEST_TIMEOUT = 20

# ==================================================
# CONFIGURACAO DO RANKING
# ==================================================

MIN_MINUTE = 15
MAX_MINUTE = 85

MIN_POTENTIAL = 7.0
MAX_RANKED_GAMES = 10

# ==================================================
# CABECALHOS
# ==================================================

HEADERS = {
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json"
}


# ==================================================
# TEMPO
# ==================================================

def now_utc():
    return datetime.now(timezone.utc)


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

        return result.get("data", result)

    return result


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


def send_long_message(message):

    max_length = 3900

    if len(message) <= max_length:
        send_telegram(message)
        return

    chunks = []
    current = ""

    for line in message.split("\n"):

        candidate = current + line + "\n"

        if len(candidate) > max_length and current:

            chunks.append(current)
            current = line + "\n"

        else:
            current = candidate

    if current:
        chunks.append(current)

    for chunk in chunks:
        send_telegram(chunk)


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
            str(value)
            .replace("%", "")
            .replace(",", ".")
            .strip()
        )

    except (ValueError, TypeError):
        return 0


# ==================================================
# RESULTADO
# ==================================================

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
# MINUTO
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


# ==================================================
# PERIODO
# ==================================================

def get_match_period(match):

    return str(
        match.get("matchPeriod", "")
    ).upper()


def is_valid_live_period(match):

    period = get_match_period(match)

    excluded = [
        "EXTRA",
        "PENALTY",
        "FINISHED",
        "HALF_TIME",
        "HALFTIME",
        "AFTER",
        "POSTPONED",
        "CANCELLED"
    ]

    return not any(
        word in period
        for word in excluded
    )


# ==================================================
# EQUIPAS
# ==================================================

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
# NORMALIZAR NOMES DAS ESTATISTICAS
# ==================================================

def normalize_stat_name(value):

    return re.sub(
        r"[^a-z]",
        "",
        str(value).lower()
    )


# ==================================================
# EXTRAIR ESTATISTICAS DA API
# ==================================================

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


# ==================================================
# OBTER ESTATISTICAS DE UM JOGO
# ==================================================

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
    corners = 0

    found_dangerous = False
    found_target = False
    found_shots = False
    found_corners = False

    for item in stats_list:

        name = normalize_stat_name(
            item.get(
                "type",
                item.get(
                    "name",
                    item.get("statistic", "")
                )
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
            found_dangerous = True

        elif (
            "shotsontarget" in name
            or "shotsongoal" in name
        ):

            target = total
            found_target = True

        elif "shotsofftarget" in name:

            off_target = total

        elif name in ["totalshots", "shots"]:

            total_shots = total
            found_shots = True

        elif (
            "corner" in name
            and "firsthalf" not in name
            and "1sthalf" not in name
        ):

            corners = total
            found_corners = True

    if not found_shots:

        total_shots = target + off_target

    has_data = any([
        found_dangerous,
        found_target,
        found_shots,
        found_corners
    ])

    return {
        "dangerous": dangerous,
        "target": target,
        "off_target": off_target,
        "shots": total_shots,
        "corners": corners,
        "has_data": has_data
    }


# ==================================================
# CALCULAR INDICE DE POTENCIAL
# ==================================================

def calculate_potential(match, stats):

    minute = get_match_minute(match)

    home_score, away_score = get_score(match)

    difference = abs(home_score - away_score)

    # 1. REMATES ENQUADRADOS - MAXIMO 3 PONTOS

    target_points = min(
        stats["target"] / 6,
        1
    ) * 3

    # 2. REMATES TOTAIS - MAXIMO 2 PONTOS

    shots_points = min(
        stats["shots"] / 15,
        1
    ) * 2

    # 3. ATAQUES PERIGOSOS - MAXIMO 1.5 PONTOS

    dangerous_points = min(
        stats["dangerous"] / 60,
        1
    ) * 1.5

    # 4. CANTOS - MAXIMO 1 PONTO

    corners_points = min(
        stats["corners"] / 10,
        1
    ) * 1

    # 5. MINUTO DO JOGO - MAXIMO 1.5 PONTOS

    if 50 <= minute <= 78:
        minute_points = 1.5

    elif 40 <= minute < 50 or 79 <= minute <= 82:
        minute_points = 1.0

    elif 30 <= minute < 40 or 83 <= minute <= 85:
        minute_points = 0.5

    else:
        minute_points = 0.25

    # 6. CONTEXTO DO RESULTADO - MAXIMO 1 PONTO

    if difference == 0:
        result_points = 1.0

    elif difference == 1:
        result_points = 0.8

    elif difference == 2:
        result_points = 0.5

    elif difference == 3:
        result_points = 0.25

    else:
        result_points = 0.0

    # SOMA FINAL

    total = (
        target_points
        + shots_points
        + dangerous_points
        + corners_points
        + minute_points
        + result_points
    )

    total = min(round(total, 2), 10)

    return {
        "potential": total,
        "minute": minute,
        "home_score": home_score,
        "away_score": away_score,
        "target_points": round(target_points, 2),
        "shots_points": round(shots_points, 2),
        "dangerous_points": round(dangerous_points, 2),
        "corners_points": round(corners_points, 2),
        "minute_points": round(minute_points, 2),
        "result_points": round(result_points, 2)
    }


# ==================================================
# CLASSIFICACAO DO POTENCIAL
# ==================================================

def get_potential_label(potential):

    if potential >= 9.0:
        return "MUITO ALTO 🔥"

    elif potential >= 8.0:
        return "ALTO 🟢"

    elif potential >= 7.0:
        return "INTERESSANTE 🟡"

    return "ABAIXO DO LIMITE"


# ==================================================
# CRIAR CANDIDATO
# ==================================================

def create_candidate(match, stats):

    fixture_id = str(match.get("id", ""))

    home, away = get_team_names(match)

    quality = calculate_potential(
        match,
        stats
    )

    return {
        "fixture_id": fixture_id,
        "name": f"{home} - {away}",
        "minute": quality["minute"],
        "score": (
            f"{quality['home_score']}-"
            f"{quality['away_score']}"
        ),
        "potential": quality["potential"],
        "label": get_potential_label(
            quality["potential"]
        ),
        "dangerous": stats["dangerous"],
        "target": stats["target"],
        "shots": stats["shots"],
        "corners": stats["corners"],
        "details": quality
    }


# ==================================================
# ORDENAR RANKING
# ==================================================

def ranking_key(item):

    return (
        item["potential"],
        item["target"],
        item["shots"],
        item["dangerous"],
        item["corners"]
    )


def rank_candidates(candidates):

    # FILTRO MINIMO DE 7.0/10

    approved = [
        item for item in candidates
        if item["potential"] >= MIN_POTENTIAL
    ]

    ranked = sorted(
        approved,
        key=ranking_key,
        reverse=True
    )

    return ranked[:MAX_RANKED_GAMES]


# ==================================================
# MENSAGEM QUANDO NAO HA JOGOS APROVADOS
# ==================================================

def build_no_signals_message(total_live, total_analyzed):

    now = now_utc().strftime("%H:%M UTC")

    return (
        "🟢 <b>ALL GREEN — RANKING LIVE</b>\n\n"
        f"🕒 Atualizado: {now}\n"
        f"⚽ Jogos ao vivo recebidos: {total_live}\n"
        f"📊 Jogos analisados: {total_analyzed}\n\n"
        "🔍 <b>Nenhum jogo aprovado neste momento.</b>\n\n"
        f"O índice mínimo exigido é "
        f"<b>{MIN_POTENTIAL:.1f}/10</b>.\n\n"
        "Não foram encontrados jogos com indicadores "
        "suficientes para entrar no ranking.\n\n"
        "🧠 O ALL GREEN mantém-se seletivo e "
        "não apresenta jogos abaixo do limite.\n\n"
        "🟢 <b>ALL GREEN</b>"
    )


# ==================================================
# CONSTRUIR MENSAGEM TELEGRAM
# ==================================================

def build_ranking_message(ranked, total_live, total_analyzed):

    now = now_utc().strftime("%H:%M UTC")

    lines = [
        "🟢 <b>ALL GREEN — RANKING LIVE</b>",
        "",
        f"🕒 Atualizado: {now}",
        f"⚽ Jogos ao vivo recebidos: {total_live}",
        f"📊 Jogos analisados: {total_analyzed}",
        f"🎯 Índice mínimo: {MIN_POTENTIAL:.1f}/10",
        "",
        "🏆 <b>JOGOS COM MAIOR POTENCIAL DE MAIS UM GOLO</b>",
        "",
        "━━━━━━━━━━━━━━━━━━"
    ]

    for index, item in enumerate(ranked, start=1):

        if index == 1:
            position = "🥇 1.º"
        elif index == 2:
            position = "🥈 2.º"
        elif index == 3:
            position = "🥉 3.º"
        else:
            position = f"🔹 {index}.º"

        lines.extend([
            "",
            f"<b>{position} LUGAR</b>",
            f"⚽ <b>{html.escape(item['name'])}</b>",
            f"Resultado: <b>{item['score']}</b>",
            f"Minuto: {item['minute']}'",
            "",
            f"🟢 Índice de potencial: <b>{item['potential']:.2f}/10</b>",
            f"📊 Classificação: <b>{item['label']}</b>",
            "",
            f"🎯 Remates enquadrados: {item['target']:.0f}",
            f"⚽ Remates totais: {item['shots']:.0f}",
            f"🔥 Ataques perigosos: {item['dangerous']:.0f}",
            f"🚩 Cantos: {item['corners']:.0f}",
            "",
            "━━━━━━━━━━━━━━━━━━"
        ])

    lines.extend([
        "",
        "🧠 <b>CLASSIFICACAO</b>",
        "🔥 9,0 a 10,0 — Potencial muito alto",
        "🟢 8,0 a 8,9 — Potencial alto",
        "🟡 7,0 a 7,9 — Potencial interessante",
        "",
        "São apresentados apenas jogos com índice",
        "igual ou superior a 7,0/10.",
        "",
        "⚠️ O índice é uma pontuação estatística,",
        "não uma percentagem de probabilidade real.",
        "Não existe garantia de que saia mais um golo.",
        "",
        "🟢 <b>ALL GREEN</b>"
    ])

    return "\n".join(lines)


# ==================================================
# MOTOR PRINCIPAL
# ==================================================

def main():

    print("==============================================")
    print("          ALL GREEN - RANKING LIVE")
    print("==============================================")
    print("Mercado: Futebol ao vivo")
    print("Objetivo: Mais um golo")
    print("Consulta de odds: DESATIVADA")
    print("Minuto minimo:", MIN_MINUTE)
    print("Minuto maximo:", MAX_MINUTE)
    print("Potencial minimo:", MIN_POTENTIAL)
    print("Maximo de jogos:", MAX_RANKED_GAMES)
    print("Boletins e multiplas: DESATIVADOS")
    print("CORNER GREEN: DESATIVADO")
    print("==============================================")

    if not API_KEY:
        raise Exception(
            "FOOTBALL_API_KEY/GOAL_API_KEY em falta."
        )

    if not BOT_TOKEN:
        raise Exception(
            "TELEGRAM_BOT_TOKEN em falta."
        )

    if not CHAT_ID:
        raise Exception(
            "TELEGRAM_CHAT_ID em falta."
        )

    # OBTER JOGOS

    matches = get_live_matches()

    print(
        "\nJogos ao vivo recebidos pela API:",
        len(matches)
    )

    if not matches:

        print("Sem jogos ao vivo.")

        send_telegram(
            "🟢 <b>ALL GREEN — RANKING LIVE</b>\n\n"
            "Neste momento nao existem jogos ao vivo."
        )

        return

    # PREPARAR JOGOS ELEGIVEIS

    eligible = []

    for match in matches:

        fixture_id = str(match.get("id", ""))

        if not fixture_id or fixture_id == "None":
            continue

        minute = get_match_minute(match)

        if minute is None:
            continue

        if not MIN_MINUTE <= minute <= MAX_MINUTE:
            continue

        if not is_valid_live_period(match):
            continue

        eligible.append(match)

    print(
        "Jogos elegiveis para analise:",
        len(eligible)
    )

    if not eligible:

        print("Nenhum jogo dentro da janela de analise.")

        send_telegram(
            "🟢 <b>ALL GREEN — RANKING LIVE</b>\n\n"
            "Neste momento nao existem jogos elegiveis "
            "entre os minutos "
            f"{MIN_MINUTE} e {MAX_MINUTE}."
        )

        return

    # ANALISAR TODOS OS JOGOS

    candidates = []
    analyzed = 0
    failed = 0

    for index, match in enumerate(eligible, start=1):

        fixture_id = str(match["id"])

        home, away = get_team_names(match)

        minute = get_match_minute(match)

        print(
            f"\nA analisar jogo {index}/{len(eligible)}:",
            home,
            "-",
            away,
            "|",
            minute,
            "'"
        )

        try:

            stats = get_statistics(fixture_id)

            if stats is None or not stats["has_data"]:

                print("Sem estatisticas validas.")
                failed += 1
                analyzed += 1
                continue

            candidate = create_candidate(
                match,
                stats
            )

            candidates.append(candidate)

            analyzed += 1

            print(
                "Indice de potencial:",
                candidate["potential"],
                "/10"
            )

            print(
                "Estatisticas:",
                {
                    "dangerous": stats["dangerous"],
                    "target": stats["target"],
                    "shots": stats["shots"],
                    "corners": stats["corners"]
                }
            )

            if candidate["potential"] >= MIN_POTENTIAL:
                print("APROVADO PARA O RANKING.")
            else:
                print("REJEITADO: abaixo de 7.0.")

        except Exception as error:

            print(
                "Erro no jogo:",
                fixture_id,
                str(error)
            )

            failed += 1
            analyzed += 1

    # RESUMO

    print("\n==============================================")
    print("RESUMO DA ANALISE")
    print("==============================================")
    print("Jogos recebidos:", len(matches))
    print("Jogos elegiveis:", len(eligible))
    print("Jogos analisados:", analyzed)
    print("Falhas/sem estatisticas:", failed)
    print("Jogos com dados:", len(candidates))
    print("==============================================")

    # ORDENAR E FILTRAR

    ranked = rank_candidates(candidates)

    print(
        "Jogos aprovados com potencial >= 7.0:",
        len(ranked)
    )

    # SEM JOGOS APROVADOS

    if not ranked:

        print(
            "Nenhum jogo atingiu o potencial minimo de",
            MIN_POTENTIAL
        )

        message = build_no_signals_message(
            len(matches),
            analyzed
        )

        send_telegram(message)

        return

    # MOSTRAR RANKING NO LOG

    print("\n==============================================")
    print("RANKING DE POTENCIAL DE MAIS UM GOLO")
    print("==============================================")

    for index, item in enumerate(ranked, start=1):

        print(
            f"{index}. {item['name']} | "
            f"{item['score']} | "
            f"{item['minute']}' | "
            f"{item['potential']}/10 | "
            f"{item['label']}"
        )

    # ENVIAR RANKING PARA TELEGRAM

    message = build_ranking_message(
        ranked,
        len(matches),
        analyzed
    )

    send_long_message(message)

    print("\nRANKING ENVIADO COM SUCESSO.")


# ==================================================
# EXECUCAO
# ==================================================

if __name__ == "__main__":

    try:

        main()

    except Exception as error:

        print("\nERRO GERAL ALL GREEN:")
        print(str(error))

        raise
