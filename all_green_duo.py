
import os
import json
import logging
import requests

# ============================================================
# ALL GREEN CANTOS V2 - DIAGNOSTICO
# OBJETIVO: DESCOBRIR A ESTRUTURA REAL DAS ESTATISTICAS
# APENAS UMA CONSULTA DE ESTATISTICAS
# ============================================================

API_BASE = "https://api.goal-api.com/v1"

API_KEY = (
    os.getenv("GOAL_API_KEY")
    or os.getenv("FOOTBALL_API_KEY")
    or os.getenv("API_KEY")
    or ""
).strip()

TIMEOUT = 25

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

log = logging.getLogger("ALL_GREEN_DIAGNOSTICO")


def api_get(endpoint):

    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Accept": "application/json"
    }

    resposta = requests.get(
        API_BASE + endpoint,
        headers=headers,
        timeout=TIMEOUT
    )

    resposta.raise_for_status()

    return resposta.json()


def obter_jogos(resposta):

    if isinstance(resposta, list):
        return resposta

    if not isinstance(resposta, dict):
        return []

    data = resposta.get("data", [])

    if isinstance(data, list):
        return data

    if isinstance(data, dict):

        for chave in (
            "fixtures",
            "matches",
            "items",
            "results"
        ):
            if isinstance(data.get(chave), list):
                return data[chave]

    return []


def obter_id(jogo):

    return (
        jogo.get("id")
        or jogo.get("fixtureId")
        or jogo.get("matchId")
    )


def nome_equipa(jogo, lado):

    campos = (
        ("homeTeamName", "home_team_name")
        if lado == "home"
        else ("awayTeamName", "away_team_name")
    )

    for campo in campos:
        if jogo.get(campo):
            return jogo[campo]

    equipa = jogo.get(lado)

    if isinstance(equipa, dict):
        return (
            equipa.get("name")
            or equipa.get("shortName")
            or lado
        )

    return lado


def executar():

    print("\n" + "=" * 55)
    print("       ALL GREEN CANTOS V2 - DIAGNOSTICO")
    print("=" * 55)

    if not API_KEY:
        raise RuntimeError(
            "GOAL_API_KEY não está configurada."
        )

    # 1. Consultar jogos LIVE
    log.info("A consultar jogos LIVE...")

    resposta_live = api_get("/fixtures/live")

    jogos = obter_jogos(resposta_live)

    log.info("Jogos LIVE encontrados: %s", len(jogos))

    if not jogos:
        log.warning("Não existem jogos LIVE para consultar.")
        return

    # 2. Escolher o primeiro jogo com ID
    jogo_escolhido = None

    for jogo in jogos:

        if not isinstance(jogo, dict):
            continue

        fid = obter_id(jogo)

        if fid:
            jogo_escolhido = jogo
            break

    if not jogo_escolhido:
        log.error("Não foi encontrado nenhum ID de jogo.")
        return

    fid = obter_id(jogo_escolhido)

    casa = nome_equipa(jogo_escolhido, "home")
    fora = nome_equipa(jogo_escolhido, "away")

    print("\nJOGO SELECIONADO")
    print("ID:", fid)
    print("Casa:", casa)
    print("Fora:", fora)

    # 3. Fazer apenas UMA consulta de estatísticas
    log.info("A consultar estatísticas do jogo...")

    resposta_stats = api_get(
        f"/fixtures/{fid}/statistics"
    )

    # 4. Mostrar estrutura real da resposta
    print("\n" + "=" * 55)
    print("ESTRUTURA REAL DAS ESTATISTICAS")
    print("=" * 55)

    print("Tipo da resposta:", type(resposta_stats).__name__)

    if isinstance(resposta_stats, dict):
        print(
            "Campos principais:",
            list(resposta_stats.keys())
        )

    print("\nAMOSTRA JSON (máximo 1500 caracteres):")

    amostra = json.dumps(
        resposta_stats,
        ensure_ascii=False,
        indent=2,
        default=str
    )

    print(amostra[:1500])

    if len(amostra) > 1500:
        print("\n[AMOSTRA CORTADA AOS 1500 CARACTERES]")

    print("\n" + "=" * 55)
    print("DIAGNOSTICO CONCLUIDO")
    print("Consultas de estatisticas: 1")
    print("=" * 55)


if __name__ == "__main__":

    try:
        executar()

    except requests.HTTPError as erro:
        log.error("Erro HTTP: %s", erro)

        if erro.response is not None:
            log.error(
                "Resposta: %s",
                erro.response.text[:1000]
            )

        raise

    except Exception:
        log.exception("Erro no diagnóstico.")
        raise
