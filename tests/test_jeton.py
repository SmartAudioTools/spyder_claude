"""Banc hors ligne de autonome/jeton.py [CLA-120] (W256, deplace par W259). Lancer :
PYTHONPATH=. python3 tests/test_jeton.py (code 0 = vert), ou pytest."""
import sys
from spyder_claude.autonome.jeton import etat_initial, arbitrer, peut_parler

echecs, a_trancher = [], []


def jouer(evts, actif=None):
    e = etat_initial(actif)
    for ev in evts:
        e, _ = arbitrer(e, ev)
    return e


def cas(nom, cond):
    if not cond:
        echecs.append(nom)


# Decision 2a : clic et molette prennent, le survol ne prend pas.
cas("clic prend", jouer([{"type": "clic", "t": 0, "onglet": "B"}], "A")["actif"] == "B")
cas("molette prend", jouer([{"type": "molette", "t": 0, "onglet": "B"}], "A")["actif"] == "B")
cas("survol ne prend pas", jouer([{"type": "souris", "t": 0, "onglet": "B"}], "A")["actif"] == "A")

# Reserve a : bail de 45 s, cas a 44 et 46 s.
base = [{"type": "clic", "t": 0, "onglet": "A"}, {"type": "veut_parler", "t": 1, "onglet": "B"}]
cas("bail tenu a 44 s", jouer(base + [{"type": "tic", "t": 44}])["actif"] == "A")
cas("bail echu a 46 s", jouer(base + [{"type": "tic", "t": 46}])["actif"] == "B")
# Decision 2b : touche et mouvement gardent.
cas("touche prolonge", jouer(base + [{"type": "touche", "t": 30}, {"type": "tic", "t": 70}])["actif"] == "A")
cas("souris prolonge", jouer(base + [{"type": "souris", "t": 30, "onglet": "A"}, {"type": "tic", "t": 70}])["actif"] == "A")

# Entree rend tout de suite ; signalement 19:52 et 20:05 (« je viens de valider ta commande et tu gardes le focus »).
cas("Entree rend", jouer(base + [{"type": "entree", "t": 5}])["actif"] == "B")
# Decision 3 : dialogue non fini, Entree garde jusqu'a la derniere question.
dlg = base + [{"type": "dialogue", "t": 2, "onglet": "A", "ouvert": True}, {"type": "entree", "t": 5}]
cas("dialogue : Entree garde", jouer(dlg)["actif"] == "A")
cas("dialogue fini : Entree rend", jouer(dlg + [{"type": "dialogue", "t": 6, "onglet": "A", "ouvert": False},
                                                  {"type": "entree", "t": 7}])["actif"] == "B")

# Decision 1 : la dictee en cours retient, meme bail echu.
d = base + [{"type": "dictee_debut", "t": 40, "onglet": "A"}, {"type": "tic", "t": 60}]
cas("dictee retient", jouer(d)["actif"] == "A")
cas("fin de dictee : bail neuf", jouer(d + [{"type": "dictee_fin", "t": 61, "onglet": "A"},
                                            {"type": "tic", "t": 100}])["actif"] == "A")

# Son tour : la plus ancienne d'abord.
f = [{"type": "veut_parler", "t": 0, "onglet": "B"}, {"type": "veut_parler", "t": 1, "onglet": "C"}, {"type": "tic", "t": 2}]
cas("file par anciennete", jouer(f)["actif"] == "B")
cas("tour suivant", jouer(f + [{"type": "fini", "t": 3, "onglet": "B"}])["actif"] == "C")

# FO11 (W259, etape 2) : une session de la file qui tient l'onglet le garde jusqu'a sa reponse.
cas("rouge au clavier garde", jouer([{"type": "veut_parler", "t": 0, "onglet": "B"}, {"type": "clic", "t": 0, "onglet": "A"},
                                     {"type": "veut_parler", "t": 1, "onglet": "A"}, {"type": "tic", "t": 46}])["actif"] == "A")

# Onglet neuf sans geste (fenetre.demande_de_session, geste=False) : il ne prend que s'il n'y a ni bail ni file.
cas("offre libre", jouer([{"type": "offre", "t": 0, "onglet": "N"}], "A")["actif"] == "N")
cas("offre refusee pendant un bail", jouer([{"type": "clic", "t": 0, "onglet": "A"},
                                           {"type": "offre", "t": 5, "onglet": "N"}])["actif"] == "A")
cas("offre refusee si file", jouer([{"type": "veut_parler", "t": 0, "onglet": "B"},
                                   {"type": "offre", "t": 1, "onglet": "N"}])["actif"] == "B")

cas("dictee de la session en file : l'onglet va a elle", jouer([
    {"type": "clic", "t": 0, "onglet": "A"}, {"type": "veut_parler", "t": 1, "onglet": "B"},
    {"type": "dictee_debut", "t": 2, "onglet": "B"}])["actif"] == "B")
cas("dictee d'une session hors file : rien ne bouge", jouer([
    {"type": "clic", "t": 0, "onglet": "A"}, {"type": "dictee_debut", "t": 2, "onglet": "C"}])["actif"] == "A")

# Decision 4 et perte : la session qui perd le focus est coupee (la voix redit toute la phrase, cote voix).
e = jouer(base)
e, act = arbitrer(e, {"type": "tic", "t": 46})
cas("perte : coupure demandee", ("couper_voix_et_dictee", "A") in act)
cas("voix seulement avec le focus", peut_parler(e, "B") and not peut_parler(e, "A"))

# 19:51:58 (dictee.log) : dictee deposee (donc Entree) pour f1c0, c3df en attente prend le clavier. Sous les
# nouvelles regles c'est CONFORME (Entree rend, c3df est en tete de file), pas un defaut.
r = jouer([{"type": "veut_parler", "t": 0, "onglet": "c3df"}, {"type": "clic", "t": 1, "onglet": "f1c0"},
           {"type": "entree", "t": 57}])
cas("19:51:58 conforme", r["actif"] == "c3df")

# A TRANCHER par le professeur (non devines) :
a_trancher.append("b. il tape alors qu'une SESSION tient l'onglet actif sans bail humain : la touche cree-t-elle "
                  "un bail humain sur cet onglet ? Code : GESTE_GARDE_ONGLET_DE_SESSION = True (oui, prudent).")
a_trancher.append("Il est dans une AUTRE application, la tete de file obtient l'onglet actif du dock : la voix "
                  "parle-t-elle, et la dictee qu'il prononce va-t-elle a cet onglet ?")

print(f"{len(echecs)} echec(s) : {echecs}" if echecs else "VERT")
for q in a_trancher:
    print("A TRANCHER :", q)


def test_jeton():
    assert not echecs, echecs


if __name__ == "__main__":
    sys.exit(1 if echecs else 0)
