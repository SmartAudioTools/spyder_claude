# -*- coding: utf-8 -*-
"""Le dock AUTONOME (`claude-dock`), monte hors de Spyder.

⚠ CE BANC NE LANCE JAMAIS `claude` : les vues sont fausses (aucun shell, aucun pty) et ce
qu'elles « tapent » est seulement enregistre dans `envois`. Un `claude -r <id>` reel sur
un identifiant reel reprendrait une conversation de l'utilisateur — exigence du
Superviseur, 11/10/2026. Les reglages vont dans un QSettings JETABLE (INI sous un dossier
temporaire), le registre dans un XDG_RUNTIME_DIR temporaire : rien du vrai dock n'est lu
ni ecrit.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from qtpy.QtCore import (QEvent, QObject, QPoint, QPointF, QSettings, Qt,  # noqa: E402
                         QTimer, Signal)
from qtpy.QtGui import QIcon, QKeyEvent, QWheelEvent  # noqa: E402
from qtpy.QtDBus import QDBusMessage  # noqa: E402
from qtpy.QtTest import QTest  # noqa: E402
from qtpy.QtWidgets import (QApplication, QPushButton, QTabBar,  # noqa: E402
                            QVBoxLayout, QWidget)

APP = QApplication.instance() or QApplication([])

from spyder_claude import etat_instances, saisie, usage  # noqa: E402
from spyder_claude.autonome import fenetre as fenetre_module, filtre_depots  # noqa: E402
from spyder_claude.autonome.fenetre import (FenetreClaude,  # noqa: E402
                                            dossier_de_la_ligne_de_commande,
                                            demande_de_la_ligne_de_commande)


class FausseVue(QWidget):
    """Ce que la fenetre attend d'une vue Konsole, et rien de plus."""

    sig_titre = Signal(str)
    sig_termine = Signal(int)
    sig_sortie = Signal()
    sig_fond = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.arrets = []
        self.envois = []
        self.demarrages = []
        self.schemas = []
        self.liserets = []
        self.pids = (42, 42)
        disposition = QVBoxLayout(self)
        disposition.addWidget(QWidget(self))

    def demarrer(self, commande=None, repertoire=None, environnement=None):
        self.demarrages.append((commande, repertoire, environnement))

    def arreter(self, force=False):
        self.arrets.append(force)

    def envoyer(self, texte):
        self.envois.append(texte)

    def appliquer_schema(self, nom):
        self.schemas.append(nom)

    def poser_liseret(self, couleur, double=True):
        self.liserets.append((couleur, double))

    def pid_shell(self):
        return self.pids[0]

    def pid_premier_plan(self):
        return self.pids[1]

    def terminer(self):
        """Ce que fait la vraie vue quand le shell sort."""
        self.sig_termine.emit(0)


class Banc(unittest.TestCase):

    def setUp(self):
        self.temporaire = tempfile.mkdtemp()
        self._xdg = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = self.temporaire
        # Jamais le spyder.ini reel : la reprise y lit les sessions de SmartPythonEditor.
        self._confdir = os.environ.get("SPYDER_CONFDIR")
        os.environ["SPYDER_CONFDIR"] = os.path.join(self.temporaire, "spyder-py3")
        # [CLA-69] La copie quotidienne des gels : jamais le vrai dossier dock_gels.
        self._gels = os.environ.get("CLAUDE_DOCK_GELS")
        os.environ["CLAUDE_DOCK_GELS"] = os.path.join(self.temporaire, "dock_gels")
        self.chemin_reglages = os.path.join(self.temporaire, "claude-dock.ini")
        self.fenetres = []

    def tearDown(self):
        for fenetre in self.fenetres:
            fenetre._minuteur.stop()
            fenetre._en_fermeture = True
            fenetre.deleteLater()
        APP.processEvents()
        if self._xdg is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self._xdg
        if self._confdir is None:
            os.environ.pop("SPYDER_CONFDIR", None)
        else:
            os.environ["SPYDER_CONFDIR"] = self._confdir
        if self._gels is None:
            os.environ.pop("CLAUDE_DOCK_GELS", None)
        else:
            os.environ["CLAUDE_DOCK_GELS"] = self._gels
        shutil.rmtree(self.temporaire, ignore_errors=True)

    def reglages(self, **valeurs):
        reglages = QSettings(self.chemin_reglages, QSettings.IniFormat)
        reglages.setValue("commande", "cat")   # inerte, et jamais lancee : vues fausses
        for cle, valeur in valeurs.items():
            reglages.setValue(cle, valeur)
        reglages.sync()
        return reglages

    def fenetre(self, theme=None, **valeurs):
        # Jamais le vrai claude-voix.sh : un script absent, que `TestTitre` remplace.
        fenetre = FenetreClaude(reglages=self.reglages(**valeurs), dossier=self.temporaire,
                                fabrique_vue=FausseVue, theme=theme,
                                script_voix=getattr(self, "script_voix",
                                                    os.path.join(self.temporaire, "absent")))
        # [SPE-16] Pas de boite de confirmation a chaque close() du banc ; TestFermeture la teste.
        fenetre._extinction_en_cours = lambda: True
        self.fenetres.append(fenetre)
        return fenetre

    def statusline(self, pid, pane, session, dossier="/projet", horodatage=1):
        """Ce qu'ecrit claude-statusline.sh pour une instance vivante (`pid`)."""
        usage.deposer_usage(pid, {"CU_PANE": pane, "CU_SESSION": session,
                                  "CU_DOSSIER": dossier, "CU_HORODATAGE": horodatage,
                                  "CU_CENTIMES": 0},
                            dossier=os.path.join(self.temporaire, "claude-windows"))


class TestOuverture(Banc):

    def test_demarrer_ouvre_une_session_quand_rien_n_est_memorise(self):
        f = self.fenetre()
        f.demarrer()
        self.assertEqual(len(f.sessions()), 1)
        vue = f.sessions()[0]
        self.assertEqual(vue.demarrages[0][1], self.temporaire)
        self.assertIn("SPYDER_CLAUDE_PANE", vue.demarrages[0][2])
        self.assertEqual(vue.envois, ["clear; cat\n"])
        self.assertEqual(f._onglets.count(), 1)

    def test_la_croix_d_onglet_ferme_son_propre_onglet(self):
        """La croix retrouve SON onglet, meme apres une fermeture qui decale les index."""
        f = self.fenetre()
        a, b, c = f.ouvrir_session(), f.ouvrir_session(), f.ouvrir_session()
        barre = f._onglets.tabBar()
        f._fermer_par_croix(barre.tabButton(2, QTabBar.RightSide))
        self.assertEqual(c.arrets, [False])
        self.assertEqual((a.arrets, b.arrets), ([], []))
        c.terminer()
        self.assertEqual(f.sessions(), [a, b])
        f._fermer_par_croix(barre.tabButton(1, QTabBar.RightSide))
        self.assertEqual(b.arrets, [False])

    def test_jamais_zero_session(self):
        f = self.fenetre()
        vue = f.ouvrir_session()
        f._debut_derniere_session -= 10
        vue.terminer()
        APP.processEvents()
        self.assertEqual(len(f.sessions()), 1)
        self.assertIsNot(f.sessions()[0], vue)

    def test_sortie_immediate_ne_relance_pas_en_boucle(self):
        f = self.fenetre()
        vue = f.ouvrir_session()
        vue.terminer()
        APP.processEvents()
        self.assertEqual(f.sessions(), [])
        self.assertEqual(f._onglets.widget(0).objectName(), "etat_vide")


class TestMosaique(Banc):

    def test_aller_retour_garde_les_sessions_et_leurs_croix(self):
        f = self.fenetre()
        vues = [f.ouvrir_session() for _ in range(3)]
        f.basculer_mosaique(True)
        self.assertTrue(f.en_mosaique())
        self.assertTrue(f._onglets.isHidden())
        self.assertEqual(len(f._mosaique.cellules()), 3)
        f.basculer_mosaique(False)
        self.assertFalse(f.en_mosaique())
        self.assertEqual([f._vue_a(i) for i in range(3)], vues)
        for index in range(3):
            self.assertIsNotNone(f._onglets.tabBar().tabButton(index, QTabBar.RightSide))

    def test_l_onglet_ne_reserve_que_la_place_de_la_croix(self):
        """[CLA-116] « enlever les jauges des barres de titre [...] ça prend de la place pour
        rien » (le professeur, 21/12/2026). Echoue sans le retrait : coin de 34 px."""
        f = self.fenetre()
        f.ouvrir_session()
        f.ouvrir_session()
        barre = f._onglets.tabBar()
        croix = barre.tabButton(0, QTabBar.RightSide)
        self.assertEqual((croix.width(), croix.height()), (18, 22))
        self.assertEqual((croix.sizeHint().width(), croix.sizeHint().height()), (18, 22))
        croix.click()                       # et elle ferme SON onglet
        self.assertEqual([vue.arrets for vue in f.sessions()], [[False], []])

    def test_aller_retour_garde_les_memes_croix(self):
        # 13/11/2026 : les onglets et leurs croix restent pendant la
        # mosaique au lieu d'etre detruits puis recrees a chaque bascule.
        f = self.fenetre()
        for _ in range(3):
            f.ouvrir_session()
        barre = f._onglets.tabBar()
        avant = [barre.tabButton(i, QTabBar.RightSide) for i in range(3)]
        f.basculer_mosaique(True)
        f.basculer_mosaique(False)
        self.assertEqual([barre.tabButton(i, QTabBar.RightSide) for i in range(3)], avant)

    def test_session_ouverte_ou_fermee_en_mosaique_refait_les_onglets(self):
        f = self.fenetre()
        a, b = f.ouvrir_session(), f.ouvrir_session()
        f.basculer_mosaique(True)
        c = f.ouvrir_session()
        a.terminer()
        QApplication.processEvents()
        f.basculer_mosaique(False)
        self.assertEqual([f._vue_a(i) for i in range(f._onglets.count())], [b, c])
        for index in range(2):
            self.assertIsNotNone(f._onglets.tabBar().tabButton(index, QTabBar.RightSide))

    def test_fermeture_en_mosaique(self):
        f = self.fenetre()
        a, b = f.ouvrir_session(), f.ouvrir_session()
        f.basculer_mosaique(True)
        b.terminer()
        self.assertEqual(f.sessions(), [a])
        self.assertTrue(f.en_mosaique())
        self.assertEqual(len(f._mosaique.cellules()), 1)

    def test_le_bouton_reduire_n_est_pas_pose(self):
        f = self.fenetre()
        f.ouvrir_session()
        f.basculer_mosaique(True)
        self.assertNotIn(f._mosaique._bouton_reduire, f._mosaique._boutons_de_titre)
        self.assertFalse(f._mosaique._bouton_reduire.isVisible())


class _Redimensions(QObject):
    """Compte les QEvent.Resize recus par chaque vue observee."""

    def __init__(self, vues):
        super().__init__()
        self.comptes = {vue: 0 for vue in vues}
        for vue in vues:
            vue.installEventFilter(self)

    def eventFilter(self, objet, evenement):  # noqa: N802 - API Qt
        if evenement.type() == QEvent.Resize and objet in self.comptes:
            self.comptes[objet] += 1
        return False


class TestBasculeSansToucherAuxVues(Banc):
    """« on ne peut pas juste ne pas toucher aux fenêtres en vue onglet tant qu'on ne les
    rouvre pas ? » (utilisateur, 12/11/2026). Avant : le retour aux onglets defaisait la
    mosaique (toutes les vues reparentees), le passage en mosaique la refaisait (toutes
    reparentees et redimensionnees) - chaque terminal faisait redessiner Claude Code."""

    def fenetre_en_mosaique(self, nombre=4):
        f = self.fenetre()
        vues = [f.ouvrir_session() for _ in range(nombre)]
        f.resize(900, 700)
        f.show()
        APP.processEvents()
        f.basculer_mosaique(True)
        APP.processEvents()
        return f, vues

    def test_aller_retour_ne_touche_pas_aux_vues_jamais_ouvertes(self):
        f, (a, b, c, d) = self.fenetre_en_mosaique()
        cellules = {vue: f._mosaique.cellule_de(vue) for vue in (a, b, c, d)}
        tailles = {vue: vue.size() for vue in (a, b, c, d)}
        f._onglets.setCurrentIndex(0)
        c.setFocus()
        espion = _Redimensions([b, c, d])
        f.basculer_mosaique(False)
        APP.processEvents()
        self.assertIs(f._vue_a(f._onglets.currentIndex()), c)
        f.basculer_mosaique(True)
        APP.processEvents()
        # Meme mosaique, memes cellules (memes objets), chaque vue dedans.
        self.assertEqual({v: f._mosaique.cellule_de(v) for v in (a, b, c, d)}, cellules)
        for vue in (a, b, c, d):
            self.assertIs(vue.parentWidget(), cellules[vue])
        # b et d n'ont jamais ete montrees en onglets : ni parent, ni taille, ni evenement.
        self.assertEqual((espion.comptes[b], espion.comptes[d]), (0, 0))
        self.assertEqual((b.size(), d.size()), (tailles[b], tailles[d]))
        # c, montree en onglet, a retrouve sa taille de cellule.
        self.assertEqual(c.size(), tailles[c])

    def test_le_changement_d_onglet_emprunte_et_rend_la_bonne_vue(self):
        f, (a, b, c, d) = self.fenetre_en_mosaique()
        a.setFocus()
        f.basculer_mosaique(False)
        APP.processEvents()
        self.assertIs(a.parentWidget(), f._emplacements[a])
        f._onglets.setCurrentIndex(2)
        APP.processEvents()
        self.assertIs(c.parentWidget(), f._emplacements[c])
        self.assertIs(a.parentWidget(), f._mosaique.cellule_de(a))
        for vue in (b, d):
            self.assertIs(vue.parentWidget(), f._mosaique.cellule_de(vue))
        self.assertTrue(c.isVisible())
        self.assertFalse(a.isVisible())

    def test_le_clavier_suit_le_changement_d_onglet(self):
        f, (a, b, c, d) = self.fenetre_en_mosaique()
        f.activateWindow()
        a.setFocus()
        f.basculer_mosaique(False)
        APP.processEvents()
        f._onglets.setCurrentIndex(1)
        APP.processEvents()
        actif = APP.focusWidget()
        self.assertTrue(actif is b or b.isAncestorOf(actif))

    def test_fermeture_en_onglets_puis_mosaique(self):
        f, (a, b, c, d) = self.fenetre_en_mosaique()
        b.setFocus()
        f.basculer_mosaique(False)
        APP.processEvents()
        self.assertIs(f._vue_a(f._onglets.currentIndex()), b)
        b.terminer()                      # la vue montree
        d.terminer()                      # une vue restee dans sa cellule cachee
        APP.processEvents()
        self.assertEqual(f.sessions(), [a, c])
        self.assertEqual([f._vue_a(i) for i in range(f._onglets.count())], [a, c])
        courante = f._vue_a(f._onglets.currentIndex())
        self.assertIs(courante.parentWidget(), f._emplacements[courante])
        f.basculer_mosaique(True)
        APP.processEvents()
        self.assertEqual([cellule.vue for cellule in f._mosaique.cellules()], [a, c])
        for vue in (a, c):
            self.assertIs(vue.parentWidget(), f._mosaique.cellule_de(vue))
        f.basculer_mosaique(False)
        self.assertEqual([f._vue_a(i) for i in range(f._onglets.count())], [a, c])

    def test_session_ouverte_en_onglets_rejoint_la_mosaique(self):
        f, (a, b, c, d) = self.fenetre_en_mosaique()
        f.basculer_mosaique(False)
        e = f.ouvrir_session()
        self.assertIs(f._vue_a(f._onglets.currentIndex()), e)
        self.assertIs(e.parentWidget(), f._emplacements[e])
        f.basculer_mosaique(True)
        self.assertEqual([cellule.vue for cellule in f._mosaique.cellules()],
                         [a, b, c, d, e])

    def test_titre_change_en_onglets_repris_par_la_cellule(self):
        f, (a, b, c, d) = self.fenetre_en_mosaique()
        f.basculer_mosaique(False)
        f._afficher_titre(d, "nouveau titre")
        f.basculer_mosaique(True)
        self.assertEqual(f._mosaique.cellule_de(d).titre(), "nouveau titre")


class TestOrdre(Banc):
    """« je souhaite pouvoir reorganiser les onglet par glissé / deposser et les fenetre en
    vu mosaique également » (utilisateur, 19/10/2026). Les onglets se deplacaient deja
    (`setMovable`), mais `_vues` ne suivait pas : l'ordre se perdait en mosaique, au
    retour, et dans les sessions memorisees."""

    def test_l_ordre_des_onglets_survit_a_la_mosaique(self):
        f = self.fenetre()
        a, b, c = f.ouvrir_session(), f.ouvrir_session(), f.ouvrir_session()
        f._onglets.tabBar().moveTab(0, 2)
        self.assertEqual(f.sessions(), [b, c, a])
        f.basculer_mosaique(True)
        self.assertEqual([cellule.vue for cellule in f._mosaique.cellules()], [b, c, a])
        f.basculer_mosaique(False)
        self.assertEqual([f._vue_a(i) for i in range(3)], [b, c, a])

    def test_un_depot_en_mosaique_reordonne_et_revient_en_onglets(self):
        f = self.fenetre()
        a, b, c = f.ouvrir_session(), f.ouvrir_session(), f.ouvrir_session()
        f.basculer_mosaique(True)
        f._mosaique.sig_ordre_demande.emit([c, a, b])
        self.assertTrue(f.en_mosaique())
        self.assertEqual([cellule.vue for cellule in f._mosaique.cellules()], [c, a, b])
        f.basculer_mosaique(False)
        self.assertEqual([f._vue_a(i) for i in range(3)], [c, a, b])

    def test_l_ordre_est_memorise(self):
        f = self.fenetre()
        f.demarrer()
        a, b = f.sessions()[0], f.ouvrir_session()
        self.statusline(os.getpid(), f.identifiant_de(a), "aaa", "/a")
        self.statusline(os.getppid(), f.identifiant_de(b), "bbb", "/b")  # vivant, lui aussi
        f.relire_le_registre()
        f._onglets.tabBar().moveTab(1, 0)
        self.assertEqual(json.loads(f._reglages.value("sessions_ouvertes")),
                         [["bbb", "/b"], ["aaa", "/a"]])


