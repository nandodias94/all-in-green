"""Bot de analise: taxa de conversao e probabilidades (sem odds).

Uso:
  python bot_conversao.py            -> analisa os jogos de hoje ainda por comecar
  python bot_conversao.py btts       -> entradas de hoje so num mercado
                                        (casa, empate, fora, btts, over15)
  (sem argumento, no terminal, pergunta o mercado; no GitHub usa a variavel MERCADO)
  python bot_conversao.py --testar   -> mede o acerto do metodo em jogos passados

Telegram: TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID_NANDO / TELEGRAM_CHAT_ID_CHAT /
TELEGRAM_CHAT_ID (opcional: TELEGRAM_CHAT_ID_EXTRA, separados por virgulas).
Estado (evita repetidos): STATE_FILE; no GitHub tambem GITHUB_TOKEN, GITHUB_REPOSITORY, GITHUB_BRANCH.
Dados: football-data.co.uk (gratuito, sem key).
"""
import base64, csv, io, json, os, sys, urllib.error, urllib.parse, urllib.request
from datetime import date, datetime
from zoneinfo import ZoneInfo

LIGAS = {"P1": "Portugal", "E0": "Inglaterra", "SP1": "Espanha",
         "I1": "Italia", "D1": "Alemanha", "F1": "Franca"}
N_JOGOS = 10          # ultimos jogos de cada equipa
MINIMO = float(os.getenv("MIN_SIGNAL_PROBABILITY") or 55)  # filtro dos sinais (%)
BASE = "https://www.football-data.co.uk"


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


def epocas():
    hoje = date.today()
    ano = hoje.year if hoje.month >= 7 else hoje.year - 1
    return [f"{a % 100:02d}{(a + 1) % 100:02d}" for a in (ano - 1, ano)]


def carregar_liga(liga):
    jogos = []
    for ep in epocas():
        try:
            linhas = descarregar(f"{BASE}/mmz4281/{ep}/{liga}.csv")
        except Exception as e:
            print(f"Aviso: {liga} {ep} indisponivel ({e})")
            continue
        for l in linhas:
            try:
                jogos.append({
                    "data": ler_data(l["Date"]), "casa": l["HomeTeam"], "fora": l["AwayTeam"],
                    "gc": int(l["FTHG"]), "gf": int(l["FTAG"]),
                    "rc": int(l["HST"]), "rf": int(l["AST"])})
            except (KeyError, ValueError, TypeError):
                continue  # linha sem dados completos
    return sorted((j for j in jogos if j["data"]), key=lambda j: j["data"])


def forma(jogos, equipa, antes_de):
    ult = [j for j in jogos if j["data"] < antes_de and equipa in (j["casa"], j["fora"])][-N_JOGOS:]
    if len(ult) < N_JOGOS:
        return None
    v = e = d = golos = remates = marca = sofre = mais15 = 0
    for j in ult:
        em_casa = j["casa"] == equipa
        marcados, sofridos = (j["gc"], j["gf"]) if em_casa else (j["gf"], j["gc"])
        golos += marcados
        marca += marcados > 0
        sofre += sofridos > 0
        mais15 += marcados + sofridos >= 2
        remates += j["rc"] if em_casa else j["rf"]
        v += marcados > sofridos
        e += marcados == sofridos
        d += marcados < sofridos
    n = len(ult)
    return {"v": 100 * v / n, "e": 100 * e / n, "d": 100 * d / n,
            "marca": marca / n, "sofre": sofre / n, "mais15": 100 * mais15 / n,
            "conv": 100 * golos / remates if remates else 0}


def nivel(c):
    return "excelente" if c > 30 else "bom" if c >= 20 else "medio" if c >= 10 else "fraco"


def probabilidades(c, f):
    """Formula do video: (casa, empate, fora) em %."""
    return (c["v"] + f["d"]) / 2, (c["e"] + f["e"]) / 2, (f["v"] + c["d"]) / 2


def mercados(c, f):
    p1, px, p2 = probabilidades(c, f)
    ambas = 100 * ((c["marca"] + f["sofre"]) / 2) * ((f["marca"] + c["sofre"]) / 2)
    return [("Vitoria casa", p1), ("Empate", px), ("Vitoria fora", p2),
            ("Ambas marcam", ambas), ("Mais de 1.5 golos", (c["mais15"] + f["mais15"]) / 2)]


