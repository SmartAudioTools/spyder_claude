# -*- coding: utf-8 -*-
"""[CLA-122] Le volet d'apercu suit les reecritures du fichier, meme sans inotify.

Le professeur, 22/12/2026 23:35 : le visualiseur « devrait se recharger tout seul ». Dans le
bac, la surveillance inotify marche (banc w261 de SmartOS_essais) ; dans le dock, un addPath
refuse (limite de surveillances du compte) passait inapercu. Ces cas remplacent donc la
surveillance par une SURVEILLANCE MUETTE (addPath rend False, aucun signal) : seule la sonde
peut recharger. La vue est fausse : elle note le CONTENU du fichier a chaque chargement, ce
qui dit aussi si une page vide (troncature d'un `open("w")`) a ete chargee.
"""

import os
import shutil
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from qtpy.QtCore import QCoreApplication, QObject, Signal  # noqa: E402
from qtpy.QtWidgets import QApplication, QWidget  # noqa: E402

APP = QApplication.instance() or QApplication([])

from spyder_claude.autonome import apercu  # noqa: E402


class SurveillanceMuette(QObject):
    """QFileSystemWatcher dont chaque addPath echoue (inotify_add_watch en ENOSPC)."""
    fileChanged = Signal(str)
    directoryChanged = Signal(str)

    def addPath(self, _chemin):
        return False

    def removePaths(self, chemins):
        return list(chemins)

    def files(self):
        return []

    def directories(self):
        return []


class FausseVue(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.chemin = None
        self.contenus = []

    def setUrl(self, url):
        self.chemin = url.toLocalFile()
        self._lire()

    def reload(self):
        self._lire()

    def _lire(self):
        with open(self.chemin) as fichier:
            self.contenus.append(fichier.read())


def attendre(condition, delai=3.0):
    fin = time.monotonic() + delai
    while not condition() and time.monotonic() < fin:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    QCoreApplication.processEvents()


class Banc(unittest.TestCase):
    MUETTE = True

    def setUp(self):
        self.dossier = tempfile.mkdtemp(prefix="test_apercu_")
        self.addCleanup(shutil.rmtree, self.dossier, True)
        self.page = os.path.join(self.dossier, "page.html")
        self.ecrire_sur_place("v0")
        for nom, valeur in (("fabriquer_vue", FausseVue),
                            ("QFileSystemWatcher", SurveillanceMuette if self.MUETTE
                             else apercu.QFileSystemWatcher)):
            self.addCleanup(setattr, apercu, nom, getattr(apercu, nom))
            setattr(apercu, nom, valeur)
        self.apercu = apercu.Apercu()
        self.addCleanup(self.apercu.deleteLater)
        self.apercu._minuterie.setInterval(10)
        if hasattr(self.apercu, "_sonde"):     # absente avant [CLA-122] : le banc tourne aussi
            self.apercu._sonde.setInterval(40)  # sur l'ancien module, pour le voir echouer
        self.apercu.montrer(self.page)
        self.contenus = self.apercu.vue.contenus

    def ecrire_sur_place(self, texte):
        with open(self.page, "w") as fichier:
            fichier.write(texte)

    def ecrire_par_renommage(self, texte):
        with open(self.page + ".tmp", "w") as fichier:
            fichier.write(texte)
        os.replace(self.page + ".tmp", self.page)

    def verifier_suit(self, ecrire):
        for i in (1, 2, 3):
            ecrire("v%d" % i)
            attendre(lambda: self.contenus[-1] == "v%d" % i)
            self.assertEqual(self.contenus[-1], "v%d" % i)


class TestSansInotify(Banc):
    """Echouent sans la sonde : la page reste sur v0."""

    def test_reecriture_sur_place(self):
        self.verifier_suit(self.ecrire_sur_place)

    def test_reecriture_par_renommage(self):
        self.verifier_suit(self.ecrire_par_renommage)

    def test_fichier_absent_puis_revenu(self):
        os.rename(self.page, self.page + ".ancien")
        attendre(lambda: False, 0.3)
        self.assertEqual(self.contenus, ["v0"])
        self.ecrire_par_renommage("v1")
        attendre(lambda: self.contenus[-1] == "v1")
        self.assertEqual(self.contenus[-1], "v1")


class TestTroncature(Banc):
    """Ecriture en deux temps : troncature, pause plus longue que DELAI et que la sonde,
    puis contenu. Sans le correctif, une page VIDE est chargee pendant la pause."""
    MUETTE = False

    def test_jamais_de_page_vide(self):
        fichier = open(self.page, "w")
        self.addCleanup(fichier.close)
        attendre(lambda: False, 0.4)
        fichier.write("v1")
        fichier.close()
        attendre(lambda: self.contenus[-1] == "v1")
        self.assertEqual(self.contenus[-1], "v1")
        self.assertNotIn("", self.contenus)


class TestAvecInotify(Banc):
    """Non-regression : la vraie surveillance, sur place puis par renommage, sonde ARRETEE
    (sinon elle suffirait a faire passer ces cas, surveillance cassee ou non)."""
    MUETTE = False

    def setUp(self):
        super().setUp()
        if hasattr(self.apercu, "_sonde"):
            self.apercu._sonde.stop()

    def test_reecriture_sur_place(self):
        self.verifier_suit(self.ecrire_sur_place)

    def test_reecriture_par_renommage(self):
        self.verifier_suit(self.ecrire_par_renommage)


if __name__ == "__main__":
    unittest.main()