class TestBasculeGardeLeClavier(Banc):
    """« le focus ne reste pas sur le bon onglet quand on change de vue mosaique/onglets »
    (utilisateur, 07/11/2026). Mesure avant correctif : en mosaique le clavier allait a la
    barre d'onglets, au retour il n'etait sur aucune vue."""

    def _a_le_clavier(self, f):
        actif = APP.focusWidget()
        return [v for v in f.sessions() if actif is v or v.isAncestorOf(actif)]

    def test_aller_retour(self):
        f = self.fenetre()
        a, b, c = f.ouvrir_session(), f.ouvrir_session(), f.ouvrir_session()
        f.show()
        f.activateWindow()
        f._onglets.setCurrentIndex(1)
        b.setFocus()
        APP.processEvents()
        f.basculer_mosaique(True)
        APP.processEvents()
        self.assertEqual(self._a_le_clavier(f), [b])
        c.setFocus()
        APP.processEvents()
        f.basculer_mosaique(False)
        APP.processEvents()
        self.assertIs(f._vue_a(f._onglets.currentIndex()), c)
        self.assertEqual(self._a_le_clavier(f), [c])


class TestTitreAffiche(Banc):
    """[CLA-113] « remplacer le mot "Superviseur" par un symbole ⭐ » ; [CLA-114] « ne mettre le
    nom du depot dans le titre que quand on affiche simultanement [...] plusieurs depots » ;
    [CLA-118] « pour le superviseur je ne veux pas que tu retire le nom du dépot »."""

    def depot(self, nom):
        dossier = os.path.join(self.temporaire, nom)
        os.makedirs(dossier, exist_ok=True)
        return dossier

    def onglets(self, f):
        return [f._onglets.tabText(f._onglet_de(vue)) for vue in f.sessions()]

    def cellules(self, f):
        return [titre for _vue, titre in f._elements()]

    def test_depot_seulement_si_plusieurs_affiches(self):
        f = self.fenetre(commande="claude -r")
        prof, mao = self.depot("Prof"), self.depot("MAO")
        for titre in ("Superviseur Prof", "W1 - Prof - notes du Prof", "Worker 3 Prof : Prof",
                      "W2 - le Superviseur"):
            f._afficher_titre(f.ouvrir_session(prof), titre)
        courts = ["⭐ Prof", "W1 - notes du Prof", "Worker 3", "W2 - le Superviseur"]
        longs = ["⭐ Prof", "W1 - Prof - notes du Prof", "Worker 3 Prof : Prof",
                 "W2 - le Superviseur"]
        self.assertEqual(self.onglets(f), courts)
        self.assertEqual(f._onglets.tabToolTip(0), "Superviseur Prof")
        autre = f.ouvrir_session(mao)
        f._afficher_titre(autre, "W5 - MAO - son")
        self.assertEqual(self.onglets(f), longs + ["W5 - MAO - son"])
        f.poser_masques({mao})
        self.assertEqual(self.onglets(f)[:4], courts)
        self.assertEqual(self.cellules(f), courts)
        f.poser_masques(set())
        self.assertEqual(self.cellules(f), longs + ["W5 - MAO - son"])
        f._session_terminee(autre)
        self.assertEqual(self.onglets(f), courts)

    def test_la_mosaique_ouverte_suit(self):
        f = self.fenetre(commande="claude -r")
        un, deux = f.ouvrir_session(self.depot("Prof")), f.ouvrir_session(self.depot("Prof"))
        f._afficher_titre(un, "W1 - Prof - notes")
        f.basculer_mosaique()
        poses = {}
        origine = f._mosaique.poser_titre
        f._mosaique.poser_titre = lambda vue, t: (poses.__setitem__(vue, t), origine(vue, t))
        f.ouvrir_session(self.depot("MAO"))
        self.assertEqual(poses[un], "W1 - Prof - notes")
        self.assertIn(deux, poses)


class TestOngletsAuClavier(Banc):
    """[CLA-109] « naviguer dans les onglets avec les fleches de clavier, avec une
    combinaison » (le professeur, 21/12/2026) : Alt+gauche / Alt+droite."""

    def _montrer(self, *dossiers):
        f = self.fenetre()
        vues = [f.ouvrir_session(dossier) for dossier in dossiers]
        f.show()
        f.activateWindow()
        vues[0].setFocus()
        f._onglets.setCurrentIndex(0)
        APP.processEvents()
        return f, vues

    def _taper(self, f, touche, modificateur=Qt.AltModifier):
        QTest.keyClick(APP.focusWidget(), touche, modificateur)
        APP.processEvents()
        actif = APP.focusWidget()
        return [v for v in f.sessions() if actif is v or v.isAncestorOf(actif)]

    def test_alt_fleche_suit_l_ordre_en_boucle(self):
        f, (a, b, c) = self._montrer(None, None, None)
        for touche, attendue in ((Qt.Key_Right, b), (Qt.Key_Right, c), (Qt.Key_Right, a),
                                 (Qt.Key_Left, c), (Qt.Key_Left, b)):
            self.assertEqual(self._taper(f, touche), [attendue])
            self.assertIs(f._vue_a(f._onglets.currentIndex()), attendue)

    def test_ctrl_fleche_reste_a_la_saisie(self):
        f, (a, _b) = self._montrer(None, None)
        self.assertEqual(self._taper(f, Qt.Key_Right, Qt.ControlModifier), [a])

    def test_onglet_masque_saute_puis_seul_visible(self):
        pro, perso = (os.path.join(self.temporaire, nom) for nom in ("Prof", "MAO"))
        os.makedirs(pro)
        os.makedirs(perso)
        f, (a, _b, c) = self._montrer(pro, perso, pro)
        f.poser_masques({perso})
        self.assertEqual(self._taper(f, Qt.Key_Right), [c])
        self.assertEqual(self._taper(f, Qt.Key_Left), [a])
        c.terminer()
        a.setFocus()
        self.assertEqual(self._taper(f, Qt.Key_Right), [a])

    def test_en_mosaique_le_clavier_passe_a_la_cellule_voisine(self):
        f, (a, b) = self._montrer(None, None)
        f.basculer_mosaique(True)
        APP.processEvents()
        self.assertEqual(self._taper(f, Qt.Key_Right), [b])
        self.assertEqual(self._taper(f, Qt.Key_Right), [a])
        self.assertTrue(f.en_mosaique())

    def test_en_mosaique_haut_et_bas_changent_de_rangee(self):
        """[CLA-110] « il faut aussi les fleches haut et bas en mode mosaique ! »"""
        f, (a, b, c, d, e) = self._montrer(*[None] * 5)     # rangees a b c / d e
        f.resize(1200, 800)
        f.basculer_mosaique(True)
        APP.processEvents()
        for depart, touche, attendue in ((a, Qt.Key_Down, d), (c, Qt.Key_Down, e),
                                         (d, Qt.Key_Up, a), (e, Qt.Key_Up, c),
                                         (a, Qt.Key_Up, d), (e, Qt.Key_Down, c)):
            depart.setFocus()
            self.assertEqual(self._taper(f, touche), [attendue])

    def test_mosaique_d_une_rangee_le_clavier_y_reste(self):
        f, (a, _b) = self._montrer(None, None)
        f.basculer_mosaique(True)
        APP.processEvents()
        a.setFocus()
        self.assertEqual(self._taper(f, Qt.Key_Down), [a])

    def test_en_onglets_alt_haut_et_bas_restent_au_terminal(self):
        f, (a, _b) = self._montrer(None, None)
        for mosaique in (None, True, False):    # au depart, puis apres un aller-retour
            if mosaique is not None:
                f.basculer_mosaique(mosaique)
            APP.processEvents()
            self.assertEqual([r.isEnabled() for r in f._raccourcis_de_rangee],
                             [bool(mosaique)] * 2)


class TestReprise(Banc):
    """« pouvoir reprendre toutes les sessions où elles en sont après une fermeture /
    reouverture » (utilisateur, 11/10/2026)."""

    def test_memorise_puis_rouvre_par_claude_r(self):
        f = self.fenetre()
        f.demarrer()
        vue = f.sessions()[0]
        self.statusline(os.getpid(), f.identifiant_de(vue), "abc-123", "/projet")
        f.relire_le_registre()
        self.assertEqual(json.loads(f._reglages.value("sessions_ouvertes")),
                         [["abc-123", "/projet"]])

        f.close()
        self.assertEqual(vue.arrets, [True])
        # L'instance s'est arretee avec la fenetre : plus de statusline vivante.
        os.remove(os.path.join(self.temporaire, "claude-windows",
                               "usage-%d" % os.getpid()))

        g = self.fenetre()
        g.demarrer()
        self.assertEqual(len(g.sessions()), 1)
        reprise = g.sessions()[0]
        self.assertEqual(reprise.demarrages[0][1], "/projet")
        self.assertEqual(reprise.envois, ["clear; cat -r abc-123\n"])

    def test_la_fermeture_ne_vide_pas_la_liste(self):
        """Les sessions qui meurent AVEC la fenetre ne sont pas des fermetures voulues."""
        f = self.fenetre()
        f.demarrer()
        vue = f.sessions()[0]
        self.statusline(os.getpid(), f.identifiant_de(vue), "abc-123")
        f.relire_le_registre()
        f.close()
        vue.terminer()
        f.relire_le_registre()
        self.assertEqual(json.loads(f._reglages.value("sessions_ouvertes")),
                         [["abc-123", "/projet"]])
        self.assertEqual(f._sessions_fermees(), [])

    def test_ne_reprend_pas_une_conversation_deja_ouverte_ailleurs(self):
        """GARDE-FOU DE DOUBLE REPRISE (Superviseur, 11/10/2026) : le dock de Spyder rouvre
        lui aussi ses conversations ; une instance VIVANTE qui porte deja ce session_id
        interdit le `claude -r`. Echoue sans le test `session in vivantes`."""
        reglages = {"sessions_ouvertes": json.dumps([["deja-prise", "/a"],
                                                     ["libre", "/b"]])}
        # Une instance vivante (ce processus) porte « deja-prise », depuis un AUTRE dock.
        self.statusline(os.getpid(), "onglet-de-spyder", "deja-prise", "/a")
        f = self.fenetre(**reglages)
        f.demarrer()
        envois = [v.envois for v in f.sessions()]
        self.assertEqual(envois, [["clear; cat -r libre\n"]])
        self.assertIn("deja-prise", f.statusBar().currentMessage())
        # Elle reste memorisee : l'autre dock peut l'avoir fermee au prochain lancement.
        self.assertEqual(f._sessions_memorisees, [["deja-prise", "/a"], ["libre", "/b"]])

    def test_un_second_dock_n_efface_pas_les_sessions_du_premier(self):
        """12/11/2026 : un second dock, lance pendant que le premier portait 19 sessions,
        ecrivait au premier battement SA liste seule ; le premier plante, elles etaient
        perdues. Echoue sans `_reservees` dans `_memoriser_les_sessions`."""
        reglages = {"sessions_ouvertes": json.dumps([["du-premier", "/a"]])}
        self.statusline(os.getpid(), "onglet-du-premier", "du-premier", "/a")
        f = self.fenetre(**reglages)
        f.demarrer()
        self.assertEqual(len(f.sessions()), 1)          # la session neuve, seule
        vue = f.sessions()[0]
        self.statusline(os.getpid(), f.identifiant_de(vue), "neuve", "/b")
        f.relire_le_registre()
        self.assertEqual(json.loads(f._reglages.value("sessions_ouvertes")),
                         [["neuve", "/b"], ["du-premier", "/a"]])

    def test_une_reservee_fermee_dans_l_autre_dock_sort_de_la_liste(self):
        reglages = {"sessions_ouvertes": json.dumps([["du-premier", "/a"]]),
                    "sessions_fermees": json.dumps(["du-premier"])}
        self.statusline(os.getpid(), "onglet-du-premier", "du-premier", "/a")
        f = self.fenetre(**reglages)
        f.demarrer()
        f._reservees = [["du-premier", "/a"]]
        f._ecrire_les_fermees(["du-premier"])
        vue = f.sessions()[0]
        self.statusline(os.getpid(), f.identifiant_de(vue), "neuve", "/b")
        f.relire_le_registre()
        self.assertEqual(json.loads(f._reglages.value("sessions_ouvertes")),
                         [["neuve", "/b"]])

    # ---- [CLA-108] sujets perdus au redemarrage (registre sur tmpfs)

    def _sujet(self, session, texte=None):
        chemin = os.path.join(self.temporaire, "claude-windows", "sujet-" + session)
        if texte is None:
            try:
                with open(chemin, encoding="utf-8") as fichier:
                    return fichier.read()
            except OSError:
                return None
        os.makedirs(os.path.dirname(chemin), exist_ok=True)
        with open(chemin, "w", encoding="utf-8") as fichier:
            fichier.write(texte + "\n")
        return None

    def _redemarrer(self):
        """Le redemarrage de la machine : le registre (tmpfs) est vide en entier, puis recree
        vide par claude_acces_session.service a la connexion."""
        registre = os.path.join(self.temporaire, "claude-windows")
        shutil.rmtree(registre, ignore_errors=True)
        os.makedirs(registre)

    def test_le_sujet_revient_apres_un_redemarrage(self):
        """« les titre des fenetre de reviennent pas dans claude Dock après un relancemetn »
        (le professeur, 21/12/2026). Echoue sans CLE_SUJETS ni restaurer_sujet : registre vide,
        l'onglet repart sur « Claude : projet » et sujet-abc-123 n'existe plus."""
        f = self.fenetre()
        f.demarrer()
        vue = f.sessions()[0]
        self.statusline(os.getpid(), f.identifiant_de(vue), "abc-123", "/projet")
        self._sujet("abc-123", "W9 - SmartOS - essai")
        f.relire_le_registre()
        self.assertEqual(json.loads(f._reglages.value("sujets_sessions")),
                         {"abc-123": "W9 - SmartOS - essai"})
        f.close()
        self._redemarrer()

        g = self.fenetre()
        g.demarrer()
        reprise = g.sessions()[0]
        self.assertEqual(self._sujet("abc-123"), "W9 - SmartOS - essai\n")
        self.assertEqual(g._titres[reprise], "W9 - SmartOS - essai")

    def test_le_sujet_du_registre_l_emporte_sur_la_memoire(self):
        """Avis du Superviseur, 21/12/2026 : creation exclusive, jamais par-dessus un sujet que
        la session vient de poser ; c'est lui qui s'affiche."""
        reglages = {"sessions_ouvertes": json.dumps([["abc-123", "/projet"]]),
                    "sujets_sessions": json.dumps({"abc-123": "ancien"})}
        self._sujet("abc-123", "neuf")
        f = self.fenetre(**reglages)
        f.demarrer()
        self.assertEqual(self._sujet("abc-123"), "neuf\n")
        self.assertEqual(f._titres[f.sessions()[0]], "neuf")

    def test_le_sujet_sort_avec_sa_conversation(self):
        """Une conversation qui quitte `sessions_ouvertes` (fermee, ou ancien id apres /clear)
        emporte son sujet : la table ne grossit pas sans fin."""
        reglages = {"sessions_ouvertes": json.dumps([["abc-123", "/projet"]]),
                    "sujets_sessions": json.dumps({"abc-123": "a", "partie": "b"})}
        f = self.fenetre(**reglages)
        f.demarrer()
        vue = f.sessions()[0]
        self.statusline(os.getpid(), f.identifiant_de(vue), "apres-clear", "/projet")
        f.relire_le_registre()
        self.assertEqual(json.loads(f._reglages.value("sujets_sessions")), {})

    def test_chaque_liste_ecrite_a_sa_copie_datee(self):
        """« il ne faudrait pas écraser, mais avoir des fichiers incrementaux avec des
        dates » (utilisateur, 12/11/2026)."""
        f = self.fenetre()
        f.demarrer()
        vue = f.sessions()[0]
        self.statusline(os.getpid(), f.identifiant_de(vue), "abc-123", "/projet")
        f.relire_le_registre()
        dossier = os.path.join(self.temporaire, "claude-dock-historique")
        copies = sorted(os.listdir(dossier))
        self.assertTrue(copies and copies[-1].startswith("sessions-"))
        with open(os.path.join(dossier, copies[-1])) as fichier:
            self.assertEqual(json.load(fichier), [["abc-123", "/projet"]])

    def test_l_historique_garde_les_plus_recentes(self):
        f = self.fenetre()
        f.HISTORIQUE_MAXIMUM = 3
        for i in range(5):
            f._archiver_la_liste([["s%d" % i, "/p"]])
            time.sleep(0.002)
        dossier = os.path.join(self.temporaire, "claude-dock-historique")
        copies = sorted(os.listdir(dossier))
        self.assertEqual(len(copies), 3)
        with open(os.path.join(dossier, copies[-1])) as fichier:
            self.assertEqual(json.load(fichier), [["s4", "/p"]])

    def test_rouvre_aussi_celles_de_smartpythoneditor(self):
        """« les sessions de SmartPythonEditor ne sont pas réouvertes » (utilisateur,
        11/10/2026) : celles de son spyder.ini, apres celles du dock, sans doublon."""
        dossier = os.path.join(os.environ["SPYDER_CONFDIR"], "config")
        os.makedirs(dossier)
        with open(os.path.join(dossier, "spyder.ini"), "w", encoding="utf-8") as ini:
            ini.write("[claude_pane]\nsessions_ouvertes = "
                      "[['commune', '/c'], ['de-spyder', '/s']]\n")
        f = self.fenetre(sessions_ouvertes=json.dumps([["du-dock", "/d"],
                                                       ["commune", "/c"]]))
        f.demarrer()
        self.assertEqual([v.envois for v in f.sessions()],
                         [["clear; cat -r du-dock\n"], ["clear; cat -r commune\n"],
                          ["clear; cat -r de-spyder\n"]])
        self.assertEqual(f.sessions()[2].demarrages[0][1], "/s")

    def spyder_ini(self, *sessions):
        dossier = os.path.join(os.environ["SPYDER_CONFDIR"], "config")
        os.makedirs(dossier, exist_ok=True)
        with open(os.path.join(dossier, "spyder.ini"), "w", encoding="utf-8") as ini:
            ini.write("[claude_pane]\nsessions_ouvertes = %r\n" % [list(s) for s in sessions])

    def test_fermee_dans_le_dock_ne_revient_pas_de_smartpythoneditor(self):
        """« il se souvient de sessions que j'ai pourtant fermées et qui me rouvrent à
        chaque fois que je lance Claude Dock » (utilisateur, 23/10/2026) : le dock lit la
        liste de SmartPythonEditor sans la modifier, il doit donc retenir lui-meme ce qu'il
        a ferme. Echoue sans `_marquer_fermee` / le filtre de `rouvrir_les_sessions`."""
        self.spyder_ini(("de-spyder", "/s"), ("gardee", "/g"))
        f = self.fenetre()
        f.demarrer()
        fermee, gardee = f.sessions()
        self.assertEqual(fermee.envois, ["clear; cat -r de-spyder\n"])
        f._fermer_par_croix(f._onglets.tabBar().tabButton(0, QTabBar.RightSide))
        fermee.terminer()
        self.assertEqual(f._sessions_fermees(), ["de-spyder"])
        f.close()

        g = self.fenetre()
        g.demarrer()
        self.assertEqual([v.envois for v in g.sessions()], [["clear; cat -r gardee\n"]])

    def test_reprise_volontaire_efface_la_fermeture(self):
        """Rouverte par le selecteur ou « Reprendre Claude » : ce n'est plus une fermee."""
        f = self.fenetre(sessions_fermees=json.dumps(["x", "y"]))
        f.demarrer()
        vue = f.sessions()[0]
        self.statusline(os.getpid(), f.identifiant_de(vue), "x", "/x")
        f.relire_le_registre()
        self.assertEqual(f._sessions_fermees(), ["y"])

    def test_les_fermees_suivent_la_liste_de_smartpythoneditor(self):
        """Ce que SmartPythonEditor ne memorise plus n'a plus rien a filtrer : la liste des
        fermees ne grossit pas sans fin. Une liste de SmartPythonEditor vide ou illisible
        ne la vide pas (rien n'est filtre, rien n'est oublie)."""
        f = self.fenetre(sessions_fermees=json.dumps(["vieille", "de-spyder"]))
        f.demarrer()
        self.assertEqual(f._sessions_fermees(), ["vieille", "de-spyder"])
        f.close()
        self.spyder_ini(("de-spyder", "/s"))
        g = self.fenetre(sessions_fermees=json.dumps(["vieille", "de-spyder"]))
        g.demarrer()
        self.assertEqual(g._sessions_fermees(), ["de-spyder"])
        self.assertEqual(g.sessions()[0].envois, ["clear; cat\n"])

    def test_entree_illisible_ignoree(self):
        f = self.fenetre(sessions_ouvertes="pas du json")
        f.demarrer()
        self.assertEqual(len(f.sessions()), 1)
        self.assertEqual(f.sessions()[0].envois, ["clear; cat\n"])

    def test_rien_n_est_ecrit_avant_la_reprise(self):
        """Sinon le premier battement ecraserait la liste avant qu'on l'ait relue."""
        f = self.fenetre(sessions_ouvertes=json.dumps([["x", "/x"]]))
        f.ouvrir_session()
        f.relire_le_registre()
        self.assertEqual(json.loads(f._reglages.value("sessions_ouvertes")), [["x", "/x"]])


