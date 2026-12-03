"""Sonde v2 jetable : 1 chargement par page, aucun contournement d'anti-robot ni de CAPTCHA.
Teste chaque source en requete simple puis en navigateur headless (Chromium, UA par defaut).
"""
import json, re, sys, urllib.request, urllib.error

UA = "console-stock-probe/0.2 (veille perso, 1 requete par page)"
SITES = {
    "Amazon.fr": "https://www.amazon.fr/s?k=ps5+console",
    "Fnac": "https://www.fnac.com/SearchResult/ResultList.aspx?Search=ps5+console",
    "Darty": "https://www.darty.com/nav/recherche?text=ps5+console",
    "Boulanger": "https://www.boulanger.com/resultats?tr=ps5+console",
    "Micromania": "https://www.micromania.fr/search?q=ps5",
    "Cdiscount": "https://www.cdiscount.com/search/10/ps5+console.html",
    "E.Leclerc": "https://www.e.leclerc/recherche?q=ps5+console",
    "Carrefour": "https://www.carrefour.fr/s?q=ps5+console",
    "Auchan": "https://www.auchan.fr/recherche?text=ps5+console",
    "Back Market": "https://www.backmarket.fr/fr-fr/search?q=ps5",
    "Rakuten": "https://fr.shopping.rakuten.com/search/ps5",
    "Microsoft Store": "https://www.xbox.com/fr-FR/consoles/xbox-series-x",
    "idealo": "https://www.idealo.fr/prechcat.html?q=ps5",
    "LeDenicheur": "https://ledenicheur.fr/search?search=ps5",
    "Dealabs (page)": "https://www.dealabs.com/search?q=ps5",
    "Dealabs (RSS)": "https://www.dealabs.com/rss/nouveaux",
}
BLOCK = re.compile(r"captcha|are you a robot|access denied|unusual traffic|datadome|px-captcha|cf-chl|just a moment", re.I)
PRICE = re.compile(r"\d{2,4}(?:[.,]\d{2})?\s?€")


def offers_with_price(node, out):
    """Collecte les Offer schema.org qui ont un prix (une Offer vide = faux positif)."""
    if isinstance(node, dict):
        if node.get("@type") in ("Offer", "AggregateOffer") and (node.get("price") or node.get("lowPrice")):
            out.append(node)
        for v in node.values():
            offers_with_price(v, out)
    elif isinstance(node, list):
        for v in node:
            offers_with_price(v, out)
    return out


def analyse(url, final_url, code, body):
    found = []
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', body, re.S | re.I):
        try:
            offers_with_price(json.loads(block), found)
        except ValueError:
            pass
    host = lambda u: re.sub(r"^https?://([^/]+).*", r"\1", u or "")
    redirected = host(final_url) != host(url)
    n_prix, n_ps5 = len(PRICE.findall(body)), len(re.findall(r"ps5|playstation 5|series x", body, re.I))
    if code != 200:
        verdict = "bloque"
    elif redirected:
        verdict = f"redirige vers {host(final_url)}"
    elif BLOCK.search(body[:20000]) and n_ps5 < 3:
        verdict = "bloque (anti-robot)"
    elif found:
        verdict = "OK (JSON-LD avec prix)"
    elif n_prix >= 5 and n_ps5 >= 3:
        verdict = "OK (prix dans le HTML)"
    else:
        verdict = "page sans produits"
    return f"{code} | {len(body)} | {len(found)} | {n_prix} | {n_ps5} | {verdict}"


def simple(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "fr-FR"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return analyse(url, r.geturl(), r.status, r.read(3_000_000).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return analyse(url, url, e.code, "")
    except Exception as e:  # timeout, DNS...
        return f"{type(e).__name__} | 0 | 0 | 0 | 0 | erreur"


def headless_all():
    from playwright.sync_api import sync_playwright
    res = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(locale="fr-FR")
        for name, url in SITES.items():
            page = ctx.new_page()
            try:
                resp = page.goto(url, timeout=45000, wait_until="domcontentloaded")
                page.wait_for_timeout(6000)  # laisse le JS afficher les produits
                res[name] = analyse(url, page.url, resp.status if resp else 0, page.content())
            except Exception as e:
                res[name] = f"{type(e).__name__} | 0 | 0 | 0 | 0 | erreur"
            page.close()
        browser.close()
    return res


if __name__ == "__main__":
    print("## Sonde v2\n")
    print("Colonnes : HTTP | octets | offres JSON-LD avec prix | prix en euros vus | mentions console | verdict\n")
    print("| Site | Mode | HTTP | Octets | JSON-LD prix | Prix vus | Mentions | Verdict |")
    print("|---|---|---|---|---|---|---|---|")
    for name, url in SITES.items():
        print(f"| {name} | simple | {simple(url)} |")
    try:
        for name, line in headless_all().items():
            print(f"| {name} | navigateur | {line} |")
    except Exception as e:
        print(f"\nNavigateur headless indisponible : {e}", file=sys.stderr)
