# -*- coding: utf-8 -*-
"""[CLA-46] Le filtre des depots du dock : reglages, jeux « pro » / « perso », combobox.
Reglages dans un QSettings JETABLE ; aucune session lancee."""

import os
import shutil
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from qtpy.QtCore import QSettings, Qt  # noqa: E402
from qtpy.QtWidgets import QApplication  # noqa: E402

APP = QApplication.instance() or QApplication([])

from spyder_claude.autonome import filtre_depots as fd  # noqa: E402


class TestReglages(unittest.TestCase):

    def setUp(self):
        self.temporaire = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temporaire, True)
        self.r = QSettings(os.path.join(self.temporaire, "d.ini"), QSettings.IniFormat)

    def test_masques_relus_normalises_et_valeur_abimee_ignoree(self):
        self.assertEqual(fd.lire_masques(self.r), set())
        fd.ecrire_masques(self.r, {"/a/", "/b"})
        self.assertEqual(fd.lire_masques(self.r), {"/a", "/b"})
        self.r.setValue(fd.CLE_MASQUES, "{pas du json")
        self.assertEqual(fd.lire_masques(self.r), set())

    def test_jeu_enregistre_puis_rappele_masque_le_reste_meme_le_nouveau(self):
        fd.enregistrer_jeu(self.r, "pro", ["/Prof/", "/SmartTeacher"])
        fd.enregistrer_jeu(self.r, "inconnu", ["/x"])     # seuls pro et perso sont relus
        jeux = fd.lire_jeux(self.r)
        self.assertEqual(jeux, {"pro": ["/Prof", "/SmartTeacher"]})
        connus = ["/Prof", "/SmartTeacher", "/MAO", "/Nouveau"]
        self.assertEqual(fd.masques_du_jeu(jeux["pro"], connus), {"/MAO", "/Nouveau"})

    def test_filtrer_garde_l_ordre(self):
        self.assertEqual(fd.filtrer(["/c", "/a/", "/b"], {"/a"}), ["/c", "/b"])
        self.assertIs(fd.est_masque(None, {"/a"}), False)


class TestCombo(unittest.TestCase):

    def setUp(self):
        self.connus = ["/d/Prof", "/d/SmartOS", "/d/MAO"]
        self.masques = {"/d/MAO"}
        self.jeux = {}
        self.recus, self.enregistres = [], []
        self.combo = fd.ComboDepots(lambda: self.connus, lambda: self.masques,
                                    lambda: self.jeux)
        self.combo.sig_masques.connect(self._recevoir)
        self.combo.sig_enregistrer.connect(lambda nom, c: self.enregistres.append((nom, c)))
        self.addCleanup(self.combo.deleteLater)

    def _recevoir(self, masques):
        self.recus.append(set(masques))
        self.masques = set(masques)       # ce que fait le dock

    def rangee(self, texte):
        modele = self.combo.model()
        for i in range(modele.rowCount()):
            libelle = modele.item(i).text() if modele.item(i) is not None else ""
            if libelle.lstrip(fd.COCHE + fd.DECOCHE + " ").startswith(texte) \
                    or libelle.startswith(texte):          # [CLA-68] case dans le libelle
                return i
        raise AssertionError(texte)

    def test_titre_et_cases_suivent_le_filtre(self):
        self.assertEqual(self.combo.currentText(), "2/3")
        self.assertEqual(self.combo.coches(), ["/d/Prof", "/d/SmartOS"])

    def test_decocher_reste_ouvert_et_emet_les_masques(self):
        self.assertTrue(self.combo.activer_ligne(self.rangee("SmartOS")))
        self.assertEqual(self.recus, [{"/d/SmartOS", "/d/MAO"}])
        self.assertEqual(self.combo.currentText(), "1/3")
        self.assertTrue(self.combo.activer_ligne(self.rangee("MAO")))
        self.assertEqual(self.recus[-1], {"/d/SmartOS"})

    def test_jeu_absent_inerte_puis_enregistre_et_rappele(self):
        self.assertTrue(self.combo.activer_ligne(self.rangee("★ Jeu « pro »")))
        self.assertEqual(self.recus, [])
        self.assertFalse(self.combo.activer_ligne(self.rangee("Enregistrer ces cases comme « pro »")))
        self.assertEqual(self.enregistres, [("pro", ["/d/Prof", "/d/SmartOS"])])
        self.jeux = {"pro": ["/d/Prof", "/d/SmartOS"], "perso": ["/d/MAO"]}
        self.combo.reconstruire()
        self.assertEqual(self.combo.currentText(), "pro")
        self.assertFalse(self.combo.activer_ligne(self.rangee("★ Jeu « perso »")))
        self.assertEqual(self.recus[-1], {"/d/Prof", "/d/SmartOS"})
        self.assertEqual(self.combo.currentText(), "perso")

    def test_clavier_revient_a_la_ligne_de_titre(self):
        self.combo.activated.emit(self.rangee("Prof"))
        self.assertEqual(self.recus, [{"/d/Prof", "/d/MAO"}])
        self.assertEqual(self.combo.currentIndex(), 0)


if __name__ == "__main__":
    unittest.main()