class TestRendu(Banc):
    """« la barre de titre de SmartPythonEditor n'a pas la couleur de fond, les poignés non
    plus, tu n'encadre pas en bleu comme SmartPythonEditor » (utilisateur, 11/10/2026).
    Theme de qdarkstyle : les memes noms de couleurs que SpyderPalette, sans Spyder."""

    FOND = "#123456"

    def theme(self):
        from qdarkstyle.dark.palette import DarkPalette
        return {"palette": DarkPalette, "fond": self.FOND, "feuille_onglets": "",
                "peindre_conges": None}

    def test_la_bascule_garde_le_cadre_bleu_sur_la_meme_vue(self):
        """07/11/2026 : « ce n'est pas que le focus clavier, c'est aussi le focus de cadre
        bleu avec eclaircissement ». Avant correctif, en mosaique aucune vue n'etait bleue."""
        f = self.fenetre_visible()
        a, b, c = f.ouvrir_session(), f.ouvrir_session(), f.ouvrir_session()
        bleu = f._theme["palette"].COLOR_ACCENT_3
        f._onglets.setCurrentIndex(1)
        b.setFocus()
        APP.processEvents()
        f.basculer_mosaique(True)
        APP.processEvents()
        self.assertEqual([v for v in (a, b, c) if v.property("smartos_cadre") == "focus"], [b])
        self.assertEqual(b.liserets[-1][0], bleu)
        c.setFocus()
        APP.processEvents()
        f.basculer_mosaique(False)
        APP.processEvents()
        self.assertTrue(f._onglets.tabBar().property("smartos_focus"))
        self.assertEqual(c.property("smartos_cadre"), "focus")

    def fenetre_visible(self):
        f = self.fenetre(theme=self.theme())
        f.show()
        f.activateWindow()
        APP.processEvents()
        return f

    def test_aller_retour_ne_restyle_que_la_vue_active(self):
        """12/11/2026, bascule de 0,5 s a 10 vues, dont 0,3 s de setStyleSheet : la feuille
        du widget central changeait (coin carre en mosaique, arrondi en onglets) et
        repolissait toutes les vues ; chaque vue cachee passait au focus en onglets et le
        quittait en mosaique (un jeu de couleurs de terminal a chaque fois). « Une vue qui
        n'est pas affichee ne change pas d'etat pendant la bascule. »"""
        f = self.fenetre_visible()
        vues = [f.ouvrir_session() for _ in range(6)]
        active = vues[2]
        f._onglets.setCurrentIndex(2)       # coin arrondi en onglets, carre en mosaique
        active.setFocus()
        APP.processEvents()
        f.basculer_mosaique(True)           # premier passage : construit la mosaique
        f.basculer_mosaique(False)
        APP.processEvents()
        cachees = [v for v in vues if v is not active]
        suivies = set(cachees)
        for vue in cachees:
            suivies.update(vue.findChildren(QWidget))
        restylees, feuilles = [], []

        class Espion(QObject):
            def eventFilter(self, objet, evenement):
                if evenement.type() == QEvent.StyleChange and objet in suivies:
                    restylees.append(objet)
                return False

        espion = Espion()
        poser = QWidget.setStyleSheet
        cibles = {f.centralWidget(), f._onglets, *vues}

        def compter(widget, feuille):
            if widget in cibles:
                feuilles.append(widget)
            return poser(widget, feuille)

        liserets = {vue: len(vue.liserets) for vue in cachees}
        APP.installEventFilter(espion)
        QWidget.setStyleSheet = compter
        try:
            for sens in (True, False, True, False):
                f.basculer_mosaique(sens)
                APP.processEvents()
        finally:
            QWidget.setStyleSheet = poser
            APP.removeEventFilter(espion)
        self.assertEqual(feuilles, [], "feuille reposee sur le centre, les onglets ou une vue")
        self.assertEqual(len(restylees), 0, "vues cachees repolies")
        changements = {vues.index(v): v.liserets[n:] for v, n in liserets.items()
                       if len(set(v.liserets[n - 1:])) > 1}
        self.assertEqual(changements, {}, "liseret change sur une vue cachee")
        self.assertIs(f._vue_a(f._onglets.currentIndex()), active)
        self.assertEqual(active.property("smartos_cadre"), "focus")

    def test_cadre_bleu_quand_le_dock_a_le_clavier(self):
        from qdarkstyle.dark.palette import DarkPalette as P
        f = self.fenetre_visible()
        vue = f.ouvrir_session()
        APP.processEvents()
        # Feuilles fixes (gris par defaut, bleu sous la propriete), cf. _feuille_cadre.
        self.assertIn(P.COLOR_ACCENT_3, f.centralWidget().styleSheet())
        self.assertIn('[smartos_focus="true"]', f._onglets.styleSheet())
        self.assertEqual(vue.property("smartos_cadre"), "focus")
        self.assertTrue(f._onglets.tabBar().property("smartos_focus"))
        self.assertEqual(vue.liserets[-1], (P.COLOR_ACCENT_3, False))
        f._suivre_le_focus(vue, None)          # le clavier quitte la fenetre
        self.assertEqual(vue.property("smartos_cadre"), "repos")
        self.assertFalse(f._onglets.tabBar().property("smartos_focus"))
        self.assertEqual(vue.liserets[-1], (None, False))

    def test_onglet_actif_teint_eclairci_au_focus_et_coin_du_cadre(self):
        """« l'onglet doit etre legerement eclairci de la meme maniere que la fenetre quand
        c'est l'onglet actif, quelle que soit la couleur de fond » et « arrondi en haut a
        gauche, si l'onglet n'est pas celui tout a gauche » (utilisateur, 24/10/2026). Le
        dock teignait sans eclaircir, et gardait le coin carre."""
        from spyder_claude import etat_instances
        from spyder_konsole import konsole_view
        f = self.fenetre_visible()
        a, _b = f.ouvrir_session(), f.ouvrir_session()
        f._onglets.setCurrentIndex(f._onglet_de(a))   # l'onglet porte un emplacement
        f._etats[a] = "waiting"
        f._appliquer_cadre(True)
        barre = f._onglets.tabBar()
        image = barre.grab().toImage()
        cadre = barre.tabRect(0)
        self.assertEqual(image.pixelColor(cadre.left() + 4, cadre.center().y()).name(),
                         konsole_view.eclaircir(etat_instances.COULEURS["waiting"]))
        # Non eclaircie : le conge l'eclaircit lui-meme au focus.
        self.assertEqual(barre.property("smartos_fond_onglet"),
                         etat_instances.COULEURS["waiting"])
        self.assertEqual(a.property("smartos_coin"), "carre")
        f._onglets.setCurrentIndex(1)
        self.assertEqual(_b.property("smartos_coin"), "arrondi")
        barre.moveTab(1, 0)
        self.assertEqual(_b.property("smartos_coin"), "carre")

    def test_mosaique_un_seul_cadre_bleu_et_poignees_au_fond(self):
        from qdarkstyle.dark.palette import DarkPalette as P
        f = self.fenetre_visible()
        a, b = f.ouvrir_session(), f.ouvrir_session()
        f.basculer_mosaique(True)
        b.setFocus()
        APP.processEvents()
        self.assertEqual((a.property("smartos_cadre"), b.property("smartos_cadre")),
                         ("repos", "focus"))
        self.assertEqual(b.property("smartos_coin"), "carre")
        self.assertEqual((a.liserets[-1], b.liserets[-1]),
                         ((None, True), (P.COLOR_ACCENT_3, True)))
        self.assertIn(P.COLOR_BACKGROUND_1, f._mosaique._racine.styleSheet())
        f.basculer_mosaique(False)
        # Aucune vue ne porte de feuille : le cadre vient du widget central, par proprietes.
        self.assertIs(f._vue_a(f._onglets.currentIndex()), b)
        self.assertEqual((a.styleSheet(), b.styleSheet()), ("", ""))
        self.assertEqual(b.property("smartos_cadre"), "focus")
        f._onglets.setCurrentIndex(0)
        a.setFocus()
        APP.processEvents()
        self.assertEqual(a.property("smartos_cadre"), "focus")

    def test_retour_en_mosaique_l_onglet_recouvre_le_haut_de_la_vue(self):
        """Ligne bleue entre le titre d'une cellule et sa session au retour en mosaique
        (utilisateur, 12/11/2026) : la vue empruntee, remise dans sa cellule, passait
        au-dessus de l'onglet, dont le pied deborde sur elle (DEBORD_ONGLET) ; le trait haut
        du cadre se voyait alors sous le titre. Rendu : sous le titre, a la jonction, c'est
        l'onglet qui doit etre peint, pas la vue."""
        from qtpy.QtGui import QColor, QPalette
        from qtpy.QtWidgets import QWidget
        f = self.fenetre_visible()
        vues = [f.ouvrir_session() for _ in range(3)]
        rouge = QColor("#ff0000")
        for vue in vues:
            palette = vue.palette()
            palette.setColor(QPalette.Window, rouge)
            vue.setPalette(palette)
            vue.setAutoFillBackground(True)
        f.basculer_mosaique(True)
        vues[1].setFocus()
        APP.processEvents()
        f.basculer_mosaique(False)       # emprunt de la vue courante par les onglets
        APP.processEvents()
        f.basculer_mosaique(True)        # rendue a sa cellule
        APP.processEvents()
        for vue in vues:
            cellule = f._mosaique.cellule_de(vue)
            freres = [w for w in cellule.children() if isinstance(w, QWidget)]
            self.assertGreater(freres.index(cellule._onglet), freres.index(vue))
            onglet = cellule._onglet.geometry()
            self.assertGreater(onglet.bottom(), vue.geometry().top())  # il deborde bien
            image = cellule.grab().toImage()
            point = (onglet.center().x(), vue.geometry().top())
            self.assertNotEqual(QColor(image.pixel(*point)), rouge)

    def test_onglets_en_haut_et_boutons_immobiles_d_une_vue_a_l_autre(self):
        """« les boutons bougent d'une vue à l'autre . les onglets doivent remonter dans les
        vue onglets » (utilisateur, 11/10/2026). Les trois regles de PanesTabBarStyleSheet
        en cause, reproduites ici sans importer Spyder (donc CONF)."""
        from qtpy.QtCore import QPoint
        from qtpy.QtWidgets import QTabBar
        theme = dict(self.theme(), feuille_onglets=(
            "QTabBar#pane-tabbar::tab { margin-top: 12px; padding: 4px; }"
            "QTabBar#pane-tabbar QToolButton { margin-top: 12px; }"
            "QTabWidget::pane { border-top: 0px; top: -1px; }"
            "QTabWidget::right-corner { top: -1px; right: -1px; }"))
        f = self.fenetre(theme=theme)
        f.resize(1000, 500)
        f.show()
        f.ouvrir_session(), f.ouvrir_session()
        APP.processEvents()
        barre = f._onglets.tabBar()
        self.assertEqual(barre.tabRect(0).y(), 0)
        # La marge se loge DANS le rectangle de l'onglet (y reste 0) : c'est sa hauteur qui
        # la trahit, le texte et ses 2 x 4 px de padding n'y laissant pas place a 12 px de plus.
        self.assertLess(barre.tabRect(0).height(), barre.fontMetrics().height() + 2 * 4 + 12)
        # La croix centree dans SON bouton : la marge de la feuille la decalait de 6 px vers le
        # bas sans changer la geometrie du bouton, d'ou une mesure sur les pixels peints.
        image = barre.tabButton(0, QTabBar.RightSide).grab().toImage()
        fond = image.pixel(0, 0)
        lignes = [y for y in range(image.height())
                  if any(image.pixel(x, y) != fond for x in range(image.width()))]
        self.assertTrue(lignes)
        self.assertLessEqual(abs((lignes[0] + lignes[-1]) / 2 - (image.height() - 1) / 2), 1)

        def positions(boutons):
            return [b.mapTo(f, QPoint(0, 0)) for b in boutons]
        coin = f._onglets.cornerWidget().layout()
        en_onglets = positions(coin.itemAt(i).widget() for i in range(coin.count()))
        f.basculer_mosaique(True)
        APP.processEvents()
        self.assertEqual(positions(f._mosaique._boutons_de_titre), en_onglets)

    def test_conge_droit_du_dernier_onglet_dans_la_barre(self):
        """« traite Claude Dock » (utilisateur, 12/10/2026) : la barre bute sur les boutons
        de coin, et le conge droit du dernier onglet actif, peint hors d'elle, etait coupe -
        le flanc s'arretait au-dessus du cadre. Un faux conge (un carre rouge a droite du
        flanc, la ou le fork peint le sien) doit se voir, fenetre large ou titres raccourcis."""
        from qtpy.QtCore import QRect
        from qtpy.QtGui import QColor
        from spyder_claude.autonome.fenetre import MARGE_CONGE

        def faux_conge(barre, peintre):
            zone = barre.tabRect(barre.currentIndex())
            peintre.fillRect(QRect(zone.right() + 1, 0, MARGE_CONGE - 1, 4), QColor("red"))
        f = self.fenetre(theme=dict(self.theme(), peindre_conges=faux_conge))
        f.show()
        for _ in range(3):
            f.ouvrir_session()
        barre = f._onglets.tabBar()
        for i in range(3):
            f._onglets.setTabText(i, "une-session-au-titre-long")
        for largeur in (1200, 400):
            f.resize(largeur, 300)
            APP.processEvents()
            zone = barre.tabRect(2)
            image = barre.grab().toImage()
            self.assertEqual(image.pixelColor(zone.right() + MARGE_CONGE - 1, 1).name(),
                             "#ff0000", f"largeur {largeur}")

    def test_croix_du_dernier_onglet_hors_de_la_marge_du_conge(self):
        """« la croix touche le contour » (utilisateur, 12/10/2026) : Qt calait la croix du
        dernier onglet sur son rectangle marge du conge comprise - ecart au flanc -1 px au lieu
        des 5 des autres onglets. Meme ecart partout, large, etroit, et onglet seul."""
        f = self.fenetre(theme=dict(self.theme(), peindre_conges=lambda barre, peintre: None))
        f.show()
        for _ in range(3):
            f.ouvrir_session()
        barre = f._onglets.tabBar()

        def ecarts():
            APP.processEvents()
            return [barre.tabRect(i).right()
                    - barre.tabButton(i, QTabBar.RightSide).geometry().right()
                    for i in range(barre.count())]
        attendu = ecarts()[0]
        for largeur in (1200, 500):
            f.resize(largeur, 300)
            self.assertEqual(set(ecarts()), {attendu}, f"largeur {largeur}")
        f._onglets.removeTab(2)
        f._onglets.removeTab(1)
        self.assertEqual(ecarts(), [attendu], "onglet seul")

    def test_sans_theme_ni_cadre_ni_teinte(self):
        f = self.fenetre()
        f.ouvrir_session()
        f.basculer_mosaique(True)
        self.assertEqual(f.centralWidget().styleSheet(), "")
        self.assertEqual(f._mosaique._racine.styleSheet(), "")


