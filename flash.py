"""Flash infos en temps réel : lit en continu les flux d'une trentaine de médias (France et monde, banques centrales,
crypto, dépôts SEC) et envoie AUSSITÔT sur le bot Telegram des news ce qui peut faire bouger la bourse ou nos titres.

Programme autonome (bibliothèque standard Python 3.9+ uniquement) : il tourne sur GitHub Actions ou sur l'ordinateur
d'Agim, là où les sites d'info sont joignables.

Usage :
  python flash.py --une-fois      un passage (GitHub Actions toutes les 5 à 10 minutes)
  python flash.py --boucle 120    tourne sans fin, un passage toutes les 120 secondes (ordinateur)
  python flash.py --boucle 120 --duree 20700   idem pendant 5 h 45 (GitHub Actions : une tâche dure 6 h au plus)
  python flash.py --essai         un passage sans rien envoyer : affiche ce qui partirait
Premier passage : il apprend ce qui est déjà publié sans rien envoyer (sinon 300 vieux titres partiraient d'un coup).

Telegram : variables TELEGRAM_TOKEN et TELEGRAM_CHAT_ID (secrets GitHub), sinon telegram.json à côté du programme.
Liste suivie : suivi.json à côté du programme (écrit par collecte.py : titres en portefeuille, radar, candidats...).
"""
import hashlib, html, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
PARIS = ZoneInfo("Europe/Paris")
UA = {"User-Agent": "Mozilla/5.0 (veille-news)"}
ESSAI = "--essai" in sys.argv

GN = "https://news.google.com/rss/search?"


def gnews(q, fr=False):
    lang = {"hl": "fr", "gl": "FR", "ceid": "FR:fr"} if fr else {"hl": "en-US", "gl": "US", "ceid": "US:en"}
    return GN + urllib.parse.urlencode(dict(q=q + " when:1h", **lang))


# (nom affiché, url, poids de la source : 2 = officiel / agence de référence, 1 = grand média, 0 = agrégateur)
FLUX = [
    ("Fed", "https://www.federalreserve.gov/feeds/press_all.xml", 2),
    ("BLS", "https://www.bls.gov/feed/bls_latest.rss", 2),
    ("BCE", "https://www.ecb.europa.eu/rss/press.html", 2),
    ("Bloomberg", "https://feeds.bloomberg.com/markets/news.rss", 2),
    ("Bloomberg éco", "https://feeds.bloomberg.com/economics/news.rss", 1),
    ("WSJ Marchés", "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain", 2),
    ("WSJ Monde", "https://feeds.content.dowjones.io/public/rss/RSSWorldNews", 1),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories", 1),
    ("MarketWatch flash", "https://feeds.content.dowjones.io/public/rss/mw_bulletins", 2),
    ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html", 1),
    ("CNBC Marchés", "https://www.cnbc.com/id/20910258/device/rss/rss.html", 1),
    ("CNBC Finance", "https://www.cnbc.com/id/10000664/device/rss/rss.html", 1),
    ("CNBC Tech", "https://www.cnbc.com/id/19854910/device/rss/rss.html", 1),
    ("FT", "https://www.ft.com/markets?format=rss", 2),
    ("Investing.com", "https://www.investing.com/rss/news_25.rss", 0),
    ("Investing.com éco", "https://www.investing.com/rss/news_14.rss", 0),
    ("BFM Bourse", "https://www.bfmtv.com/rss/economie/", 1),
    ("Le Monde éco", "https://www.lemonde.fr/economie/rss_full.xml", 1),
    ("CoinDesk", gnews("site:coindesk.com"), 1),
    # médias français dont le flux direct est fermé : lus via Google Actualités (dernière heure)
    ("Les Echos", gnews("site:lesechos.fr", fr=True), 1),
    ("Boursorama", gnews("site:boursorama.com", fr=True), 1),
    ("Zonebourse", gnews("site:zonebourse.com", fr=True), 1),
    ("La Tribune", gnews("site:latribune.fr", fr=True), 1),
    ("Le Figaro Bourse", gnews("site:lefigaro.fr bourse OR économie", fr=True), 1),
    ("Yahoo Finance", gnews("site:finance.yahoo.com"), 0),
    ("Cointelegraph FR", gnews("site:fr.cointelegraph.com", fr=True), 0),
    # Google Actualités : reprend Reuters, AP, Bloomberg, AFP... sur les sujets clés de la dernière heure
    ("Google Actu (Reuters)", gnews("site:reuters.com (markets OR stocks OR Fed OR economy)"), 2),
    ("Google Actu (Fed)", gnews("Federal Reserve OR Powell OR FOMC"), 1),
    ("Google Actu (BCE)", gnews("BCE OR Lagarde OR \"zone euro\" taux", fr=True), 1),
    ("Google Actu (bourse)", gnews("Wall Street OR CAC 40 OR bourse krach OR chute OR envolée", fr=True), 0),
    ("Google Actu (crypto)", gnews("bitcoin OR crypto plunge OR surge OR SEC"), 0),
    ("Google Actu (géopolitique)", gnews("tariffs OR sanctions OR \"oil prices\" OR China Taiwan OR Iran"), 0),
]

