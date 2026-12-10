"""[CLA-38] Conversations passees : racines lues et touche Entree sans resultat."""

import json
import os
import tempfile
import threading
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy.QtCore import Qt  # noqa: E402
from qtpy.QtTest import QTest  # noqa: E402
from qtpy.QtWidgets import QApplication  # noqa: E402

from spyder_claude.autonome import historique  # noqa: E402

APP = QApplication.instance() or QApplication([])


class TestRacines(unittest.TestCase):

    def test_config_posee_seule(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/x/conf"}):
            self.assertEqual(historique.racines_des_projets(["/d"]),
                             [("/x/conf/projects", os.path.join("*", "*.jsonl"))])

    def test_conversations_montees_des_projets(self):
        """Transcripts du compte isole lus dans <dossier>/.claude/conversations, une fois
        chacun meme vus par deux chemins."""
        with tempfile.TemporaryDirectory() as t:
            projet = os.path.join(t, "Projet")
            conv = os.path.join(projet, ".claude", "conversations")
            os.makedirs(conv)
            os.symlink(projet, os.path.join(t, "Lien"))
            with open(os.path.join(conv, "aaaa-1111.jsonl"), "w", encoding="utf-8") as f:
                f.write(json.dumps({"type": "user", "cwd": projet, "message": {
                    "role": "user", "content": "ajoute une bulle"}}) + "\n")
            env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}
            env["HOME"] = os.path.join(t, "maison")
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(historique, "MOTIFS_CONVERSATIONS", []):
                liste = historique.conversations(
                    dossiers=[projet, os.path.join(t, "Lien"), os.path.join(t, "absent")])
            self.assertEqual([(c["id"], c["dossier"]) for c in liste], [("aaaa-1111", projet)])


class TestLenteur(unittest.TestCase):
    """Ouverture lente et dock gele (10/12/2026 18:27) : cache et lecture hors interface."""

    def test_cache_ne_relit_que_ce_qui_a_change(self):
        with tempfile.TemporaryDirectory() as t:
            projet = os.path.join(t, "P")
            conv = os.path.join(projet, ".claude", "conversations")
            os.makedirs(conv)
            for i in ("a", "b"):
                with open(os.path.join(conv, i + ".jsonl"), "w", encoding="utf-8") as f:
                    f.write(json.dumps({"type": "user", "cwd": projet, "message": {
                        "role": "user", "content": "message " + i}}) + "\n")
            cache = os.path.join(t, "cache", "h.json")
            env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}
            env["HOME"] = os.path.join(t, "maison")
            vraie = historique.lire_conversation
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(historique, "MOTIFS_CONVERSATIONS", []), \
                    mock.patch.object(historique, "lire_conversation",
                                      side_effect=vraie) as lire:
                premiere = historique.conversations(dossiers=[projet], cache=cache)
                self.assertEqual(lire.call_count, 2)
                with open(os.path.join(conv, "b.jsonl"), "a", encoding="utf-8") as f:
                    f.write("\n")
                seconde = historique.conversations(dossiers=[projet], cache=cache)
                self.assertEqual(lire.call_count, 3)          # seul b relu
            self.assertEqual(sorted(c["id"] for c in premiere), ["a", "b"])
            self.assertEqual(sorted(c["id"] for c in seconde), ["a", "b"])

    def test_la_fenetre_s_ouvre_avant_la_fin_du_chargement(self):
        feu = threading.Event()
        conv = {"id": "aaaa", "titre": "Dock", "apercu": "x", "dossier": "/d", "date": 0}
        d = historique.DialogueHistorique(charger=lambda: (feu.wait(5), [conv])[1])
        self.assertEqual(d.resultats.item(0).text(), "Chargement des conversations…")
        self.assertIsNone(d.resultats.currentItem())
        feu.set()
        self.assertEqual(d.choisie()["id"], "aaaa")
        d.deleteLater()


class TestEntree(unittest.TestCase):

    def conversation(self):
        return {"id": "aaaa", "titre": "Dock : bulles", "apercu": "bulle", "dossier": "/d",
                "date": 0}

    def test_entree_sans_resultat_garde_la_fenetre(self):
        d = historique.DialogueHistorique([self.conversation()])
        d.show()
        QTest.keyClicks(d.recherche, "introuvable")
        QTest.keyClick(d.recherche, Qt.Key_Return)
        self.assertTrue(d.isVisible())
        self.assertEqual(d.result(), 0)
        d.deleteLater()

    def test_entree_avec_resultat_accepte(self):
        d = historique.DialogueHistorique([self.conversation()])
        d.show()
        QTest.keyClicks(d.recherche, "bulles")
        QTest.keyClick(d.recherche, Qt.Key_Return)
        self.assertEqual(d.result(), 1)
        self.assertEqual(d.choisie()["id"], "aaaa")
        d.deleteLater()


if __name__ == "__main__":
    unittest.main()