class TestKonsole(Banc):
    """[CLA-100] Le « + » ouvre aussi un shell nu (le professeur, 20/12/2026 : « une konsole
    sans session claude [...] pour taper les commandes lavande »). Tout ce qui parcourt les
    onglets doit le tolerer sans session_id."""

    def _avec_une_konsole(self, mosaique=False):
        f = self.fenetre(commande="claude -r")
        depot = os.path.join(self.temporaire, "SmartOS")
        os.makedirs(depot)
        f.demarrer()                                 # reprise passee : memorisation active
        claude = f.ouvrir_session(depot)
        if mosaique:
            f.basculer_mosaique(True)
        menu = f.menu_des_dossiers()
        libelles = [a.text() for a in menu.actions() if not a.isSeparator()]
        self.assertEqual(libelles[-3:], ["Konsole (sans Claude)", "Conversations passées…",
                                         "Autre dossier…"])    # les entrees d'avant restent
        [a for a in menu.actions() if a.text() == "Konsole (sans Claude)"][0].trigger()
        konsole = f.sessions()[-1]
        self.assertIsNot(konsole, claude)
        # Pas de /proc par defaut : le faux pid 42 peut exister dans l'espace de pids du bac a
        # sable (suites lancees en parallele), et son dossier courant remplacait le depot.
        konsole.pids = (0, 0)
        return f, depot, claude, konsole

    def test_le_plus_ouvre_un_shell_nu_dans_le_dossier_courant(self):
        f, depot, claude, konsole = self._avec_une_konsole()
        self.assertEqual(konsole.demarrages[0][1], depot)
        self.assertEqual(konsole.envois, [])                 # rien tape : pas de claude
        self.assertIsNone(konsole.demarrages[0][2])          # ni SPYDER_CLAUDE_PANE ni fenetre
        self.assertNotIn(konsole, f._bandeaux)
        self.assertEqual(f._onglets.tabText(f._onglets.count() - 1), "Konsole : SmartOS")
        konsole.sig_titre.emit("smartaudiotools@machine:~")  # le shell ne retitre pas
        self.assertEqual(f._onglets.tabText(f._onglets.count() - 1), "Konsole : SmartOS")

    def test_en_mosaique_elle_prend_une_cellule(self):
        f, depot, claude, konsole = self._avec_une_konsole(mosaique=True)
        self.assertEqual([v for v, _ in f._elements()][-2:], [claude, konsole])
        self.assertEqual(konsole.envois, [])

    def test_registre_fermeture_et_relance_la_tolerent_et_la_rouvrent(self):
        """[CLA-108] « il faudrait aussi que le claud dock sauvegarde les ongles konsole à sa
        fermeture et les restore à l'ouverture » (le professeur, 21/12/2026). Echoue sans le
        correctif : la Konsole n'etait jamais memorisee ([CLA-100]), donc pas rouverte."""
        f, depot, claude, konsole = self._avec_une_konsole()
        konsole.pids = (0, 0)                        # pas de /proc : le dossier d'ouverture
        self.statusline(os.getpid(), f.identifiant_de(claude), "abc-123", depot)
        f.relire_le_registre()                       # etats, sujets, memorisation
        konsole.sig_sortie.emit()
        f.relire_le_registre()
        self.assertEqual(json.loads(f._reglages.value("sessions_ouvertes")),
                         [["abc-123", depot], ["konsole", depot]])
        self.assertIn("les 2 sessions ouvertes et la Konsole", f.question_de_fermeture())
        self.assertIn("rouverte vide", f.question_de_fermeture())
        f.close()
        self.assertEqual(konsole.arrets, [True])
        self.assertEqual(json.loads(f._reglages.value("sessions_ouvertes")),
                         [["abc-123", depot], ["konsole", depot]])   # la fermeture la garde
        os.remove(os.path.join(self.temporaire, "claude-windows", "usage-%d" % os.getpid()))
        g = self.fenetre()
        g.demarrer()
        reprises = g.sessions()
        self.assertEqual([v.envois for v in reprises], [["clear; cat -r abc-123\n"], []])
        self.assertIn(reprises[1], g._konsoles)
        self.assertEqual(reprises[1].demarrages[0][1], depot)
        self.assertIsNone(reprises[1].demarrages[0][2])          # toujours sans SPYDER_CLAUDE_PANE
        self.assertEqual(g._titres[reprises[1]], "Konsole : SmartOS")

    def test_son_dossier_courant_est_lu_dans_proc(self):
        """[CLA-108] Le dossier garde est celui ou le shell est ALLE (cd), pas celui d'ouverture."""
        f, depot, claude, konsole = self._avec_une_konsole()
        konsole.pids = (os.getpid(), os.getpid())  # /proc/<pid>/cwd : le dossier du banc
        f.relire_le_registre()
        self.assertEqual(json.loads(f._reglages.value("sessions_ouvertes"))[-1],
                         ["konsole", os.getcwd()])

    def test_ordre_garde_et_dossier_disparu_au_dossier_par_defaut(self):
        """[CLA-108] Chaque Konsole revient a sa place ; un dossier disparu (volume non monte)
        la rouvre dans le dossier par defaut, et la barre d'etat le dit."""
        disparu = os.path.join(self.temporaire, "demonte")
        liste = [["konsole", self.temporaire], ["abc-123", "/projet"], ["konsole", disparu]]
        f = self.fenetre(commande="claude -r", sessions_ouvertes=json.dumps(liste))
        f.demarrer()
        vues = f.sessions()
        self.assertEqual([v in f._konsoles for v in vues], [True, False, True])
        self.assertEqual(vues[0].demarrages[0][1], self.temporaire)
        self.assertEqual(vues[2].demarrages[0][1], f.dossier_par_defaut())
        self.assertIn(disparu, f.statusBar().currentMessage())

    def test_exit_ferme_son_onglet_sans_la_marquer_fermee(self):
        f, depot, claude, konsole = self._avec_une_konsole()
        f.relire_le_registre()
        self.assertEqual(json.loads(f._reglages.value("sessions_ouvertes")), [["konsole", depot]])
        konsole.terminer()
        self.assertEqual(f.sessions()[-1], claude)
        self.assertEqual(f._onglets.count(), len(f.sessions()))
        self.assertNotIn(konsole, f.sessions())
        self.assertEqual(f._sessions_fermees(), [])
        self.assertNotIn(konsole, f._konsoles)
        f.relire_le_registre()                       # [CLA-108] et sort de la liste
        self.assertNotIn("konsole", [s for s, _ in
                                     json.loads(f._reglages.value("sessions_ouvertes"))])


class TestMenuDeDolphin(Banc):
    """Les quatre entrees du menu de Dolphin (06/11/2026), recues par `ecouter` : « Reprendre
    une session », « Nouvelle session Opus », « Nouveau superviseur Fable », « Reprendre
    superviseur Fable ».

    Le TRANSPORT (socket local, socat) n'est pas exerce ici : le bac a sable de Claude
    interdit les sockets AF_UNIX. Seul le traitement de la ligne l'est.
    """

    def fenetre_du_menu(self):
        f = self.fenetre(commande="claude -r")
        f.montrees = []
        f._se_montrer = lambda: f.montrees.append(True)   # jamais de kdotool au banc
        return f

    def depot(self, nom="SmartOS"):
        dossier = os.path.join(self.temporaire, nom)
        os.makedirs(dossier, exist_ok=True)
        return dossier

    def test_lancer_ouvre_une_session_opus_neuve_dans_le_dossier(self):
        f = self.fenetre_du_menu()
        self.assertEqual(f.demande_du_menu("lancer\t%s\n" % self.temporaire), "ok")
        vue = f.sessions()[-1]
        self.assertEqual(vue.demarrages[0][1], self.temporaire)
        self.assertEqual(vue.envois, ["clear; claude --model claude-opus-5-5\n"])
        self.assertEqual(f.montrees, [True])

    def test_dock_lance_par_le_menu_ouvre_la_demande_sans_session_par_defaut(self):
        """`--menu` (06/11/2026) : le dock lance par Dolphin ouvre la session demandee des
        son demarrage, et pas en plus l'onglet par defaut d'un dock sans rien a rouvrir."""
        f = self.fenetre_du_menu()
        f.demarrer("lancer\t%s\n" % self.temporaire)
        self.assertEqual([v.envois for v in f.sessions()],
                         [["clear; claude --model claude-opus-5-5\n"]])

    def test_reprendre_ouvre_le_selecteur(self):
        f = self.fenetre_du_menu()
        self.assertEqual(f.demande_du_menu("reprendre\t%s\n" % self.temporaire), "ok")
        self.assertEqual(f.sessions()[-1].envois, ["clear; claude -r\n"])

    def test_superviseur_neuf_dans_le_dossier_clique(self):
        f = self.fenetre_du_menu()
        depot = self.depot()
        self.assertEqual(f.demande_du_menu("superviseur\t%s\n" % depot), "ok")
        vue = f.sessions()[-1]
        self.assertEqual(vue.demarrages[0][1], depot)
        self.assertEqual(vue.envois, ["clear; claude --model claude-fable-5-1 "
                                      "-n 'Superviseur SmartOS' supervise\n"])
        self.assertEqual(f._titres[vue], "Superviseur : SmartOS")
        self.assertEqual(f.montrees, [True])

    def test_reprendre_superviseur_rouvre_la_session_donnee(self):
        f = self.fenetre_du_menu()
        depot = self.depot()
        self.assertEqual(f.demande_du_menu("reprendre\t%s\tsess-sup\n" % depot), "ok")
        vue = f.sessions()[-1]
        self.assertEqual(vue.envois, ["clear; claude -r sess-sup\n"])
        self.assertEqual(f._conversations[vue], ("sess-sup", depot))
        # Deja dans un onglet : cet onglet, pas un second `claude -r` sur le meme transcript.
        f.ouvrir_session(depot)
        self.assertEqual(f.demande_du_menu("reprendre\t%s\tsess-sup\n" % depot), "ok")
        self.assertEqual(len(f.sessions()), 2)
        self.assertIs(f._vue_a(f._onglets.currentIndex()), vue)

    def test_reprendre_superviseur_refuse_s_il_vit_ailleurs(self):
        f = self.fenetre_du_menu()
        depot = self.depot()
        self.statusline(os.getpid(), "pane-ailleurs", "sess-sup", depot)
        reponse = f.demande_du_menu("reprendre\t%s\tsess-sup\n" % depot)
        self.assertTrue(reponse.startswith("refus ") and "déjà ouvert" in reponse, reponse)
        self.assertEqual(f.sessions(), [])

    def test_le_ok_part_avant_l_ouverture_de_l_onglet(self):
        """12/11/2026 : la reponse partait apres `ouvrir_session`, lent a 19 vues ;
        claude_dolphin.sh, sans reponse a temps, lancait un second dock pendant que le
        premier ouvrait quand meme la session. Le « ok » doit partir AVANT, l'onglet suivre."""
        f = self.fenetre_du_menu()

        class Client:
            def __init__(self, ligne):
                self.ligne, self.ecrits = ligne, []
            def canReadLine(self):
                return True
            def readLine(self):
                return self.ligne.encode("utf-8")
            def write(self, donnees):
                self.ecrits.append((bytes(donnees), len(f.sessions())))
            def flush(self):
                pass
            def disconnectFromServer(self):
                pass

        client = Client("lancer\t%s\n" % self.temporaire)
        f._lire_demande(client)
        self.assertEqual(client.ecrits, [(b"ok\n", 0)])
        QApplication.processEvents()
        self.assertEqual(len(f.sessions()), 1)
        # Un refus, lui, part tel quel et n'ouvre rien.
        client = Client("lancer\t/nulle/part\n")
        f._lire_demande(client)
        QApplication.processEvents()
        self.assertEqual(client.ecrits, [(b"refus\n", 1)])
        self.assertEqual(len(f.sessions()), 1)

    def test_refuse_un_mode_inconnu_ou_un_dossier_absent(self):
        f = self.fenetre_du_menu()
        self.assertEqual(f.demande_du_menu("effacer\t%s\n" % self.temporaire), "refus")
        self.assertEqual(f.demande_du_menu("lancer\t/nulle/part\n"), "refus")
        self.assertEqual(f.sessions(), [])
        self.assertEqual(f.montrees, [])


class TestPlus(Banc):
    """Le « + » demande le DOSSIER (06/11/2026) : sans cela, un superviseur ouvert depuis
    lui partait dans le dossier par defaut, donc dans le mauvais depot."""

    def depot(self, nom):
        dossier = os.path.join(self.temporaire, nom)
        os.makedirs(dossier, exist_ok=True)
        return dossier

    def test_dossiers_des_onglets_puis_memorises_puis_defaut_sans_doublon(self):
        a, b, c = self.depot("A"), self.depot("B"), self.depot("C")
        memorisees = json.dumps([["s1", b + "/"], ["s2", c], ["s3", "/nulle/part"]])
        f = self.fenetre(commande="claude -r", sessions_ouvertes=memorisees)
        f.ouvrir_session(a)
        f.ouvrir_session(b)
        self.assertEqual(f.dossiers_proposes(), [a, b, c, self.temporaire])

    def test_le_menu_ouvre_le_selecteur_dans_le_dossier_choisi(self):
        f = self.fenetre(commande="claude -r")
        depot = self.depot("SmartOS")
        f.ouvrir_session(depot)
        menu = f.menu_des_dossiers()
        libelles = [a.text() for a in menu.actions() if not a.isSeparator()]
        self.assertEqual(libelles[-1], "Autre dossier…")
        self.assertTrue(libelles[0].startswith("SmartOS"))
        menu.actions()[0].trigger()
        vue = f.sessions()[-1]
        self.assertEqual(len(f.sessions()), 2)
        self.assertEqual(vue.demarrages[0][1], depot)
        self.assertEqual(vue.envois, ["clear; claude -r\n"])
        self.assertIn(vue, f._bandeaux)            # le bandeau, donc « Nouveau superviseur »

    def test_les_deux_plus_passent_par_le_menu(self):
        f = self.fenetre(commande="claude -r")
        demandes = []
        f.demander_un_dossier = lambda ancre=None: demandes.append(ancre)
        f._bouton_plus.click()
        f._mosaique.sig_nouvelle_demande.emit()
        self.assertEqual(demandes, [f._bouton_plus, f._mosaique._bouton_nouveau])
        self.assertEqual(f.sessions(), [])


class TestBandeau(Banc):
    """Les boutons de nouvelle session au-dessus du selecteur. « Nouveau superviseur Fable »
    nomme la session par le depot de l'onglet (« Superviseur <depot> », une equipe par depot) :
    c'est ce qui remplace les entrees Dolphin « Nouvelle équipe » / « Reprendre équipe » du
    23/10/2026, retirees le jour meme (utilisateur : « le menu qui permet de choisir le model
    au démarrage d'un onglet dans Claude Dock ne suffit pas ? »)."""

    def test_le_superviseur_porte_le_depot_de_son_onglet(self):
        f = self.fenetre(commande="claude -r")
        depot = os.path.join(self.temporaire, "SmartOS")
        os.makedirs(depot)
        vue = f.ouvrir_session(depot)
        self.assertEqual(vue.envois, ["clear; claude -r\n"])
        f._nouvelle_session(vue, dict(f.NOUVELLES_SESSIONS)["Nouveau superviseur Fable"])
        f._relancer_si_prete(vue)      # FausseVue : le shell est au premier plan
        self.assertEqual(vue.envois[-1], "clear; claude --model claude-fable-5-1 "
                                         "-n 'Superviseur SmartOS' supervise\n")

    def test_libelles_session_et_non_worker(self):
        f = self.fenetre(commande="claude -r")
        vue = f.ouvrir_session(self.temporaire)
        boutons = [b.text() for b in f._bandeaux[vue].findChildren(QPushButton)]
        self.assertEqual(boutons, ["Nouveau superviseur Fable", "Nouvelle session Fable",
                                   "Nouvelle session Opus"])

    def test_ligne_de_commande_le_dossier_seulement(self):
        self.assertEqual(dossier_de_la_ligne_de_commande(["dock", self.temporaire]),
                         self.temporaire)
        self.assertIsNone(dossier_de_la_ligne_de_commande(["dock"]))

    def test_ligne_de_commande_la_demande_du_menu(self):
        ligne = "lancer\t%s" % self.temporaire
        argv = ["dock", "--menu", ligne]
        self.assertEqual(demande_de_la_ligne_de_commande(argv), ligne)
        self.assertIsNone(dossier_de_la_ligne_de_commande(argv))
        self.assertIsNone(demande_de_la_ligne_de_commande(["dock", self.temporaire]))


