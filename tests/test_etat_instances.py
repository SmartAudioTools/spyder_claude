# -*- coding: utf-8 -*-
"""Tests du protocole d'etat partage avec claude-window.sh.

CE QU'ILS PROUVENT, et qu'aucune lecture de code ne prouve : que le format ecrit par le
hook est bien celui que le panneau relit. C'est le seul endroit ou deux programmes ecrits
dans deux langages se donnent rendez-vous, donc le seul endroit ou une faute de frappe
dans un nom de cle passerait inapercue jusqu'a l'usage — un panneau qui n'affiche jamais
la moindre couleur, sans un message d'erreur.

Le registre est deplace par XDG_RUNTIME_DIR : aucun test n'ecrit dans le vrai dossier,
ou tournent les instances de l'utilisateur.

Lancement :
    python3 tests/test_etat_instances.py
"""

import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spyder_claude import etat_instances  # noqa: E402


class BaseRegistre(unittest.TestCase):
    """Un registre jetable par test, dans un dossier temporaire."""

    def setUp(self):
        self.dossier_racine = tempfile.mkdtemp(prefix="claude-etat-")
        self._ancien = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = self.dossier_racine
        self.registre = etat_instances.dossier_etat()
        # [CLA-103] ND1 : jamais de vraie bulle pendant les tests
        self.bulles = []
        prevenir = etat_instances.prevenir_dictee_non_remise
        etat_instances.prevenir_dictee_non_remise = lambda *a: self.bulles.append(a)
        self.addCleanup(setattr, etat_instances, "prevenir_dictee_non_remise", prevenir)
        os.makedirs(self.registre, exist_ok=True)

    def tearDown(self):
        if self._ancien is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self._ancien
        shutil.rmtree(self.dossier_racine, ignore_errors=True)

    def ecrire_instance(self, pid, etat, session, service="spyder", depuis=1):
        """Ecrit un fichier inst-<pid> EXACTEMENT comme le fait claude-window.sh."""
        with open(os.path.join(self.registre, "inst-%s" % pid), "w",
                  encoding="utf-8") as fichier:
            fichier.write("CW_STATE=%s\n" % etat)
            fichier.write("CW_SINCE=%s\n" % depuis)
            fichier.write("CW_KONSOLE=4242\n")
            fichier.write("CW_SVC=%s\n" % service)
            fichier.write("CW_SESSION=%s\n" % session)


#: Un PID qui n'existe pas (au-dela de pid_max) : un lecteur de voix mort.
PID_MORT = 2 ** 22 + 7


