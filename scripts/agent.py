"""Agent d'alerte stock consoles : detecte, double-verifie, notifie via ntfy.
Aucun contournement d'anti-robot : une source bloquee est journalisee et ignoree.
"""
import hashlib, json, os, re, sys, time, urllib.request

PLAFOND = float(os.environ.get("PLAFOND", "700"))
STATE = "state/seen.json"        # offres deja notifiees
CACHE = "state/cache.json"       # rejets recents : pas de re-verification avant CACHE_TTL
SANTE = "state/sante.json"       # derniere alerte de panne par source
JOURNAL = "state/journal.jsonl"  # nouvelles decisions seulement, lu par la revue Claude
CACHE_TTL = 6 * 3600
UA = "console-stock-alert/1.0 (veille perso, 1 requete par page)"

# Modeles cibles.
# plancher : en dessous, prix suspect -> notification "A VERIFIER" au lieu d'une alerte normale.
MODELES = {
    "PS5 Pro": {"re": r"ps5 ?pro|playstation 5 pro", "plancher": 450},
    "PS5": {"re": r"ps5|playstation ?5", "plancher": 300},
    "Xbox Series X": {"re": r"xbox series x\b|series x\b", "plancher": 300},
}
# Jamais une cible, meme avec le mot "console".
HORS_CIBLE = re.compile(r"series s\b|one x|one s\b|ps4|portal|bon d'achat|\bhors ps5", re.I)
# Accessoires : rejetes sauf si le titre decrit clairement une console (ex. "Console PS5 + 2 manettes").
ACCESSOIRE = re.compile(
    r"manette|dualsense|controller|\bjeu\b|\bgame\b|coque|skin|support|station de charge|casque|"
    r"cam[eé]ra|volant|cl[eé] d'activation|abonnement|carte|\bstand\b|housse|sacoche|c[aâ]ble|"
    r"ventilateur|disque dur|ssd|cover|faceplate|plaque",
    re.I,
)
CONSOLE = re.compile(r"\bconsole\b", re.I)
PRIX_MIN_CONSOLE = 150  # en dessous : forcement un accessoire ou une erreur, rejet direct
VENDEURS_OK = [  # vente directe et reconditionneurs pros uniquement
    "amazon", "fnac", "darty", "boulanger", "micromania", "e.leclerc", "leclerc", "carrefour",
    "auchan", "cdiscount", "playstation", "microsoft", "back market", "backmarket", "rakuten",
    "magasins u", "super u", "hyper u", "intermarch", "cultura", "e-leclerc", "eleclerc",
]
VENDEURS_KO = re.compile(r"particulier|leboncoin|vinted|ebay|marketplace|vendeur partenaire|vendeur tiers|vendu par un tiers", re.I)
RECOND = re.compile(r"reconditionn|refurb|occasion|seconde main|comme neuf|tr[eè]s bon [eé]tat", re.I)


def modele(titre):
    """Renvoie le nom du modele cible, ou None si accessoire / hors cible."""
    if HORS_CIBLE.search(titre) or (ACCESSOIRE.search(titre) and not CONSOLE.search(titre)):
        return None
    for nom, m in MODELES.items():
        if re.search(m["re"], titre, re.I):
            return nom
    return None


def vendeur_ok(vendeur):
    v = (vendeur or "").lower()
    return bool(v) and not VENDEURS_KO.search(v) and any(k in v for k in VENDEURS_OK)


def prix(valeur):
    """'649,99 €' / '649.99' / 649.99 -> 649.99 ; None si illisible."""
    if isinstance(valeur, (int, float)):
        return float(valeur)
    m = re.search(r"\d[\d\s .]*(?:,\d{1,2})?", str(valeur or ""))
    if not m:
        return None
    s = m.group(0).replace(" ", "").replace(" ", "")
    s = s.replace(".", "").replace(",", ".") if "," in s else s
    try:
        return float(s)
    except ValueError:
        return None


