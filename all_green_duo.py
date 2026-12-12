"""Bot de golos: +1.5, +2.5 e ambas marcam nos jogos de hoje.

  python bot_golos.py            -> jogos de hoje ainda por comecar
  python bot_golos.py --testar   -> mede o modelo em jogos passados

Modelo: forca de ataque e defesa (casa e fora separados) face a media da liga,
jogos recentes pesam mais, golos esperados -> probabilidades (Poisson).
Dados: football-data.co.uk (gratuito, sem chave).
Telegram: TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID_NANDO / _CHAT / TELEGRAM_CHAT_ID
(opcional: TELEGRAM_CHAT_ID_EXTRA). Sem estas variaveis so mostra no ecra.
"""
import csv, io, math, os, sys, urllib.parse, urllib.request
from datetime import date, datetime
from zoneinfo import ZoneInfo

LIGAS = {"P1": "Portugal", "E0": "Inglaterra", "SP1": "Espanha",
         "I1": "Italia", "D1": "Alemanha", "F1": "Franca"}
BASE = "https://www.football-data.co.uk"
MEIA_VIDA = 180   # dias ate um jogo passar a valer metade
PRUDENCIA = 10    # puxa equipas com poucos jogos para a media
MIN_JOGOS = 5     # jogos em casa (ou fora) necessarios
MERCADOS = ["+1.5 golos", "+2.5 golos", "Ambas marcam"]


def descarregar(url):
    pedido = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(pedido, timeout=30) as r:
        bruto = r.read()
    try:
        texto = bruto.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = bruto.decode("latin-1")
    return list(csv.DictReader(io.StringIO(texto)))


def ler_data(s):
    for f in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s.strip(), f).date()
        except (ValueError, AttributeError):
            pass
    return None


def carregar_liga(liga):
    hoje = date.today()
    ano = hoje.year if hoje.month >= 7 else hoje.year - 1
    jogos = []
    for a in (ano - 1, ano):
        try:
            linhas = descarregar(f"{BASE}/mmz4281/{a % 100:02d}{(a + 1) % 100:02d}/{liga}.csv")
        except OSError as e:
            print(f"Aviso: dados de {LIGAS[liga]} indisponiveis ({e})")
            continue
        for l in linhas:
            try:
                d = ler_data(l["Date"])
                if d:
                    jogos.append((d, l["HomeTeam"], l["AwayTeam"], int(l["FTHG"]), int(l["FTAG"])))
            except (KeyError, ValueError, TypeError):
                continue
    return sorted(jogos)


def golos_esperados(jogos, casa, fora, dia):
    """Devolve (golos esperados casa, golos esperados fora) ou None."""
    total = golos_c = golos_f = 0.0
    c = [0.0, 0.0, 0.0, 0]  # peso, marcados, sofridos, numero (equipa da casa, em casa)
    f = [0.0, 0.0, 0.0, 0]  # o mesmo para a equipa de fora, fora
    for d, h, a, gh, ga in jogos:
        if d >= dia:
            break
        p = 0.5 ** ((dia - d).days / MEIA_VIDA)
        total += p
        golos_c += p * gh
        golos_f += p * ga
        for equipa, t, m, s in ((h == casa, c, gh, ga), (a == fora, f, ga, gh)):
            if equipa:
                t[0] += p
                t[1] += p * m
                t[2] += p * s
                t[3] += 1
    if c[3] < MIN_JOGOS or f[3] < MIN_JOGOS or not golos_c or not golos_f:
        return None
    media_c, media_f = golos_c / total, golos_f / total

    def forca(soma, peso, media):
        return (soma + PRUDENCIA * media) / ((peso + PRUDENCIA) * media)

    lc = media_c * forca(c[1], c[0], media_c) * forca(f[2], f[0], media_c)
    lf = media_f * forca(f[1], f[0], media_f) * forca(c[2], c[0], media_f)
    return lc, lf


def probabilidades(lc, lf):
    """[+1.5, +2.5, ambas marcam] entre 0 e 1."""
    t = lc + lf
    ate1 = math.exp(-t) * (1 + t)
    ate2 = ate1 + math.exp(-t) * t * t / 2
    return [1 - ate1, 1 - ate2, (1 - math.exp(-lc)) * (1 - math.exp(-lf))]


