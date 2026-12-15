# -*- coding: utf-8 -*-
"""Les bibliotheques du dock restent en memoire ([SPE-15], etape D, 15/12/2026).

Cause mesuree : les gels de 2 a 5 s sont des attentes DISQUE du thread Qt. Le noyau evince des
pages de code (Qt6Gui, Qt6Core, libpython...) peu servies, et les relit sur /DATA au premier
appel ; deux defauts de page ont suffi a 2,1 s de gel (dock_gels/2026-12-15.log, 20:19).
`mlock` charge ces pages et interdit au noyau de les evincer ; les lire sans les verrouiller ne
suffirait pas.

Dans un thread : a froid et disque occupe, la lecture peut durer, et elle figerait la fenetre
qui s'ouvre (ctypes relache le GIL pendant `mlock`). Pas de `mlockall` : il prendrait aussi le
tas et les piles. Non couverts : les bibliotheques chargees APRES l'appel, les polices, et le
tas de Python, que le noyau peut mettre dans l'echange.

Une ligne sur stderr, donc dans claude-dock.log. Aucune erreur ne remonte au dock.
"""

import ctypes
import os
import re
import resource
import sys
import threading
import time

#: `libX.so`, `libX.so.6` ; certaines (libicudata) n'ont que des donnees, sans plage executable.
BIBLIOTHEQUE = re.compile(r"\.so(\.[0-9.]+)?( \(deleted\))?$")


def zones():
    """{chemin: [(debut, taille)]} des programmes et bibliotheques projetes en memoire."""
    fichiers, executables = {}, set()
    with open("/proc/self/maps") as maps:
        for ligne in maps:
            champs = ligne.rstrip("\n").split(None, 5)
            if len(champs) < 6 or not champs[5].startswith("/"):
                continue
            droits, chemin = champs[1], champs[5]
            if "x" in droits or BIBLIOTHEQUE.search(chemin):
                executables.add(chemin)
            if droits[0] == "r":            # « ---p » : rien a lire, mlock le refuserait
                debut, fin = (int(borne, 16) for borne in champs[0].split("-"))
                fichiers.setdefault(chemin, []).append((debut, fin - debut))
    return {chemin: plages for chemin, plages in fichiers.items() if chemin in executables}


def verrouille_mo():
    """`VmLck` de ce processus, en Mo."""
    with open("/proc/self/status") as statut:
        for ligne in statut:
            if ligne.startswith("VmLck:"):
                return int(ligne.split()[1]) * 1024 / 1e6
    return 0.0


def verrouiller():
    """Verrouille les bibliotheques deja chargees ; rend la ligne de compte rendu."""
    depart = time.monotonic()
    souple, dure = resource.getrlimit(resource.RLIMIT_MEMLOCK)
    if souple != dure:
        resource.setrlimit(resource.RLIMIT_MEMLOCK, (dure, dure))
    mlock = ctypes.CDLL(None, use_errno=True).mlock
    mlock.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
    fichiers, echecs, refuses = zones(), {}, 0
    for plages in fichiers.values():
        for debut, taille in plages:
            if mlock(debut, taille):
                erreur = os.strerror(ctypes.get_errno())
                echecs[erreur] = echecs.get(erreur, 0) + 1
                refuses += taille
    if souple != dure:                      # les sessions lancees ensuite n'en heritent pas
        resource.setrlimit(resource.RLIMIT_MEMLOCK, (souple, dure))
    ligne = "verrou memoire : %d fichiers, %.1f Mo verrouilles, %.2f s" % (
        len(fichiers), verrouille_mo(), time.monotonic() - depart)
    if echecs:
        ligne += " ; ECHEC sur %.1f Mo (%s), limite memlock %s" % (
            refuses / 1e6, ", ".join("%s x%d" % paire for paire in echecs.items()),
            "illimitee" if dure == resource.RLIM_INFINITY else "%.1f Mo" % (dure / 1e6))
    return ligne


def _travail():
    try:
        ligne = verrouiller()
    except Exception as erreur:             # jamais d'exception dans le dock
        ligne = "verrou memoire : abandonne, %r" % erreur
    try:
        print(time.strftime("%F %T"), ligne, file=sys.stderr, flush=True)
    except Exception:
        pass


def lancer():
    """A appeler une fois, les bibliotheques Qt chargees ; rend le thread, None s'il n'a pu partir."""
    try:
        thread = threading.Thread(target=_travail, name="verrou-memoire", daemon=True)
        thread.start()
        return thread
    except Exception:
        return None