class TestTitre(Banc):
    """« cacher la barre de titre et reporter les bouton de fenetre à gauche des boutons de
    bascule mosaique/onglet et + [...] deux boutons, un pour la synthèse vocale et un pour la
    dictée, indépendants (entre le plus et le boutons de fenetre) [...] elargir la taille des
    onglets en vue onglet » (utilisateur, 11/10/2026)."""

    def setUp(self):
        super().setUp()
        self.registre = os.path.join(self.temporaire, "claude-windows")
        os.makedirs(self.registre, exist_ok=True)
        self.appels = os.path.join(self.temporaire, "appels")
        self.script_voix = os.path.join(self.temporaire, "claude-voix.sh")
        with open(self.script_voix, "w") as fichier:
            fichier.write('#!/bin/sh\necho "$@" >> %s\n' % self.appels)
        os.chmod(self.script_voix, 0o755)

    def temoin(self, nom):
        open(os.path.join(self.registre, nom), "w").close()

    @staticmethod
    def rangee(f):
        coin = f._onglets.cornerWidget(Qt.TopRightCorner)
        disposition = coin.layout()
        return [disposition.itemAt(i).widget().toolTip() for i in range(disposition.count())]

    def test_sans_barre_et_boutons_dans_l_ordre(self):
        f = self.fenetre()
        self.assertTrue(f.windowFlags() & Qt.FramelessWindowHint)
        self.assertEqual(self.rangee(f)[:2], ["Ouvrir une instance Claude",
                                              "Afficher les instances en mosaïque"])
        self.assertTrue(self.rangee(f)[2].startswith("Dépôts affichés"))   # [CLA-46]
        self.assertIn("TortoiseHg", self.rangee(f)[3])
        self.assertIn("Aperçu", self.rangee(f)[4])
        self.assertTrue(self.rangee(f)[5].startswith(("Son :", "Sons coupés")))   # [CLA-89]
        self.assertEqual(self.rangee(f)[6:], ["Réduire", "Agrandir / restaurer", "Fermer"])
        mosaique = f._mosaique._boutons_de_titre
        self.assertEqual(mosaique[:2], (f._mosaique._bouton_nouveau,
                                        f._mosaique._bouton_disposition))
        self.assertEqual([b.toolTip() for b in mosaique[2:]], self.rangee(f)[2:])
        # Tous de la meme taille, et pas de bandeau au-dessus des onglets de cellule.
        # [CLA-88] la combobox des depots comprise : un oeil de meme taille.
        self.assertEqual({(b.width(), b.height()) for b in mosaique if b is not mosaique[2]},
                         {(24, 24)})
        self.assertEqual((mosaique[2].width(), mosaique[2].height()), (24, 24))
        coin = f._onglets.cornerWidget().layout()
        self.assertEqual({(coin.itemAt(i).widget().width(), coin.itemAt(i).widget().height()) for i in range(coin.count()) if i != 2},
                         {(24, 24)})
        # Le coin couvre toute la barre, rangee en haut : Qt le cale sinon contre le bas.
        barre = f._onglets.tabBar().sizeHint().height()
        self.assertGreaterEqual(f._onglets.cornerWidget().sizeHint().height(), barre)
        self.assertEqual(coin.alignment(), Qt.AlignTop)
        self.assertEqual(f._mosaique.hauteur_bandeau, 0)
        self.assertFalse(any(b.isVisible() for b in mosaique))

    def test_titre_entier_et_raccourci_par_la_gauche(self):
        f = self.fenetre()
        f.demarrer()
        titre = "Une conversation au titre nettement plus long que vingt-quatre"
        f._titre_change(f.sessions()[0], titre)
        self.assertEqual(f._onglets.tabText(0), titre)
        self.assertEqual(f._onglets.tabBar().elideMode(), Qt.ElideLeft)
        # Les fleches en dernier recours : sans elles, 20 onglets elargissaient la fenetre
        # au-dela de l'ecran (12/11/2026).
        self.assertTrue(f._onglets.usesScrollButtons())
        self.assertLess(f._onglets.minimumSizeHint().width(), 400)

    def test_le_sujet_annonce_l_emporte_sur_le_titre_de_claude(self):
        f = self.fenetre()
        f.demarrer()
        vue = f.sessions()[0]
        self.statusline(os.getpid(), f.identifiant_de(vue), "sess-sujet")
        f._titre_change(vue, "◐ Claude Code")
        self.assertEqual(f._onglets.tabText(0), "Claude Code")
        with open(os.path.join(self.temporaire, "claude-windows", "sujet-sess-sujet"), "w",
                  encoding="utf-8") as fichier:
            fichier.write("Worker 35 — titre d'onglet\nligne ignoree\n")
        f.relire_le_registre()
        self.assertEqual(f._onglets.tabText(0), "Worker 35 — titre d'onglet")
        f._titre_change(vue, "◑ Claude Code")   # l'image suivante du temoin anime
        self.assertEqual(f._onglets.tabText(0), "Worker 35 — titre d'onglet")
        self.assertEqual(f._onglets.tabToolTip(0), "Worker 35 — titre d'onglet")

    def test_etat_vocal_lu_dans_le_registre(self):
        f = self.fenetre()
        self.assertEqual(f.etat_vocal(), {"parole": "cloche", "sortie": "cloche", "dictee": False})
        self.temoin("voix-active")
        self.assertEqual(f.etat_vocal(), {"parole": "voix", "sortie": "voix", "dictee": True})
        self.temoin("parole-coupee")
        self.assertEqual(f.etat_vocal(), {"parole": "cloche", "sortie": "cloche", "dictee": True})
        f.relire_le_registre()
        self.assertIn("bips seuls", f._boutons_son[0].toolTip())
        self.temoin("sons-coupes")
        self.assertEqual(f.etat_vocal()["parole"], "muet")
        f.relire_le_registre()
        self.assertIn("Sons coupés", f._boutons_son[0].toolTip())

    def test_cla89_une_seule_icone_telephone_ou_cloche_barree_en_silence(self):
        """[CLA-89] : la forme dit le mode (Meta+M), le trait dit le silence (clic)."""
        f = self.fenetre()
        demandees = []
        f._icone = lambda nom, **_options: demandees.append(nom) or QIcon()

        def icone():
            del demandees[:]
            f._etat_vocal = None
            f._rafraichir_vocal()
            self.assertEqual(len(set(demandees)), 1)
            return demandees[0]

        self.assertEqual(icone(), "mdi.bell-ring")
        self.temoin("sons-coupes")
        self.assertEqual(icone(), "mdi.bell-off")
        self.temoin("voix-active")
        self.temoin("voix-msbc")
        self.assertEqual(icone(), "mdi.phone-off")
        self.assertIn("voix mSBC", f._boutons_son[0].toolTip())
        os.remove(os.path.join(self.temporaire, "claude-windows", "sons-coupes"))
        self.assertEqual(icone(), "mdi.phone-in-talk")
        self.assertNotIn("Dictée coupée", f._boutons_son[0].toolTip())
        self.temoin("dictee-coupee")
        icone()
        self.assertIn("Dictée coupée", f._boutons_son[0].toolTip())

    def test_le_clic_du_son_appelle_claude_voix(self):
        f = self.fenetre()
        f._boutons_son[0].click()
        for _ in range(500):   # startDetached : attendre le script par son effet
            if self.lignes_appelees():
                break
            time.sleep(0.01)
        self.assertEqual(self.lignes_appelees(), ["--son-mode bascule"])

    def test_cla89_le_clic_droit_du_son_change_la_forme(self):
        """[CLA-89], 20/12/2026 : le clic droit passe de cloche a telephone (et retour)."""
        f = self.fenetre()
        bouton = f._boutons_son[0]
        bouton.customContextMenuRequested.emit(bouton.rect().center())
        for _ in range(500):   # startDetached : attendre le script par son effet
            if self.lignes_appelees():
                break
            time.sleep(0.01)
        self.assertEqual(self.lignes_appelees(), ["--son-mode forme"])
        f._etat_vocal = None
        f._rafraichir_vocal()
        self.assertIn("Clic droit", bouton.toolTip())

    def lignes_appelees(self):
        try:
            with open(self.appels) as fichier:
                return fichier.read().splitlines()
        except FileNotFoundError:
            return []



class TestDemandesDesSessions(Banc):
    """La boite aux lettres du registre : une session (claude-dock.sh) demande au dock
    d'ouvrir ou de fermer un onglet (utilisateur, 23/10/2026 : « l'architecte decide
    d'ouvrir lui-meme des nouveaux onglets [...] ou en fermer si un worker a fini »)."""

    def fenetre_prete(self):
        f = self.fenetre(commande="claude -r")
        f.demarrer()
        f.montrees = []
        f._se_montrer = lambda: f.montrees.append(True)
        return f

    def depot(self, nom="SmartOS"):
        dossier = os.path.join(self.temporaire, nom)
        os.makedirs(dossier, exist_ok=True)
        return dossier

    def test_lancer_ouvre_un_worker_nomme_sur_son_modele_avec_son_premier_message(self):
        f = self.fenetre_prete()
        depot = self.depot()
        avant = len(f.sessions())
        etat_instances.deposer_demande_au_dock(
            "d1", "lancer\t%s\tWorker 3 SmartOS\tclaude-opus-5-5\tworker\n" % depot)
        f.relire_le_registre()
        self.assertEqual(etat_instances.reponse_du_dock("d1"), "ok Worker 3 SmartOS")
        self.assertEqual(etat_instances.demandes_au_dock(), [])   # consommee
        vue = f.sessions()[-1]
        self.assertEqual(len(f.sessions()), avant + 1)
        self.assertEqual(vue.demarrages[0][1], depot)
        self.assertEqual(vue.envois, [
            "clear; claude --model claude-opus-5-5 -n 'Worker 3 SmartOS' worker\n"])
        self.assertEqual(f._titres[vue], "Worker 3 SmartOS : SmartOS")
        self.assertEqual(f.montrees, [])            # rien demande par l'utilisateur

    def test_lancer_avec_effort_en_sixieme_champ(self):
        # 08/11/2026 : claude-dock.sh --effort <niveau>, workers mecaniques en reflexion reduite.
        f = self.fenetre_prete()
        depot = self.depot()
        etat_instances.deposer_demande_au_dock(
            "d1", "lancer\t%s\tWorker 4 SmartOS\tclaude-opus-5-5\tworker\tlow\n" % depot)
        f.relire_le_registre()
        self.assertEqual(etat_instances.reponse_du_dock("d1"), "ok Worker 4 SmartOS")
        self.assertEqual(f.sessions()[-1].envois, [
            "clear; claude --model claude-opus-5-5 --effort low -n 'Worker 4 SmartOS' worker\n"])

    def test_lancer_sans_modele_ni_message_et_message_a_espaces_cite(self):
        f = self.fenetre_prete()
        depot = self.depot()
        etat_instances.deposer_demande_au_dock("d1", "lancer\t%s\tW\t\t\n" % depot)
        etat_instances.deposer_demande_au_dock("d2", "lancer\t%s\tW 2\t\tdeux mots\n" % depot)
        f.relire_le_registre()
        self.assertEqual(etat_instances.reponse_du_dock("d1"), "ok W")
        self.assertEqual(etat_instances.reponse_du_dock("d2"), "ok W 2")
        un, deux = f.sessions()[-2:]
        self.assertEqual(un.envois, ["clear; claude -n W\n"])
        self.assertEqual(deux.envois, ["clear; claude -n 'W 2' 'deux mots'\n"])

    def test_lancer_refuse_un_dossier_absent_ou_un_nom_vide(self):
        f = self.fenetre_prete()
        avant = len(f.sessions())
        etat_instances.deposer_demande_au_dock(
            "d1", "lancer\t%s\tW\t\t\n" % os.path.join(self.temporaire, "absent"))
        etat_instances.deposer_demande_au_dock("d2", "lancer\t%s\t \t\t\n" % self.depot())
        etat_instances.deposer_demande_au_dock("d3", "danser\tx\n")
        f.relire_le_registre()
        self.assertTrue(etat_instances.reponse_du_dock("d1").startswith("refus dossier"))
        self.assertEqual(etat_instances.reponse_du_dock("d2"), "refus nom de session vide")
        self.assertTrue(etat_instances.reponse_du_dock("d3").startswith("refus demande inconnue"))
        self.assertEqual(len(f.sessions()), avant)

    def test_fermer_arrete_l_onglet_qui_tient_la_session_et_le_marque_fermee(self):
        f = self.fenetre_prete()
        depot = self.depot()
        f.demande_du_menu("lancer\t%s\n" % depot)
        vue = f.sessions()[-1]
        self.statusline(os.getpid(), f.identifiant_de(vue), "sess-worker", depot)
        f.relire_le_registre()
        etat_instances.deposer_demande_au_dock("d1", "fermer\tsess-worker\n")
        f.relire_le_registre()
        self.assertEqual(etat_instances.reponse_du_dock("d1"), "ok sess-worker")
        self.assertEqual(vue.arrets, [False])
        vue.sig_termine.emit(0)
        APP.processEvents()
        self.assertNotIn(vue, f.sessions())
        self.assertIn("sess-worker", f._sessions_fermees())

    def test_relever_tape_clear_puis_le_message_une_fois_la_session_neuve_demarree(self):
        f = self.fenetre_prete()
        f.SONDE_RELEVE, f.APRES_DEMARRAGE, f.PAUSE_VALIDATION_DICTEE, f.VERIF_ENVOI = 20, 20, 10, 400
        depot = self.depot()
        f.demande_du_menu("lancer\t%s\n" % depot)
        vue = f.sessions()[-1]
        self.statusline(os.getpid(), f.identifiant_de(vue), "sess-sup", depot)
        f.relire_le_registre()
        etat_instances.deposer_demande_au_dock("d1", "relever\tsess-sup\tsupervise : relis\n")
        f.relire_le_registre()
        self.assertEqual(etat_instances.reponse_du_dock("d1"), "ok sess-sup")
        # La condition, pas une duree : 100 ms fixes ont echoue une fois, machine chargee (21/12/2026).
        # Laisse passer a tort un retour chariot en retard, jusqu'a 5 s ; un CR absent echoue toujours.
        attendre_que(lambda: vue.envois[-2:] == ["/clear", "\r"], 5000)
        self.assertEqual(vue.envois[-2:], ["/clear", "\r"])
        for _ in range(3):                   # le tour finit, sorties : la session n'a pas change
            QTest.qWait(30)
            vue.sig_sortie.emit()
        QTest.qWait(150)
        self.assertNotIn("supervise : relis", vue.envois)
        self.statusline(os.getpid(), f.identifiant_de(vue), "sess-neuve", depot)  # SessionStart clear
        attendre_que(lambda: vue.envois[-2:] == ["supervise : relis", "\r"], 5000)
        self.assertEqual(vue.envois[-2:], ["supervise : relis", "\r"])
        self.assertEqual(f._conversations[vue][0], "sess-neuve")
        # CR perdu (aucun UserPromptSubmit) : retapé ; le hook réécrit l'horodatage : plus rien.
        QTest.qWait(f.PAUSE_VALIDATION_DICTEE + f.VERIF_ENVOI + 100)
        self.assertEqual(vue.envois[-3:], ["supervise : relis", "\r", "\r"])
        self.statusline(os.getpid(), f.identifiant_de(vue), "sess-neuve", depot, horodatage=2)
        n = len(vue.envois)
        QTest.qWait(2 * (f.PAUSE_VALIDATION_DICTEE + f.VERIF_ENVOI) + 100)
        self.assertEqual(len(vue.envois), n)
        etat_instances.deposer_demande_au_dock("d2", "relever\tsess-sup\t\n")
        etat_instances.deposer_demande_au_dock("d3", "relever\tsess-autre\tx\n")
        f.relire_le_registre()
        self.assertEqual(etat_instances.reponse_du_dock("d2"), "refus message de releve vide")
        self.assertTrue(etat_instances.reponse_du_dock("d3").startswith("refus aucun onglet"))

    def test_fermer_refuse_une_session_que_ce_dock_ne_tient_pas(self):
        f = self.fenetre_prete()
        etat_instances.deposer_demande_au_dock("d1", "fermer\tsess-inconnue\n")
        f.relire_le_registre()
        self.assertTrue(etat_instances.reponse_du_dock("d1").startswith("refus aucun onglet"))
        self.assertIsNone(etat_instances.reponse_du_dock("d1"))   # consommee

    def test_reprendre_rouvre_la_conversation_par_son_identifiant_avec_son_message(self):
        f = self.fenetre_prete()
        depot = self.depot()
        etat_instances.deposer_demande_au_dock(
            "d1", "reprendre\t%s\tsess-w14\tWorker 14 SmartOS\tcontinue ton brief\n" % depot)
        etat_instances.deposer_demande_au_dock("d2", "reprendre\t%s\tsess-w18\t\t\n" % depot)
        f.relire_le_registre()
        self.assertEqual(etat_instances.reponse_du_dock("d1"), "ok sess-w14")
        self.assertEqual(etat_instances.reponse_du_dock("d2"), "ok sess-w18")
        un, deux = f.sessions()[-2:]
        self.assertEqual(un.demarrages[0][1], depot)
        self.assertEqual(un.envois, ["clear; claude -r sess-w14 'continue ton brief'\n"])
        self.assertEqual(deux.envois, ["clear; claude -r sess-w18\n"])
        self.assertEqual(f._titres[un], "Worker 14 SmartOS : SmartOS")
        self.assertEqual(f._conversations[un], ("sess-w14", depot))   # fermable par `fermer`
        self.assertEqual(f.montrees, [])

    def test_reprendre_refuse_dossier_absent_identifiant_vide_ou_deja_ouverte(self):
        f = self.fenetre_prete()
        depot = self.depot()
        etat_instances.deposer_demande_au_dock("d0", "reprendre\t%s\tsess-w20\tW\t\n" % depot)
        f.relire_le_registre()
        avant = len(f.sessions())
        etat_instances.deposer_demande_au_dock(
            "d1", "reprendre\t%s\tsess-x\tW\t\n" % os.path.join(self.temporaire, "absent"))
        etat_instances.deposer_demande_au_dock("d2", "reprendre\t%s\t \tW\t\n" % depot)
        etat_instances.deposer_demande_au_dock("d3", "reprendre\t%s\tsess-w20\tW\t\n" % depot)
        f.relire_le_registre()
        self.assertTrue(etat_instances.reponse_du_dock("d1").startswith("refus dossier"))
        self.assertEqual(etat_instances.reponse_du_dock("d2"), "refus session_id vide")
        self.assertTrue(etat_instances.reponse_du_dock("d3").endswith("deja ouverte dans ce dock"))
        self.assertEqual(len(f.sessions()), avant)


class TestRevueDesChangements(Banc):
    """[CLA-7] point 1 : le bouton de revue ouvre `thg commit` sur le depot de la session
    courante. TortoiseHg n'est JAMAIS lance : `_demarrer_detache` est remplace."""

    def setUp(self):
        super().setUp()
        self.lancements = []
        self.lance = (True, 4242)   # PySide6 : startDetached rend (ok, pid)
        self.depot = os.path.join(self.temporaire, "depot")
        os.makedirs(os.path.join(self.depot, ".hg"))
        os.makedirs(os.path.join(self.depot, "sous", "dossier"))
        self.hors = os.path.join(self.temporaire, "hors")
        os.makedirs(self.hors)
        self.thg = os.path.join(self.temporaire, "bin", "thg")
        os.makedirs(os.path.dirname(self.thg))
        with open(self.thg, "w") as script:
            script.write("#!/bin/sh\n")
        os.chmod(self.thg, 0o755)

    def fenetre(self, **valeurs):
        f = super().fenetre(**valeurs)
        f._demarrer_detache = lambda *arguments: self.lancements.append(arguments) or self.lance
        f.PROGRAMMES_THG = (self.thg,)
        return f

    def test_onglet_courant_dans_un_sous_dossier_du_depot(self):
        f = self.fenetre()
        f.ouvrir_session(self.hors)
        f.ouvrir_session(os.path.join(self.depot, "sous", "dossier"))
        f._onglets.setCurrentIndex(1)
        self.assertEqual(f.revoir_les_changements(), self.depot)
        self.assertEqual(self.lancements, [(self.thg, ["-R", self.depot, "commit"], self.depot)])

    def test_lancement_en_echec_est_dit(self):
        self.lance = (False, 0)
        f = self.fenetre()
        f.ouvrir_session(os.path.join(self.depot, "sous", "dossier"))
        self.assertTrue(f.revoir_les_changements().startswith("Impossible de lancer"))

    def test_hors_depot_refuse_sans_lancer(self):
        f = self.fenetre()
        f.ouvrir_session(self.depot)
        f.ouvrir_session(self.hors)
        f._onglets.setCurrentIndex(1)
        self.assertIn("Pas de dépôt Mercurial", f.revoir_les_changements())
        self.assertEqual(self.lancements, [])

    def test_sans_tortoisehg_refuse(self):
        f = self.fenetre()
        f.PROGRAMMES_THG = (os.path.join(self.temporaire, "absent"),)
        f.ouvrir_session(self.depot)
        self.assertIn("TortoiseHg introuvable", f.revoir_les_changements())
        self.assertEqual(self.lancements, [])

    def test_en_mosaique_la_vue_qui_a_le_clavier(self):
        f = self.fenetre()
        f.show()
        a = f.ouvrir_session(self.hors)
        b = f.ouvrir_session(self.depot)
        f.basculer_mosaique(True)
        APP.processEvents()
        a.setFocus()
        APP.processEvents()
        self.assertIs(f.vue_courante(), a)
        self.assertIn("Pas de dépôt", f.revoir_les_changements())
        b.setFocus()
        APP.processEvents()
        self.assertEqual(f.revoir_les_changements(), self.depot)
        self.assertEqual(len(self.lancements), 1)

    def test_le_bouton_de_la_rangee_declenche_la_revue(self):
        f = self.fenetre()
        f.ouvrir_session(self.depot)
        coin = f._onglets.cornerWidget(Qt.TopRightCorner).layout()
        bouton = coin.itemAt(3).widget()      # [CLA-46] la combobox est en 2
        bouton.click()
        self.assertEqual(len(self.lancements), 1)

    def test_les_shims_de_pyenv_sont_ecartes(self):
        f = super().fenetre()
        shims = os.path.join(self.temporaire, ".pyenv", "shims")
        os.makedirs(shims)
        shutil.copy(self.thg, os.path.join(shims, "thg"))
        chemin = os.environ.get("PATH", "")
        os.environ["PATH"] = shims
        try:
            f.PROGRAMMES_THG = ("thg",)
            self.assertIsNone(f.programme_thg())
            os.environ["PATH"] = shims + os.pathsep + os.path.dirname(self.thg)
            self.assertEqual(f.programme_thg(), self.thg)
        finally:
            os.environ["PATH"] = chemin


