"""Agent d'alerte stock consoles : detecte, double-verifie, notifie via ntfy.
Aucun contournement d'anti-robot : une source bloquee est journalisee et ignoree.
"""
import hashlib, json, os, re, sys, urllib.request

PLAFOND = float(os.environ.get("PLAFOND", "700"))
STATE = "state/seen.json"
UA = "console-stock-alert/1.0 (veille perso, 1 requete par page)"

# Modeles cibles. neuf_ok=False : seule une offre reconditionnee peut passer sous le plafond.
# plancher : en dessous, prix suspect -> notification "A VERIFIER" au lieu d'une alerte normale.
MODELES = {
    "PS5 Pro": {"re": r"ps5 ?pro|playstation 5 pro", "neuf_ok": False, "plancher": 450},
    "PS5": {"re": r"ps5|playstation ?5", "neuf_ok": True, "plancher": 300},
    "Xbox Series X": {"re": r"xbox series x\b|series x\b", "neuf_ok": False, "plancher": 300},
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
    verif = [o for o in verif if o["prix"] is not None]
    if not verif:
        return "REJET", None, "aucun prix relu (verification impossible)"
    o = min(verif, key=lambda x: abs(x["prix"] - (cand["prix"] or 0)))
    vendeur = o["vendeur"] or cand.get("vendeur", "")
    if cand["prix"] is None or abs(o["prix"] - cand["prix"]) > 0.01:
        return "REJET", None, f"prix discordant ({cand['prix']} vs page {o['prix']})"
    if not o["dispo"]:
        return "REJET", None, "pas en stock sur la page"
    if o["prix"] < PRIX_MIN_CONSOLE:
        return "REJET", None, f"prix {o['prix']} trop bas pour une console"
    if o["prix"] >= PLAFOND:
        return "REJET", None, f"prix {o['prix']} >= plafond"
    if not vendeur_ok(vendeur):
        return "REJET", None, f"vendeur non autorise ({vendeur or 'inconnu'})"
    recond = bool(RECOND.search(cand["titre"] + " " + cand.get("etat", "") + " " + o["etat"])) or "used" in o["etat"].lower() or "refurb" in o["etat"].lower()
    if not MODELES[nom]["neuf_ok"] and not recond:
        return "REJET", None, f"{nom} neuve sous le plafond : incoherent"
    offre = {**cand, "modele": nom, "prix": o["prix"], "vendeur": vendeur, "recond": recond}
    if o["prix"] < MODELES[nom]["plancher"]:
        return "A_VERIFIER", offre, "prix anormalement bas"
    return "OK", offre, ""


def notifier(topic, statut, o):
    titre = f"{'A VERIFIER - ' if statut == 'A_VERIFIER' else ''}{o['modele']} a {o['prix']:.2f} EUR"
    corps = (f"{'Reconditionnee' if o['recond'] else 'Neuve'} chez {o['vendeur']}\n{o['titre']}"
             f"\nSource : {o['source']} (prix verifie 2 fois sur la source)")
    req = urllib.request.Request(
        f"https://ntfy.sh/{topic}", data=corps.encode(), method="POST",
        headers={"Title": titre.encode("ascii", "ignore").decode(), "Priority": "high", "Click": o["url"], "Tags": "video_game"},
    )
    urllib.request.urlopen(req, timeout=20).read()


def cle(o):
    return hashlib.sha1(f"{o['url']}|{o['prix']:.2f}".encode()).hexdigest()[:16]


def charger_etat():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def sauver_etat(etat):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(etat, f, indent=0, sort_keys=True)


def lancer(candidats, verifier, topic):
    """candidats : offres detectees ; verifier(cand) -> offres relues independamment."""
    etat, vues, envoyes = charger_etat(), set(), 0
    for c in candidats:
        try:
            statut, o, raison = evaluer(c, verifier(c))
        except Exception as e:
            statut, o, raison = "REJET", None, f"verification en erreur ({type(e).__name__})"
        if statut == "REJET":
            print(f"rejet | {c.get('source')} | {c['titre'][:60]} | {c.get('prix')} | {raison}")
            continue
        k = cle(o)
        vues.add(k)
        if k in etat:
            continue
        notifier(topic, statut, o)
        etat[k] = o["url"]
        envoyes += 1
        print(f"NOTIF {statut} | {o['modele']} | {o['prix']} | {o['vendeur']} | {o['url']}")
    # une offre disparue puis revenue sera re-notifiee
    sauver_etat({k: v for k, v in etat.items() if k in vues})
    print(f"{len(candidats)} candidats, {envoyes} notification(s)")


# ---------- Source : Dealabs (flux RSS des groupes, puis relecture de la page du deal) ----------
DEALABS_FLUX = ["playstation-5", "xbox-series-x", "consoles"]


def http(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "fr-FR"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read(3_000_000).decode("utf-8", "replace")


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


def verifier(c):
    if c["source"] == "Dealabs":
        return verif_dealabs(http(c["url"]))
    return offres_jsonld(http(c["url"]))


def main():
    topic = os.environ["NTFY_TOPIC"]
    vus, candidats = set(), []
    for g in DEALABS_FLUX:
        try:
            for c in dealabs_candidats(http(f"https://www.dealabs.com/rss/groupe/{g}")):
                if c["url"] not in vus:
                    vus.add(c["url"])
                    candidats.append(c)
        except Exception as e:  # source indisponible : on journalise et on continue
            print(f"source Dealabs/{g} indisponible : {type(e).__name__} {e}")
    # pre-filtre gratuit avant de recharger les pages (evite une requete par deal hors sujet)
    candidats = [c for c in candidats if modele(c["titre"]) and c["prix"] and PRIX_MIN_CONSOLE <= c["prix"] < PLAFOND]
    lancer(candidats, verifier, topic)


if __name__ == "__main__" and "--test-notif" not in sys.argv:
    main()

if __name__ == "__main__" and "--test-notif" in sys.argv:
    notifier(os.environ["NTFY_TOPIC"], "OK", {"modele": "TEST", "prix": 0.0, "recond": False,
             "vendeur": "console-stock-alert", "titre": "Notification de test : tout fonctionne.", "source": "test",
             "url": "https://github.com/wasanono/console-stock-alert"})
    print("notification de test envoyee")