def resultado(gh, ga):
    return [gh + ga >= 2, gh + ga >= 3, gh > 0 and ga > 0]


def env(nome):
    return (os.getenv(nome) or "").strip().strip('"').strip("'")


def enviar(texto):
    print(texto)
    token = env("TELEGRAM_BOT_TOKEN")
    principal = env("TELEGRAM_CHAT_ID_NANDO") or env("TELEGRAM_CHAT_ID_CHAT") or env("TELEGRAM_CHAT_ID")
    chats = [x.strip() for x in [principal] + env("TELEGRAM_CHAT_ID_EXTRA").split(",") if x.strip()]
    if not token or not chats:
        print("\n(Telegram nao configurado: nada foi enviado.)")
        return
    partes, atual = [], ""
    for bloco in texto.split("\n\n"):  # o Telegram limita cada mensagem a 4096 caracteres
        if atual and len(atual) + len(bloco) > 3800:
            partes.append(atual)
            atual = ""
        atual += bloco + "\n\n"
    partes.append(atual)
    for chat in dict.fromkeys(chats):
        for parte in partes:
            dados = urllib.parse.urlencode({"chat_id": chat, "text": parte}).encode()
            try:
                urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", dados, timeout=30)
            except OSError as e:
                print(f"Erro Telegram: {e}")


def hoje_bot():
    agora = datetime.now(ZoneInfo("Europe/Lisbon"))
    cache, lista = {}, []
    for p in descarregar(f"{BASE}/fixtures.csv"):
        liga, dia = p.get("Div"), ler_data(p.get("Date"))
        hora = (p.get("Time") or "").strip()  # hora do Reino Unido = hora de Portugal
        if liga not in LIGAS or dia != agora.date() or (hora and hora <= f"{agora:%H:%M}"):
            continue
        if liga not in cache:
            cache[liga] = carregar_liga(liga)
        jogos = cache[liga]
        esperados = golos_esperados(jogos, p["HomeTeam"], p["AwayTeam"], dia)
        if not esperados:
            continue
        passados = [resultado(j[3], j[4]) for j in jogos]
        linhas = [f"{hora} {p['HomeTeam']} vs {p['AwayTeam']} ({LIGAS[liga]})",
                  f"Golos esperados: {sum(esperados):.2f}"]
        for i, prob in enumerate(probabilidades(*esperados)):
            media = sum(r[i] for r in passados) / len(passados)
            linhas.append(f"{MERCADOS[i]}: {100 * prob:.0f}% (liga {100 * media:.0f}%)")
        lista.append((sum(esperados), "\n".join(linhas)))
    if lista:
        enviar("BOT DE GOLOS - hoje, do jogo com mais golos esperados para o com menos\n\n"
               + "\n\n".join(t for _, t in sorted(lista, reverse=True)))
    else:
        enviar("BOT DE GOLOS: sem jogos por comecar hoje com dados suficientes.")


def testar():
    previsoes = []  # (probabilidades, o que aconteceu)
    for liga in LIGAS:
        jogos = carregar_liga(liga)
        for d, casa, fora, gh, ga in jogos:
            esperados = golos_esperados(jogos, casa, fora, d)  # so usa jogos anteriores
            if esperados:
                previsoes.append((probabilidades(*esperados), resultado(gh, ga)))
    if len(previsoes) < 50:
        print("Sem dados suficientes para testar.")
        return
    n = len(previsoes) // 5
    print(f"Jogos testados: {len(previsoes)}\n")
    for i, nome in enumerate(MERCADOS):
        ordem = sorted(previsoes, key=lambda x: x[0][i], reverse=True)
        topo = ordem[:n]
        previsto = 100 * sum(x[0][i] for x in topo) / n
        real = 100 * sum(x[1][i] for x in topo) / n
        geral = 100 * sum(x[1][i] for x in previsoes) / len(previsoes)
        print(f"{nome}: nos {n} jogos mais fortes previa {previsto:.1f}%, "
              f"aconteceu {real:.1f}% (todos os jogos: {geral:.1f}%)")


if __name__ == "__main__":
    testar() if "--testar" in sys.argv else hoje_bot()
