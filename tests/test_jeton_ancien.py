# -*- coding: utf-8 -*-
"""[CLA-120] etape 2 (W259) : l'arbitre jeton.py face a l'ANCIENNE logique du dock.

L'ancienne logique est la vraie : FenetreClaude._servir_les_rouges, retiree de fenetre.py au patch
de nettoyage et relue ici dans la revision 4c484fe du greffon (git show), appelee sur un self factice, avec les vraies saisie.prochain_rouge, brouillon_en_cours, clavier_libre_pour ; seul
le registre (etat_instances) est remplace par des valeurs posees. Chaque cas dit qui recoit le
clavier selon l'une et l'autre, et si elles doivent s'accorder ou non (constat ecrit dans la section
[CLA-120] de TODO - Claude.txt). Lancer : PYTHONPATH=. python3 tests/test_jeton_ancien.py, ou pytest.
"""
import os
import sys
import time
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from spyder_claude import etat_instances, saisie  # noqa: E402
from spyder_claude.autonome.fenetre import FenetreClaude  # noqa: E402
from spyder_claude.autonome.jeton import arbitrer, etat_initial  # noqa: E402


class _Vue:
    """Vue factice, hachable (cle de _etats et de _identifiants) comme une vraie vue Qt."""

    def __init__(self, nom, brouillon):
        self.nom = nom
        self.temoin_de_saisie = SimpleNamespace(brouillon=brouillon)


def _servir_les_rouges_d_avant():
    """La methode d'avant le jeton, relue dans l'historique git (revision d'avant [CLA-120])."""
    import subprocess
    import textwrap
    from spyder_claude.autonome import fenetre
    racine = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    source = subprocess.run(
        ["git", "-c", "safe.directory=*", "-C", racine, "show", REVISION_D_AVANT + ":spyder_claude/autonome/fenetre.py"],
        capture_output=True, text=True, check=True).stdout
    debut = source.index("    def _servir_les_rouges(self):")
    fin = source.index("\n    def ", debut + 10)
    espace = {**vars(saisie), **vars(fenetre)}      # prochain_rouge, clavier_libre_pour... d'avant
    exec(textwrap.dedent(source[debut:fin]), espace)
    return espace["_servir_les_rouges"]


REVISION_D_AVANT = "4c484fe"


def ancien(active, rouges, etats, brouillon=False, saisie_inst=False, souris_il_y_a=None, echange=False):
    """Qui a le clavier apres un passage de l'ancien _servir_les_rouges."""
    vues = {n: _Vue(n, brouillon and n == active) for n in set([active, *rouges]) if n}
    tenu = {"active": vues.get(active)}

    def activer(identifiant):
        tenu["active"] = vues[identifiant]
        return True
    soi = SimpleNamespace(
        DELAI_PROMESSE=FenetreClaude.DELAI_PROMESSE, _clavier_promis=-60.0,
        _rouges=[vues[n] for n in rouges], _etats={vues[n]: e for n, e in etats.items()},
        _identifiants={v: n for n, v in vues.items()},
        _vue_qui_a_le_clavier=lambda: tenu["active"], activer_session=activer)
    saisie._derniere_souris["t"] = None if souris_il_y_a is None else time.monotonic() - souris_il_y_a
    with mock.patch.object(etat_instances, "saisie_en_cours", return_value=1 if saisie_inst else None), \
            mock.patch.object(etat_instances, "echange_d_un_autre", return_value=echange), \
            mock.patch.object(etat_instances, "tracer_dictee"):
        _servir_les_rouges_d_avant()(soi)
    saisie._derniere_souris["t"] = None
    return tenu["active"].nom if tenu["active"] else None


def nouveau(evts, actif=None):
    e = etat_initial(actif)
    for ev in evts:
        e, _ = arbitrer(e, ev)
    return e["actif"]


CAS = []   # (nom, ancien, nouveau, accord attendu, commentaire)


def cas(nom, a, n, accord, commentaire):
    CAS.append((nom, a, n, accord, commentaire))


# 1. Rejeu 19:51:58 (dictee.log) : dictee deposee pour f1c0 (= Entree), c3df en attente prend le clavier.
cas("19:51:58", ancien("f1c0", ["c3df"], {"c3df": "waiting", "f1c0": "busy"}),
    nouveau([{"type": "veut_parler", "t": 0, "onglet": "c3df"}, {"type": "clic", "t": 1, "onglet": "f1c0"},
             {"type": "entree", "t": 57}]), True, "les deux donnent a c3df")