# ------------------------------------------------------------------ importance
MOTS = [  # anglais et français ; (motif, points, étiquette)
    (r"earnings|results|quarterly|revenue|profit|\beps\b|\bbeats?\b|\bmiss(es|ed)?\b|résultats|chiffre d'affaires|"
     r"bénéfice", 3, "résultats"),
    (r"guidance|outlook|forecast|profit warning|\bwarns\b|prévisions|avertissement|objectifs? annuels?", 3,
     "prévisions"),
    (r"acqui|merger|takeover|buyout|\bbid\b|spin-?off|\bipo\b|rachat|fusion|\bopa\b|introduction en bourse|cession",
     3, "opération"),
    (r"downgrade|upgrade|dégrad|relève sa recommandation|abaisse", 2, "analystes"),
    (r"\bceo\b|chief executive|resign|steps down|ousted|démission|directeur général|pdg", 2, "dirigeants"),
    (r"\bsec\b|doj|ftc|antitrust|probe|investigation|lawsuit|sued|\bfined?\b|enquête|amende|plainte|"
     r"commission européenne|bruxelles", 3, "justice / régulateur"),
    (r"\bfda\b|approval|approves|recall|autorisation|rappel", 2, "santé / produit"),
    (r"\bfed\b|fomc|powell|rate (cut|hike|decision)|interest rates?|yields?|taux directeur|taux d'intérêt|"
     r"réserve fédérale", 4, "Fed / taux"),
    (r"rate (cut|hike)s?|raises rates|cuts rates|holds rates|keeps rates|leaves rates|hausse des taux|"
     r"baisse des taux|relève ses taux|abaisse ses taux|maintient ses taux|statu quo", 2, "décision de taux"),
    (r"\d+([.,]\d+)? ?%", 1, "chiffre"),
    (r"\becb\b|\bbce\b|lagarde|\bboj\b|bank of japan|banque du japon|\bboe\b|bank of england|pboc|\bsnb\b", 4,
     "banques centrales"),
    (r"\bcpi\b|\bpce\b|inflation|payrolls|jobs report|unemployment|jobless|\bgdp\b|recession|\bism\b|"
     r"retail sales|chômage|emploi|\bpib\b|récession|croissance économique", 3, "macro"),
    (r"tariff|droits? de douane|sanction|export (curbs|controls|ban)|china|chine|taiwan|taïwan|white house|"
     r"maison blanche|trump|congress|congrès|shutdown|debt ceiling|plafond de la dette|election|élection", 2,
     "politique"),
    (r"\boil\b|crude|pétrole|brent|opec|opep|hormuz|ormuz|\bwar\b|guerre|missile|invasion|ceasefire|cessez-le-feu|"
     r"attack|attaque", 2, "géopolitique / énergie"),
    (r"bitcoin|crypto|ether(eum)?\b|stablecoin|coinbase|binance|\betf\b", 2, "crypto"),
    (r"plunge|soar|surge|tumble|sink|slump|crash|sell-?off|rout|record high|all-time|biggest|plonge|"
     r"s'envole|chute|krach|bondit|dévisse|flambe|record", 3, "forte variation"),
    (r"bankrupt|default|faillite|défaut|bank run|contagion|liquidity crisis|cyberattack|cyberattaque|outage|panne",
     4, "choc"),
    (r"\bai\b|\bia\b|data center|nvidia|openai|anthropic|chips?|puces?|semiconductor|semi-conducteur", 1, "IA / puces"),
]
MOTS = [(re.compile(m, re.I), p, e) for m, p, e in MOTS]
BRUIT = re.compile(
    r"day guide|buffett (once )?(said|says|famously)|buffett a (déclaré|dit)|^(the )?\d+ (biggest|best|worst|key|major)|^les \d+ (plus|principa|meilleur|pire)|(next|coming) \d+ years|\d+ prochaines années|time to buy|est-il temps|il est temps d.acheter|latest (global )?econom(y|ic) news|dernières nouvelles (sur|de) l.économie|worth a (closer )?look|mérit\w* (qu.on s.y|un) (attarde|coup d.œil)|relève (son|l.)objectif|rel[eè]vent (leurs?|l.)objectifs?|(raises|lifts|boosts|hikes) (its |their )?(price )?targets?|decisions taken by the governing council|décisions prises par le conseil des gouverneurs|united energy corp|ecb.s [a-z]+ (says|sees)|ecb policymakers?|ecb officials?|responsables de la bce|gouverneur de la bce|de la bce (estime|voit|juge)|kaasik|kocher|moulin|nagel|villeroy|schnabel|holzmann|ishihara|decision guide|guide de décision|\bpreview\b|^aperçu|contrarian|à contre-courant|the case for|can it (do it )?again|peut-il (le )?refaire|history (says|suggests|shows)|l.histoire (dit|montre|suggère)|retail traders|commerçants de détail|^buy |^achetez|approval rating|cote d.approbation|price target|\$\d+ target|objectif de \d+|phase (1|2|3|i|ii|iii)\b|is the (sell-?off|drop|dip|decline) (over|overdone|a buy)|went too far|allée trop loin|weighs in|peut-il résister|can .{3,40} (withstand|survive)|worst (possible )?time|pire moment|cours action|cotation bourse|actions à suivre|valeurs à suivre|live updates|live blog|price today|prices today|prix (de l.or )?aujourd.hui|guide du jour|should you (buy|sell)|is it (time|too late)|here'?s why|stocks? to (buy|watch|own)|better buy|smarter buy|"
    r"weekly|hebdo|could (rise|jump|soar|surge) (by )?(more than )?\d+%|pourrai(en)?t (augmenter|grimper|bondir) de (plus de )?\d+ ?%|millionaire|retire|social security|dividend stocks|how much|would be worth|top \d|\d+ (stocks|actions) (à|to)|"
    r"faut-il (acheter|vendre)|quelles actions|podcast|newsletter|en direct|live:|watch:|video:|vidéo|"
    r"horoscope|recette|promo|bon plan|sponsored|partenaire|price prediction|prévisions? de prix|seasonal|"
    r"saisonnier|unusual options|options activity|\bvs\.?\b|versus|comparison|comparaison|commentary|"
    r"commentaire|opinion|column|chronique|what to know|what to watch|ce qu.il faut surveiller|week ahead|semaine à venir|ce qu'il faut savoir|morning meeting|à lire sur|"
    r"\([A-Z0-9^.=-]+\.[A-Z]{1,3}\)|\([A-Z]{1,5}\) (stock|share) price|valuation, estimates|analyst estimates|"
    r"stock quote|historical prices|what .* means|ce que .* signifie|^why |[:—–-] (why|pourquoi) |quel potentiel|what potential|^pourquoi |^how |^comment |could .* shape|pourrait façonner|\bh/f\b|figaro emploi|offre d'emploi|recrute|littératie|literacy|\bvideo\b|savings|épargne|apy|retraite|for a \d+-year-old|grant cardone|carte des", re.I)