class TestSaisieEtParole(BaseRegistre):
    """[CLA-28] : le temoin saisie.inst (contrat w102/contrat_saisie.md) et la voix."""

    def chemin(self):
        return os.path.join(self.registre, etat_instances.FICHIER_SAISIE)

    def test_posee_puis_retiree(self):
        self.assertIsNone(etat_instances.saisie_en_cours())
        self.assertTrue(etat_instances.poser_saisie(4321))
        with open(self.chemin()) as fichier:
            self.assertEqual(fichier.read(), "4321\n")
        self.assertEqual(etat_instances.saisie_en_cours(), 4321)
        self.assertTrue(etat_instances.retirer_saisie(4321))
        self.assertIsNone(etat_instances.saisie_en_cours())

    def test_rafraichie_au_plus_une_fois_par_seconde(self):
        t = os.stat(self.registre).st_mtime + 100
        self.assertTrue(etat_instances.poser_saisie(1, maintenant=t))
        os.utime(self.chemin(), (t, t))
        self.assertFalse(etat_instances.poser_saisie(1, maintenant=t + 0.5))
        self.assertTrue(etat_instances.poser_saisie(1, maintenant=t + 1.5))
        # Une autre instance reprend le micro tout de suite, sans attendre la seconde.
        os.utime(self.chemin(), (t, t))
        self.assertTrue(etat_instances.poser_saisie(2, maintenant=t + 0.1))

    def test_perimee_45_s_apres_la_derniere_touche(self):
        etat_instances.poser_saisie(7)
        t = os.stat(self.chemin()).st_mtime
        self.assertEqual(etat_instances.saisie_en_cours(maintenant=t + 44), 7)
        self.assertIsNone(etat_instances.saisie_en_cours(maintenant=t + 45))

    def test_on_ne_retire_pas_le_temoin_d_une_autre_instance(self):
        etat_instances.poser_saisie(8)
        self.assertFalse(etat_instances.retirer_saisie(9))
        self.assertEqual(etat_instances.saisie_en_cours(), 8)

    def ecrire_voix(self, lecteur, pour):
        for nom, valeur in (("voix.pid", lecteur), ("voix.pour", pour)):
            with open(os.path.join(self.registre, nom), "w") as fichier:
                fichier.write("%s\n" % valeur)

    def test_onglet_qui_parle(self):
        self.ecrire_instance(os.getpid(), "busy", "onglet-a")
        self.assertIsNone(etat_instances.onglet_qui_parle())
        self.ecrire_voix(os.getpid(), os.getpid())
        self.assertEqual(etat_instances.onglet_qui_parle(), "onglet-a")
        self.assertEqual(etat_instances.pid_de_l_onglet("onglet-a"), os.getpid())
        self.assertIsNone(etat_instances.pid_de_l_onglet("inconnu"))

    def test_compte_isole_onglet_dans_cw_pane(self):
        """[CLA-41] inst-<pid> du compte isole : CW_STATE, CW_SINCE, CW_PANE seuls."""
        with open(os.path.join(self.registre, "inst-%d" % os.getpid()), "w") as fichier:
            fichier.write("CW_STATE=busy\nCW_SINCE=1\nCW_PANE=onglet-b\n")
        self.ecrire_voix(os.getpid(), os.getpid())
        self.assertEqual(etat_instances.onglet_qui_parle(), "onglet-b")
        self.assertEqual(etat_instances.pid_de_l_onglet("onglet-b"), os.getpid())

    def test_compte_isole_session_d_un_autre_compte(self):
        """[CLA-41] Le dock (compte principal) recoit EPERM en signalant une session du compte claude."""
        from unittest import mock
        with open(os.path.join(self.registre, "inst-%d" % os.getpid()), "w") as fichier:
            fichier.write("CW_STATE=busy\nCW_SINCE=1\nCW_PANE=onglet-c\n")
        with mock.patch.object(etat_instances.os, "kill", side_effect=PermissionError):
            self.assertEqual(etat_instances.pid_de_l_onglet("onglet-c"), os.getpid())

    def test_voix_finie_personne_ne_parle(self):
        self.ecrire_instance(os.getpid(), "busy", "onglet-a")
        self.ecrire_voix(PID_MORT, os.getpid())
        self.assertIsNone(etat_instances.onglet_qui_parle())


class TestLectureDuRegistre(BaseRegistre):

    def test_une_instance_de_panneau_est_lue(self):
        self.ecrire_instance(os.getpid(), "waiting", "abc123")
        self.assertEqual(etat_instances.etats_par_onglet(), {"abc123": "waiting"})

    def test_une_instance_konsole_est_ignoree(self):
        """Le panneau ne doit colorer QUE ses propres onglets.

        Sans ce filtre, une fenetre Konsole dont le numero de session vaut « 1 »
        teindrait l'onglet d'un panneau dont l'identifiant vaudrait « 1 » : les deux
        espaces de nommage n'ont rien a voir.
        """
        self.ecrire_instance(os.getpid(), "waiting", "1",
                             service="org.kde.konsole-999")
        self.assertEqual(etat_instances.etats_par_onglet(), {})

    def test_cla102_nfo9_pid_recycle_est_ignore(self):
        """[CLA-102] NFO9 : un temoin ecrit AVANT le demarrage du processus qui porte ce PID
        aujourd'hui (instance morte, PID repris) ne retient plus rien."""
        self.ecrire_instance(os.getpid(), "waiting", "abc123")
        temoin = os.path.join(self.registre, "inst-%d" % os.getpid())
        ancien = time.time() - 3600 * 24 * 30                     # bien avant ce test
        os.utime(temoin, (ancien, ancien))
        self.assertEqual(etat_instances.etats_par_onglet(), {})
        os.utime(temoin, None)                                    # reecrit maintenant : vivant
        self.assertEqual(etat_instances.etats_par_onglet(), {"abc123": "waiting"})

    def test_une_instance_morte_est_ignoree(self):
        """Un PID libre ne doit rien colorer — sinon un onglet reste rouge pour toujours."""
        # PID hors de portee : aucun processus ne peut le porter.
        self.ecrire_instance(2 ** 31 - 1, "waiting", "mort")
        self.assertEqual(etat_instances.etats_par_onglet(), {})

    def test_le_registre_absent_ne_leve_pas(self):
        shutil.rmtree(self.registre)
        self.assertEqual(etat_instances.etats_par_onglet(), {})

    def test_un_fichier_illisible_ne_leve_pas(self):
        with open(os.path.join(self.registre, "inst-%s" % os.getpid()), "wb") as fichier:
            fichier.write(b"\xff\xfe pas du texte\n")
        self.assertEqual(etat_instances.etats_par_onglet(), {})

    def test_le_fichier_n_est_pas_execute(self):
        """Le registre est du TEXTE, jamais du code.

        Il vit dans $XDG_RUNTIME_DIR : y sourcer un fichier donnerait a n'importe quel
        programme capable d'y ecrire les droits du processus Spyder.
        """
        temoin = os.path.join(self.dossier_racine, "temoin")
        with open(os.path.join(self.registre, "inst-%s" % os.getpid()), "w",
                  encoding="utf-8") as fichier:
            fichier.write("CW_STATE=$(touch %s)idle\n" % temoin)
            fichier.write("CW_SVC=spyder\nCW_SESSION=x\n")
        etats = etat_instances.etats_par_onglet()
        self.assertFalse(os.path.exists(temoin))
        self.assertEqual(etats["x"], "$(touch %s)idle" % temoin)


