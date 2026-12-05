"""Historique des conversations passees, tous dossiers confondus ([CLA-7] point 3).

Le selecteur de `claude -r` ne montre que les conversations du dossier courant : ici, on lit
les transcripts de `~/.claude/projects/*/*.jsonl` (ou de `$CLAUDE_CONFIG_DIR/projects`), on
filtre par mots, et la conversation choisie se rouvre dans SON dossier par
`FenetreAutonome.ouvrir_session(dossier, conversation=...)`, qui lance `claude -r <id>`.

Seul le debut de chaque fichier est lu (`OCTETS_LUS`) : titre personnalise, dossier, premier
message tape. Une recherche dans le texte entier relirait des centaines de Mo a chaque frappe.
"""

import glob
import json
import os
import time

from qtpy.QtCore import Qt
from qtpy.QtWidgets import (QDialog, QDialogButtonBox, QLineEdit, QListWidget,
                            QListWidgetItem, QVBoxLayout)

OCTETS_LUS = 256 * 1024
LIMITE = 1000


def racine_des_projets():
    config = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return os.path.join(config, "projects")


def _texte_tape(message):
    """Le texte d'un message utilisateur, ou None pour un retour d'outil, une commande
    interne ou un rappel injecte (rien que la personne ait tape)."""
    contenu = (message or {}).get("content")
    if isinstance(contenu, list):
        morceaux = [m.get("text", "") for m in contenu
                    if isinstance(m, dict) and m.get("type") == "text"]
        contenu = " ".join(morceaux) if morceaux else None
    if not isinstance(contenu, str):
        return None
    contenu = " ".join(contenu.split())
    if not contenu or contenu.startswith("<"):
        return None
    return contenu


def lire_conversation(chemin):
    """{id, titre, dossier, date, apercu} d'un transcript, ou None s'il n'a ni dossier ni
    message tape (fichier vide, conversation abandonnee au selecteur)."""
    titre = dossier = apercu = None
    try:
        date = os.path.getmtime(chemin)
        with open(chemin, "rb") as fichier:
            lignes = _lignes_du_debut(fichier)
            for ligne in lignes:
                titre, dossier, apercu = _retenir(ligne, titre, dossier, apercu)
                if dossier and apercu:
                    break    # le titre personnalise, s'il existe, est en tete
    except OSError:
        return None
    if not dossier or not apercu:
        return None
    return {"id": os.path.splitext(os.path.basename(chemin))[0], "titre": titre or apercu,
            "dossier": dossier, "date": date, "apercu": apercu}


def _lignes_du_debut(fichier):
    """Les lignes du fichier, jusqu'a OCTETS_LUS : on s'arrete des que tout est trouve, ce
    qui, d'ordinaire, tient dans les premiers ko (titre et premier message en tete)."""
    reste = OCTETS_LUS
    while reste > 0:
        ligne = fichier.readline(reste)    # borne aussi une ligne de plusieurs Mo
        if not ligne:
            return
        reste -= len(ligne)
        yield ligne


def _retenir(ligne, titre, dossier, apercu):
    if b'"user"' not in ligne and b'custom-title' not in ligne:
        return titre, dossier, apercu      # pieces jointes, outils : pas de json.loads
    try:
        entree = json.loads(ligne)
    except ValueError:
        return titre, dossier, apercu    # ligne en cours d'ecriture
    if not isinstance(entree, dict):
        return titre, dossier, apercu
    if entree.get("type") == "custom-title" and entree.get("customTitle"):
        titre = entree["customTitle"]
    if (entree.get("type") == "user" and not entree.get("isSidechain")
            and not entree.get("isMeta") and not entree.get("isCompactSummary")):
        dossier = dossier or entree.get("cwd")
        apercu = apercu or _texte_tape(entree.get("message"))
    return titre, dossier, apercu


def conversations(racine=None, limite=LIMITE):
    """Les conversations reprenables, la plus recente d'abord ; au plus `limite` fichiers lus."""
    chemins = glob.glob(os.path.join(racine or racine_des_projets(), "*", "*.jsonl"))
    chemins.sort(key=lambda c: os.path.getmtime(c) if os.path.exists(c) else 0, reverse=True)
    lues = (lire_conversation(c) for c in chemins[:limite])
    # Dossier disparu : `claude -r <id>` ne cherche l'id que dans le projet du dossier courant,
    # la reprise echouerait ailleurs ; on ne la propose donc pas.
    return [c for c in lues if c and os.path.isdir(c["dossier"])]


def filtrer(liste, texte):
    """Celles qui contiennent TOUS les mots de `texte` (casse ignoree) dans leur titre,
    leur premier message, leur dossier ou leur identifiant."""
    mots = texte.casefold().split()
    return [c for c in liste
            if all(m in " ".join((c["titre"], c["apercu"], c["dossier"], c["id"])).casefold()
                   for m in mots)]


class DialogueHistorique(QDialog):
    """Champ de recherche + liste ; Entree ou double-clic choisit. `choisie()` rend la
    conversation retenue (dict de `lire_conversation`) ou None."""

    def __init__(self, liste, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Historique des conversations")
        self.resize(900, 560)
        self._liste = liste
        self.recherche = QLineEdit(self)
        self.recherche.setPlaceholderText("Rechercher (titre, premier message, dossier)…")
        self.recherche.setClearButtonEnabled(True)
        self.resultats = QListWidget(self)
        boutons = QDialogButtonBox(QDialogButtonBox.Open | QDialogButtonBox.Cancel, self)
        boutons.accepted.connect(self.accept)
        boutons.rejected.connect(self.reject)
        disposition = QVBoxLayout(self)
        disposition.addWidget(self.recherche)
        disposition.addWidget(self.resultats)
        disposition.addWidget(boutons)
        self.recherche.textChanged.connect(self._remplir)
        self.recherche.returnPressed.connect(self.accept)
        self.resultats.itemActivated.connect(lambda _element: self.accept())
        self._remplir("")

    def _remplir(self, texte):
        self.resultats.clear()
        for conversation in filtrer(self._liste, texte):
            date = time.strftime("%d/%m/%Y %H:%M", time.localtime(conversation["date"]))
            element = QListWidgetItem("%s   %s\n      %s" % (
                date, conversation["titre"][:110], conversation["dossier"]))
            element.setToolTip(conversation["apercu"][:500])
            element.setData(Qt.UserRole, conversation)
            self.resultats.addItem(element)
        if self.resultats.count():
            self.resultats.setCurrentRow(0)

    def choisie(self):
        element = self.resultats.currentItem()
        return element.data(Qt.UserRole) if element is not None else None
