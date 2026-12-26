# -*- coding: utf-8 -*-
"""Tests du temoin de saisie ([CLA-28]) : taper dans une session, c'est prendre le micro.

Le professeur, 08/12/2026 : « le fait d'ecrire doit etre considere comme une prise micro,
les autres sessions attendent qu'on ait valide le message avant de nous parler ». Le
filtre pose saisie.inst a la frappe, et le retire a Entree, Echap, Ctrl+C ou au changement
d'onglet ; jamais quand la fenetre passe simplement derriere une autre application.

Lancement :
    QT_QPA_PLATFORM=offscreen python3 tests/test_saisie.py
"""

import os
import pty
import shutil
import signal
import sys
import tempfile
import termios
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy.QtCore import QEvent, Qt  # noqa: E402
from qtpy.QtGui import QFocusEvent, QKeyEvent  # noqa: E402
from qtpy.QtTest import QTest  # noqa: E402
from qtpy.QtWidgets import QApplication, QVBoxLayout, QWidget  # noqa: E402

APP = QApplication.instance() or QApplication([])

from spyder_claude import etat_instances, saisie  # noqa: E402
from spyder_claude.saisie import TemoinDeSaisie  # noqa: E402


class FausseVue(QWidget):
    """L'interface de VueKonsole dont le temoin se sert : ses widgets de terminal."""

    def __init__(self):
        super().__init__()
        QVBoxLayout(self)
        self.terminal = QWidget(self)
        self.layout().addWidget(self.terminal)

    def widgets_du_terminal(self):
        return [self.terminal]