def relatorio(liga, casa, fora, hora, c, f):
    """Devolve a mensagem, ou None se nenhum mercado passar o filtro."""
    todos = mercados(c, f)[3:]  # so "ambas marcam" e "mais de 1.5 golos"
    sinais = [f"{nome} {p:.0f}%" for nome, p in todos if p >= MINIMO]
    if not sinais:
        return None
    linhas = [f"{LIGAS[liga]} | {hora or 'hora por confirmar'}", f"{casa} vs {fora}",
              f"Conversao: {casa} {c['conv']:.0f}% ({nivel(c['conv'])}), "
              f"{fora} {f['conv']:.0f}% ({nivel(f['conv'])})", ""]
    linhas += [f"{nome}: {p:.0f}%" for nome, p in todos]
    linhas += ["", f"SINAIS (>= {MINIMO:.0f}%): " + " | ".join(sinais)]
    return "\n".join(linhas)


def env(nome):
    return (os.getenv(nome) or "").strip().strip('"').strip("'")


def destinos():
    principal = env("TELEGRAM_CHAT_ID_NANDO") or env("TELEGRAM_CHAT_ID_CHAT") or env("TELEGRAM_CHAT_ID")
    extra = [x.strip() for x in env("TELEGRAM_CHAT_ID_EXTRA").split(",")]
    return list(dict.fromkeys(x for x in [principal] + extra if x))


