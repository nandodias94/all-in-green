
import os
import json
import logging
import requests

API_BASE = "https://api.goal-api.com/v1"
API_KEY = (
    os.getenv("GOAL_API_KEY")
    or os.getenv("FOOTBALL_API_KEY")
    or os.getenv("API_KEY")
    or ""
).strip()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

def get(endpoint):
    r = requests.get(
        API_BASE + endpoint,
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Accept": "application/json"
        },
        timeout=25
    )
    r.raise_for_status()
    return r.json()

def executar():
    if not API_KEY:
        raise RuntimeError("GOAL_API_KEY não configurada.")

    print("ALL GREEN - DIAGNOSTICO DE ESTATISTICAS")

    resposta = get("/fixtures/live")
    data = resposta.get("data", [])

    if isinstance(data, dict):
        jogos = next(
            (data[k] for k in ("fixtures", "matches", "items", "results")
             if isinstance(data.get(k), list)),
            []
        )
    else:
        jogos = data if isinstance(data, list) else []

    print("Jogos LIVE:", len(jogos))

    consultados = 0

    for jogo in jogos:
        if not isinstance(jogo, dict):
            continue

        fid = jogo.get("id") or jogo.get("fixtureId") or jogo.get("matchId")
        if not fid:
            continue

        casa = jogo.get("homeTeamName", "Casa")
        fora = jogo.get("awayTeamName", "Fora")

        try:
            stats = get(f"/fixtures/{fid}/statistics")
            consultados += 1

            dados = stats.get("data", {})
            disponivel = (
                isinstance(dados, dict)
                and dados.get("hasStatistics") is True
            )

            print(
                f"Jogo {consultados}: {casa} - {fora} | "
                f"Estatísticas: {'SIM' if disponivel else 'NÃO'}"
            )

            if disponivel:
                print("\nESTATISTICAS ENCONTRADAS")
                print("ID:", fid)

                amostra = json.dumps(
                    stats,
                    ensure_ascii=False,
                    indent=2
                )
                print(amostra[:1500])
                print("\nDIAGNOSTICO CONCLUIDO")
                return

            if consultados >= 5:
                break

        except Exception as erro:
            print("Erro no jogo", fid, ":", str(erro)[:200])

            consultados += 1
            if consultados >= 5:
                break

    print("\nNão foram encontradas estatísticas disponíveis.")
    print("Jogos consultados:", consultados)

if __name__ == "__main__":
    executar()
