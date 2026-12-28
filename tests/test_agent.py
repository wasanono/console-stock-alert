import os, sys, urllib.error
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import agent as a


def page(name, price, avail="https://schema.org/InStock", seller="Fnac", cond="https://schema.org/NewCondition"):
    return ('<script type="application/ld+json">{"@type":"Product","name":"%s","offers":{"@type":"Offer",'
            '"price":"%s","availability":"%s","seller":{"@type":"Organization","name":"%s"},"itemCondition":"%s"}}</script>'
            % (name, price, avail, seller, cond))


def ld(*args, **kw):
    return a.offres_jsonld(page(*args, **kw))


def cand(titre, prix, vendeur="Fnac", source="t"):
    return {"titre": titre, "prix": prix, "vendeur": vendeur, "url": "https://x.fr/p", "source": source, "etat": ""}


def test_modele_titres_reels_dealabs():
    ok = {
        "Console Sony PS5 Slim Digitale - 825go et 2 manettes": "PS5",
        "Console PS5 Edition numérique - Colmar (68)": "PS5",
        "PS5 slim avec lecteur - Super U Noisy-le-Grand (93)": "PS5",
        "Console Playstation 5 Pro - avec Manette sans fil DualSense Edge": "PS5 Pro",
        "Xbox Series X 1 To": "Xbox Series X",
    }
    for t, m in ok.items():
        assert a.modele(t) == m, t
    for t in ["Manette sans fil Oniverse Corion Plasma Sunset - PS5, PS5 Pro, PC",
              "Pack LOGITECH G - Volant de course + pédales Logitech G29 - PS5",
              "20€ en bon d'achat sur les consoles, jeux vidéo et accessoires (Hors PS5)",
              "Console Xbox Series S 512 Go", "GTA VI PS5 jeu", "Xbox One X 1 To", "Coque PS5 Slim"]:
        assert a.modele(t) is None, t


def test_prix():
    assert a.prix("649,99 €") == 649.99 and a.prix("1 099,00") == 1099.0 and a.prix("599.99") == 599.99
    assert a.prix("679€") == 679.0 and a.prix("") is None


def test_ok_neuve():
    s, o, _ = a.evaluer(cand("PS5 Standard", 649.99), ld("PS5", "649.99"))
    assert s == "OK" and o["prix"] == 649.99


def test_rejets():
    assert a.evaluer(cand("PS5", 649.99), ld("PS5", "659.99"))[0] == "REJET"  # prix discordant
    assert a.evaluer(cand("PS5", 649.99), ld("PS5", "649.99", avail="https://schema.org/OutOfStock"))[0] == "REJET"
    assert a.evaluer(cand("PS5", 749.99), ld("PS5", "749.99"))[0] == "REJET"  # plafond
    assert a.evaluer(cand("PS5", 649.99, "Vendeur particulier"), ld("PS5", "649.99", seller="Vendeur particulier"))[0] == "REJET"
    assert a.evaluer(cand("Console PS5 Slim vendeur tiers", 513.22, "Boulanger"), ld("PS5", "513.22", seller="Boulanger"))[0] == "REJET"
    assert a.evaluer(cand("PS5", 649.99), [])[0] == "REJET"
    assert a.evaluer(cand("Console PS5", 49.0), ld("PS5", "49.00"))[0] == "REJET"  # trop bas : accessoire
    # Xbox Series X neuve sous 700 : possible (ancien stock vu sur Dealabs a 599,99), doit passer
    assert a.evaluer(cand("Xbox Series X", 599.99), ld("Xbox Series X", "599.99"))[0] == "OK"


def test_recond_et_suspect():
    s, o, _ = a.evaluer(cand("Xbox Series X reconditionnee", 489.0, "Back Market"),
                        ld("Xbox Series X", "489.00", seller="Back Market", cond="https://schema.org/RefurbishedCondition"))
    assert s == "OK" and o["recond"]
    assert a.evaluer(cand("PS5 Digital", 199.0), ld("PS5", "199.00"))[0] == "A_VERIFIER"


RSS = """<?xml version="1.0"?><rss xmlns:pepper="http://www.pepper.com/rss"><channel>
<item><category>Consoles</category><pepper:merchant name="Cdiscount" price="679€"/>
<title>Console Sony PS5 Slim Digitale - 825go et 2 manettes</title>
<link>https://www.dealabs.com/bons-plans/ps5-slim-3477840?utm_source=rss</link></item>
<item><pepper:merchant name="Electro Dépôt" price="29,94€"/><title>Manette sans fil PS5</title>
<link>https://www.dealabs.com/bons-plans/manette-1</link></item>
</channel></rss>"""


