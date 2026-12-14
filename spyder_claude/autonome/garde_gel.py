# -*- coding: utf-8 -*-
"""Horloge de garde du dock : elle journalise chaque gel du thread Qt ([CLA-69], etape A).

But. Le dock se fige, et l'on ne sait ni combien de temps, ni ou, ni dans quel etat (plan
/DATA/Python/SmartOS_essais/equipe/plan_dock_figes.md, §3.A). Ce module MESURE, il ne
corrige rien : aucun comportement du dock ne change.

Principe. Un QTimer de 100 ms, dans le thread principal, pose un battement
(`time.monotonic()`) et rafraichit au meme moment quelques attributs simples (etat de la
fenetre, nombre de sessions, derniere demande `dock-demande-*` servie, sorties recues par
terminal dans les 2 dernieres secondes). Un `threading.Thread` demon relit ce battement
toutes les 100 ms. Il ne fait AUCUN appel Qt et ne lit que ces attributs : ce sont donc les
valeurs d'AVANT le gel, et c'est voulu (le thread Qt ne peut pas repondre pendant le gel).
Au-dela de 500 ms sans battement, il ecrit TOUT DE SUITE une ligne JSON « debut » (heure,
pile Python du thread principal par `sys._current_frames`, CPU du processus, attributs) ;
quand le battement revient, une ligne « fin » avec la duree. Un gel termine par la mort du
dock laisse donc sa ligne « debut ».

Chaque ligne va, en ajout, fichier ouvert et ferme a chaque ligne, dans :
  - `<registre>/dock-gels.log` (registre = `etat_instances.dossier_etat()`, en pratique
    `$XDG_RUNTIME_DIR/claude-windows`) ;
  - `<DOSSIER_QUOTIDIEN>/AAAA-MM-JJ.log` (defaut /DATA/Python/SmartOS_essais/equipe/dock_gels,
    `CLAUDE_DOCK_GELS` le deplace — les tests), dossier cree s'il manque.
Une erreur d'ecriture est avalee : la garde ne leve jamais d'exception dans le dock.
`CLAUDE_DOCK_SANS_GARDE=1` desactive tout (ni minuteur ni thread).

Limite connue. Pendant un gel en C++ (emulation ou peinture de Konsole, Wayland), la pile
Python montrera `_possibly_static_exec` (la boucle d'evenements) ou l'appel Qt en cours, pas
la fonction C++ qui bloque. C'est attendu : l'etape C (pile native, gdb/py-spy) est faite
pour ca. La pile dit au moins si le gel est en Python (H3) ou dans Qt (H1/H2).

Ce que la garde attrape A TORT :
  - un debogueur qui suspend le thread principal (pdb, point d'arret) : « gel » de la duree
    de la pause ;
  - le demarrage, si la boucle d'evenements ne tournait pas : la surveillance ne s'arme
    qu'au PREMIER battement, pour ne pas compter la construction de la fenetre ;
  - une mise en veille de la machine. Sous Linux CLOCK_MONOTONIC s'arrete pendant la veille,
    et le thread de garde est suspendu avec tout le reste : elle ne devrait rien produire.
    Mais au reveil l'ordre de reprise des threads n'est pas garanti ; un « gel » sans CPU
    (moins de 5 % d'un coeur) et de plus de 60 s porte donc `"veille_probable": true` — il
    est ECRIT quand meme (marque, pas ecarte : la ligne « debut » est deja partie).
"""

import json
import os
import sys
import threading
import time
import traceback
from collections import deque

from qtpy.QtCore import QCoreApplication, QObject, QTimer

from spyder_claude import etat_instances

#: Ou va la copie quotidienne des gels, hors registre (le registre est efface au redemarrage).
DOSSIER_QUOTIDIEN = "/DATA/Python/SmartOS_essais/equipe/dock_gels"
NOM_JOURNAL = "dock-gels.log"
PERIODE_MS = 100            # battement ET relecture
SEUIL_S = 0.5               # au-dela : gel
FENETRE_SORTIES_S = 2.0     # fenetre glissante du compteur de sorties par terminal
VEILLE_DUREE_S = 60.0       # cf. en-tete : marque « veille_probable »
VEILLE_CPU_PART = 0.05
PROFONDEUR_PILE = 40


def garde_desactivee():
    return os.environ.get("CLAUDE_DOCK_SANS_GARDE") == "1"


