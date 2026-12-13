
import os
import requests

API = "https://api.goal-api.com/v1"
KEY = (
    os.getenv("GOAL_API_KEY")
    or os.getenv("FOOTBALL_API_KEY")
    or os.getenv("API_KEY")
    or ""
).strip()

def get(path):
    r = requests.get(
        API + path,
        headers={
            "Authorization": f"Bearer {KEY}",
            "Accept": "application/json"
        },
        timeout=25
    )
    r.raise_for_status()
    return r.json()

def executar():
    jogos = get("/fixtures/live").get("data", [])

    if isinstance(jogos, dict):
        jogos = jogos.get("fixtures", [])

    for jogo in jogos:
        fid = jogo.get("id") or jogo.get("fixtureId")
        if not fid:
            continue

        resposta = get(f"/fixtures/{fid}/statistics")
        dados = resposta.get("data", {})
        match = dados.get("match", {})

        if dados.get("hasStatistics") is not True:
            continue

        print("\nJOGO:", fid)

        for periodo in ("fullTime", "firstHalf", "secondHalf"):
            lista = match.get(periodo, [])

            print(f"\n{periodo}:")

            for item in lista:
                print(
                    item.get("type"),
                    "| Casa:", item.get("home"),
                    "| Fora:", item.get("away")
                )

        return

    print("Não foram encontradas estatísticas.")

if __name__ == "__main__":
    executar()
