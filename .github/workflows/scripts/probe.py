"""Sonde jetable : 1 requete GET par URL, user-agent honnete, aucun contournement."""
import json, re, urllib.request, urllib.error

UA = "console-stock-probe/0.1 (veille perso, 1 requete par page)"
SITES = {  # nom: URL de recherche (a remplacer par une page produit pour tester le JSON-LD Offer)
    "Amazon.fr": "https://www.amazon.fr/s?k=ps5+console",
    "Fnac": "https://www.fnac.com/SearchResult/ResultList.aspx?Search=ps5+console",
    "Darty": "https://www.darty.com/nav/recherche?text=ps5+console",
    "Boulanger": "https://www.boulanger.com/resultats?tr=ps5+console",
    "Micromania": "https://www.micromania.fr/search?q=ps5",
    "Cdiscount": "https://www.cdiscount.com/search/10/ps5+console.html",
    "Back Market": "https://www.backmarket.fr/fr-fr/search?q=ps5",
    "Rakuten": "https://fr.shopping.rakuten.com/search/ps5+console",
    "PlayStation Direct": "https://direct.playstation.com/fr-fr/hardware",
    "Microsoft Store": "https://www.microsoft.com/fr-fr/store/collections/xboxconsoles",
    "idealo": "https://www.idealo.fr/prechcat.html?q=ps5",
    "LeDenicheur": "https://ledenicheur.fr/search?search=ps5",
}
BLOCK = re.compile(r"captcha|robot|access denied|unusual traffic|datadome|px-captcha", re.I)

def offers(node, out):
    if isinstance(node, dict):
        if node.get("@type") in ("Offer", "AggregateOffer"):
            out.append(node)
        for v in node.values():
            offers(v, out)
    elif isinstance(node, list):
        for v in node:
            offers(v, out)

def probe(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "fr-FR"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            code, body = r.status, r.read(2_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, "", 0, "bloque"
    except Exception as e:
        return type(e).__name__, "", 0, "erreur"
    blocks = re.findall(r'<script[^>]*ld\+json[^>]*>(.*?)</script>', body, re.S | re.I)
    found = []
    for b in blocks:
        try:
            offers(json.loads(b), found)
        except Exception:
            pass
    verdict = "bloque (anti-robot)" if BLOCK.search(body[:5000]) and not found else \
              "JSON-LD Offer OK" if found else \
              "HTML sans Offer (navigateur headless probable)" if len(body) > 20000 else "page vide (JS requis)"
    return code, len(body), len(found), verdict

print("| Site | HTTP | Octets | Offers JSON-LD | Verdict |\n|---|---|---|---|---|")
for name, url in SITES.items():
    code, size, n, verdict = probe(url)
    print(f"| {name} | {code} | {size} | {n} | {verdict} |")
