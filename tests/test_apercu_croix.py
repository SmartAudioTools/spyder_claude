# -*- coding: utf-8 -*-
"""[CLA-123] La croix du panneau d'apercu recoit bien le clic.

Le professeur, 24/12/2026 : « la croix du dock html ne le ferme pas ». Le panneau est ancre a
droite d'une fenetre SANS CADRE, dont la poignee du coin haut-droit (spyder_window_controls,
toujours remontee au-dessus du contenu) recouvrait la croix : `childAt()` au centre de la croix
rendait la poignee. Le banc pose le panneau comme fenetre.ouvrir_un_apercu (QDockWidget a
droite, Apercu dedans, montrer()), la vue web remplacee par un QWidget.
"""

import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ICI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ICI, ".."))
sys.path.insert(0, os.path.join(ICI, "..", "..", "spyder_window_controls"))

from qtpy.QtCore import Qt  # noqa: E402
from qtpy.QtWidgets import (QAbstractButton, QApplication, QDockWidget,  # noqa: E402
                            QMainWindow, QWidget)

APP = QApplication.instance() or QApplication([])

from spyder_claude.autonome import apercu  # noqa: E402
from spyder_window_controls.spyder.resize import ResizeGrips  # noqa: E402


class FausseVue(QWidget):
    def setUrl(self, _url):
        pass

    def reload(self):
        pass


class TestCroix(unittest.TestCase):

    def setUp(self):
        self._vraie = apercu.fabriquer_vue
        apercu.fabriquer_vue = FausseVue
        self.dossier = tempfile.mkdtemp()
        page = os.path.join(self.dossier, "page.html")
        with open(page, "w") as fichier:
            fichier.write("<p>x</p>")
        self.fen = QMainWindow()
        self.fen.setWindowFlag(Qt.FramelessWindowHint, True)
        self.fen.setCentralWidget(QWidget())
        self.fen.resize(900, 700)
        self.fen.show()
        self.poignees = ResizeGrips(self.fen)
        # meme ordre que fenetre.ouvrir_un_apercu
        self.apercu = apercu.Apercu()
        self.panneau = QDockWidget(self.apercu.windowTitle(), self.fen)
        self.panneau.setWidget(self.apercu)
        self.apercu.windowTitleChanged.connect(self.panneau.setWindowTitle)
        self.fen.addDockWidget(Qt.RightDockWidgetArea, self.panneau)
        self.apercu.montrer(page)
        self.panneau.show()
        for _ in range(5):
            APP.processEvents()

    def tearDown(self):
        apercu.fabriquer_vue = self._vraie
        self.fen.close()
        self.fen.deleteLater()
        APP.processEvents()

    def _bouton(self, nom):
        # la barre posee par le greffon si elle existe (les boutons d'origine restent, caches)
        barre = self.panneau.titleBarWidget() or self.panneau
        bouton = barre.findChild(QAbstractButton, nom)
        self.assertIsNotNone(bouton, nom)
        self.assertTrue(bouton.isVisible(), nom)
        return bouton

    def test_croix_et_detacher_non_recouverts(self):
        for nom in ("qt_dockwidget_closebutton", "qt_dockwidget_floatbutton"):
            bouton = self._bouton(nom)
            for point in (bouton.rect().center(), bouton.rect().topRight(),
                          bouton.rect().topLeft()):
                cible = self.fen.childAt(bouton.mapTo(self.fen, point))
                self.assertIs(cible, bouton, "%s recouvert par %s" % (nom, type(cible).__name__))

    def test_croix_ferme_et_globe_rouvre(self):
        self._bouton("qt_dockwidget_closebutton").click()
        APP.processEvents()
        self.assertTrue(self.panneau.isHidden())
        self.panneau.show()          # ce que fait le globe ([CLA-39])
        self.assertFalse(self.panneau.isHidden())

    def test_titre_suit_la_page(self):
        barre = self.panneau.titleBarWidget()
        self.assertIsNotNone(barre)
        self.assertIn("page.html", self.panneau.windowTitle())
        self.assertEqual(barre.findChild(type(barre.layout().itemAt(0).widget())).text(),
                         self.panneau.windowTitle())

    def test_long_nom_n_elargit_pas_le_panneau(self):
        """Relecture : un QLabel non compressible imposait le titre entier comme largeur minimale."""
        court = self.panneau.minimumSizeHint().width()
        long_ = os.path.join(self.dossier, "x" * 120 + ".html")
        with open(long_, "w") as fichier:
            fichier.write("<p>y</p>")
        self.apercu.montrer(long_)
        APP.processEvents()
        self.assertLessEqual(self.panneau.minimumSizeHint().width(), court + 5)

    def test_montrer_deux_fois_une_seule_barre(self):
        barre = self.panneau.titleBarWidget()
        self.apercu.montrer(os.path.join(self.dossier, "page.html"))
        self.assertIs(self.panneau.titleBarWidget(), barre)


if __name__ == "__main__":
    unittest.main()