class TestDemandeDeFocus(BaseRegistre):

    def test_absente_par_defaut(self):
        self.assertIsNone(etat_instances.demande_de_focus())

    def test_deposee_puis_consommee_une_seule_fois(self):
        """UNE demande, UNE activation.

        Si elle se relisait, le panneau reprendrait le clavier a chaque battement de son
        minuteur : impossible de changer d'onglet a la main.
        """
        etat_instances.deposer_demande_de_focus("abc123")
        self.assertEqual(etat_instances.demande_de_focus(), "abc123")
        self.assertIsNone(etat_instances.demande_de_focus())

    def test_lecture_sans_consommation(self):
        etat_instances.deposer_demande_de_focus("abc123")
        self.assertEqual(etat_instances.demande_de_focus(consommer=False), "abc123")
        self.assertEqual(etat_instances.demande_de_focus(), "abc123")


class TestDemandesAuDock(BaseRegistre):
    """La boite aux lettres : une session depose, le dock consomme et repond, la session
    consomme la reponse (23/10/2026, workers ouverts par l'Architecte)."""

    def test_vide_par_defaut(self):
        self.assertEqual(etat_instances.demandes_au_dock(), [])
        self.assertIsNone(etat_instances.reponse_du_dock("x"))

    def test_deposees_lues_dans_l_ordre_et_consommees_puis_repondues(self):
        etat_instances.deposer_demande_au_dock("b", "fermer\tsess\n")
        etat_instances.deposer_demande_au_dock("a", "lancer\t/d\tW\t\t\n")
        with open(os.path.join(self.registre, "dock-demande-c.tmp"), "w") as f:
            f.write("en cours d'ecriture")
        self.assertEqual(etat_instances.demandes_au_dock(),
                         [("a", "lancer\t/d\tW\t\t\n"), ("b", "fermer\tsess\n")])
        self.assertEqual(etat_instances.demandes_au_dock(), [])      # consommees
        self.assertTrue(os.path.exists(os.path.join(self.registre, "dock-demande-c.tmp")))
        etat_instances.repondre_au_dock("a", "ok W")
        self.assertEqual(etat_instances.reponse_du_dock("a"), "ok W")
        self.assertIsNone(etat_instances.reponse_du_dock("a"))        # consommee


