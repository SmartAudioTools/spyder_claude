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
historique.DialogueHistorique.EXTRAIRE = False     # jamais d'extraction reelle dans les tests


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


def _ecrire_transcript(chemin, date):
    lignes = [
        {"type": "custom-title", "customTitle": "Titre perso"},
        {"type": "user", "cwd": "/DATA/Python/X", "message": {"content": "parle-moi de voxtral"}},
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "Voxtral   est un modele"},
            {"type": "tool_use", "input": {"command": "ls /tmp/" + "z" * 1000}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "content": "SECRET_DU_RETOUR_D_OUTIL"}]}},
    ]
    with open(chemin, "w") as f:
        f.write("\n".join(json.dumps(l) for l in lignes) + "\n")
    os.utime(chemin, (date, date))


class TestContenu(unittest.TestCase):
    """[CLA-44] Textes extraits pour Baloo, seulement des transcripts au repos depuis une heure."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, "src")
        self.dst = os.path.join(self.tmp.name, "textes")
        os.makedirs(self.src)
        self.racines = [(self.src, "*.jsonl")]

    def tearDown(self):
        self.tmp.cleanup()

    def test_texte_sans_retour_d_outil_et_commande_bornee(self):
        _ecrire_transcript(os.path.join(self.src, "a.jsonl"), 1000)
        texte = historique.texte_conversation(os.path.join(self.src, "a.jsonl"))
        lignes = texte.splitlines()
        self.assertEqual(lignes[:4], ["/DATA/Python/X", "Titre perso", "parle-moi de voxtral",
                                      "Voxtral est un modele"])
        self.assertEqual(len(lignes[4]), historique.LONGUEUR_CHAMP)
        self.assertNotIn("SECRET_DU_RETOUR_D_OUTIL", texte)

    def test_une_heure_de_repos_puis_a_jour(self):
        t = 1_000_000
        _ecrire_transcript(os.path.join(self.src, "vieux.jsonl"), t - 3601)
        _ecrire_transcript(os.path.join(self.src, "actif.jsonl"), t - 60)
        r = historique.extraire_textes(self.dst, maintenant=t, racines=self.racines)
        self.assertEqual(r, (1, 0, 1))
        self.assertEqual(os.listdir(self.dst), ["vieux.txt"])
        # Second passage : rien de reecrit (Baloo ne reindexe pas en boucle).
        avant = os.stat(os.path.join(self.dst, "vieux.txt")).st_ino
        self.assertEqual(historique.extraire_textes(self.dst, maintenant=t, racines=self.racines),
                         (0, 1, 1))
        self.assertEqual(os.stat(os.path.join(self.dst, "vieux.txt")).st_ino, avant)
        # La conversation active, une fois au repos, est ecrite ; le vieux, modifie, reecrit.
        _ecrire_transcript(os.path.join(self.src, "vieux.jsonl"), t + 100)
        self.assertEqual(historique.extraire_textes(self.dst, maintenant=t + 3800,
                                                    racines=self.racines), (2, 0, 0))

    def test_baloo_d_abord(self):
        with open(os.path.join(self.tmp.name, "x.txt"), "w") as f:
            f.write("/DATA\nvoxtral\n")
        with mock.patch.object(historique, "_baloosearch", return_value={"b"}):
            self.assertEqual(historique.chercher_contenu("Voxtral", self.tmp.name), {"b"})

    def test_lecture_des_textes_si_baloo_absent_ou_dossier_non_indexe(self):
        with open(os.path.join(self.tmp.name, "x.txt"), "w") as f:
            f.write("/DATA\nVoxtral modele\n")
        with mock.patch.object(historique, "_baloosearch", return_value=None):
            self.assertEqual(historique.chercher_contenu("voxtral modele", self.tmp.name), {"x"})
        with mock.patch.object(historique, "_baloosearch", return_value=set()):
            self.assertEqual(historique.chercher_contenu("voxtral", self.tmp.name), {"x"})

    def test_rien_si_baloo_indexe_et_ne_trouve_pas(self):
        with open(os.path.join(self.tmp.name, "x.txt"), "w") as f:
            f.write("/DATA\nvoxtral\n")
        with mock.patch.object(historique, "_baloosearch",
                               side_effect=lambda mots, d, limite=0:
                               {"x"} if mots == ["data"] else set()):
            self.assertEqual(historique.chercher_contenu("voxtral", self.tmp.name), set())

    def test_le_dialogue_ajoute_les_trouvees_par_contenu(self):
        a = {"id": "a", "titre": "Dock", "apercu": "bulle", "dossier": "/d", "date": 0}
        b = {"id": "b", "titre": "Autre", "apercu": "rien", "dossier": "/e", "date": 0}
        d = historique.DialogueHistorique([a, b])
        with mock.patch.object(historique, "chercher_contenu", return_value={"b"}):
            d.recherche.setText("voxtral")
            d._lancer_recherche_contenu()
            d.attendre_la_recherche()
        ids = [d.resultats.item(i).data(Qt.UserRole)["id"] for i in range(d.resultats.count())]
        self.assertEqual(ids, ["b"])
        d.recherche.setText("voxtral2")              # autre texte : resultat perime ignore
        self.assertEqual(d.resultats.count(), 0)
        d.deleteLater()


if __name__ == "__main__":
    unittest.main()