class TestNotificationDAttente(Banc):
    """[CLA-7] point 2 : bulle KDE quand une session passe en attente, dock pas au premier
    plan. notify-send n'est JAMAIS lance : `_notifier_l_attente` est remplace."""

    def fenetre(self, **valeurs):
        f = super().fenetre(**valeurs)
        self.bulles = []
        f._notifier_l_attente = self.bulles.append
        return f

    def test_passage_en_attente_dock_en_arriere_plan(self):
        f = self.fenetre()
        vue = f.ouvrir_session()
        f._changer_etat(vue, "busy")       # premier etat connu : jamais de bulle
        self.assertEqual(self.bulles, [])
        f._changer_etat(vue, "waiting")
        self.assertEqual(self.bulles, [vue])
        f._changer_etat(vue, "idle")
        self.assertEqual(self.bulles, [vue])

    def test_premier_etat_en_attente_sans_bulle(self):
        f = self.fenetre()
        f._changer_etat(f.ouvrir_session(), "waiting")
        self.assertEqual(self.bulles, [])

    def test_entree_perdue_puis_attente_donne_une_bulle(self):
        f = self.fenetre()
        vue = f.ouvrir_session()
        f._changer_etat(vue, "busy")
        f._changer_etat(vue, None)
        f._changer_etat(vue, "waiting")
        self.assertEqual(self.bulles, [vue])

    def test_dock_au_premier_plan_sans_bulle(self):
        f = self.fenetre()
        f.isActiveWindow = lambda: True
        vue = f.ouvrir_session()
        f._changer_etat(vue, "busy")
        f._changer_etat(vue, "waiting")
        self.assertEqual(self.bulles, [])

    def test_la_bulle_se_remplace_et_son_action_ramene_la_session(self):
        f = self.fenetre()
        vue = f.ouvrir_session()
        montrees, activees = [], []
        f._se_montrer = lambda: montrees.append(1)
        f.activer_session = activees.append
        f._identifiants[vue] = "pane-1"

        class Sortie:
            def __init__(self, texte):
                self.texte = texte

            def readAllStandardOutput(self):
                return self.texte
        f._lire_la_notification(Sortie(b"17\n"), vue)
        self.assertEqual(f._notifications[vue], "17")
        self.assertEqual(montrees, [])
        f._lire_la_notification(Sortie(b"afficher\n"), vue)
        self.assertEqual((montrees, activees), ([1], ["pane-1"]))
        # La bulle suivante remplace celle-ci : arguments construits sans lancer notify-send.
        f2 = super().fenetre()
        f2._notifications[vue] = "17"
        f2._vues.append(vue)
        lancees = []
        from qtpy.QtCore import QProcess
        demarrer = QProcess.start
        QProcess.start = lambda self_, programme, arguments: lancees.append(
            (programme, arguments))
        try:
            arguments = f2._notifier_l_attente(vue)
        finally:
            QProcess.start = demarrer
        self.assertEqual(lancees[0][0], "notify-send")
        self.assertIn("-r", arguments)
        self.assertEqual(arguments[arguments.index("-r") + 1], "17")


class TestHistoriqueDesConversations(Banc):
    """[CLA-7] point 3 : conversations de tous les dossiers, recherche, reprise dans leur
    dossier. Transcripts factices sous un CLAUDE_CONFIG_DIR temporaire."""

    def setUp(self):
        super().setUp()
        self.projets = os.path.join(self.temporaire, "config", "projects")
        self.depot_a = os.path.join(self.temporaire, "SmartOS")
        os.makedirs(self.depot_a)
        self.ecrire("-a", "aaaa-1111", [
            {"type": "custom-title", "customTitle": "Dock : bulles KDE", "sessionId": "x"},
            {"type": "user", "cwd": self.depot_a, "isSidechain": False,
             "message": {"role": "user", "content": "<command-name>/clear</command-name>"}},
            {"type": "user", "cwd": self.depot_a,
             "message": {"role": "user", "content": [{"type": "text", "text": "ajoute  une\nbulle"}]}},
        ], date=2000)
        self.ecrire("-b", "bbbb-2222", [
            {"type": "user", "cwd": "/nulle/part",
             "message": {"role": "user", "content": "corrige le barème de NSI"}},
        ], date=3000)
        self.ecrire("-c", "vide", [{"type": "mode", "mode": "x"}], date=4000)
        self.ecrire("-d", "dddd-4444", [
            {"type": "user", "cwd": self.depot_a, "isCompactSummary": True,
             "message": {"role": "user", "content": "This session is being continued"}},
            {"type": "user", "cwd": self.depot_a, "isMeta": True,
             "message": {"role": "user", "content": "Base directory for this skill"}},
            {"type": "user", "cwd": self.depot_a,
             "message": {"role": "user", "content": "x" * 300000}},
        ], date=1000)
        ancien = os.environ.get("CLAUDE_CONFIG_DIR")
        os.environ["CLAUDE_CONFIG_DIR"] = os.path.dirname(self.projets)
        self.addCleanup(lambda: os.environ.__setitem__("CLAUDE_CONFIG_DIR", ancien)
                        if ancien is not None else os.environ.pop("CLAUDE_CONFIG_DIR", None))

    def ecrire(self, projet, identifiant, entrees, date):
        dossier = os.path.join(self.projets, projet)
        os.makedirs(dossier, exist_ok=True)
        chemin = os.path.join(dossier, identifiant + ".jsonl")
        with open(chemin, "w", encoding="utf-8") as fichier:
            for entree in entrees:
                fichier.write(json.dumps(entree) + "\n")
            fichier.write('{"type": "user", "coupe')     # ligne tronquee : ignoree
        os.utime(chemin, (date, date))

    def test_lecture_tri_et_filtre(self):
        from spyder_claude.autonome import historique
        liste = historique.conversations()
        # bbbb : dossier disparu, non reprenable ; dddd : message tape au-dela de OCTETS_LUS.
        self.assertEqual([c["id"] for c in liste], ["aaaa-1111"])
        a = liste[0]
        self.assertEqual((a["titre"], a["dossier"], a["apercu"]),
                         ("Dock : bulles KDE", self.depot_a, "ajoute une bulle"))
        b = historique.lire_conversation(os.path.join(self.projets, "-b", "bbbb-2222.jsonl"))
        self.assertEqual(b["titre"], "corrige le barème de NSI")
        self.assertIsNone(historique.lire_conversation(
            os.path.join(self.projets, "-d", "dddd-4444.jsonl")))
        liste.append(b)
        self.assertEqual([c["id"] for c in historique.filtrer(liste, "BULLE smartos")],
                         ["aaaa-1111"])
        self.assertEqual(historique.filtrer(liste, "bulle nsi"), [])
        self.assertEqual(len(historique.filtrer(liste, "  ")), 2)

    def test_le_choix_rouvre_la_conversation_dans_son_dossier(self):
        f = self.fenetre(commande="claude -r")

        def choisir(dialogue):
            dialogue.recherche.setText("bulles")
            return True
        f._executer_le_dialogue = choisir
        vue = f.ouvrir_l_historique()
        self.assertEqual(vue.demarrages[0][1], self.depot_a)
        self.assertTrue(any("-r aaaa-1111" in envoi for envoi in vue.envois), vue.envois)

    def test_annulation_et_dossier_disparu(self):
        f = self.fenetre(commande="claude -r")
        f._executer_le_dialogue = lambda dialogue: False
        self.assertIsNone(f.ouvrir_l_historique())
        f._executer_le_dialogue = lambda dialogue: (dialogue.recherche.setText("barème"),
                                                    True)[1]
        self.assertIsNone(f.ouvrir_l_historique())     # dossier disparu : pas proposee
        self.assertEqual(len(f.sessions()), 0)

    def test_l_entree_du_menu(self):
        f = self.fenetre(commande="claude -r")
        appels = []
        f.ouvrir_l_historique = lambda: appels.append(1)
        menu = f.menu_des_dossiers()
        [action] = [a for a in menu.actions() if a.text() == "Conversations passées…"]
        action.trigger()
        self.assertEqual(appels, [1])


class TestApercu(Banc):
    """[CLA-7] point 5 : volet d'apercu. QtWebEngine n'est JAMAIS charge : fausse vue."""

    def setUp(self):
        super().setUp()
        from spyder_claude.autonome import apercu
        from qtpy.QtWidgets import QWidget
        self.vues = []

        def fabrique(parent):
            vue = QWidget(parent)
            vue.urls = []
            vue.setUrl = lambda url, v=vue: v.urls.append(url.toLocalFile())
            vue.reload = lambda v=vue: v.urls.append("rechargee")
            self.vues.append(vue)
            return vue
        ancienne = apercu.fabriquer_vue
        apercu.fabriquer_vue = fabrique
        self.addCleanup(setattr, apercu, "fabriquer_vue", ancienne)
        self.page = os.path.join(self.temporaire, "page.html")
        with open(self.page, "w") as fichier:
            fichier.write("<p>un</p>")

    def test_choix_dans_le_dossier_de_la_session_et_volet_unique(self):
        f = self.fenetre()
        f._dossiers[f.ouvrir_session()] = self.temporaire
        departs = []
        f._choisir_une_page = lambda dossier: departs.append(dossier) or self.page
        self.assertEqual(f.ouvrir_un_apercu(), self.page)
        self.assertEqual(departs, [self.temporaire])
        self.assertEqual(f.ouvrir_un_apercu(self.page), self.page)
        self.assertEqual(len(self.vues), 1)
        self.assertEqual(self.vues[0].urls, [self.page, self.page])
        f._choisir_une_page = lambda dossier: ""
        self.assertIsNone(f.ouvrir_un_apercu())
        f.close()
        self.assertIsNone(f._apercu)       # ferme avec le dock

    def test_panneau_ancre_hors_des_sessions_cache_puis_remontre(self):
        """[CLA-39] : QDockWidget de la fenetre, pas dans le central ; la bascule mosaique ne
        l'emporte pas ; fermer le cache, le globe remontre LA MEME vue (pas de rechargement)."""
        from qtpy.QtWidgets import QDockWidget
        f = self.fenetre()
        self.addCleanup(f.close)
        f.ouvrir_session()
        f.show()
        f.ouvrir_un_apercu(self.page)
        panneau = f._dock_apercu
        self.assertIsInstance(panneau, QDockWidget)
        self.assertIs(panneau.widget(), f._apercu)
        self.assertFalse(f.centralWidget().isAncestorOf(f._apercu))
        self.assertEqual(panneau.windowTitle(), "Aperçu — page.html")
        f.basculer_mosaique(True)
        self.assertTrue(panneau.isVisible())
        f.basculer_mosaique(False)
        self.assertTrue(panneau.isVisible())
        panneau.close()
        self.assertFalse(panneau.isVisible())
        # Le globe (sans chemin) remontre le panneau ferme SANS redemander de page (20:27).
        f._choisir_une_page = lambda dossier: self.fail("le globe a redemande une page")
        self.assertEqual(f.ouvrir_un_apercu(), str(self.page))
        self.assertTrue(panneau.isVisible())
        self.assertIs(f._dock_apercu, panneau)
        self.assertEqual(len(self.vues), 1)

    def attendre(self, urls, nombre):
        from qtpy.QtCore import QCoreApplication
        fin = time.monotonic() + 3
        while len(urls) < nombre and time.monotonic() < fin:
            QCoreApplication.processEvents()
            time.sleep(0.02)

    def test_rechargement_a_l_ecriture_et_au_renommage(self):
        f = self.fenetre()
        f.ouvrir_un_apercu(self.page)
        self.addCleanup(f.close)
        f._apercu._minuterie.setInterval(10)
        urls = self.vues[0].urls
        with open(self.page, "w") as fichier:
            fichier.write("<p>deux</p>")
        self.attendre(urls, 2)
        self.assertEqual(urls, [self.page, "rechargee"])
        # Enregistrement par renommage, fichier ABSENT au moment du rechargement : la page
        # reste, puis le retour du fichier (signale par le dossier) recharge et re-surveille.
        os.rename(self.page, self.page + ".ancien")
        self.attendre(urls, 3)     # rien ne doit venir : on attend pour rien, 3 s au plus
        self.assertEqual(urls, [self.page, "rechargee"])
        with open(self.page + ".tmp", "w") as fichier:
            fichier.write("<p>trois</p>")
        os.rename(self.page + ".tmp", self.page)
        self.attendre(urls, 3)
        self.assertEqual(urls[-1], "rechargee")
        self.assertIn(self.page, f._apercu._surveillance.files())
        n = len(urls)
        with open(self.page, "w") as fichier:
            fichier.write("<p>quatre</p>")
        self.attendre(urls, n + 1)
        self.assertGreater(len(urls), n)