class TestDicteeDUnAutre(BaseRegistre):
    """[AUD-20] FO6 et FO3 : dictee_d_un_autre doit retenir le clavier pendant TOUTE la dictee,
    y compris la dictee fenetre (Meta+D) et le trou entre son lancement et le premier son."""

    def poser(self, nom, contenu=""):
        with open(os.path.join(self.registre, nom), "w") as fichier:
            fichier.write(contenu)

    def test_micro_ouvert_session_retient_un_autre_onglet(self):
        self.ecrire_instance(os.getpid(), "busy", "a")
        self.ecrire_instance(os.getppid(), "waiting", "b")
        self.poser("dictee.inst", "%d\n" % os.getpid())
        self.poser("dictee.pid", "%d\n" % os.getpid())
        self.poser("micro-ouvert")
        self.assertEqual(etat_instances.dictee_d_un_autre(vers="b"), os.getpid())
        self.assertIsNone(etat_instances.dictee_d_un_autre(vers="a"))

    def test_cla63_compte_isole_dictee_de_la_session_qui_parle(self):
        """Compte isole : inst-<pid> ne porte que CW_PANE, sa propre dictee ne la retient pas."""
        self.poser("inst-%d" % os.getpid(), "CW_STATE=waiting\nCW_SINCE=1\nCW_PANE=a\n")
        self.poser("inst-%d" % os.getppid(), "CW_STATE=waiting\nCW_SINCE=1\nCW_PANE=b\n")
        self.poser("dictee.inst", "%d\n" % os.getpid())
        self.poser("dictee.pid", "%d\n" % os.getpid())
        self.poser("micro-ouvert")
        self.assertIsNone(etat_instances.dictee_d_un_autre(vers="a"))
        self.assertEqual(etat_instances.dictee_d_un_autre(vers="b"), os.getpid())

    def test_fo6_dictee_fenetre_retient_tout_onglet(self):
        """Meta+D : le texte se tape dans la fenetre ACTIVE, aucun onglet ne doit prendre le clavier."""
        self.ecrire_instance(os.getppid(), "waiting", "b")
        self.poser("dictee.inst", "fenetre\n")
        self.poser("dictee.pid", "%d\n" % os.getpid())
        self.poser("micro-ouvert")
        self.assertIsNotNone(etat_instances.dictee_d_un_autre(vers="b"))
        self.assertIsNotNone(etat_instances.dictee_d_un_autre(vers=None))

    def test_fo3_micro_demande_avant_le_premier_son(self):
        """dictee.inst + dictee.pid vivant + micro-demande, pas encore micro-ouvert : retenu."""
        self.ecrire_instance(os.getpid(), "busy", "a")
        self.ecrire_instance(os.getppid(), "waiting", "b")
        self.poser("dictee.inst", "%d\n" % os.getpid())
        self.poser("dictee.pid", "%d\n" % os.getpid())
        self.poser("micro-demande")
        self.assertEqual(etat_instances.dictee_d_un_autre(vers="b"), os.getpid())
        self.assertIsNone(etat_instances.dictee_d_un_autre(vers="a"))

    def test_fo3_micro_demande_d_une_dictee_morte_ignore(self):
        self.ecrire_instance(os.getppid(), "waiting", "b")
        self.poser("dictee.inst", "1111\n")
        self.poser("dictee.pid", "%d\n" % PID_MORT)
        self.poser("micro-demande")
        self.assertIsNone(etat_instances.dictee_d_un_autre(vers="b"))

    def test_aud20_j5_micro_ouvert_d_une_dictee_morte_ignore(self):
        """[AUD-20] FO12, J5 : dictee tuee micro ouvert, le clavier restait retenu 330 s."""
        self.ecrire_instance(os.getppid(), "waiting", "b")
        self.poser("dictee.inst", "1111\n")
        self.poser("dictee.pid", "%d\n" % PID_MORT)
        self.poser("micro-ouvert")
        self.assertIsNone(etat_instances.dictee_d_un_autre(vers="b"))

    def test_aud20_fo13_demande_perimee(self):
        etat_instances.deposer_demande_de_focus("b")
        self.assertFalse(etat_instances.demande_de_focus_perimee())
        chemin = os.path.join(self.registre, etat_instances.FICHIER_FOCUS)
        os.utime(chemin, (os.stat(chemin).st_mtime - 10,) * 2)
        self.assertTrue(etat_instances.demande_de_focus_perimee())

    def test_fo3_micro_demande_perime_ignore(self):
        self.ecrire_instance(os.getppid(), "waiting", "b")
        self.poser("dictee.inst", "1111\n")
        self.poser("dictee.pid", "%d\n" % os.getpid())
        self.poser("micro-demande")
        vieux = os.stat(os.path.join(self.registre, "micro-demande")).st_mtime - 3600
        os.utime(os.path.join(self.registre, "micro-demande"), (vieux, vieux))
        self.assertIsNone(etat_instances.dictee_d_un_autre(vers="b"))

    def test_bilan_de_fin_ne_retient_pas(self):
        """dictee.pid vit jusqu'au bilan (30 s apres le texte) : sans temoin de micro, rien n'est retenu."""
        self.ecrire_instance(os.getppid(), "waiting", "b")
        self.poser("dictee.inst", "1111\n")
        self.poser("dictee.pid", "%d\n" % os.getpid())
        self.assertIsNone(etat_instances.dictee_d_un_autre(vers="b"))