def offres_jsonld(html):
    """Offres schema.org (Product + Offer) lues dans les donnees structurees de la page."""
    res = []

    def walk(n, nom=None):
        if isinstance(n, list):
            for x in n:
                walk(x, nom)
        elif isinstance(n, dict):
            nom = n.get("name", nom) if n.get("@type") in ("Product", "ProductGroup") else nom
            if n.get("@type") == "Offer" and n.get("price") is not None:
                seller = n.get("seller")
                res.append({
                    "titre": nom or "",
                    "prix": prix(n.get("price")),
                    "dispo": "instock" in str(n.get("availability", "")).lower(),
                    "vendeur": seller.get("name", "") if isinstance(seller, dict) else str(seller or ""),
                    "etat": str(n.get("itemCondition", "")),
                })
            for v in n.values():
                walk(v, nom)

    for bloc in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            walk(json.loads(bloc))
        except ValueError:
            pass
    return res


def evaluer(cand, verif):
    """Double verification. cand = offre detectee (titre, prix, vendeur, url, etat) ;
    verif = offres relues independamment (offres_jsonld d'une page produit, ou verif_dealabs).
    Renvoie (statut, offre_verifiee, raison) avec statut 'OK', 'A_VERIFIER' ou 'REJET'."""
    nom = modele(cand["titre"])
    if not nom:
        return "REJET", None, "hors cible ou accessoire"
    if VENDEURS_KO.search(cand["titre"]):
        return "REJET", None, "vendeur tiers / marketplace"
    if verif and not any(o["dispo"] for o in verif):  # avant le prix : une page expiree n'affiche plus le prix du deal
        return "REJET", None, "plus en stock (deal expire ou rupture)"
    verif = [o for o in verif if o["prix"] is not None]
    if not verif:
        return "REJET", None, "aucun prix relu (verification impossible)"
    o = min(verif, key=lambda x: abs(x["prix"] - (cand["prix"] or 0)))
    vendeur = o["vendeur"] or cand.get("vendeur", "")
    if cand["prix"] is None or abs(o["prix"] - cand["prix"]) > 0.01:
        return "REJET", None, f"prix discordant ({cand['prix']} vs page {o['prix']})"
    if not o["dispo"]:
        return "REJET", None, "plus en stock (deal expire ou rupture)"
    if o["prix"] < PRIX_MIN_CONSOLE:
        return "REJET", None, f"prix {o['prix']} trop bas pour une console"
    if o["prix"] >= PLAFOND:
        return "REJET", None, f"prix {o['prix']} >= plafond"
    if not vendeur_ok(vendeur):
        return "REJET", None, f"vendeur non autorise ({vendeur or 'inconnu'})"
    recond = bool(RECOND.search(cand["titre"] + " " + cand.get("etat", "") + " " + o["etat"])) or "used" in o["etat"].lower() or "refurb" in o["etat"].lower()
    offre = {**cand, "modele": nom, "prix": o["prix"], "vendeur": vendeur, "recond": recond}
    if o["prix"] < MODELES[nom]["plancher"]:
        return "A_VERIFIER", offre, "prix anormalement bas"
    return "OK", offre, ""


def ntfy(topic, titre, corps, priorite, url=None):
    h = {"Title": titre.encode("ascii", "ignore").decode(), "Priority": priorite, "Tags": "video_game"}
    if url:
        h["Click"] = url
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=corps.encode(), method="POST", headers=h)
    urllib.request.urlopen(req, timeout=20).read()


def notifier(topic, statut, o):
    titre = f"{'A VERIFIER - ' if statut == 'A_VERIFIER' else ''}{o['modele']} a {o['prix']:.2f} EUR"
    corps = (f"{'Reconditionnee' if o['recond'] else 'Neuve'} chez {o['vendeur']}\n{o['titre']}"
             f"\nSource : {o['source']} (prix verifie 2 fois)")
    # urgent = vibration longue meme en mode silencieux selon reglages ntfy
    ntfy(topic, titre, corps, "urgent" if statut == "OK" else "high", o["url"])


def cle(o):
    return hashlib.sha1(f"{o['url']}|{o['prix']:.2f}".encode()).hexdigest()[:16]