class TestTemoinDeSaisie(unittest.TestCase):

    def setUp(self):
        self.temporaire = tempfile.mkdtemp()
        self.registre = os.path.join(self.temporaire, "claude-windows")
        os.makedirs(self.registre)
        self.pid = 4321
        self.vue = FausseVue()
        self.temoin = TemoinDeSaisie(self.vue, lambda: self.pid, dossier=self.registre)

    def tearDown(self):
        self.vue.deleteLater()
        APP.processEvents()
        shutil.rmtree(self.temporaire, ignore_errors=True)

    def touche(self, touche, texte="", mods=Qt.NoModifier):
        APP.sendEvent(self.vue.terminal, QKeyEvent(QEvent.KeyPress, touche, mods, texte))

    def perte_du_clavier(self, raison):
        APP.sendEvent(self.vue.terminal, QFocusEvent(QEvent.FocusOut, raison))

    def micro(self):
        return etat_instances.saisie_en_cours(self.registre)

    def test_une_lettre_prend_le_micro_entree_le_rend(self):
        self.assertIsNone(self.micro())
        self.touche(Qt.Key_A, "a")
        self.assertEqual(self.micro(), 4321)
        self.touche(Qt.Key_Return)
        self.assertIsNone(self.micro())

    def test_souris_pose_souris_inst_sans_prendre_le_micro(self):
        """[CLA-63] La souris qui bouge pose souris.inst (la voix d'une autre session attend),
        une fois par seconde au plus, et ne pose jamais saisie.inst (elle ne coupe aucune voix)."""
        from qtpy.QtCore import QPointF
        from qtpy.QtGui import QMouseEvent
        chemin = os.path.join(self.registre, etat_instances.FICHIER_SOURIS)
        self.vue.terminal.setMouseTracking(True)   # sans lui, Qt jette MouseMove avant les filtres
        bouge = lambda: APP.sendEvent(self.vue.terminal, QMouseEvent(  # noqa: E731
            QEvent.MouseMove, QPointF(1, 1), QPointF(1, 1), Qt.NoButton, Qt.NoButton, Qt.NoModifier))
        avant = saisie._derniere_souris["t"]
        with mock.patch.object(saisie.QApplication, "focusWidget", return_value=None):
            bouge()   # le clavier est ailleurs : survoler ne retient ni voix ni clavier
        self.assertFalse(os.path.exists(chemin))
        self.assertEqual(saisie._derniere_souris["t"], avant)
        focus = mock.patch.object(saisie.QApplication, "focusWidget", return_value=self.vue.terminal)
        focus.start()
        self.addCleanup(focus.stop)
        bouge()
        with open(chemin) as fichier:
            self.assertEqual(fichier.read().strip(), "4321")
        self.assertIsNone(self.micro())
        with open(os.path.join(self.registre, saisie.FICHIER_SOURIS_DUREE)) as fichier:
            self.assertEqual(float(fichier.read()), saisie.SOURIS_MAX)
        self.pid = 9999
        bouge()   # moins d'une seconde apres : pas de nouvelle ecriture
        with open(chemin) as fichier:
            self.assertEqual(fichier.read().strip(), "4321")

    def test_maj_entree_est_un_saut_de_ligne(self):
        self.touche(Qt.Key_A, "a")
        self.touche(Qt.Key_Return, "\r", Qt.ShiftModifier)
        self.assertEqual(self.micro(), 4321)

    def test_alt_entree_est_un_saut_de_ligne(self):
        """[CLA-120] Relecture 6 W260 : Alt+Entree (saut de ligne de Claude Code) ne clot pas la saisie."""
        self.touche(Qt.Key_A, "a")
        self.touche(Qt.Key_Return, "\r", Qt.AltModifier)
        self.assertEqual(self.micro(), 4321)

    def test_echap_et_ctrl_c_abandonnent(self):
        for touche, texte, mods in ((Qt.Key_Escape, "\x1b", Qt.NoModifier),
                                    (Qt.Key_C, "\x03", Qt.ControlModifier)):
            self.touche(Qt.Key_A, "a")
            self.assertEqual(self.micro(), 4321)
            self.touche(touche, texte, mods)
            self.assertIsNone(self.micro())

    def test_aud20_fo14_collage_et_touches_de_correction(self):
        """[AUD-20] FO14 : le collage ouvre la saisie ; fleches et retour arriere la prolongent."""
        self.touche(Qt.Key_V, "", Qt.ControlModifier | Qt.ShiftModifier)
        self.assertEqual(self.micro(), 4321)
        chemin = os.path.join(self.registre, "saisie.inst")
        for touche in (Qt.Key_Left, Qt.Key_Backspace):
            os.utime(chemin, (1, 1))
            self.assertIsNone(self.micro())              # perimee
            self.touche(touche)
            self.assertEqual(self.micro(), 4321)

    def test_les_raccourcis_ne_prennent_pas_le_micro(self):
        self.touche(Qt.Key_O, "\x0f", Qt.ControlModifier)       # Ctrl+O
        self.touche(Qt.Key_Up)                                   # historique
        self.touche(Qt.Key_PageUp)
        self.assertIsNone(self.micro())

    def test_cla63_un_message_non_envoye_garde_le_micro_pendant_une_pause(self):
        """[CLA-63] Une voix prenait le clavier 45 s apres la derniere touche, message pas parti."""
        chemin = os.path.join(self.registre, "saisie.inst")
        self.touche(Qt.Key_A, "a")
        self.assertTrue(self.temoin._entretien.isActive())
        self.assertLess(self.temoin._entretien.interval(), etat_instances.SAISIE_MAX * 1000)
        os.utime(chemin, (1, 1))                                 # les 45 s sont passees
        self.assertIsNone(self.micro())
        self.temoin._entretien.timeout.emit()
        self.assertEqual(self.micro(), 4321)
        self.temoin._touche -= saisie.BROUILLON_MAX              # abandonne depuis longtemps
        self.temoin._entretien.timeout.emit()                    # retire, pas seulement perime
        self.assertIsNone(self.micro())
        self.assertTrue(saisie.brouillon_en_cours(self.vue))     # les rouges attendent toujours
        self.assertFalse(self.temoin._entretien.isActive())
        self.touche(Qt.Key_B, "b")                               # il reprend
        self.assertEqual(self.micro(), 4321)
        self.touche(Qt.Key_Return)
        self.assertFalse(self.temoin._entretien.isActive())
        self.assertIsNone(self.micro())

    def test_cla63_message_parti_sans_touche_entree(self):
        """[CLA-63] Choix valide par son chiffre, dictee validee par le dock : aucun Entree."""
        self.touche(Qt.Key_1, "1")
        saisie.etat_change(self.vue, "busy", "idle")             # la session vit sa vie
        saisie.etat_change(self.vue, "waiting", None)            # registre illisible un instant
        self.assertTrue(saisie.brouillon_en_cours(self.vue))
        saisie.etat_change(self.vue, "waiting", "busy")
        self.assertFalse(saisie.brouillon_en_cours(self.vue))
        self.assertIsNone(self.micro())
        self.touche(Qt.Key_A, "a")
        saisie.message_parti(self.vue)
        self.assertFalse(saisie.brouillon_en_cours(self.vue))
        self.assertIsNone(self.micro())

    def test_changement_d_onglet_rend_le_micro(self):
        self.touche(Qt.Key_A, "a")
        self.perte_du_clavier(Qt.OtherFocusReason)
        APP.processEvents()
        self.assertIsNone(self.micro())

    def test_focus_reste_dans_la_vue_garde_le_micro(self):
        self.vue.show()
        self.vue.terminal.setFocusPolicy(Qt.StrongFocus)
        self.vue.terminal.setFocus()
        APP.processEvents()
        self.touche(Qt.Key_A, "a")
        self.perte_du_clavier(Qt.MouseFocusReason)   # le clavier n'a pas quitte la vue
        APP.processEvents()
        self.assertEqual(self.micro(), 4321)

    def test_onglet_ferme_en_pleine_frappe(self):
        self.touche(Qt.Key_A, "a")
        self.vue.deleteLater()
        APP.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertIsNone(self.micro())
        self.vue = QWidget()      # pour tearDown

    def test_claude_relance_dans_l_onglet(self):
        self.touche(Qt.Key_A, "a")
        self.pid = 5555
        self.temoin._etat["relu"] = 0.0      # plus d'une seconde depuis la relecture
        self.touche(Qt.Key_B, "b")
        self.assertEqual(self.micro(), 5555)

    def test_autre_application_garde_le_micro(self):
        self.touche(Qt.Key_A, "a")
        self.perte_du_clavier(Qt.ActiveWindowFocusReason)
        self.assertEqual(self.micro(), 4321)

    def test_shell_nu_sans_instance_pas_de_temoin(self):
        self.pid = None
        self.touche(Qt.Key_A, "a")
        self.assertIsNone(self.micro())

    def test_le_temoin_d_une_autre_session_n_est_pas_retire(self):
        etat_instances.poser_saisie(9999, self.registre)
        self.touche(Qt.Key_Return)
        self.assertEqual(self.micro(), 9999)