class TestDicteesATaper(BaseRegistre):

    def test_aud20_k9_une_validation_clot_la_livraison(self):
        """Une dictee neuve deposee derriere une ancienne jamais lue n'est pas validee avec elle."""
        for nom, texte in (("@0001", "bon"), ("@0002", "jour"), ("@0003.valider", ""), ("@0004", "encore")):
            with open(os.path.join(etat_instances.dossier_etat(), "dictee-pane-zz" + nom), "w") as fichier:
                fichier.write(texte)
        lire = lambda: etat_instances.dictees_a_taper(["zz"])
        self.assertEqual(lire(), {"zz": ("bonjour", True)})
        self.assertEqual(lire(), {"zz": ("encore", False)})
        self.assertEqual(lire(), {})

    def test_aud20_k2_une_dictee_orpheline_est_gardee_et_tracee(self):
        dossier = etat_instances.dossier_etat()
        for nom, age in (("vieux@0001", 90), ("neuf@0001", 5)):
            chemin = os.path.join(dossier, "dictee-pane-" + nom)
            with open(chemin, "w") as fichier:
                fichier.write("texte " + nom)
            os.utime(chemin, (time.time() - age,) * 2)
        self.assertEqual(etat_instances.dictees_a_taper(["zz"]), {})
        self.assertFalse(os.path.exists(os.path.join(dossier, "dictee-pane-vieux@0001")))
        self.assertTrue(os.path.exists(os.path.join(dossier, "dictee-pane-neuf@0001")))
        with open(os.path.join(dossier, "dictees-orphelines.txt")) as garde:
            self.assertIn("texte vieux@0001", garde.read())
        with open(os.path.join(dossier, "dictee.log")) as journal:
            self.assertIn("NON tapes", journal.read())
        self.assertEqual(self.bulles, [("Onglet disparu", "texte vieux@0001")])

    def test_cla103_nd1_onglet_ferme_texte_garde_et_bulle(self):
        etat_instances.garder_dictee_refusee("zz", "bonjour", "dock", motif="ferme")
        etat_instances.garder_dictee_refusee("zz", "", "dock", motif="ferme")   # validation seule
        with open(os.path.join(etat_instances.dossier_etat(), "dictees-orphelines.txt")) as garde:
            self.assertEqual(garde.read().count("bonjour"), 1)
        self.assertEqual(self.bulles, [("Onglet ferme", "bonjour")])


class TestVariablesDeSession(unittest.TestCase):

    def test_les_deux_variables_attendues_par_le_hook(self):
        variables = etat_instances.variables_de_session("abc123", 4242)
        self.assertEqual(variables["SPYDER_CLAUDE_PANE"], "abc123")
        self.assertEqual(variables["SPYDER_CLAUDE_WINDOW"], "4242")

    def test_le_rendu_plein_ecran_n_est_plus_force_au_classique(self):
        variables = etat_instances.variables_de_session("abc123", 4242)
        self.assertNotIn("CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN", variables)

    def test_les_couleurs_sont_celles_du_hook(self):
        """Les teintes sont recopiees de claude-window.sh : elles doivent coller.

        Ce test n'a l'air de rien, mais c'est lui qui attrapera le jour ou l'une des deux
        listes bougera sans l'autre — l'utilisateur verrait alors deux rouges differents
        selon que l'instance est en fenetre ou en panneau.
        """
        self.assertEqual(etat_instances.COULEURS["waiting"], "#3a1414")
        self.assertEqual(etat_instances.COULEURS["idle"], "#14351f")
        self.assertIsNone(etat_instances.COULEURS["busy"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