def lire(chemin, defaut):
    try:
        with open(chemin) as f:
            return json.load(f)
    except (OSError, ValueError):
        return defaut


def ecrire(chemin, data):
    os.makedirs(os.path.dirname(chemin), exist_ok=True)
    with open(chemin, "w") as f:
        json.dump(data, f, indent=0, sort_keys=True, ensure_ascii=False)


def journaliser(lignes, garder=1000):
    if not lignes:
        return
    os.makedirs(os.path.dirname(JOURNAL), exist_ok=True)
    try:
        with open(JOURNAL) as f:
            anciennes = f.read().splitlines()
    except OSError:
        anciennes = []
    with open(JOURNAL, "w") as f:
        f.write("\n".join((anciennes + [json.dumps(l, ensure_ascii=False) for l in lignes])[-garder:]) + "\n")


def lancer(candidats, verifier, topic, maintenant=None):
    """candidats : offres detectees ; verifier(cand) -> offres relues independamment.
    Un rejet est mis en cache CACHE_TTL : pas de requete de verification d'ici la."""
    now = maintenant or time.time()
    etat, cache = lire(STATE, {}), lire(CACHE, {})
    vues, gardes, journal, envoyes, verifs, echecs = set(), {}, [], 0, 0, 0
    ntfy_muet = False
    for c in candidats:
        k0 = f"{c['url']}|{c.get('prix')}"
        prev = cache.get(k0)
        if prev and now - prev["t"] < CACHE_TTL:
            gardes[k0] = prev
            continue
        verifs += 1
        try:
            statut, o, raison = evaluer(c, verifier(c))
            erreur = False
        except Exception as e:
            statut, o, raison, erreur = "REJET", None, f"verification en erreur ({type(e).__name__})", True
        if not prev or prev["r"] != raison:  # on ne journalise que les changements
            journal.append({"t": time.strftime("%Y-%m-%d %H:%M", time.gmtime(now)), "statut": statut, "source": c.get("source"),
                            "titre": c["titre"][:90], "prix": c.get("prix"), "vendeur": c.get("vendeur"), "raison": raison, "url": c["url"]})
        if statut == "REJET":
            print(f"rejet | {c.get('source')} | {c['titre'][:60]} | {c.get('prix')} | {raison}")
            if not erreur:  # une erreur reseau sera retentee au prochain passage
                gardes[k0] = {"r": raison, "t": now}
            continue
        k = cle(o)
        vues.add(k)
        if k in etat:
            continue
        if ntfy_muet:  # ntfy a deja expire : pas 20 s d'attente par offre (timeout du job), renotifiee au prochain passage
            echecs += 1
            continue
        try:
            notifier(topic, statut, o)
        except Exception as e:  # ntfy indisponible : non memorisee, renotifiee au prochain passage
            echecs += 1
            ntfy_muet = isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError)
            print(f"NOTIF EN ECHEC {type(e).__name__} | {o['modele']} | {o['prix']} | {o['url']}")
            continue
        etat[k] = o["url"]
        envoyes += 1
        print(f"NOTIF {statut} | {o['modele']} | {o['prix']} | {o['vendeur']} | {o['url']}")
    # offre disparue puis revenue = re-notifiee ; cache limite aux offres encore en ligne
    ecrire(STATE, {k: v for k, v in etat.items() if k in vues})
    ecrire(CACHE, gardes)
    journaliser(journal)
    print(f"{len(candidats)} candidats, {verifs} verifications, {envoyes} notification(s)")
    if echecs:  # etat deja sauve ; passage en rouge pour que l'echec se voie dans Actions
        raise RuntimeError(f"{echecs} notification(s) d'offre non envoyee(s)")
    raisons = {}
    for g in gardes.values():
        r = g["r"].split(" (")[0]
        raisons[r] = raisons.get(r, 0) + 1
    return len(candidats), verifs, envoyes, raisons