class TestGestesDuJeton(unittest.TestCase):
    """[CLA-120] Le temoin remet au jeton du dock chaque geste : clic et molette prennent, souris
    (clavier ici seulement) et touche gardent, Entree d'une session rend ; Entree d'une console garde."""

    def setUp(self):
        self.temporaire = tempfile.mkdtemp()
        self.registre = os.path.join(self.temporaire, "claude-windows")
        os.makedirs(self.registre)
        self.pid = 4321
        self.gestes = []
        self.vue = FausseVue()
        self.temoin = TemoinDeSaisie(self.vue, lambda: self.pid, dossier=self.registre,
                                     geste=self.gestes.append)

    def tearDown(self):
        self.vue.deleteLater()
        APP.processEvents()
        shutil.rmtree(self.temporaire, ignore_errors=True)

    def test_chaque_geste(self):
        from qtpy.QtCore import QPoint, QPointF
        from qtpy.QtGui import QMouseEvent, QWheelEvent
        t = self.vue.terminal
        t.setMouseTracking(True)
        souris = lambda genre, bouton: APP.sendEvent(t, QMouseEvent(  # noqa: E731
            genre, QPointF(1, 1), QPointF(1, 1), bouton, bouton, Qt.NoModifier))
        with mock.patch.object(saisie.QApplication, "focusWidget", return_value=None):
            souris(QEvent.MouseMove, Qt.NoButton)          # clavier ailleurs : rien
        self.assertEqual(self.gestes, [])
        souris(QEvent.MouseButtonPress, Qt.LeftButton)
        APP.sendEvent(t, QWheelEvent(QPointF(1, 1), QPointF(1, 1), QPoint(0, 0), QPoint(0, 120),
                                     Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
        with mock.patch.object(saisie.QApplication, "focusWidget", return_value=t):
            souris(QEvent.MouseMove, Qt.NoButton)
        APP.sendEvent(t, QKeyEvent(QEvent.KeyPress, Qt.Key_A, Qt.NoModifier, "a"))
        APP.sendEvent(t, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.ShiftModifier, ""))
        APP.sendEvent(t, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.AltModifier, ""))   # saut de ligne (W260, m3)
        APP.sendEvent(t, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier, ""))
        self.assertEqual(self.gestes, ["clic", "molette", "souris", "touche", "touche", "touche", "entree"])

    def test_entree_d_une_console_garde(self):
        self.pid = None                                   # pas de session : une Konsole
        APP.sendEvent(self.vue.terminal, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier, ""))
        self.assertEqual(self.gestes, ["touche"])