class TestSaisieGardeLeClavier(Banc):
    """[CLA-28], le professeur, 08/12/2026 : « le fait d'ecrire doit etre considere comme
    une prise micro » ; « une fois que j'ai fait le enter, le focus part sur la session qui
    commence a me parler juste apres ». Jamais de vol du clavier pendant une saisie."""

    def registre(self, nom, valeur):
        dossier = etat_instances.dossier_etat()
        os.makedirs(dossier, exist_ok=True)
        with open(os.path.join(dossier, nom), "w") as fichier:
            fichier.write(valeur)

    def preparer(self):
        f = self.fenetre()
        a, b = f.ouvrir_session(), f.ouvrir_session()
        f.basculer_mosaique(True)
        f.show()
        f.activateWindow()
        a.setFocus()
        APP.processEvents()
        from spyder_claude.autonome import jeton
        f._jeton = jeton.etat_initial(f.identifiant_de(a))
        # L'instance de b tourne sous notre PID (vivant) ; la voix parle pour elle.
        self.registre("inst-%d" % os.getpid(),
                      "CW_STATE=busy\nCW_SINCE=1\nCW_KONSOLE=1\nCW_SVC=spyder\n"
                      "CW_SESSION=%s\n" % f.identifiant_de(b))
        return f, a, b

    def parler_pour_b(self):
        self.registre("voix.pid", "%d\n" % os.getpid())
        self.registre("voix.pour", "%d\n" % os.getpid())

    def clavier(self, f):
        actif = APP.focusWidget()
        return [v for v in f.sessions() if actif is v or v.isAncestorOf(actif)]

    def test_la_demande_de_l_arbitre_attend_la_fin_de_la_saisie(self):
        f, a, b = self.preparer()
        etat_instances.poser_saisie(1234)
        etat_instances.deposer_demande_de_focus(f.identifiant_de(b))
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [a])
        self.assertIsNotNone(etat_instances.demande_de_focus(consommer=False))
        etat_instances.retirer_saisie(1234)
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])

    def rougir(self, f, vue):
        saisie._derniere_souris["t"] = None   # l'affichage offscreen a pu bouger la souris
        f._fond_demande(vue, "#000000")
        f._fond_demande(vue, etat_instances.COULEURS["waiting"])
        APP.processEvents()

    def test_cla102_nfo2_l_arbitre_attend_la_voix_et_le_micro_d_une_autre(self):
        """[CLA-102] NFO2 : la demande de l'arbitre vers a etait servie pendant la voix de b."""
        f, a, b = self.preparer()
        b.setFocus()
        f._jeton = {**f._jeton, "actif": f.identifiant_de(b), "bail_fin": None}
        self.parler_pour_b()
        etat_instances.deposer_demande_de_focus(f.identifiant_de(a))
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])
        os.remove(os.path.join(etat_instances.dossier_etat(), "voix.pid"))
        self.registre("micro-a-venir", "%d\n" % os.getpid())     # b a fini, son micro vient
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])
        os.remove(os.path.join(etat_instances.dossier_etat(), "micro-a-venir"))
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [a])

    def test_cla120_clic_sur_le_titre_de_l_onglet_courant_donne_un_bail(self):
        """[CLA-120] Relecture 5 W260, m4 : un clic sur le titre de l'onglet deja courant ne passe pas
        par currentChanged ; il prend l'onglet comme un clic dans la vue (bail)."""
        f, a, b = self.preparer()
        f.basculer_mosaique(False)                  # en onglets : la mosaique ne passe pas par la barre
        APP.processEvents()
        f._jeton = {**f._jeton, "bail_fin": None}
        f._onglets.tabBarClicked.emit(f._onglets.currentIndex())
        self.assertIsNotNone(f._jeton["bail_fin"])

    def test_aud20_fo2_le_rouge_attend_la_voix_et_le_micro_d_une_autre(self):
        """[AUD-20] FO2 : a passait au rouge pendant la voix de b et lui prenait le clavier."""
        f, a, b = self.preparer()
        b.setFocus()
        f._jeton = {**f._jeton, "actif": f.identifiant_de(b), "bail_fin": None}
        self.parler_pour_b()
        self.rougir(f, a)
        self.assertEqual(self.clavier(f), [b])
        os.remove(os.path.join(etat_instances.dossier_etat(), "voix.pid"))
        self.registre("micro-a-venir", "%d\n" % os.getpid())     # b a fini, son micro vient
        self.rougir(f, a)
        self.assertEqual(self.clavier(f), [b])
        os.remove(os.path.join(etat_instances.dossier_etat(), "micro-a-venir"))
        self.rougir(f, a)
        self.assertEqual(self.clavier(f), [a])

    def test_cla63_un_rouge_ne_coupe_pas_un_message_non_envoye(self):
        """[CLA-63], 16/12/2026 17:47 : « j'etais en train d'ecrire au worker aurora et le worker
        161 a vole le focus ». saisie.inst perime (45 s sans touche), message pas envoye."""
        f, a, b = self.preparer()
        os.remove(os.path.join(etat_instances.dossier_etat(), "inst-%d" % os.getpid()))
        a.setFocus()
        APP.processEvents()
        a.widgets_du_terminal = lambda: [a]
        saisie.TemoinDeSaisie(a, os.getpid, geste=lambda g: f._geste(a, g))
        def touche(code, texte):
            a.temoin_de_saisie.eventFilter(
                a, QKeyEvent(QEvent.KeyPress, code, Qt.NoModifier, texte))
        touche(Qt.Key_B, "b")
        etat_instances.retirer_saisie(os.getpid())           # les 45 s sont passees
        f._jeton["bail_fin"] = None                              # le bail aussi est passe
        self.assertIsNone(etat_instances.saisie_en_cours())
        self.rougir(f, b)
        self.assertEqual(self.clavier(f), [a])
        touche(Qt.Key_Return, "\r")
        saisie._derniere_souris["t"] = None
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])

    def test_cla63_une_voix_ne_coupe_pas_un_message_non_envoye(self):
        """[CLA-63] La voix d'une autre session, plus de 45 s apres la derniere touche."""
        f, a, b = self.preparer()
        a.setFocus()
        APP.processEvents()
        a.widgets_du_terminal = lambda: [a]
        # L'instance de a : un PID quelconque, different de celui de b (le notre).
        temoin = saisie.TemoinDeSaisie(a, lambda: 1)
        temoin.eventFilter(a, QKeyEvent(QEvent.KeyPress, Qt.Key_B, Qt.NoModifier, "b"))
        os.utime(os.path.join(etat_instances.dossier_etat(), "saisie.inst"), (1, 1))
        temoin._entretien.timeout.emit()
        saisie._derniere_souris["t"] = None
        self.parler_pour_b()
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [a])
        f._changer_etat(a, "waiting")                            # il repond par un chiffre
        f._changer_etat(a, "busy")
        self.assertFalse(saisie.brouillon_en_cours(a))
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])

    def test_aud20_fo11_deux_rouges_retenus_servis_l_un_apres_l_autre(self):
        """[AUD-20] FO11 : rouges pendant une frappe, aucun ne recevait le clavier apres Entree."""
        f, a, b = self.preparer()
        os.remove(os.path.join(etat_instances.dossier_etat(), "inst-%d" % os.getpid()))
        c = f.ouvrir_session()
        c.setFocus()
        APP.processEvents()
        etat_instances.poser_saisie(1234)
        self.rougir(f, b)
        self.rougir(f, a)
        self.assertEqual(self.clavier(f), [c])
        etat_instances.retirer_saisie(1234)
        for attendu in (b, b):                     # b reste servi tant qu'il n'a pas sa reponse
            saisie._derniere_souris["t"] = None
            f.relire_le_registre()
            APP.processEvents()
            self.assertEqual(self.clavier(f), [attendu])
        f._fond_demande(b, "#000000")              # b a sa reponse
        saisie._derniere_souris["t"] = None
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [a])

    def test_aud20_fo13_demande_pour_un_onglet_inconnu_laissee_a_l_autre(self):
        f, a, _b = self.preparer()
        saisie._derniere_souris["t"] = None
        etat_instances.deposer_demande_de_focus("onglet-du-panneau")
        f.relire_le_registre()
        self.assertEqual(etat_instances.demande_de_focus(consommer=False), "onglet-du-panneau")
        chemin = os.path.join(etat_instances.dossier_etat(), etat_instances.FICHIER_FOCUS)
        os.utime(chemin, (time.time() - 10,) * 2)
        f.relire_le_registre()
        self.assertIsNone(etat_instances.demande_de_focus(consommer=False))
        self.assertEqual(self.clavier(f), [a])

    def test_aud20_fo12_voix_refusee_puis_suivie(self):
        """[AUD-20] FO12 : clavier refuse (depot masque) au debut de la voix, jamais redonne."""
        f, a, b = self.preparer()
        saisie._derniere_souris["t"] = None
        self.parler_pour_b()
        with mock.patch.object(f, "_est_masquee", return_value=True):
            f.relire_le_registre()
            self.assertEqual(self.clavier(f), [a])
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])

    def temoin(self, nom):
        try:
            with open(os.path.join(etat_instances.dossier_etat(), nom)) as fichier:
                return fichier.read().strip()
        except OSError:
            return None

    def test_aud20_fo1_le_cadre_est_donne_avant_la_voix(self):
        """[AUD-20] FO1 : « la voix ne devrait jamais commencer sans le cadre »."""
        f, a, b = self.preparer()
        saisie._derniere_souris["t"] = None
        jeton = "%d %s" % (os.getpid(), f.identifiant_de(b))
        self.registre("cadre-voulu", jeton + "\n")
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])
        self.assertEqual(self.temoin("cadre-donne"), jeton)
        # Servi : le professeur reprend une autre session, le battement suivant ne lui reprend rien.
        f.activer_session(f.identifiant_de(a))
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [a])

    def test_aud20_fo1_un_rouge_en_file_ne_reprend_pas_le_cadre(self):
        """Relecture du 15/12/2026 : voix.pid pas encore ecrit, un rouge en file passait devant la voix."""
        for par_l_arbitre in (False, True):
            with self.subTest(par_l_arbitre=par_l_arbitre):
                f, a, b = self.preparer()
                etat_instances.poser_saisie(1234)
                self.rougir(f, a)
                f._rouges[:] = [a]
                c = f.ouvrir_session()
                c.setFocus()
                APP.processEvents()
                etat_instances.retirer_saisie(1234)
                # [CLA-120] La fin d'une saisie faite AVANT le « + » ne rend plus l'onglet neuf (relecture 4
                # W260, defauts 4 et 5) : c'est l'Entree tapee dans c qui le rend.
                f._geste(c, "entree")
                saisie._derniere_souris["t"] = None
                if par_l_arbitre:
                    etat_instances.deposer_demande_de_focus(f.identifiant_de(b))
                else:
                    self.registre("cadre-voulu", "%d %s\n" % (os.getpid(), f.identifiant_de(b)))
                for _ in range(2):
                    f.relire_le_registre()
                    APP.processEvents()
                    self.assertEqual(self.clavier(f), [b])
                f._clavier_promis -= 10            # la voix est finie depuis longtemps
                f.relire_le_registre()
                APP.processEvents()
                self.assertEqual(self.clavier(f), [a])

    def test_aud20_fo1_le_cadre_attend_saisie_et_masquage(self):
        f, a, b = self.preparer()
        saisie._derniere_souris["t"] = None
        self.registre("cadre-voulu", "%d %s\n" % (os.getpid(), f.identifiant_de(b)))
        self.assertTrue(etat_instances.poser_saisie(1234))
        f.relire_le_registre()
        self.assertEqual((self.clavier(f), self.temoin("cadre-donne")), ([a], None))
        etat_instances.retirer_saisie(1234)
        with mock.patch.object(f, "_est_masquee", side_effect=lambda v: v is b):
            f.relire_le_registre()
            self.assertEqual((self.clavier(f), self.temoin("cadre-donne")), ([a], None))
            self.assertIn("%s masque" % f.identifiant_de(b), self.temoin("dock-cadre"))
        f.relire_le_registre()
        self.assertIn("%s affiche" % f.identifiant_de(b), self.temoin("dock-cadre"))
        self.assertEqual(self.temoin("dock-cadre").split()[0], str(os.getpid()))
        self.assertIsNotNone(self.temoin("cadre-donne"))

    def test_cla102_nfo5_cadre_la_voix_attend_le_brouillon(self):
        """[CLA-102] NFO5-cadre : le professeur, 21/12/2026, « La voix attend » un message non envoye."""
        f, a, b = self.preparer()
        os.remove(os.path.join(etat_instances.dossier_etat(), "inst-%d" % os.getpid()))
        a.setFocus()
        APP.processEvents()
        a.widgets_du_terminal = lambda: [a]
        saisie.TemoinDeSaisie(a, os.getpid, geste=lambda g: f._geste(a, g))
        def touche(code, texte):
            a.temoin_de_saisie.eventFilter(
                a, QKeyEvent(QEvent.KeyPress, code, Qt.NoModifier, texte))
        touche(Qt.Key_B, "b")
        etat_instances.retirer_saisie(os.getpid())               # les 60 s sont passees
        f._jeton["bail_fin"] = None                              # le bail aussi est passe
        saisie._derniere_souris["t"] = None
        self.registre("cadre-voulu", "%d %s\n" % (os.getpid(), f.identifiant_de(b)))
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual((self.clavier(f), self.temoin("cadre-donne")), ([a], None))
        touche(Qt.Key_Return, "\r")                              # le message part
        saisie._derniere_souris["t"] = None
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])

    def test_aud20_fo1_jamais_pendant_la_voix_d_une_autre(self):
        f, a, b = self.preparer()
        saisie._derniere_souris["t"] = None
        self.parler_pour_b()
        self.registre("cadre-voulu", "%d %s\n" % (os.getpid(), f.identifiant_de(a)))
        f.relire_le_registre()
        APP.processEvents()
        self.assertIsNone(self.temoin("cadre-donne"))
        self.assertEqual(self.clavier(f), [b])

    def test_aud20_fo8_une_session_ouverte_par_une_autre_laisse_le_clavier(self):
        """[AUD-20] FO8 : un worker ouvert pendant la frappe prenait le clavier."""
        for mosaique in (True, False):
            with self.subTest(mosaique=mosaique):
                f, a, _b = self.preparer()
                f.basculer_mosaique(mosaique)
                f.activer_session(f.identifiant_de(a))
                APP.processEvents()
                saisie._derniere_souris["t"] = None
                self.assertTrue(etat_instances.poser_saisie(1234))
                self.assertIsNotNone(f.ouvrir_session(geste=False))
                APP.processEvents()
                self.assertEqual(self.clavier(f), [a])
                etat_instances.retirer_saisie(1234)
                saisie._derniere_souris["t"] = None
                c = f.ouvrir_session(geste=False)
                APP.processEvents()
                self.assertEqual(self.clavier(f), [c])

    def test_cla102_nfo5_ouverture_sans_geste_respecte_le_brouillon(self):
        """[CLA-102] NFO5 : saisie.inst expire (60 s), le brouillon non envoye reste ; une session
        ouverte par une autre lui prenait le clavier au milieu du message."""
        f, a, _b = self.preparer()
        os.remove(os.path.join(etat_instances.dossier_etat(), "inst-%d" % os.getpid()))
        a.setFocus()
        APP.processEvents()
        a.widgets_du_terminal = lambda: [a]
        saisie.TemoinDeSaisie(a, os.getpid)
        a.temoin_de_saisie.eventFilter(
            a, QKeyEvent(QEvent.KeyPress, Qt.Key_B, Qt.NoModifier, "b"))
        etat_instances.retirer_saisie(os.getpid())               # les 60 s sont passees
        f._jeton["bail_fin"] = None                              # le bail aussi est passe
        saisie._derniere_souris["t"] = None
        self.assertTrue(saisie.brouillon_en_cours(a))
        self.assertIsNotNone(f.ouvrir_session(geste=False))
        APP.processEvents()
        self.assertEqual(self.clavier(f), [a])

    def test_aud20_k1_dictee_refusee_quand_claude_a_quitte(self):
        """[AUD-20] K1 : le shell de la vue recevait la phrase dictee, puis Entree."""
        prevenir = etat_instances.prevenir_dictee_non_remise
        etat_instances.prevenir_dictee_non_remise = lambda *args: None   # aucune vraie bulle
        self.addCleanup(setattr, etat_instances, "prevenir_dictee_non_remise", prevenir)
        f, a, b = self.preparer()
        a.pids, b.pids = (42, 42), (43, 99)
        a.envois.clear()
        b.envois.clear()
        for vue in (a, b):
            self.registre("dictee-pane-%s@0001.valider" % f.identifiant_de(vue), "bonjour")
        f.relire_le_registre()
        self.assertEqual((a.envois, b.envois), ([], ["bonjour"]))
        # [CLA-102] NFO8 : le texte refuse n'est plus perdu, il est garde comme K2
        with open(os.path.join(etat_instances.dossier_etat(), "dictees-orphelines.txt"),
                  encoding="utf-8") as garde:
            lignes = garde.read().splitlines()
        self.assertEqual(len(lignes), 1)
        self.assertIn("refusee-%s : bonjour" % f.identifiant_de(a), lignes[0])

    def test_cla103_nd1_dictee_d_un_onglet_ferme_gardee_et_dite(self):
        """[CLA-103] ND1 : la dictee arrivee apres la fermeture etait consommee puis jetee."""
        f, _a, _b = self.preparer()
        bulles = []
        prevenir = etat_instances.prevenir_dictee_non_remise
        etat_instances.prevenir_dictee_non_remise = lambda *args: bulles.append(args)
        self.addCleanup(setattr, etat_instances, "prevenir_dictee_non_remise", prevenir)
        f._identifiants_fermes.add("ferme1")
        self.registre("dictee-pane-ferme1@0001.valider", "bonjour")
        f.relire_le_registre()
        with open(os.path.join(etat_instances.dossier_etat(), "dictees-orphelines.txt"),
                  encoding="utf-8") as garde:
            self.assertIn("refusee-ferme1 : bonjour", garde.read())
        self.assertEqual([texte for _motif, texte in bulles], ["bonjour"])

    def test_fond_rouge_pendant_la_saisie_ne_prend_pas_le_clavier(self):
        """[CLA-41], 10/12/2026 18:12 : « le focus change encore alors que je suis en train
        d'ecrire a une session ». Le fond rouge (OSC 11) d'une session hors registre la
        rendait active sans regarder la saisie ; sans saisie, il la rend toujours active."""
        f = self.fenetre()
        a, b = f.ouvrir_session(), f.ouvrir_session()
        f.basculer_mosaique(True)
        f.show()
        f.activateWindow()
        a.setFocus()
        APP.processEvents()
        rouge = etat_instances.COULEURS["waiting"]
        saisie._derniere_souris["t"] = None
        os.makedirs(etat_instances.dossier_etat(), exist_ok=True)
        self.assertTrue(etat_instances.poser_saisie(1234))
        f._fond_demande(b, rouge)
        APP.processEvents()
        self.assertEqual(self.clavier(f), [a])
        etat_instances.retirer_saisie(1234)
        saisie._derniere_souris["t"] = None   # l'affichage offscreen a pu bouger la souris
        f._fond_demande(b, "#000000")
        f._fond_demande(b, rouge)
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])

    def test_le_clavier_suit_la_session_qui_se_met_a_parler(self):
        f, a, b = self.preparer()
        self.parler_pour_b()
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])
        # Le professeur reprend la main : la meme parole ne lui vole plus le clavier.
        a.setFocus()
        APP.processEvents()
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [a])

    def test_parole_pendant_la_saisie_puis_entree(self):
        f, a, b = self.preparer()
        etat_instances.poser_saisie(1234)
        self.parler_pour_b()
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [a])
        etat_instances.retirer_saisie(1234)      # Entree
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])

    def dicter_a(self, pid, age=0):
        self.registre("micro-ouvert", "")
        self.registre("dictee.inst", "%d\n" % pid)
        self.registre("dictee.pid", "%d\n" % os.getpid())
        if age:
            chemin = os.path.join(etat_instances.dossier_etat(), "micro-ouvert")
            os.utime(chemin, (time.time() - age,) * 2)

    def test_micro_ouvert_retient_la_demande_de_l_arbitre(self):
        """[CLA-63] le professeur, 12/12/2026 18:58 : « il y a eu un changement de focus sur un
        autre worker alors que je suis en train de te parler [...] Le changement de focus devrait
        au moins attendre la fermeture du micro. » Cas de 18:58:29 : dictee a la session qui
        venait de parler (voix.pour = dictee.inst), demande de l'arbitre vers une autre."""
        f, a, b = self.preparer()
        self.registre("voix.pour", "%d\n" % (os.getpid() + 1))   # a parlait, dictee pour a
        self.dicter_a(os.getpid() + 1)
        etat_instances.deposer_demande_de_focus(f.identifiant_de(b))
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [a])
        os.remove(os.path.join(etat_instances.dossier_etat(), "micro-ouvert"))   # micro ferme
        f.relire_le_registre()                   # fin de dictee vue
        f._geste(a, "entree")                    # le texte dicte est valide
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])

    def test_micro_ouvert_retient_la_voix_d_une_autre_session(self):
        """[CLA-41] 10/12/2026 21:50 : la voix de b attend la fin de la dictee a a."""
        f, a, b = self.preparer()
        self.dicter_a(os.getpid() + 1)
        self.parler_pour_b()
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [a])
        os.remove(os.path.join(etat_instances.dossier_etat(), "micro-ouvert"))
        f.relire_le_registre()                   # fin de dictee vue
        f._geste(a, "entree")                    # le texte dicte est valide
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])

    def test_micro_ouvert_laisse_aller_le_clavier_a_la_session_dictee(self):
        f, a, b = self.preparer()
        self.dicter_a(os.getpid())                 # dictee pour b, qui parle
        self.parler_pour_b()
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])

    def test_micro_ouvert_perime_ne_retient_plus(self):
        """Dictee tuee sans son trap : au-dela du plafond, le temoin ne compte plus."""
        f, a, b = self.preparer()
        self.dicter_a(os.getpid() + 1, age=etat_instances.MICRO_OUVERT_PLAFOND + 5)
        etat_instances.deposer_demande_de_focus(f.identifiant_de(b))
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])

    def test_locuteur_qui_se_tait_pendant_la_saisie_puis_reparle(self):
        f, a, b = self.preparer()
        self.parler_pour_b()
        f.relire_le_registre()
        APP.processEvents()
        a.setFocus()
        etat_instances.poser_saisie(1234)
        os.remove(os.path.join(etat_instances.dossier_etat(), "voix.pid"))   # b se tait
        f.relire_le_registre()
        etat_instances.retirer_saisie(1234)
        self.parler_pour_b()                      # b reparle apres Entree
        f.relire_le_registre()
        APP.processEvents()
        self.assertEqual(self.clavier(f), [b])