def sante(topic, source, ok, detail, aujourd_hui=None):
    """Alerte 'agent en panne' : au plus une par jour et par source."""
    jour = aujourd_hui or time.strftime("%Y-%m-%d", time.gmtime())
    s = lire(SANTE, {})
    if ok:  # efface aussi les anciennes cles par recherche ("Leclerc/ps5 console")
        s = {k: v for k, v in s.items() if k != source and not k.startswith(source + "/")}
    elif s.get(source) != jour:
        print(f"PANNE {source} : {detail}")
        try:  # un ntfy indisponible (ex. 429) ne doit pas faire planter tout le passage
            ntfy(topic, f"Agent console en panne : {source}", f"{detail}\nLes autres sources continuent de tourner.", "default",
                 "https://github.com/wasanono/console-stock-alert/actions")
            s[source] = jour
        except Exception as e:  # pas memorise : l'alerte sera retentee au prochain passage
            print(f"alerte panne non envoyee : {type(e).__name__} {str(e)[:100]}")
    ecrire(SANTE, s)


def http(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "fr-FR"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read(3_000_000).decode("utf-8", "replace")


# ---------- Source : Dealabs (flux RSS des groupes, puis relecture de la page du deal) ----------
DEALABS_FLUX = ["playstation-5", "xbox-series-x", "consoles"]


def dealabs_candidats(xml):
    import xml.etree.ElementTree as ET
    res = []
    for it in ET.fromstring(xml).iter("item"):
        m = it.find("{http://www.pepper.com/rss}merchant")
        if m is None:  # namespace inconnu : on cherche par nom local
            m = next((e for e in it if e.tag.endswith("merchant")), None)
        res.append({
            "source": "Dealabs", "titre": it.findtext("title", ""),
            "url": it.findtext("link", "").split("?")[0],
            "prix": prix(m.get("price") if m is not None else None),
            "vendeur": m.get("name", "") if m is not None else "", "etat": "",
        })
    return res


def verif_dealabs(html):
    """Relit la page du deal : prix et enseigne du titre de page, et statut expire."""
    t = re.search(r"<title>(.*?)</title>", html, re.S)
    t = t.group(1) if t else ""
    # Titre Dealabs : "<deal> 549€ chez <enseigne>". Chiffres sans espace, sinon "PlayStation 5 549€" donne 5549.
    p = (re.search(r"(?<![\w.,])(\d+(?:[.,]\d{1,2})?)\s?(?:€|&euro;|\\u20ac)\s*chez", t)
         or re.search(r"(?<![\w.,])(\d+(?:[.,]\d{1,2})?)\s?(?:€|&euro;|\\u20ac)", t))
    v = re.search(r'"merchantName":"([^"]+)"', html)
    expire = re.search(r'"isExpired":(true|false)', html)
    return [{
        "titre": t, "prix": prix(p.group(1)) if p else None,
        "dispo": bool(expire) and expire.group(1) == "false",
        "vendeur": v.group(1) if v else "", "etat": "",
    }]


# ---------- Source : E.Leclerc (page de recherche, puis fiche produit en donnees structurees) ----------
LECLERC_RECHERCHES = ["ps5 console", "xbox series x console"]


def leclerc_candidats(html):
    """Une carte <article> par produit : titre, meilleur prix affiche ("599 € , 99") et "Vendu par X"."""
    res = []
    for bloc in html.split("<article")[1:]:
        lien = re.search(r'href="(/fp/[^"?#]+)', bloc)
        if not lien:
            continue
        titre = re.search(r"<h3[^>]*>(.*?)</h3>", bloc, re.S)
        texte = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", bloc))
        p = re.search(r"(?<![\w.,])(\d{1,4})\s*€\s*,\s*(\d{2})", texte)  # chiffres colles : sinon "Playstation 5 1243 €" donne 51243
        v = re.search(r"Vendu par\s+(.+?)\s+(?:Autres offres|Le produit|$)", texte)
        res.append({
            "source": "Leclerc", "url": "https://www.e.leclerc" + lien.group(1),
            "titre": re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", titre.group(1))).strip() if titre else lien.group(1),
            "prix": prix(f"{p.group(1)},{p.group(2)}") if p else None,
            "vendeur": v.group(1).strip() if v else "", "etat": "",
        })
    return res


def verifier(c):
    if c["source"] == "Dealabs":
        return verif_dealabs(http(c["url"]))
    return offres_jsonld(http(c["url"]))


def collecter(topic):
    """Interroge chaque source ; renvoie aussi les pannes par site (source muette ou plus aucun prix lisible), signalees apres les offres."""
    from urllib.parse import quote_plus
    sources = [(f"Dealabs/{g}", f"https://www.dealabs.com/rss/groupe/{g}", dealabs_candidats) for g in DEALABS_FLUX]
    sources += [(f"Leclerc/{q}", f"https://www.e.leclerc/recherche?q={quote_plus(q)}", leclerc_candidats) for q in LECLERC_RECHERCHES]
    vus, candidats, resume, pannes = set(), [], [], {}
    for nom, url, extraire in sources:
        try:
            items = extraire(http(url))
            lisibles = sum(1 for c in items if c["prix"])
            detail = "" if lisibles else f"{len(items)} offres lues, 0 avec un prix lisible (le site a peut-etre change)"
        except Exception as e:
            items, detail = [], f"source injoignable : {type(e).__name__} {str(e)[:120]}"
        # une alerte par site, pas par recherche : les 2 recherches Leclerc tombent ensemble (403)
        site = nom.split("/")[0]
        pannes[site] = pannes.get(site) or (f"{nom} : {detail}" if detail else "")
        print(f"source {nom} : {len(items)} offres")
        resume.append(f"{nom} : {len(items)} offres" + ("" if any(c["prix"] for c in items) else " (EN PANNE)"))
        for c in items:
            if c["url"] not in vus:
                vus.add(c["url"])
                candidats.append(c)
    # pre-filtre gratuit avant toute requete de verification ; chez Leclerc on ignore les vendeurs tiers des la liste
    # shortcut: chez Leclerc seule l'offre la moins chere de chaque carte est vue ; ajouter la page "autres offres" si besoin
    return [c for c in candidats if modele(c["titre"]) and c["prix"] and PRIX_MIN_CONSOLE <= c["prix"] < PLAFOND
            and (c["source"] != "Leclerc" or vendeur_ok(c["vendeur"]))], resume, pannes


def signaler_pannes(topic, pannes):
    for site, detail in pannes.items():
        sante(topic, site, not detail, detail)


def main():
    topic = os.environ["NTFY_TOPIC"]
    pannes = {}
    try:
        candidats, resume, pannes = collecter(topic)
        n, verifs, envoyes, raisons = lancer(candidats, verifier, topic)
    except Exception as e:
        sante(topic, "agent", False, f"plantage : {type(e).__name__} {str(e)[:150]}")
        raise
    finally:  # offres d'abord : si ntfy limite (429), son quota sert aux offres avant les alertes de panne
        signaler_pannes(topic, pannes)
    sante(topic, "agent", True, "")  # passage reussi : un nouveau plantage le meme jour sera de nouveau signale
    if os.environ.get("RAPPORT") == "true":  # lancement manuel avec l'option rapport : resume meme si rien trouve
        ntfy(topic, f"Passage reel termine : {envoyes} offre(s) notifiee(s)",
             "\n".join(resume + [
                 f"{n} offres de console sous {PLAFOND:.0f} EUR trouvees, {envoyes} notifiee(s)",
                 "Rejets : " + (", ".join(f"{v} {k}" for k, v in sorted(raisons.items(), key=lambda x: -x[1])) or "aucun"),
                 f"{verifs} pages relues ce passage, les autres deja verifiees il y a moins de 6 h"]),
             "low", "https://github.com/wasanono/console-stock-alert/actions")


if __name__ == "__main__" and "--test-notif" not in sys.argv:
    main()

if __name__ == "__main__" and "--test-notif" in sys.argv:
    notifier(os.environ["NTFY_TOPIC"], "OK", {"modele": "TEST", "prix": 0.0, "recond": False,
             "vendeur": "console-stock-alert", "titre": "Notification de test : tout fonctionne.", "source": "test",
             "url": "https://github.com/wasanono/console-stock-alert"})
    print("notification de test envoyee")