class GardeGel(QObject):
    """Horloge de garde d'une fenetre du dock. `fenetre` doit offrir `sessions()`,
    `isActiveWindow()`, `isVisible()`, `isMinimized()` et, facultatif,
    `_derniere_demande` (identifiant, verbe, heure) ; `identifiant_de(vue)` sert au compteur.
    """

    def __init__(self, fenetre, registre=None, dossier_quotidien=None, seuil=SEUIL_S,
                 periode_ms=PERIODE_MS):
        super().__init__(fenetre)
        self._fenetre = fenetre
        self._registre = registre or etat_instances.dossier_etat()
        self._quotidien = (dossier_quotidien or os.environ.get("CLAUDE_DOCK_GELS")
                           or DOSSIER_QUOTIDIEN)
        self._seuil = seuil
        self._periode = periode_ms / 1000.0
        self._principal = threading.get_ident()
        # Ecrits par le thread Qt, lus par le thread de garde : des references simples,
        # remplacees d'un bloc (affectation atomique sous le GIL), jamais modifiees en place.
        self._battement = None              # (monotonic, process_time) ; None = pas arme
        self._attributs = {}
        self._sorties = {}                  # identifiant -> deque de monotonic (thread Qt seul)
        self._arret = threading.Event()

        self._minuteur = QTimer(self)
        self._minuteur.setInterval(periode_ms)
        self._minuteur.timeout.connect(self._battre)
        self._minuteur.start()
        # Fin de la fenetre ou de l'application : plus de battement, donc plus de garde
        # (sinon le thread verrait un « gel » sans fin). Une lambda qui ne tient que
        # l'Event : rien de cette garde n'est encore sur pied quand `destroyed` arrive.
        arret = self._arret
        fenetre.destroyed.connect(lambda *_: arret.set())
        application = QCoreApplication.instance()
        if application is not None:
            application.aboutToQuit.connect(arret.set)

        self._thread = threading.Thread(target=self._surveiller, name="garde-gel",
                                        daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ thread Qt

    def compter_sortie(self, identifiant):
        """Branche sur `sig_sortie` de chaque vue : une emission = un paquet recu."""
        file = self._sorties.get(identifiant)
        if file is None:
            file = self._sorties[identifiant] = deque()
        file.append(time.monotonic())

    def _battre(self):
        try:
            maintenant = time.monotonic()
            limite = maintenant - FENETRE_SORTIES_S
            vivants = {self._fenetre.identifiant_de(v) for v in self._fenetre.sessions()}
            sorties = {}
            for identifiant, file in list(self._sorties.items()):
                if identifiant not in vivants:
                    del self._sorties[identifiant]
                    continue
                while file and file[0] < limite:
                    file.popleft()
                if file:
                    sorties[identifiant] = len(file)
            self._attributs = {
                "active": bool(self._fenetre.isActiveWindow()),
                "visible": bool(self._fenetre.isVisible()),
                "minimisee": bool(self._fenetre.isMinimized()),
                "sessions": len(vivants),
                "derniere_demande": getattr(self._fenetre, "_derniere_demande", None),
                "sorties_2s": sorties,
            }
        except Exception:                   # jamais d'exception dans le dock
            pass
        self._battement = (time.monotonic(), time.process_time())

    def arreter(self, *_):
        self._arret.set()
        try:
            self._minuteur.stop()
        except RuntimeError:                # objet C++ deja detruit
            pass

    # ------------------------------------------------------------------ thread de garde

    def _surveiller(self):
        gel = None                          # battement d'avant le gel, tant qu'il dure
        while not self._arret.wait(self._periode):
            battement = self._battement
            if battement is None:
                continue
            ecart = time.monotonic() - battement[0]
            if gel is None:
                if ecart > self._seuil:
                    gel = battement
                    self._debut(battement, ecart)
            elif battement is not gel:
                self._fin(gel, battement)
                gel = None

    def _pile(self):
        cadre = sys._current_frames().get(self._principal)
        if cadre is None:
            return []
        return ["%s:%d %s | %s" % (c.filename, c.lineno, c.name, (c.line or "").strip())
                for c in traceback.extract_stack(cadre, limit=PROFONDEUR_PILE)]

    @staticmethod
    def _veille(duree, cpu):
        return duree > VEILLE_DUREE_S and cpu < VEILLE_CPU_PART * duree

    def _debut(self, battement, ecart):
        try:
            cpu = time.process_time() - battement[1]
            self._ecrire({"type": "debut", "ecart_s": round(ecart, 3),
                          "cpu_s": round(cpu, 3),
                          "veille_probable": self._veille(ecart, cpu),
                          "pile": self._pile(), "attributs": self._attributs})
        except Exception:
            pass

    def _fin(self, avant, apres):
        try:
            duree = apres[0] - avant[0]
            cpu = apres[1] - avant[1]
            self._ecrire({"type": "fin", "duree_s": round(duree, 3),
                          "cpu_s": round(cpu, 3),
                          "veille_probable": self._veille(duree, cpu)})
        except Exception:
            pass

    def _ecrire(self, champs):
        maintenant = time.time()
        ligne = json.dumps(dict({"heure": time.strftime("%Y-%m-%dT%H:%M:%S",
                                                        time.localtime(maintenant))
                                 + ".%03d" % int(maintenant % 1 * 1000),
                                 "pid": os.getpid()}, **champs),
                           ensure_ascii=False, default=str) + "\n"
        quotidien = os.path.join(self._quotidien,
                                 time.strftime("%Y-%m-%d", time.localtime(maintenant)) + ".log")
        try:
            os.makedirs(self._quotidien, exist_ok=True)   # le registre, lui, n'est pas cree
        except Exception:
            pass
        for chemin in (os.path.join(self._registre, NOM_JOURNAL), quotidien):
            try:
                with open(chemin, "a", encoding="utf-8") as fichier:
                    fichier.write(ligne)
            except Exception:
                pass


def brancher(fenetre):
    """La garde de `fenetre`, ou None si `CLAUDE_DOCK_SANS_GARDE=1`."""
    if garde_desactivee():
        return None
    try:
        return GardeGel(fenetre)
    except Exception:
        return None