SEUIL_FLASH = 10         # note minimale pour un flash (relevé le 2 déc. : 149 flashs en 6 h, beaucoup trop)
SEUIL_NUIT = 13          # entre 23 h et 6 h (heure de Paris) : seulement le très fort
MAX_PAR_HEURE = 4        # au-delà, seuls les mieux notés partent
# via Google Actualités : seulement des médias reconnus (sinon des sites inconnus reprennent tout)
SOURCES_OK = {s.lower() for s in [
    "Reuters", "Bloomberg", "Bloomberg.com", "Associated Press", "AP News", "AFP", "CNBC", "The Wall Street Journal",
    "WSJ", "Financial Times", "FT", "MarketWatch", "Barron's", "Investing.com", "Yahoo Finance", "Axios",
    "The New York Times", "The Washington Post", "Politico", "Fortune", "Business Insider", "Nikkei Asia",
    "South China Morning Post", "The Economist", "Les Echos", "Boursorama", "Zonebourse", "Zonebourse Suisse",
    "BFM Bourse", "BFMTV", "La Tribune", "Le Figaro", "Le Figaro Bourse", "Le Monde", "Le Monde.fr", "L'Agefi",
    "agefi.com", "Capital.fr", "Challenges", "Investir", "Les Echos Investir", "CoinDesk", "The Block", "Cointelegraph",
    "Cointelegraph FR", "Decrypt", "Handelsblatt", "Federal Reserve", "European Central Bank"]}
PAYS_MINEURS = re.compile(
    r"peru|brazil|brésil|taiwan raises|taïwan relève|central bank of (china|the republic of china)|\bftse\b|riksbank|sweden|suède|china resources|bank of korea|banque de corée|\bcpc\b|\bdsv\b|\bindia|indigo|britain|british|\buk\b|royaume-uni|britannique|bank of england|\bboe\b|\bgilts?\b|gulf|golfe|sterling|swiss franc|franc suisse|\bsnb\b|\bbns\b|mauritius|\bmaurice\b|pérou|south africa|afrique du sud|nigeria|kenya|ghana|chile|chili|argentin|colombia|colombie|"
    r"philippin|thai|indonesia|indonésie|malaysia|malaisie|thailand|thaïlande|vietnam|pakistan|bangladesh|egypt|égypte|"
    r"new zealand|nouvelle-zélande|czech|tchèque|hungary|hongrie|romania|roumanie|poland|pologne|sri lanka|kazakh|"
    r"\basx\b|australi|canada|canadian|bank of canada|\bindia|\binde\b|\bindien|\brbi\b|rupee|roupie|ringgit|baht|\bpeso|\blira\b|toronto|canadian (home|housing)|canadian dollar|dollar canadien|loonie|aussie dollar|dollar australien|kiwi|"
    r"cuba|bank of russia|russian central bank|russia.s central bank|banque centrale (de )?russ|banque de russie|dangote|uganda|ouganda|zambia|zambie|morocco|maroc|tunisi|algeri|alberta|manitoba", re.I)


def evenements_charge():
    """Grands rendez-vous de la semaine (evenements.json, écrit par Claude le dimanche) : [{"quand", "mots", "titre"}]."""
    try:
        out = []
        for e in json.load(open(os.path.join(HERE, "evenements.json"))):
            t = datetime.fromisoformat(e["quand"]).timestamp()
            out.append(dict(e, t=t, rx=re.compile("|".join(rf"\b{re.escape(m)}\b" for m in e["mots"]), re.I)))
        return out
    except Exception:
        return []