class TestVueSansSession(unittest.TestCase):
    """[CLA-102] RF-N1 : console du « + » ou onglet dont claude est sorti (aucune instance).
    Sans temoin, la session qui parlait prenait le clavier pendant un mot de passe sudo."""

    def setUp(self):
        self.temporaire = tempfile.mkdtemp()
        self.registre = os.path.join(self.temporaire, "claude-windows")
        os.makedirs(self.registre)
        self.vue = FausseVue()
        self.shell = 0
        self.vue.pid_shell = lambda: self.shell
        self.temoin = TemoinDeSaisie(self.vue, lambda: None, dossier=self.registre)
        focus = mock.patch.object(saisie.QApplication, "focusWidget",
                                  return_value=self.vue.terminal)
        focus.start()
        self.addCleanup(focus.stop)
        actif = mock.patch.object(type(self.vue), "isActiveWindow", return_value=True)
        actif.start()
        self.addCleanup(actif.stop)
        # [CLA-107] le focus de la FENETRE (la vue est sa propre fenetre ici), seul lu par la veille
        fenetre = mock.patch.object(type(self.vue), "focusWidget", return_value=self.vue.terminal)
        fenetre.start()
        self.addCleanup(fenetre.stop)

    def tearDown(self):
        try:
            self.vue.deleteLater()
        except RuntimeError:                       # deja detruite par le test (onglet ferme)
            pass
        APP.processEvents()
        shutil.rmtree(self.temporaire, ignore_errors=True)

    def touche(self, touche, texte=""):
        APP.sendEvent(self.vue.terminal, QKeyEvent(QEvent.KeyPress, touche, Qt.NoModifier, texte))

    def micro(self):
        return etat_instances.saisie_en_cours(self.registre)

    def programme(self, code):
        """Lance `code` (python) sur un pty neuf ; sert de « shell » de la vue."""
        pid, maitre = pty.fork()
        if pid == 0:
            os.execv(sys.executable, [sys.executable, "-c", code])
        self.addCleanup(lambda: (os.kill(pid, 9), os.waitpid(pid, 0), os.close(maitre)))
        self.shell = pid
        return pid, maitre

    def attendre_l_echo_coupe(self, maitre):
        """Le programme a pris son reglage de pty (lu sur le maitre, sans le code teste)."""
        self.attendre(lambda: not termios.tcgetattr(maitre)[3] & termios.ECHO)

    def attendre(self, condition):
        fin = time.monotonic() + 5
        while not condition() and time.monotonic() < fin:
            QTest.qWait(50)                        # les minuteurs Qt (veille) tournent
        self.assertTrue(condition())

    def test_frappe_dans_la_console_pose_le_pid_du_shell(self):
        self.shell = 777
        self.touche(Qt.Key_L, "l")
        self.assertEqual(self.micro(), 777)

    def test_entree_ne_clot_pas_la_saisie(self):
        """sudo : le mot de passe se tape APRES Entree."""
        self.shell = 777
        self.touche(Qt.Key_S, "s")
        self.touche(Qt.Key_Return)
        self.assertEqual(self.micro(), 777)
        self.touche(Qt.Key_Escape)
        self.assertIsNone(self.micro())

    def test_entree_seule_ouvre_la_saisie(self):
        """Commande rappelee de l'historique (fleche haut, aucun caractere) puis Entree."""
        self.shell = 777
        self.touche(Qt.Key_Return)
        self.assertEqual(self.micro(), 777)

    def test_cla102_entree_au_prompt_rend_la_console(self):
        """Le professeur, 21/12/2026 : commande finie, prompt, Entree : la console doit etre rendue
        (avant : 60 s de temoin et de brouillon, les rouges attendaient)."""
        self.shell = 777
        self.touche(Qt.Key_Return)
        self.assertFalse(saisie.brouillon_en_cours(self.vue))
        with mock.patch.object(saisie, "GRACE_ENTREE", 0.05):
            self.touche(Qt.Key_Return)
        self.attendre(lambda: self.micro() is None)

    def test_tout_se_clot_apres_brouillon_max(self):
        self.shell = 777
        self.touche(Qt.Key_S, "s")
        self.touche(Qt.Key_Return)
        self.temoin._touche -= saisie.BROUILLON_MAX
        self.temoin._entretien.timeout.emit()
        self.assertIsNone(self.micro())
        self.assertFalse(saisie.brouillon_en_cours(self.vue))   # les rouges n'attendent pas

    def test_invite_tenue_au_dela_de_brouillon_max(self):
        self.shell = 777
        self.touche(Qt.Key_Return)
        self.temoin._etat["invite"] = True       # la veille tient une invite sans echo
        self.temoin._touche -= saisie.BROUILLON_MAX
        self.temoin._entretien.timeout.emit()
        self.assertEqual(self.micro(), 777)
        self.assertFalse(saisie.brouillon_en_cours(self.vue))

    def test_survol_d_une_console_ne_pose_pas_la_souris(self):
        self.shell = 777
        self.temoin._poser_souris()
        self.assertFalse(os.path.exists(os.path.join(self.registre, etat_instances.FICHIER_SOURIS)))

    def test_sudo_apres_trois_minutes_sans_touche(self):
        """Un script lance il y a trois minutes appelle sudo : aucune touche, l'invite tient."""
        pid, maitre = self.programme("import getpass; getpass.getpass()")
        APP.sendEvent(self.vue.terminal, QFocusEvent(QEvent.FocusIn, Qt.OtherFocusReason))
        self.attendre_l_echo_coupe(maitre)
        QTest.qWait(1500)
        self.assertEqual(self.micro(), pid)

    def dock_inactif(self):
        """Le professeur est dans une autre application : Qt ne rend plus de focusWidget pour
        l'application ; la fenetre du dock garde le sien."""
        for cible, nom, valeur in ((saisie.QApplication, "focusWidget", None),
                                   (saisie.QApplication, "activeWindow", None),
                                   (type(self.vue), "isActiveWindow", False)):
            rustine = mock.patch.object(cible, nom, return_value=valeur)
            rustine.start()
            self.addCleanup(rustine.stop)

    def invite_tenue_dock_inactif(self, code="import getpass; getpass.getpass()"):
        pid, maitre = self.programme(code)
        APP.sendEvent(self.vue.terminal, QFocusEvent(QEvent.FocusIn, Qt.OtherFocusReason))
        self.attendre_l_echo_coupe(maitre)
        self.dock_inactif()
        QTest.qWait(1500)
        self.assertEqual(self.micro(), pid)       # le mot de passe se tapera ici au retour
        return pid, maitre

    def test_cla107_invite_tenue_dock_inactif(self):
        """Le professeur va chercher le mot de passe ailleurs : ni voix ni rouge ne deplacent le
        focus du dock (saisie.inst tenu) ; aucune touche ici (test_invite_tenue_au_dela_de_brouillon_max couvre BROUILLON_MAX)."""
        self.invite_tenue_dock_inactif()
        self.assertTrue(self.temoin._veille.isActive())

    def test_cla107_ctrl_c_retire_le_temoin(self):
        pid, _maitre = self.invite_tenue_dock_inactif()
        os.kill(pid, signal.SIGINT)                # getpass rend l'echo, le programme sort
        self.attendre(lambda: self.micro() is None)

    def test_cla107_delai_de_sudo_retire_le_temoin(self):
        """sudo abandonne a passwd_timeout : l'echo revient sans Entree, le shell reste."""
        self.invite_tenue_dock_inactif(
            "import termios, time\n"
            "a = termios.tcgetattr(0); b = list(a); b[3] &= ~termios.ECHO\n"
            "termios.tcsetattr(0, termios.TCSANOW, b); time.sleep(5)\n"
            "termios.tcsetattr(0, termios.TCSANOW, a); time.sleep(30)")
        self.attendre(lambda: self.micro() is None)

    def test_cla107_shell_tue_retire_le_temoin(self):
        pid, _maitre = self.invite_tenue_dock_inactif()
        os.kill(pid, signal.SIGKILL)               # pty ferme, /proc/<pid>/fd vide
        self.attendre(lambda: self.micro() is None)

    def test_cla107_onglet_ferme_retire_le_temoin(self):
        self.invite_tenue_dock_inactif()
        self.vue.deleteLater()
        APP.processEvents()
        APP.sendPostedEvents(None, QEvent.DeferredDelete)
        self.attendre(lambda: self.micro() is None)

    def test_cla107_autre_fenetre_de_l_application_retire_le_temoin(self):
        """Une AUTRE fenetre de la meme application est active (Spyder : editeur, dialogue,
        dock detache) : les touches y vont, la console ne retient plus rien (relecture W232)."""
        pid, maitre = self.invite_tenue_dock_inactif()
        rustine = mock.patch.object(saisie.QApplication, "activeWindow",
                                    return_value=QWidget())
        rustine.start()
        self.addCleanup(rustine.stop)
        self.attendre(lambda: self.micro() is None)
        self.assertIsNone(self.micro())

    def test_cla107_focus_du_dock_ailleurs_retire_le_temoin(self):
        """Le focus de la fenetre a quitte la console (geste du professeur) : la veille cesse."""
        self.invite_tenue_dock_inactif()
        with mock.patch.object(type(self.vue), "focusWidget", return_value=None):
            self.attendre(lambda: self.micro() is None)
        self.assertFalse(self.temoin._veille.isActive())

    def test_mode_brut_n_est_pas_une_invite(self):
        """ssh, vim, less : echo coupe aussi, mais sans mode ligne."""
        pid, maitre = self.programme("import time, tty; tty.setraw(0); time.sleep(30)")
        self.attendre_l_echo_coupe(maitre)
        self.assertFalse(saisie.invite_sans_echo(pid))
        APP.sendEvent(self.vue.terminal, QFocusEvent(QEvent.FocusIn, Qt.OtherFocusReason))
        QTest.qWait(1500)
        self.assertIsNone(self.micro())

    def test_shell_mort_n_est_pas_une_invite(self):
        self.assertFalse(saisie.invite_sans_echo(0))
        self.assertFalse(saisie.invite_sans_echo(2 ** 22 + 1))


if __name__ == "__main__":
    unittest.main()