def deal_page(prix_titre, expire="false", marchand="Cdiscount"):
    return ('<html><head><title>Sony PS5 Slim %s€ chez %s - Dealabs.com</title></head>'
            '<script>{"commentCount":135,"isExpired":%s,"merchantName":"%s"}</script></html>' % (prix_titre, marchand, expire, marchand))


def test_dealabs_bout_en_bout():
    cs = a.dealabs_candidats(RSS)
    assert cs[0]["prix"] == 679.0 and cs[0]["vendeur"] == "Cdiscount"
    assert cs[0]["url"] == "https://www.dealabs.com/bons-plans/ps5-slim-3477840"  # tracking retire
    c = cs[0]
    assert a.evaluer(c, a.verif_dealabs(deal_page("679")))[0] == "OK"
    assert a.evaluer(c, a.verif_dealabs(deal_page("679", expire="true")))[0] == "REJET"  # expire
    assert a.evaluer(c, a.verif_dealabs(deal_page("699")))[0] == "REJET"  # prix change
    assert a.evaluer(c, a.verif_dealabs(deal_page("679", marchand="JoyBuy")))[0] == "REJET"  # enseigne hors liste


def test_prix_page_ignore_chiffre_du_modele():
    v = a.verif_dealabs('<title>Console PS5 649,99€ chez Fnac</title>"isExpired":false,"merchantName":"Fnac"')
    assert v[0]["prix"] == 649.99
    # cas reel vu en production : lu 5549 au lieu de 549
    v = a.verif_dealabs('<title>Console Sony PlayStation 5 549€ chez Intermarché</title>')
    assert v[0]["prix"] == 549.0
    v = a.verif_dealabs('<title>PlayStation 5 Avec Lecteur CD 599€ chez Intermarché - Dealabs.com</title>')
    assert v[0]["prix"] == 599.0


