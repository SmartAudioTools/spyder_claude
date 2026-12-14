"""Reprise du canal du menu de Dolphin par `FenetreClaude.ecouter` ([VER-2], 11/12/2026).

Le correctif du 30/11/2026 (85b7a72) : un dock qui n'ecoute pas re-essaie toutes les 5 s et
prend le canal des que celui qui le tenait se ferme ; il re-ecoute si le socket est efface
sous lui. Il n'avait ete prouve que sur un banc simule jete apres usage ; ce fichier le garde.

Le bac a sable de Claude interdit `listen()` sur un socket AF_UNIX : QLocalServer et
QLocalSocket sont remplaces par des doublures qui tiennent un VRAI fichier au chemin du canal
(c'est lui que `ecouter` teste par os.path.exists). Le minuteur, lui, est le vrai QTimer.
Sans le correctif, `test_le_minuteur_prend_le_canal_libere_sans_appel` echoue : rien ne
rappelle `ecouter` apres le premier essai.
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy.QtCore import QObject  # noqa: E402
from qtpy.QtTest import QTest  # noqa: E402
from qtpy.QtWidgets import QApplication  # noqa: E402

APP = QApplication.instance() or QApplication([])

from spyder_claude.autonome import fenetre  # noqa: E402

ECOUTES = {}   # chemin -> doublure de serveur qui l'a ouvert


class _Signal:
    def connect(self, *_):
        pass


class FauxServeur:
    """QLocalServer : listen cree le fichier, close l'efface (comme Qt)."""

    def __init__(self, parent=None):
        self.newConnection = _Signal()
        self._chemin = None

    @staticmethod
    def removeServer(chemin):
        if os.path.exists(chemin):
            os.remove(chemin)

    def listen(self, chemin):
        if os.path.exists(chemin):
            return False
        open(chemin, "w").close()
        self._chemin = chemin
        ECOUTES[chemin] = self
        return True

    def isListening(self):
        return self._chemin is not None

    def close(self):
        if self._chemin is not None:
            if ECOUTES.get(self._chemin) is self:
                del ECOUTES[self._chemin]
                if os.path.exists(self._chemin):
                    os.remove(self._chemin)
            self._chemin = None


class FausseSonde:
    """QLocalSocket : connecte seulement si le fichier existe ET qu'un serveur l'ecoute."""

    def __init__(self, parent=None):
        self._ok = False

    def connectToServer(self, chemin):
        serveur = ECOUTES.get(chemin)
        self._ok = (os.path.exists(chemin) and serveur is not None
                    and serveur.isListening())

    def waitForConnected(self, _ms):
        return self._ok

    def abort(self):
        pass


class Dock(QObject):
    """Le strict necessaire de FenetreClaude pour `ecouter`."""

    ecouter = fenetre.FenetreClaude.ecouter

    def _accepter(self):
        pass


class TestRepriseDuCanal(unittest.TestCase):

    def setUp(self):
        self.temporaire = tempfile.mkdtemp(prefix="canal_dolphin_")
        ECOUTES.clear()
        for cible in (mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": self.temporaire,
                                              # [CLA-69] jamais le vrai dock_gels
                                              "CLAUDE_DOCK_GELS": self.temporaire}),
                      mock.patch.object(fenetre, "QLocalServer", FauxServeur),
                      mock.patch.object(fenetre, "QLocalSocket", FausseSonde)):
            cible.start()
            self.addCleanup(cible.stop)
        self.canal = fenetre.chemin_du_canal()
        self.docks = []

    def tearDown(self):
        for d in self.docks:
            d._reprise_canal.stop()
            d.deleteLater()
        shutil.rmtree(self.temporaire, ignore_errors=True)

    def dock(self):
        d = Dock()
        self.docks.append(d)
        return d

    def test_chemin_du_canal_sous_xdg_runtime_dir(self):
        self.assertEqual(self.canal, os.path.join(self.temporaire, "claude-dock.sock"))

    def test_second_dock_n_ecoute_pas_mais_arme_le_minuteur_de_5_s(self):
        a, b = self.dock(), self.dock()
        self.assertTrue(a.ecouter())
        self.assertFalse(b.ecouter())
        self.assertEqual(b._reprise_canal.interval(), 5000)
        self.assertTrue(b._reprise_canal.isActive())

    def test_le_minuteur_prend_le_canal_libere_sans_appel(self):
        """Cas du 30/11 : le dock qui tenait le canal se ferme, le restant le reprend seul."""
        a, b = self.dock(), self.dock()
        a.ecouter()
        b.ecouter()
        b._reprise_canal.setInterval(50)   # 5 s au reel, 50 ms au banc
        a._reprise_canal.stop()
        a._serveur.close()                 # le premier dock se ferme : socket efface
        self.assertFalse(os.path.exists(self.canal))
        QTest.qWait(400)
        self.assertTrue(b._serveur.isListening())
        self.assertIs(ECOUTES.get(self.canal), b._serveur)
        self.assertTrue(os.path.exists(self.canal))

    def test_socket_efface_sous_un_dock_qui_ecoute_est_recree(self):
        a = self.dock()
        a.ecouter()
        a._reprise_canal.setInterval(50)
        os.remove(self.canal)              # efface sous un serveur encore actif
        QTest.qWait(400)
        self.assertTrue(os.path.exists(self.canal))
        self.assertIs(ECOUTES.get(self.canal), a._serveur)

    def test_un_seul_minuteur_par_dock(self):
        a = self.dock()
        minuteur = (a.ecouter(), a._reprise_canal)[1]
        a.ecouter()
        a.ecouter()
        self.assertIs(a._reprise_canal, minuteur)

    def test_socket_orphelin_d_un_dock_mort_est_repris(self):
        open(self.canal, "w").close()      # fichier sans serveur : dock tue
        a = self.dock()
        self.assertTrue(a.ecouter())
        self.assertIs(ECOUTES.get(self.canal), a._serveur)


if __name__ == "__main__":
    unittest.main()