# 2. Il tape (brouillon, temoin frais) : la rouge attend.
cas("brouillon frais", ancien("A", ["B"], {"B": "waiting"}, brouillon=True, saisie_inst=True),
    nouveau([{"type": "clic", "t": 0, "onglet": "A"}, {"type": "veut_parler", "t": 1, "onglet": "B"},
             {"type": "touche", "t": 30}, {"type": "tic", "t": 40}]), True, "A garde")
# 3. Brouillon laisse 50 s sans touche : l'ancienne le tient sans limite ([CLA-63], brouillon_en_cours),
#    le jeton rend a 45 s (bail).
cas("brouillon oublie 50 s", ancien("A", ["B"], {"B": "waiting"}, brouillon=True),
    nouveau([{"type": "clic", "t": 0, "onglet": "A"}, {"type": "veut_parler", "t": 1, "onglet": "B"},
             {"type": "touche", "t": 5}, {"type": "tic", "t": 55}]), False,
    "ancien : A (brouillon sans limite) ; nouveau : B a 50 s apres la touche")
# 4. Souris qui bouge sur l'onglet qu'une SESSION a pris (aucun clic) : l'ancienne retient 3 s (SOURIS_MAX),
#    le jeton aussi par GESTE_GARDE_ONGLET_DE_SESSION (a trancher ; False : le mouvement ne garde qu'un bail
#    humain deja pris, decision 2a lue strictement, et B prend tout de suite).
cas("souris sans clic", ancien("A", ["B"], {"B": "waiting"}, souris_il_y_a=1),
    nouveau([{"type": "veut_parler", "t": 0, "onglet": "A"}, {"type": "tic", "t": 0},
             {"type": "fini", "t": 1, "onglet": "A"}, {"type": "souris", "t": 1.5, "onglet": "A"},
             {"type": "veut_parler", "t": 2, "onglet": "B"}, {"type": "tic", "t": 2}]), True,
    "accord par GESTE_GARDE_ONGLET_DE_SESSION=True (cas a trancher n. 1) ; False : B tout de suite")
# 5. Deux rouges, la session au clavier est elle-meme rouge et plus RECENTE : l'ancienne ne la lui prend
#    pas (FO11, prochain_rouge) ; le jeton, bail echu, donne a la plus ancienne de la file.
cas("rouge au clavier, plus ancienne en file", ancien("A", ["B", "A"], {"A": "waiting", "B": "waiting"}),
    nouveau([{"type": "veut_parler", "t": 0, "onglet": "B"}, {"type": "clic", "t": 0, "onglet": "A"},
             {"type": "veut_parler", "t": 1, "onglet": "A"}, {"type": "tic", "t": 46}]), True,
    "A garde : FO11 repris dans l'arbitre (W259) ; avant correction, B prenait et A restait sans reponse")
# 6. Echange vocal d'une autre session : l'ancienne retient ; le jeton n'a pas d'evenement pour lui
#    (la voix qui parle tient le jeton par la file : elle est actif).
cas("echange d'un autre", ancien("A", ["B"], {"B": "waiting"}, echange=True),
    nouveau([{"type": "veut_parler", "t": 0, "onglet": "A"}, {"type": "veut_parler", "t": 1, "onglet": "B"},
             {"type": "tic", "t": 2}]), True, "A garde : la voix en cours est tete de file")
# 7. Rien ne retient, une rouge : les deux la servent.
cas("libre", ancien("A", ["B"], {"B": "waiting", "A": "busy"}),
    nouveau([{"type": "veut_parler", "t": 0, "onglet": "B"}, {"type": "tic", "t": 1}], "A"), True, "B")


def test_jeton_ancien():
    faux = [c for c in CAS if (c[1] == c[2]) != c[3]]
    assert not faux, faux


if __name__ == "__main__":
    for nom, a, n, accord, commentaire in CAS:
        etat = ("ACCORD" if a == n else "DIVERGE") + ("" if (a == n) == accord else " (INATTENDU)")
        print("%-40s ancien=%-5s nouveau=%-5s %s - %s" % (nom, a, n, etat, commentaire))
    sys.exit(0 if all((c[1] == c[2]) == c[3] for c in CAS) else 1)