class TestFiltreDesDepots(Banc):
    """[CLA-46] Un seul dock, depots coches (le professeur, 11/12/2026 00:25, « Un seul +
    cases ») : le filtre cache sessions, conversations passees et choix du « + », sans
    fermer aucune session."""

    def depot(self, nom):
        dossier = os.path.join(self.temporaire, nom)
        os.makedirs(dossier, exist_ok=True)
        return dossier

    def fenetre_a_trois(self):
        f = self.fenetre(commande="claude -r")
        self.pro, self.perso = self.depot("Prof"), self.depot("MAO")
        self.vues = [f.ouvrir_session(self.pro), f.ouvrir_session(self.perso),
                     f.ouvrir_session(self.pro)]
        return f

    def visibles(self, f):
        barre = f._onglets.tabBar()
        return [f._vue_a(i) for i in range(barre.count()) if barre.isTabVisible(i)]

    def test_decocher_cache_les_onglets_sans_fermer_et_se_memorise(self):
        f = self.fenetre_a_trois()
        f.poser_masques({self.perso + "/"})
        self.assertEqual(self.visibles(f), [self.vues[0], self.vues[2]])
        self.assertEqual(f.sessions(), self.vues)               # rien de ferme
        self.assertEqual(self.vues[1].arrets, [])
        self.assertNotEqual(f.vue_courante(), self.vues[1])
        self.assertIs(f.activer_session(f._identifiants[self.vues[1]]), False)
        self.assertIn(self.perso, f.dossiers_proposes(tous=True))
        self.assertNotIn(self.perso, f.dossiers_proposes())    # « + » et historique
        relu = filtre_depots.lire_masques(QSettings(self.chemin_reglages, QSettings.IniFormat))
        self.assertEqual(relu, {self.perso})
        f.poser_masques(set())
        self.assertEqual(self.visibles(f), self.vues)

    def test_mosaique_ne_dispose_que_les_affichees(self):
        f = self.fenetre_a_trois()
        f.basculer_mosaique(True)
        f.poser_masques({self.pro})
        self.assertEqual([c.vue for c in f._mosaique.cellules()], [self.vues[1]])
        f.basculer_mosaique(False)
        self.assertEqual(self.visibles(f), [self.vues[1]])
        self.assertEqual(f.vue_courante(), self.vues[1])

    def test_session_ouverte_dans_un_depot_masque_reste_cachee(self):
        f = self.fenetre_a_trois()
        f.poser_masques({self.perso})
        courante = f.vue_courante()
        vue = f.ouvrir_session(self.perso)                       # reprise, menu de Dolphin
        self.assertIn(vue, f.sessions())
        self.assertNotIn(vue, self.visibles(f))
        self.assertEqual(f.vue_courante(), courante)
        actif = f.focusWidget()                                  # [CLA-102] NFO1
        self.assertFalse(actif is vue or vue.isAncestorOf(actif))   # clavier pas dans la cachee

    def test_defaut_du_plus_masque_prend_le_premier_affiche(self):
        f = self.fenetre_a_trois()
        f.poser_masques({self.temporaire})                       # dossier par defaut
        self.assertEqual(f.dossier_par_defaut(), self.pro)
        f.poser_masques({self.temporaire, self.pro, self.perso})
        self.assertEqual(f.dossier_par_defaut(), self.temporaire)   # rien d'affiche

    def test_les_deux_combos_suivent_le_filtre(self):
        f = self.fenetre_a_trois()
        self.assertEqual(len(f._combos_depots), 2)               # onglets, mosaique
        f._combos_depots[0].sig_masques.emit({self.perso})
        for combo in f._combos_depots:
            self.assertEqual(combo.currentText(), "2/3")
        f._combos_depots[1].sig_enregistrer.emit("perso", [self.perso])
        self.assertEqual(filtre_depots.lire_jeux(f._reglages), {"perso": [self.perso]})

    def test_deplacer_une_cellule_n_oublie_pas_les_sessions_masquees(self):
        """[CLA-87] La mosaique n'annonce que les cellules affichees : les masquees sortaient
        de `_vues`, donc de toute case et de la reprise."""
        f = self.fenetre_a_trois()
        a, masquee, b = self.vues
        f.poser_masques({self.perso})
        f.basculer_mosaique(True)
        f._mosaique.sig_ordre_demande.emit([b, a])
        self.assertEqual(f.sessions(), [b, masquee, a])
        f.poser_masques(set())                                   # la case recochee
        self.assertEqual(f._vues_affichees(), [b, masquee, a])
        f.basculer_mosaique(False)
        self.assertEqual(self.visibles(f), [b, masquee, a])

    def test_le_filtre_est_un_bouton_en_oeil(self):
        """[CLA-88] Une icone de la taille de ses voisines ; un clic ouvre le menu, la molette
        ne change rien."""
        feuille = APP.styleSheet()
        self.addCleanup(APP.setStyleSheet, feuille)
        APP.setStyleSheet("QComboBox { min-height: 28px; }")     # comme celle de Spyder
        f = self.fenetre_a_trois()
        f.resize(900, 600)
        f.show()
        APP.processEvents()
        for rang, combo in enumerate(f._combos_depots):          # onglets, puis mosaique
            f.basculer_mosaique(bool(rang))
            APP.processEvents()
            self.assertTrue(combo.isVisible())
            self.assertEqual((combo.width(), combo.height()), (f.COTE_BOUTON, f.COTE_BOUTON))
            self.assertFalse(combo._icone.isNull())
        f.basculer_mosaique(False)
        APP.processEvents()
        combo = f._combos_depots[0]
        centre = QPointF(combo.rect().center())
        APP.sendEvent(combo, QWheelEvent(
            centre, QPointF(combo.mapToGlobal(combo.rect().center())), QPoint(), QPoint(0, -120),
            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
        self.assertEqual(combo.currentIndex(), 0)
        self.assertEqual(f._masques, set())
        QTest.mouseClick(combo, Qt.LeftButton)
        APP.processEvents()
        self.assertTrue(combo.view().isVisible())
        self.assertGreaterEqual(combo.view().width(), 320)
        combo.hidePopup()

    def test_mosaique_jamais_vide(self):
        """Relecteur W129 : mosaique sans cellule = plus de « + » ni de combo."""
        f = self.fenetre_a_trois()
        f.basculer_mosaique(True)
        f.poser_masques({self.pro, self.perso})                  # tout decoche
        self.assertFalse(f._en_mosaique)
        f.poser_masques(set())
        f.basculer_mosaique(True)
        f.poser_masques({self.pro})
        self.vues[1].terminer()                                  # derniere affichee
        self.assertFalse(f._en_mosaique)
        self.assertEqual(f.sessions()[:2], [self.vues[0], self.vues[2]])

    def test_la_derniere_affichee_fermee_en_rouvre_une(self):
        f = self.fenetre_a_trois()
        f.poser_masques({self.pro})
        self.vues[1].terminer()
        neuve = f.sessions()[-1]
        self.assertNotIn(neuve, self.vues)
        self.assertEqual(self.visibles(f), [neuve])
        self.assertEqual(f.vue_courante(), neuve)

    def test_un_clic_n_efface_pas_le_masque_d_un_depot_absent(self):
        f = self.fenetre_a_trois()
        absent = self.depot("Ferme")
        f.poser_masques({absent, self.perso})
        self.assertNotIn(absent, f.dossiers_proposes(tous=True))
        combo = f._combos_depots[0]
        combo.reconstruire()
        rangee = next(i for i in range(combo.model().rowCount())
                      if combo.model().item(i).data(combo.ROLE_DEPOT) == self.perso)
        combo.activer_ligne(rangee)                               # recoche perso
        self.assertEqual(f._masques, {absent})

    # ------------------------------------------------------------------ [CLA-68]

    def rangee_du_depot(self, combo, dossier):
        modele = combo.model()
        return next(i for i in range(modele.rowCount())
                    if modele.item(i).data(combo.ROLE_DEPOT) == dossier)

    def test_un_clic_sur_un_depot_coche_le_masque(self):
        """[CLA-68] « cocher SmartOS montrait SmartTeacher » : un VRAI clic dans la liste
        ouverte, sur un depot coche, le decoche et le masque - l'enregistrement n'est pas
        inverse (cette verification passait deja avant le correctif)."""
        f = self.fenetre_a_trois()
        f.resize(900, 600)
        f.show()
        combo = f._combos_depots[0]
        combo.showPopup()
        APP.processEvents()
        vue = combo.view()
        rangee = self.rangee_du_depot(combo, self.pro)
        QTest.mouseClick(vue.viewport(), Qt.LeftButton, Qt.NoModifier,
                         vue.visualRect(combo.model().index(rangee, 0)).center())
        APP.processEvents()
        self.assertEqual(f._masques, {self.pro})
        self.assertEqual(self.visibles(f), [self.vues[1]])
        rangee = self.rangee_du_depot(combo, self.pro)
        QTest.mouseClick(vue.viewport(), Qt.LeftButton, Qt.NoModifier,
                         vue.visualRect(combo.model().index(rangee, 0)).center())
        APP.processEvents()
        self.assertEqual(f._masques, set())
        combo.hidePopup()

    def test_la_case_se_lit_dans_le_texte_pas_dans_le_style(self):
        """[CLA-68] Sous la feuille de Spyder, l'indicateur de Qt.CheckStateRole ne dessine
        RIEN pour un depot coche et un carre sombre a peine visible pour un decoche (rendu
        offscreen du 14/12/2026) : le professeur lisait le carre comme une coche, d'ou le
        filtre « inverse ». L'etat se lit donc dans le libelle, et aucune case de style."""
        f = self.fenetre_a_trois()
        f.poser_masques({self.perso})
        combo = f._combos_depots[0]
        for dossier, marque in ((self.pro, filtre_depots.COCHE),
                                (self.perso, filtre_depots.DECOCHE)):
            item = combo.model().item(self.rangee_du_depot(combo, dossier))
            self.assertTrue(item.text().startswith(marque + " "), item.text())
            self.assertIsNone(item.data(Qt.CheckStateRole))
            self.assertFalse(item.flags() & Qt.ItemIsUserCheckable)
        combo.activer_ligne(self.rangee_du_depot(combo, self.perso))      # recoche
        item = combo.model().item(self.rangee_du_depot(combo, self.perso))
        self.assertTrue(item.text().startswith(filtre_depots.COCHE + " "), item.text())

    def hauteur_de_l_en_tete(self, f):
        f.resize(f.width() + 1, f.height())      # force la mise en page du QTabWidget
        APP.processEvents()
        coin = f._onglets.cornerWidget(Qt.TopRightCorner)
        return coin.isVisible() and coin.height()

    def test_l_en_tete_ne_depend_pas_du_nombre_de_sessions_affichees(self):
        """[CLA-68] « tout l'en-tete de la fenetre a disparu » apres un filtre : sans onglet
        visible, QTabBar a un sizeHint de hauteur 0 et QTabWidget borne le coin a cette
        hauteur - coin a 0 px, plus aucun bouton (mesure avant correctif : barre et coin
        a 0 de haut). En onglets comme apres une mosaique videe par le filtre."""
        f = self.fenetre_a_trois()
        f.resize(900, 600)
        f.show()
        APP.processEvents()
        pleine = self.hauteur_de_l_en_tete(f)
        self.assertGreaterEqual(pleine, f.COTE_BOUTON)
        f.poser_masques({self.pro})                                  # une seule
        self.assertEqual(self.hauteur_de_l_en_tete(f), pleine)
        f.poser_masques({self.pro, self.perso})                      # aucune
        self.assertEqual(self.hauteur_de_l_en_tete(f), pleine)
        f.poser_masques(set())
        f.basculer_mosaique(True)
        f.poser_masques({self.pro})                                  # une cellule
        APP.processEvents()
        for bouton in f._mosaique._boutons_de_titre:
            if bouton is not f._mosaique._bouton_reduire:
                self.assertTrue(bouton.isVisible())
        f.poser_masques({self.pro, self.perso})                      # aucune : onglets
        self.assertFalse(f._en_mosaique)
        self.assertEqual(self.hauteur_de_l_en_tete(f), pleine)

    def test_en_tete_present_au_lancement_si_tout_est_masque(self):
        """[CLA-68] Le filtre est relu au lancement : un dock rouvert avec tous les depots
        masques n'a jamais eu d'onglet visible, et doit pourtant avoir son en-tete."""
        self.depot("Prof")
        f = self.fenetre(commande="claude -r",
                         depots_masques=json.dumps([self.temporaire]))
        f.resize(900, 600)
        f.show()
        APP.processEvents()
        self.assertGreaterEqual(self.hauteur_de_l_en_tete(f), f.COTE_BOUTON)


def attendre_que(condition, limite_ms):
    """Rend la main a Qt jusqu'a ce que la condition soit vraie (PySide6 n'expose pas QTest.qWaitFor)."""
    fin = time.monotonic() + limite_ms / 1000
    while not condition() and time.monotonic() < fin:
        QTest.qWait(10)


def _geler_le_thread_qt():
    """Un gel de 0,8 s DANS le thread Qt : ce que la garde doit voir, et nommer."""
    time.sleep(0.8)


class TestFermeture(Banc):
    """[SPE-16] Fermer avec des sessions ouvertes se confirme, sauf extinction de KDE."""

    def ouverte(self, extinction=False, sessions=2):
        f = self.fenetre()
        f._extinction_en_cours = lambda: extinction
        vues = [f.ouvrir_session() for _ in range(sessions)]
        f._minuteur.start()
        f.show()
        APP.processEvents()
        f.close()
        APP.processEvents()
        return f, vues

    def bouton(self, f, texte):
        return next(b for b in f._boite_de_fermeture.buttons() if b.text() == texte)

    def test_annuler_garde_les_sessions_et_le_battement(self):
        f, vues = self.ouverte()
        self.assertTrue(f.isVisible())
        self.assertFalse(f._boite_de_fermeture.isModal())
        self.assertIn("2 sessions", f._boite_de_fermeture.text())
        self.bouton(f, "Annuler").click()
        APP.processEvents()
        self.assertTrue(f.isVisible())
        self.assertEqual([vue.arrets for vue in vues], [[], []])
        self.assertTrue(f._minuteur.isActive())
        f.close()                              # une seconde demande repose la question
        self.assertIsNotNone(f._boite_de_fermeture)

    def test_confirmer_ferme_et_arrete_les_sessions(self):
        f, vues = self.ouverte()
        self.bouton(f, "Fermer").click()
        APP.processEvents()
        self.assertFalse(f.isVisible())
        self.assertEqual([vue.arrets for vue in vues], [[True], [True]])

    def test_deux_demandes_une_seule_boite(self):
        f, _vues = self.ouverte()
        boite = f._boite_de_fermeture
        f.close()
        self.assertIs(f._boite_de_fermeture, boite)

    def test_extinction_meme_boite_affichee_ferme_sans_demander(self):
        f, vues = self.ouverte()
        f._extinction_en_cours = lambda: True
        # Par la fenetre native, comme KWin : c'est la que Qt refuserait si la boite etait modale.
        f.windowHandle().close()
        APP.processEvents()
        self.assertFalse(f.isVisible())
        self.assertEqual([vue.arrets for vue in vues], [[True], [True]])

    def test_sans_session_ferme_aussitot(self):
        f, _vues = self.ouverte(sessions=0)
        self.assertFalse(f.isVisible())
        self.assertIsNone(f._boite_de_fermeture)

    def test_sans_reponse_de_kde_vaut_extinction(self):
        with mock.patch.object(fenetre_module, "QDBusConnection") as connexion:
            connexion.sessionBus().call.return_value = QDBusMessage()     # ni reponse ni argument
            self.assertTrue(FenetreClaude._extinction_en_cours())
            reponse = QDBusMessage.createMethodCall("a.b", "/", "a.b", "c").createReply(False)
            connexion.sessionBus().call.return_value = reponse
            self.assertFalse(FenetreClaude._extinction_en_cours())


class TestGardeGel(Banc):
    """[CLA-69] etape A : l'horloge de garde journalise les gels du thread Qt, dans le
    registre et dans la copie quotidienne (ici, tout sous le dossier temporaire)."""

    def setUp(self):
        super().setUp()
        self._sans_garde = os.environ.pop("CLAUDE_DOCK_SANS_GARDE", None)
        self.registre = os.path.join(self.temporaire, "claude-windows")
        os.makedirs(self.registre, exist_ok=True)

    def tearDown(self):
        if self._sans_garde is None:
            os.environ.pop("CLAUDE_DOCK_SANS_GARDE", None)
        else:
            os.environ["CLAUDE_DOCK_SANS_GARDE"] = self._sans_garde
        super().tearDown()

    def lignes(self):
        """{chemin: [lignes JSON]} des deux journaux ; [] pour un journal absent."""
        quotidien = os.path.join(self.temporaire, "dock_gels",
                                 time.strftime("%Y-%m-%d") + ".log")
        resultat = {}
        for chemin in (os.path.join(self.registre, "dock-gels.log"), quotidien):
            try:
                with open(chemin, encoding="utf-8") as fichier:
                    resultat[chemin] = [json.loads(l) for l in fichier if l.strip()]
            except OSError:
                resultat[chemin] = []
        return resultat

    def attendre_la_fin(self):
        """Attend la ligne « fin » des deux journaux (5 s au plus). Un delai fixe ne suffit pas :
        QTest.qWait garde le GIL, le thread de garde passe parfois 0,5 s plus tard."""
        for _ in range(50):
            QTest.qWait(100)
            time.sleep(0.01)               # rend le GIL
            if all(l and l[-1]["type"] == "fin" for l in self.lignes().values()):
                return

    def test_un_gel_de_0_8_s_donne_un_debut_et_une_fin(self):
        f = self.fenetre()
        QTest.qWait(300)                       # premier battement : la garde s'arme
        QTimer.singleShot(0, _geler_le_thread_qt)
        self.attendre_la_fin()
        for chemin, lignes in self.lignes().items():
            # Machine chargee : l'ecart vu peut depasser 1 s, d'ou une « suite » legitime.
            lignes = [l for l in lignes if l["type"] != "suite"]
            self.assertEqual([l["type"] for l in lignes], ["debut", "fin"], chemin)
            debut, fin = lignes
            self.assertGreaterEqual(fin["duree_s"], 0.7)
            self.assertFalse(fin["veille_probable"])
            pile = "\n".join(debut["pile"])
            self.assertTrue("_geler_le_thread_qt" in pile or "sleep" in pile, pile)
            self.assertEqual(debut["attributs"]["sessions"], 0)
        self.assertIsNotNone(f._garde_gel)

    def test_un_gel_long_dit_ou_le_thread_attend(self):
        """[SPE-15] etape C : le thread dort, ni processeur obtenu ni processeur attendu."""
        self.fenetre()
        QTest.qWait(300)
        QTimer.singleShot(0, lambda: time.sleep(2.5))
        self.attendre_la_fin()
        for chemin, lignes in self.lignes().items():
            self.assertEqual([l["type"] for l in lignes], ["debut", "suite", "fin"], chemin)
            for ligne in lignes[:2]:
                self.assertEqual(ligne["attente"]["etat"], "S")
                self.assertIn("nanosleep", ligne["attente"]["noyau"])
                self.assertIn("libc", ligne["attente"]["pile"][0])
            self.assertLess(lignes[2]["compteurs"]["processeur_s"], 1.0)
            self.assertIn("defauts_majeurs", lignes[2]["compteurs"])

    def test_sans_gel_aucune_ligne(self):
        self.fenetre()
        QTest.qWait(1500)
        for chemin, lignes in self.lignes().items():
            self.assertEqual(lignes, [], chemin)

    def test_sans_garde_pas_de_thread(self):
        os.environ["CLAUDE_DOCK_SANS_GARDE"] = "1"
        avant = sum(t.name == "garde-gel" and t.is_alive() for t in threading.enumerate())
        f = self.fenetre()
        apres = sum(t.name == "garde-gel" and t.is_alive() for t in threading.enumerate())
        self.assertIsNone(f._garde_gel)
        self.assertEqual(apres, avant)

    def test_le_compteur_compte_les_sorties_par_terminal(self):
        f = self.fenetre()
        f.demarrer()
        vue = f.sessions()[0]
        for _ in range(3):
            vue.sig_sortie.emit()
        f._garde_gel._battre()
        attributs = f._garde_gel._attributs
        self.assertEqual(attributs["sorties_2s"], {f.identifiant_de(vue): 3})
        self.assertEqual(attributs["sessions"], 1)


if __name__ == "__main__":
    unittest.main()