def evenement_en_cours(now):
    """Un rendez-vous dans la fenêtre 2 min avant / 20 min après : mode rapide."""
    return [e for e in evenements_charge() if e["t"] - 120 <= now <= e["t"] + 1200 and not e.get("sec")]


def surveillance_sec(now):
    """Fenêtres « dépôt SEC attendu » (evenements.json : "sec": ["NVDA"], "fin": date) : tickers à scruter."""
    out = set()
    for e in evenements_charge():
        try:
            fin = datetime.fromisoformat(e["fin"]).timestamp() if e.get("fin") else e["t"] + 1200
        except Exception:
            fin = e["t"] + 1200
        if e.get("sec") and e["t"] <= now <= fin:
            out |= set(e["sec"])
    return out


def suivi_charge():
    try:
        return json.load(open(os.path.join(HERE, "suivi.json")))
    except Exception:
        return {}


def motifs_titres(suivi):
    """Repère un titre suivi dans une manchette : par son nom (Nvidia, Micron...) ou son ticker en majuscules."""
    out = []
    for t, v in suivi.items():
        nom = (v.get("nom") or "").split(",")[0]
        nom = re.sub(r"\b(inc\.?|corp\.?|corporation|company|co\.?|ltd|plc|holdings?|group|class [a-z]|"
                     r"\(.*?\)|the)\b", "", nom, flags=re.I).strip(" .,&")
        pats = [rf"\b{re.escape(t)}\b"] if len(t) >= 3 else []
        if len(nom) >= 4:
            pats.append(rf"\b{re.escape(nom)}\b")
        if pats:
            out.append((t, v, re.compile("|".join(pats))))
    return out


RX_SEUIL = re.compile(r"tops|hits|above|crosses|breaks|record|highest since|lowest since|plus haut depuis|"
                      r"plus bas depuis|historique|franchit|dépasse", re.I)
RX_CHIFFRE_CLE = re.compile(r"payrolls|jobs report|nonfarm|\bcpi\b|\bpce\b|\bgdp\b|consumer prices|"
                            r"rapport sur l'emploi|créations d'emplois|prix à la consommation|\bpib\b", re.I)
RX_MILLIARDS = re.compile(r"\$ ?\d+(?:[.,]\d+)? ?(billion|bn|trillion)|\d+(?:[.,]\d+)? ?(milliards?|md)", re.I)
RX_DECISION_BC = re.compile(r"monetary policy decision|fomc statement|federal reserve issues fomc|"
                            r"decisions? de politique monétaire|monetary policy statement|interest rates?", re.I)
RX_GRANDES_FIGURES = re.compile(r"buffett|powell|lagarde|warsh|yellen|bessent|musk|huang|dimon|bezos|zuckerberg|"
                                r"tim cook|altman|nadella|pichai|xi jinping|\bxi\b|putin|poutine|trump|macron", re.I)
RX_DECES = re.compile(r"\bdies\b|\bdied\b|\bdeath\b|décède|décédé|\bmort\b|meurt|passes away|hospitali", re.I)
RX_PCT = re.compile(r"(\d+(?:[.,]\d+)?) ?%")
MACRO = {"Fed / taux", "banques centrales", "macro", "politique", "géopolitique / énergie", "choc", "crypto"}
SOCIETE = {"résultats", "prévisions", "opération", "analystes", "dirigeants", "santé / produit", "justice / régulateur"}


def noter(titre, poids, titres_vus):
    note, et = 0, []
    for rx, p, e in MOTS:
        if rx.search(titre):
            note += p
            et.append(e)
    note += poids
    lies = [(t, v) for t, v, rx in titres_vus if rx.search(titre)]
    if lies:
        note += {1: 6, 2: 4, 3: 3}.get(min(v.get("prio", 3) for _, v in lies), 0)
    if "décision de taux" in et and ("Fed / taux" in et or "banques centrales" in et):
        note += 4                                    # décision d'une banque centrale
    pcts = [float(x.replace(",", ".")) for x in RX_PCT.findall(titre)]
    if pcts and max(pcts) >= 7 and ("crypto" in et or "forte variation" in et):
        note += 3                                    # mouvement de 7 % ou plus
    if RX_SEUIL.search(titre) and ({"Fed / taux", "macro", "crypto", "géopolitique / énergie"} & set(et)):
        note += 2                                    # seuil franchi (taux à 5 %, record...)
    if RX_DECES.search(titre) and RX_GRANDES_FIGURES.search(titre) and not re.search(
            r"father|mother|son of|daughter|wife|husband|brother|sister|\bpère\b|\bmère\b|\bfils\b|\bfille\b|"
            r"épouse|frère|sœur|errol", titre, re.I):
        note += 8                                    # décès ou hospitalisation d'une grande figure
    if RX_CHIFFRE_CLE.search(titre):
        note += 2                                    # publication d'un chiffre clé (emploi, inflation, PIB)
    if "opération" in et and RX_MILLIARDS.search(titre):
        note += 2                                    # opération de plusieurs milliards
    if not lies and (SOCIETE & set(et)) and not (MACRO & set(et)):
        note -= 5                                    # société que nous ne suivons pas
    return note, et, lies