def enviar(texto):
    """Envia para todos os chats. Devolve True so se todos receberem."""
    print(texto, end="\n\n")
    ok = True
    for chat in destinos():
        dados = urllib.parse.urlencode({"chat_id": chat, "text": texto}).encode()
        try:
            urllib.request.urlopen(
                f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/sendMessage", dados, timeout=30)
        except OSError as e:
            print(f"Erro Telegram: {e}")
            ok = False
    return ok


def ficheiro_estado():
    return env("STATE_FILE") or "bot_conversao_state.json"


def ler_estado():
    try:
        with open(ficheiro_estado(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def guardar_estado(estado):
    texto = json.dumps(estado, ensure_ascii=False, indent=2)
    with open(ficheiro_estado(), "w", encoding="utf-8") as f:
        f.write(texto)
    token, repo = env("GITHUB_TOKEN"), env("GITHUB_REPOSITORY")
    if not token or not repo:
        return
    ramo = env("GITHUB_BRANCH") or "main"
    url = f"https://api.github.com/repos/{repo}/contents/{ficheiro_estado()}"
    cab = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    corpo = {"message": "Atualiza estado do bot", "branch": ramo,
             "content": base64.b64encode(texto.encode()).decode()}
    try:
        try:
            pedido = urllib.request.Request(f"{url}?ref={urllib.parse.quote(ramo)}", headers=cab)
            with urllib.request.urlopen(pedido, timeout=20) as r:
                corpo["sha"] = json.load(r)["sha"]
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        pedido = urllib.request.Request(url, json.dumps(corpo).encode(), cab, method="PUT")
        urllib.request.urlopen(pedido, timeout=20)
    except OSError as e:
        print(f"Aviso: estado nao guardado no GitHub ({e})")


CHAVES = {"casa": 0, "empate": 1, "fora": 2, "btts": 3, "over15": 4}


def escolher_mercado():
    args = [a.lower() for a in sys.argv[1:]]
    escolha = args[0] if args else env("MERCADO").lower()
    if not escolha and sys.stdin.isatty():
        escolha = input("Mercado (casa, empate, fora, btts, over15; Enter = btts + over15): ").strip().lower()
    if escolha in ("", "todos"):
        return None
    if escolha not in CHAVES:
        sys.exit(f"Mercado desconhecido: {escolha}. Usa: {', '.join(CHAVES)} ou todos.")
    return CHAVES[escolha]


def jogos_de_hoje():
    """Jogos de hoje ainda por comecar, com a forma das duas equipas."""
    agora = datetime.now(ZoneInfo("Europe/Lisbon"))
    cache = {}
    for p in descarregar(f"{BASE}/fixtures.csv"):
        liga, data = p.get("Div"), ler_data(p.get("Date"))
        hora = (p.get("Time") or "").strip()  # hora do Reino Unido = hora de Portugal
        if liga not in LIGAS or data != agora.date() or (hora and hora <= f"{agora:%H:%M}"):
            continue
        if liga not in cache:
            cache[liga] = carregar_liga(liga)
        casa, fora = p["HomeTeam"], p["AwayTeam"]
        c, f = forma(cache[liga], casa, data), forma(cache[liga], fora, data)
        if c and f:
            yield liga, casa, fora, hora, c, f


def entradas(indice):
    """Uma unica mensagem com as entradas de hoje num mercado."""
    lista = []
    nomes = ["Vitoria casa", "Empate", "Vitoria fora", "Ambas marcam", "Mais de 1.5 golos"]
    nome = nomes[indice]
    for liga, casa, fora, hora, c, f in jogos_de_hoje():
        prob = mercados(c, f)[indice][1]
        if prob >= MINIMO:
            lista.append((prob, f"{hora} {casa} vs {fora} ({LIGAS[liga]}): {prob:.0f}%"))
    linhas = [t for _, t in sorted(lista, reverse=True)][:30]
    corpo = "\n".join(linhas) or f"Sem entradas hoje com {MINIMO:.0f}% ou mais."
    texto = f"Entradas de hoje: {nome}\n\n{corpo}"
    if env("TELEGRAM_BOT_TOKEN") and destinos():
        enviar(texto)
    else:
        print(texto)


def analisar():
    if not env("TELEGRAM_BOT_TOKEN") or not destinos():
        sys.exit("Faltam TELEGRAM_BOT_TOKEN e um TELEGRAM_CHAT_ID.")
    hoje = datetime.now(ZoneInfo("Europe/Lisbon")).date()
    estado, total, vistos = ler_estado(), 0, 0
    for liga, casa, fora, hora, c, f in jogos_de_hoje():
        vistos += 1
        chave = f"{hoje}:{liga}:{casa}-{fora}"
        if chave in estado:
            continue
        mensagem = relatorio(liga, casa, fora, hora, c, f)
        if mensagem and enviar(mensagem):
            estado[chave] = str(hoje)
            total += 1
    guardar_estado(dict(list(estado.items())[-1000:]))
    print(f"Jogos analisados: {vistos} | enviados: {total}")
    if not total:
        enviar(f"Bot a funcionar. Jogos de hoje por comecar: {vistos}. "
               f"Nenhum sinal novo com {MINIMO:.0f}% ou mais.")


def testar():
    total = certos = casa_ganha = 0
    stats = {}  # mercado -> [sinais, sinais certos, vezes que aconteceu]
    for liga in LIGAS:
        jogos = carregar_liga(liga)
        for j in jogos:
            c, f = forma(jogos, j["casa"], j["data"]), forma(jogos, j["fora"], j["data"])
            if not (c and f):
                continue
            p = probabilidades(c, f)
            real = 0 if j["gc"] > j["gf"] else 1 if j["gc"] == j["gf"] else 2
            total += 1
            certos += p.index(max(p)) == real
            casa_ganha += real == 0
            aconteceu = [real == 0, real == 1, real == 2,
                         j["gc"] > 0 and j["gf"] > 0, j["gc"] + j["gf"] >= 2]
            for (nome, prob), sim in zip(mercados(c, f), aconteceu):
                t = stats.setdefault(nome, [0, 0, 0])
                t[2] += sim
                if prob >= MINIMO:
                    t[0] += 1
                    t[1] += sim
    if total:
        print(f"Jogos testados: {total}")
        print(f"Acerto do metodo: {100 * certos / total:.1f}%")
        print(f"Apostar sempre na equipa da casa: {100 * casa_ganha / total:.1f}%")
        print(f"\nSinais >= {MINIMO:.0f}% por mercado (acerto do sinal | frequencia em todos os jogos):")
        for nome, (sinais, certo, geral) in stats.items():
            acerto = f"{100 * certo / sinais:.1f}%" if sinais else "-"
            print(f"{nome}: {sinais} sinais, {acerto} | {100 * geral / total:.1f}%")
    else:
        print("Sem dados suficientes para testar.")


if __name__ == "__main__":
    if "--testar" in sys.argv:
        testar()
    else:
        mercado = escolher_mercado()
        analisar() if mercado is None else entradas(mercado)