def test_etat_et_doublons(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    envois = []
    monkeypatch.setattr(a, "notifier", lambda topic, s, o: envois.append(o["prix"]))
    c = cand("Console PS5", 649.99)
    a.lancer([c], lambda _: ld("PS5", "649.99"), "t")
    a.lancer([c], lambda _: ld("PS5", "649.99"), "t")
    assert envois == [649.99]  # pas de doublon
    a.lancer([], lambda _: [], "t")  # l'offre disparait...
    a.lancer([c], lambda _: ld("PS5", "649.99"), "t")
    assert envois == [649.99, 649.99]  # ...puis revient : re-notifiee


# Structure reelle d'une carte de la page de recherche E.Leclerc (attributs simplifies)
LECLERC = """<div><article class="p"><div><img src="x.jpg"></div><div><h3><a href="/fp/console-playstation-5-edition-numerique-modele-slim-ps5-0711719020837">Console PlayStation 5 Édition Numérique (Modèle - Slim) (PS5) </a></h3>
<p>Sony Playstation 5 </p></div><div><div><div><span></span></div><div><p><span>1243</span> <span><span>€</span> <span>,</span></span> <span>90</span></p></div></div></div>
<p>Vendu par <span><a>Jeux Video Du Net </a></span></p><div><a>Autres offres dispo dès<b> 1 679€</b></a></div><p>Le produit a une évaluation de 4.5 sur 5</p></article>
<article><div><h3><a href="/fp/console-playstation-5-edition-standard-ps5-123">Console PlayStation 5 Édition Standard (PS5)</a></h3></div>
<div><p><span>599</span> <span><span>€</span> <span>,</span></span> <span>99</span></p></div><p>Vendu par <span><a>E.Leclerc </a></span></p></article>
<article><div><h3><a href="/fp/manette-dualsense-ps5-9">Manette DualSense PS5</a></h3></div><p><span>69</span> <span>€</span> <span>,</span> <span>99</span></p><p>Vendu par <span>E.Leclerc</span></p></article></div>"""


def test_leclerc_extraction():
    cs = a.leclerc_candidats(LECLERC)
    assert [(c["prix"], c["vendeur"]) for c in cs] == [(1243.9, "Jeux Video Du Net"), (599.99, "E.Leclerc"), (69.99, "E.Leclerc")]
    assert cs[1]["url"] == "https://www.e.leclerc/fp/console-playstation-5-edition-standard-ps5-123"
    assert a.modele(cs[1]["titre"]) == "PS5" and a.modele(cs[2]["titre"]) is None
    # verification sur la fiche produit (donnees structurees) : vendeur tiers rejete, Leclerc accepte
    assert a.evaluer(cs[1], ld("PS5", "599.99", seller="E.Leclerc"))[0] == "OK"
    assert a.evaluer(cs[1], ld("PS5", "599.99", seller="Jeux Video Du Net"))[0] == "REJET"


def test_cache_evite_les_requetes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    appels = []
    verif = lambda c: appels.append(1) or ld("PS5", "649.99", avail="https://schema.org/OutOfStock")
    c = cand("Console PS5", 649.99)
    a.lancer([c], verif, "t", maintenant=1000)
    a.lancer([c], verif, "t", maintenant=1000 + 3600)          # dans les 6 h : pas de requete
    assert len(appels) == 1
    a.lancer([c], verif, "t", maintenant=1000 + a.CACHE_TTL + 1)  # apres 6 h : re-verifie
    assert len(appels) == 2
    lignes = open(a.JOURNAL).read().splitlines()
    assert len(lignes) == 1  # meme raison de rejet : journalisee une seule fois


def test_alerte_panne_une_fois_par_jour(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    envois = []
    monkeypatch.setattr(a, "ntfy", lambda *args, **kw: envois.append(args[1]))
    a.sante("t", "Leclerc/ps5", False, "bloque", aujourd_hui="2026-12-04")
    a.sante("t", "Leclerc/ps5", False, "bloque", aujourd_hui="2026-12-04")
    assert len(envois) == 1
    a.sante("t", "Leclerc/ps5", True, "", aujourd_hui="2026-12-04")    # retabli
    a.sante("t", "Leclerc/ps5", False, "bloque", aujourd_hui="2026-12-05")
    assert len(envois) == 2


def test_panne_ntfy_429_ne_plante_pas(tmp_path, monkeypatch):
    # cas reel 2026-12-16 14:11 : Leclerc 403 puis ntfy 429 dans sante() -> passage entier en echec
    import urllib.error
    monkeypatch.chdir(tmp_path)
    def ko(*args, **kw):
        raise urllib.error.HTTPError("https://ntfy.sh/t", 429, "Too Many Requests", {}, None)
    monkeypatch.setattr(a, "ntfy", ko)
    a.sante("t", "Leclerc/ps5 console", False, "source injoignable : HTTPError 403", aujourd_hui="2026-12-16")
    assert "Leclerc/ps5 console" not in a.lire(a.SANTE, {})  # non memorisee, donc retentee
    envois = []
    monkeypatch.setattr(a, "ntfy", lambda *args, **kw: envois.append(args[1]))
    a.sante("t", "Leclerc/ps5 console", False, "source injoignable : HTTPError 403", aujourd_hui="2026-12-16")
    assert len(envois) == 1


def test_notif_offre_en_echec_ne_perd_rien(tmp_path, monkeypatch):
    import pytest
    # ntfy en 429 sur la 1re offre : la 2e part quand meme, l'etat est sauve, la 1re est renotifiee ensuite
    monkeypatch.chdir(tmp_path)
    c1, c2 = cand("Console PS5", 649.99), dict(cand("Console PS5", 599.99), url="https://x.fr/p2")
    envois = []
    def ntfy_429_sur_649(topic, s, o):
        if o["prix"] == 649.99:
            raise OSError("HTTP Error 429")
        envois.append(o["prix"])
    monkeypatch.setattr(a, "notifier", ntfy_429_sur_649)
    verif = lambda c: ld("PS5", f"{c['prix']:.2f}")
    with pytest.raises(RuntimeError):
        a.lancer([c1, c2], verif, "t", maintenant=1000)
    assert envois == [599.99] and len(a.lire(a.STATE, {})) == 1
    monkeypatch.setattr(a, "notifier", lambda topic, s, o: envois.append(o["prix"]))
    a.lancer([c1, c2], verif, "t", maintenant=1000 + 60)
    assert envois == [599.99, 649.99]


def test_panne_agent_effacee_apres_passage_reussi(tmp_path, monkeypatch):
    # piste (c) : l'entree "agent" de sante.json restait apres un plantage, donc un 2e plantage le meme jour etait muet
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NTFY_TOPIC", "t")
    monkeypatch.delenv("RAPPORT", raising=False)
    a.ecrire(a.SANTE, {"agent": "2026-12-19"})
    monkeypatch.setattr(a, "collecter", lambda topic: ([], [], {}))
    monkeypatch.setattr(a, "lancer", lambda *args, **kw: (0, 0, 0, {}))
    a.main()
    assert "agent" not in a.lire(a.SANTE, {})


def test_une_alerte_panne_par_site(tmp_path, monkeypatch):
    # cas reel 2026-12-23 00:50 : les 2 recherches Leclerc en 403 -> 2 alertes ntfy identiques (12 en une semaine)
    import urllib.error
    monkeypatch.chdir(tmp_path)
    a.ecrire(a.SANTE, {"Leclerc/ps5 console": "2026-12-22"})  # ancienne cle par recherche
    envois, bloque = [], {"ps5", "xbox"}
    monkeypatch.setattr(a, "ntfy", lambda *args, **kw: envois.append(args[1]))
    def http(url):
        if "leclerc" in url:
            if any(m in url for m in bloque):
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
            return ""
        return RSS
    monkeypatch.setattr(a, "http", http)
    monkeypatch.setattr(a, "leclerc_candidats", lambda html: [{"prix": 599.0, "titre": "x", "url": "u"}])
    a.signaler_pannes("t", a.collecter("t")[2])
    assert envois == ["Agent console en panne : Leclerc"]
    bloque.discard("ps5")  # 1re recherche retablie, 2e toujours bloquee : le site reste en panne
    a.signaler_pannes("t", a.collecter("t")[2])
    assert len(envois) == 1 and "Leclerc" in a.lire(a.SANTE, {})
    bloque.clear()
    a.signaler_pannes("t", a.collecter("t")[2])
    assert a.lire(a.SANTE, {}) == {}  # site retabli : anciennes cles par recherche effacees aussi


@pytest.mark.parametrize("err", [urllib.error.URLError(TimeoutError("timed out")), TimeoutError("timed out")])  # connexion / lecture
def test_ntfy_qui_pend_une_seule_attente(err, tmp_path, monkeypatch):
    # piste (a) : ntfy muet = 20 s d'attente par offre ; avec beaucoup d'offres, timeout-minutes: 5 tue le job
    # avant la sauvegarde. Apres une 1re expiration, les autres offres attendent le passage suivant.
    monkeypatch.chdir(tmp_path)
    cs = [dict(cand("Console PS5", 600.0 + i), url=f"https://x.fr/p{i}") for i in range(4)]
    appels = []
    def pend(topic, s, o):
        appels.append(o["prix"])
        raise err
    monkeypatch.setattr(a, "notifier", pend)
    verif = lambda c: ld("PS5", f"{c['prix']:.2f}")
    with pytest.raises(RuntimeError, match="4 notification"):
        a.lancer(cs, verif, "t", maintenant=1000)
    assert appels == [600.0] and a.lire(a.STATE, {}) == {}
    envois = []
    monkeypatch.setattr(a, "notifier", lambda topic, s, o: envois.append(o["prix"]))
    a.lancer(cs, verif, "t", maintenant=1000 + 60)
    assert envois == [600.0, 601.0, 602.0, 603.0]


def test_deal_expire_raison_juste():
    # cas reels du 25/12 : pages expirees dont le titre n'a plus "<prix>€ chez", journalisees a tort en "prix discordant" / "aucun prix relu"
    attendu = "plus en stock (deal expire ou rupture)"
    t = '<title>Console Xbox Series X Noir – 549,99 € avec le code ECOLE26, at Fnac | Dealabs</title>"merchantName":"Fnac" "isExpired":true'
    c = cand("Console Microsoft Xbox Series X Noir (549,99 € avec le code ECOLE26)", 599.99, source="Dealabs")
    assert a.evaluer(c, a.verif_dealabs(t))[2] == attendu
    t = '<title>Pack Fnac Xbox Series X Noir + Assassin&#039;s Creed Shadows – via retrait magasin, à Fnac</title>"merchantName":"Fnac" "isExpired":true'
    c = cand("Pack Fnac Xbox Series X Noir + Assassin's Creed Shadows (via retrait magasin)", 549.99, source="Dealabs")
    assert a.evaluer(c, a.verif_dealabs(t))[2] == attendu


def test_offres_notifiees_avant_alertes_panne(tmp_path, monkeypatch):
    # piste (b), cas reel 2026-12-16 : Leclerc en 403 + ntfy en 429 ; l'alerte de panne Leclerc partait avant les offres
    # (et etait retentee a chaque passage) : elle consommait le quota ntfy au detriment d'une vraie offre
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NTFY_TOPIC", "t")
    monkeypatch.delenv("RAPPORT", raising=False)
    titres = []
    monkeypatch.setattr(a, "ntfy", lambda topic, titre, *args, **kw: titres.append(titre))
    def http(url):
        if "leclerc" in url:
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        return "<rss/>"
    monkeypatch.setattr(a, "http", http)
    monkeypatch.setattr(a, "dealabs_candidats", lambda xml: [cand("Console Xbox Series X - 1 To", 549.99, source="Dealabs")])
    monkeypatch.setattr(a, "verifier", lambda c: ld("Xbox Series X", "549.99"))
    a.main()
    assert titres == ["Xbox Series X a 549.99 EUR", "Agent console en panne : Leclerc"]