# ------------------------------------------------------------------ lecture des flux
def lire(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def articles(nom, url, poids):
    raw = lire(url)
    root = ET.fromstring(raw)
    out = []
    ns = {"a": "http://www.w3.org/2005/Atom"}
    items = root.findall(".//item") or root.findall(".//a:entry", ns)
    for it in items[:40]:
        g = lambda tag: (it.findtext(tag) or it.findtext("a:" + tag, namespaces=ns) or "").strip()
        titre = html.unescape(re.sub(r"<[^>]+>", "", g("title")))
        lien = g("link") or (it.find("a:link", ns).get("href") if it.find("a:link", ns) is not None else "")
        quand = g("pubDate") or g("published") or g("updated")
        try:
            ts = parsedate_to_datetime(quand).timestamp()
        except Exception:
            try:
                ts = datetime.fromisoformat(quand.replace("Z", "+00:00")).timestamp()
            except Exception:
                ts = time.time()
        source = nom
        if nom.startswith("Google Actu"):                    # « Titre - Reuters » : on garde le vrai média
            m = re.match(r"(.*\S)\s+[-–—|]\s+([^-–—|]{2,60})$", titre.replace("\xa0", " "))
            if m:
                titre, source = m.group(1).strip(), m.group(2).strip()
        elif "news.google." in url:                          # flux média lu via Google News : on retire « - Média »
            titre = re.sub(r"\s+[-–—|]\s+[^-–—|]{2,40}$", "", titre.replace("\xa0", " ")).strip()
        if titre:
            out.append({"titre": titre, "lien": lien, "heure": ts, "source": source, "flux": nom, "poids": poids})
    return out


MOTS_FR = set("le la les des du de un une et est sont pour sur dans avec par au aux ce cette qui que pas plus "
              "ses son sa leur selon après face hausse baisse bourse taux".split())


def est_francais(txt):
    mots = re.findall(r"[a-zà-ÿ']+", txt.lower())
    return bool(mots) and sum(m in MOTS_FR for m in mots) / len(mots) >= 0.12


def traduire(txt, strict=False):
    """Traduction en français des manchettes étrangères : Google Traduction, sinon MyMemory, sinon l'original."""
    if est_francais(txt):
        return txt
    essais = [
        ("https://translate.googleapis.com/translate_a/single?" + urllib.parse.urlencode(
            {"client": "gtx", "sl": "auto", "tl": "fr", "dt": "t", "q": txt}),
         lambda d: "".join(p[0] for p in d[0] if p and p[0])),
        ("https://clients5.google.com/translate_a/t?" + urllib.parse.urlencode(
            {"client": "dict-chrome-ex", "sl": "auto", "tl": "fr", "q": txt}),
         lambda d: d[0] if isinstance(d[0], str) else d[0][0]),
        ("https://api.mymemory.translated.net/get?" + urllib.parse.urlencode({"q": txt[:450], "langpair": "en|fr"}),
         lambda d: d["responseData"]["translatedText"]),
    ]
    essais += [
        ("https://translate.google.com/m?" + urllib.parse.urlencode({"sl": "auto", "tl": "fr", "q": txt}),
         "html"),
        ("https://lingva.ml/api/v1/auto/fr/" + urllib.parse.quote(txt, safe=""),
         lambda d: d["translation"]),
    ]
    echecs = []
    for tour in range(2):                                    # 2 tours : Google limite parfois quelques secondes
        for url, extraire in essais:
            try:
                brut = lire(url)
                if extraire == "html":
                    m = re.search(r'class="result-container">(.*?)</div>', brut.decode("utf-8", "replace"), re.S)
                    out = html.unescape(m.group(1)).strip() if m else ""
                else:
                    out = html.unescape(extraire(json.loads(brut))).strip()
                if out and out.lower() != txt.lower() and "MYMEMORY WARNING" not in out:
                    return out
                echecs.append(url.split("/")[2] + " (vide)")
            except Exception as e:
                echecs.append(f"{url.split('/')[2]} ({type(e).__name__} {getattr(e, 'code', '')})".strip())
        time.sleep(4)
    print("  ! traduction échouée : " + ", ".join(echecs[:len(essais)]))
    return None if strict else txt


def cle(titre):
    return {w for w in re.findall(r"[a-zà-ÿ0-9]{4,}", titre.lower())}


# ------------------------------------------------------------------ Telegram
def tg_config():
    if os.environ.get("TELEGRAM_TOKEN"):
        return {"token": os.environ["TELEGRAM_TOKEN"], "chat_id": os.environ.get("TELEGRAM_CHAT_ID")}
    try:
        return json.load(open(os.path.join(HERE, "telegram.json")))
    except Exception:
        return None


def envoyer(texte):
    if ESSAI:
        print("----- (essai, non envoyé)\n" + texte)
        return True
    cfg = tg_config()
    if not cfg or not cfg.get("chat_id") or not cfg.get("token"):
        print("Telegram non configuré : secret TELEGRAM_TOKEN ou TELEGRAM_CHAT_ID manquant")
        return False
    data = urllib.parse.urlencode({"chat_id": cfg["chat_id"], "text": texte, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    for _ in range(3):
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{cfg['token']}/sendMessage", data=data, timeout=30)
            return True
        except urllib.error.HTTPError as err:
            if err.code == 429:
                time.sleep(15)
                continue
            try:
                desc = json.loads(err.read()).get("description", "")
            except Exception:
                desc = ""
            cfg_tok = cfg["token"]
            print("Telegram :", err.code, desc, f"(jeton de {len(cfg_tok)} caractères ; chat_id de {len(str(cfg['chat_id']))} caractères)")
            return False
        except Exception:
            time.sleep(5)
    return False


# ------------------------------------------------------------------ dépôts officiels des positions (SEC)
FORMS = {"10-Q": "rapport trimestriel (10-Q)", "10-K": "rapport annuel (10-K)", "8-K": "communiqué officiel (8-K)",
         "NT 10-Q": "avis de retard du rapport trimestriel (NT 10-Q)", "NT 10-K": "avis de retard du rapport annuel",
         "10-Q/A": "rapport trimestriel corrigé", "10-K/A": "rapport annuel corrigé", "8-K/A": "8-K corrigé",
         "SC 13D": "prise de participation importante (13D)", "DEF 14A": "convocation d'assemblée"}
ITEMS = {"1.01": "accord important", "1.03": "faillite", "2.01": "acquisition ou cession", "2.02": "résultats",
         "2.05": "restructuration", "2.06": "dépréciation", "3.01": "avis de radiation ou de non-conformité de la Bourse",
         "4.01": "changement d'auditeur", "4.02": "comptes antérieurs à ne plus utiliser", "5.02": "dirigeants",
         "7.01": "communication", "8.01": "autre événement"}


def depots_sec(suivi, etat, now, seulement=None):
    """Nouveaux dépôts SEC des positions réelles (priorité 1) : flash immédiat."""
    vus = etat.setdefault("sec_vus", {})
    premier = not vus
    out = []
    for t, v in suivi.items():
        if v.get("prio") != 1 or not v.get("cik") or (seulement and t not in seulement):
            continue
        try:
            req = urllib.request.Request(f"https://data.sec.gov/submissions/CIK{int(v['cik']):010d}.json",
                                         headers={"User-Agent": "TradingAlertsResearch research-bot@example.com"})
            with urllib.request.urlopen(req, timeout=20) as r:
                rec = json.loads(r.read())["filings"]["recent"]
        except Exception:
            continue
        for i in range(min(15, len(rec["form"]))):
            acc, form = rec["accessionNumber"][i], rec["form"][i]
            if acc in vus:
                continue
            vus[acc] = now
            if premier or form not in FORMS:
                continue
            items = [ITEMS.get(x, x) for x in (rec["items"][i] or "").split(",") if x and x not in ("9.01",)]
            lien = (f"https://www.sec.gov/Archives/edgar/data/{int(v['cik'])}/{acc.replace('-', '')}/"
                    f"{rec['primaryDocument'][i]}")
            out.append({"acc": acc, "titre": f"{t} : {FORMS[form]} déposé à la SEC" + (f" ({', '.join(items)})" if items else ""),
                        "lien": lien, "source": "SEC", "tickers": [t], "pourquoi": v.get("pourquoi", "")})
    etat["sec_vus"] = {k: x for k, x in vus.items() if now - x < 60 * 86400}
    return out


def envoyer_depots(depots, etat, now):
    for d in depots:
        ok_sec = envoyer(f"⚡ 🔴 <b>{html.escape(d['titre'])}</b>\n"
                         f"SEC · {datetime.fromtimestamp(now, PARIS):%H h %M} · 🎯 <b>{html.escape(d['tickers'][0])}</b> "
                         f"({html.escape(d['pourquoi'])}) · <a href=\"{html.escape(d['lien'])}\">lire</a>")
        print(f"  ⚡ [SEC] {d['titre']}" + ("" if ok_sec else " (échec d'envoi, nouvel essai au prochain passage)"))
        if not ok_sec:
            etat["sec_vus"].pop(d["acc"], None)


def veille_sec_rapide(tickers):
    """Échéance d'un dépôt attendu (ex. 10-Q en retard) : EDGAR interrogé toutes les 30 s pour ces titres."""
    etat_path = os.path.join(HERE, "flash_etat.json")
    try:
        etat = json.load(open(etat_path))
    except Exception:
        return
    if not etat.get("sec_vus"):
        return
    now = time.time()
    envoyer_depots(depots_sec(suivi_charge(), etat, now, seulement=set(tickers)), etat, now)
    json.dump(etat, open(etat_path, "w"))


# ------------------------------------------------------------------ un passage
def passage():
    etat_path = os.path.join(HERE, "flash_etat.json")
    try:
        etat = json.load(open(etat_path))
    except Exception:
        etat = {"vus": {}, "envoyes": [], "premier": True}
    now = time.time()
    suivi = suivi_charge()
    tv = motifs_titres(suivi)
    nouveaux, erreurs = [], []
    pause_google = etat.setdefault("pause_google", {})
    for nom, url, poids in FLUX:
        google = url.startswith(GN)
        if google and now < pause_google.get(nom, 0):
            continue                                  # Google Actualités : une lecture toutes les 10 min au plus
        try:
            if google:
                pause_google[nom] = now + 600
            for a in articles(nom, url, poids):
                h = hashlib.sha1((a["titre"].lower()).encode()).hexdigest()[:16]
                if h in etat["vus"] or now - a["heure"] > 6 * 3600:
                    etat["vus"].setdefault(h, now)
                    continue
                etat["vus"][h] = now
                a["id"] = h
                nouveaux.append(a)
        except Exception as err:
            if google:                                # Google limite les lectures : on patiente 30 min
                pause_google[nom] = now + 1800
            erreurs.append(f"{nom} ({type(err).__name__}{' ' + str(err.code) if hasattr(err, 'code') else ''})")
    # confirmation croisée : même sujet repris par plusieurs médias dans les 2 dernières heures
    recents = etat.setdefault("recents", [])
    recents = [r for r in recents if now - r["t"] < 2 * 3600]
    flashs = []
    en_cours = evenement_en_cours(now)
    for a in nouveaux:
        if BRUIT.search(a["titre"]):
            continue
        k = cle(a["titre"])
        reprises = sum(1 for r in recents if k and len(k & set(r["k"])) / max(1, len(k | set(r["k"]))) >= 0.4)
        recents.append({"t": now, "k": sorted(k)})
        if a["flux"].startswith("Google Actu") and a["source"].lower() not in SOURCES_OK:
            continue
        note, et, lies = noter(a["titre"], a["poids"], tv)
        evt = next((e for e in en_cours if e["rx"].search(a["titre"]) and a["heure"] >= e["t"] - 300), None)
        if evt:
            note += 6                                  # le chiffre ou la décision attendus viennent de tomber
            et = et + ["rendez-vous : " + evt["titre"]]
        note += min(3, reprises)
        if PAYS_MINEURS.search(a["titre"]) and not lies:
            continue                                   # économie secondaire sans lien avec nos titres
        # même titre suivi déjà « flashé » dans les 4 dernières heures : il faut un fait nettement plus fort
        sujets = [t for t, _ in lies] + (["BTC"] if re.search(r"bitcoin|\bbtc\b|crypto", a["titre"], re.I) else []) \
            + (["BUFFETT"] if re.search(r"buffett|berkshire", a["titre"], re.I) else []) \
            + (["EMPLOI"] if re.search(r"payroll|jobs? (report|data)|nonfarm|emploi|unemployment|chômage|jobless",
                                       a["titre"], re.I) else []) \
            + (["FED"] if re.search(r"\bfed\b|fomc|powell|warsh|réserve fédérale", a["titre"], re.I) else []) \
            + (["BOJ"] if re.search(r"\bboj\b|bank of japan|banque du japon|ueda", a["titre"], re.I) else []) \
            + (["BCE"] if re.search(r"\becb\b|\bbce\b|lagarde", a["titre"], re.I) else [])
        a["sujets"] = sujets
        decision = "décision de taux" in et or any(x.startswith("rendez-vous") for x in et) or (a["flux"] in ("Fed", "BCE") and RX_DECISION_BC.search(a["titre"]))
        if decision and sujets and note < 20 and any(t in e.get("tickers", []) for t in sujets for e in etat["envoyes"]
                                                     if now - e["t"] < 3 * 3600):
            continue                                  # décision déjà annoncée : pas de 2e, 3e flash sur la même
        if not decision and any(t in e.get("tickers", []) for t in sujets for e in etat["envoyes"]
                                if now - e["t"] < 4 * 3600):
            note -= 3
            if note < 16:                             # même titre déjà « flashé » : seulement un fait majeur
                continue
        if a["flux"] in ("Fed", "BCE") and RX_DECISION_BC.search(a["titre"]):
            note = max(note, SEUIL_FLASH + 3)                   # décision de politique monétaire officielle
        deja = any(k and len(k & set(e["k"])) / max(1, len(k | set(e["k"]))) >= 0.4 for e in etat["envoyes"])
        heure_paris = datetime.fromtimestamp(now, PARIS).hour
        seuil = SEUIL_NUIT if (heure_paris >= 23 or heure_paris < 6) else SEUIL_FLASH
        if note >= seuil and not deja:
            a.update(note=note, etiquettes=et, lies=lies, k=sorted(k))
            flashs.append(a)
    etat["recents"] = recents[-800:]
    etat["vus"] = {h: t for h, t in etat["vus"].items() if now - t < 3 * 86400}
    premier = etat.get("premier")
    etat["premier"] = False
    # un même sujet dans plusieurs flux pendant ce passage : un seul flash (le mieux noté)
    # titres non traduits au passage précédent (traducteurs saturés) : on réessaie pendant 40 min
    for f in etat.pop("a_traduire", []):
        if now - f.get("vu_t", now) < 2400 and not any(f["k"] == g.get("k") for g in flashs):
            flashs.append(f)
    flashs.sort(key=lambda x: -x["note"])
    uniques = []
    for f in flashs:
        if not any(len(set(f["k"]) & set(u["k"])) / max(1, len(set(f["k"]) | set(u["k"]))) >= 0.4 for u in uniques):
            uniques.append(f)
    envoyer_depots(depots_sec(suivi, etat, now), etat, now)   # dépôts officiels : envoyés tout de suite, hors filtre
    if premier:
        print(f"premier passage : {len(nouveaux)} titres appris, rien envoyé"
              + (f" ; flux en erreur : {', '.join(erreurs)}" if erreurs else " ; tous les flux répondent"))
        json.dump(etat, open(etat_path, "w"))
        return
    derniere_heure = [e for e in etat["envoyes"] if now - e["t"] < 3600]
    place = max(0, MAX_PAR_HEURE - len(derniere_heure))
    messages = []
    choisis = []
    for f in uniques:
        if len(choisis) >= place:
            break
        if set(f.get("sujets", [])) & {t for c in choisis for t in c.get("sujets", [])} \
                and "décision de taux" not in f.get("etiquettes", []):
            continue                                  # même sujet déjà choisi dans ce passage
        f["titre_fr"] = traduire(f["titre"], strict=True)
        if f["titre_fr"] is None:                     # jamais de flash en anglais : on retentera au passage suivant
            f.setdefault("vu_t", now)
            etat.setdefault("a_traduire", []).append(f)
            continue
        kf = cle(f["titre_fr"])               # anti-doublon en français, toutes langues confondues
        if any(kf and len(kf & set(e.get("kf", []))) / max(1, len(kf | set(e.get("kf", [])))) >= 0.3
               for e in etat["envoyes"] + [{"kf": c["kf"]} for c in choisis]):
            continue
        f["kf"] = sorted(kf)
        choisis.append(f)
    uniques = choisis
    for f in uniques:
        heure = datetime.fromtimestamp(f["heure"], PARIS).strftime("%H h %M")
        titre_fr = f["titre_fr"]
        niveau = "🔴" if f["note"] >= SEUIL_FLASH + 3 or "décision de taux" in f.get("etiquettes", []) else "🟠"
        tick = ", ".join(f"{t}" for t, _ in f["lies"])
        lignes = [f"{niveau} <b>{html.escape(titre_fr)}</b>"]
        info = f"{html.escape(f['source'])} · {heure}"
        if tick:
            pourquoi = "; ".join(sorted({v.get('pourquoi', '') for _, v in f["lies"]} - {""}))
            info += f" · 🎯 <b>{html.escape(tick)}</b>" + (f" ({html.escape(pourquoi)})" if pourquoi else "")
        lignes.append(info + (f' · <a href="{html.escape(f["lien"])}">lire</a>' if f["lien"] else ""))
        messages.append("\n".join(lignes))
        etat["envoyes"].append({"t": now, "k": f["k"], "kf": f["kf"], "titre": f["titre"], "source": f["source"],
                                "tickers": f.get("sujets", [t for t, _ in f["lies"]])})
    ok = True
    if messages:
        if len(messages) <= place:
            ok = all([envoyer("⚡ " + m) for m in messages])
        else:
            blocs, cur = [], f"⚡ <b>{len(messages)} infos importantes en même temps</b>"
            for m in messages:                   # découpe par info entière (limite Telegram : 4096 caractères)
                if len(cur) + len(m) > 3500:
                    blocs.append(cur)
                    cur = "⚡ <b>(suite)</b>"
                cur += "\n\n" + m
            blocs.append(cur)
            ok = all([envoyer(b) for b in blocs])
    if not ok:                                   # échec Telegram : on retentera au prochain passage
        etat["envoyes"] = [e for e in etat["envoyes"] if e["t"] != now]
        for f in uniques:
            for h in [f["id"]]:
                etat["vus"].pop(h, None)
    etat["envoyes"] = [e for e in etat["envoyes"] if now - e["t"] < 2 * 86400]
    json.dump(etat, open(etat_path, "w"))
    with open(os.path.join(HERE, "flash_journal.csv"), "a") as j:
        for f in uniques:
            j.write(f"{datetime.fromtimestamp(now, PARIS):%Y-%m-%d %H:%M},{f['note']},{f['source']!r},"
                    f"{' '.join(t for t, _ in f['lies'])},{f['titre']!r}\n")
    for f in uniques:
        print(f"  ⚡ [{f['note']}] {f['source']} : {f.get('titre_fr', f['titre'])[:140]}")
    print(f"{datetime.now(PARIS):%H:%M} : {len(nouveaux)} nouveaux titres, {len(uniques)} flash(s)"
          + (f" ; flux en erreur : {', '.join(erreurs)}" if erreurs else ""))


if __name__ == "__main__":
    if "--boucle" in sys.argv:
        pause = int(sys.argv[sys.argv.index("--boucle") + 1])
        duree = int(sys.argv[sys.argv.index("--duree") + 1]) if "--duree" in sys.argv else 10 ** 9
        fin = time.time() + duree
        while time.time() < fin:
            try:
                passage()
            except Exception as err:
                print("erreur :", err)
            attente = time.time() + (15 if evenement_en_cours(time.time()) else pause)   # mode rapide autour d'un rendez-vous
            while time.time() < attente:
                sec = surveillance_sec(time.time())
                if sec:
                    try:
                        veille_sec_rapide(sec)
                    except Exception as err:
                        print("erreur veille SEC :", err)
                time.sleep(max(0, min(30, attente - time.time())))
    else:
        passage()
