"""Volet d'apercu d'une page locale ([CLA-7] point 5).

Un panneau ancrable du dock ([CLA-39] : QDockWidget pose par fenetre.ouvrir_un_apercu, hors de la
zone des sessions, detachable), qui affiche une page HTML (ou SVG, image) du disque dans un
QWebEngineView et la RECHARGE a chaque ecriture : Claude modifie la page, l'apercu suit.
QtWebEngine (Chromium, ~150 Mo de memoire) n'est importe qu'au premier apercu, jamais au
lancement du dock. Les artefacts claude.ai ne sont pas couverts : ils demandent la connexion du
compte (etat stocke dans le navigateur), hors de portee d'un volet sans session.
"""

import os

from qtpy.QtCore import QFileSystemWatcher, QTimer, QUrl
from qtpy.QtWidgets import QVBoxLayout, QWidget

FILTRE = "Pages (*.html *.htm *.svg *.png *.jpg *.jpeg *.gif *.pdf);;Tout (*)"


def fabriquer_vue(parent):
    """Le QWebEngineView, importe ici seulement ; le banc le remplace."""
    from qtpy.QtWebEngineWidgets import QWebEngineView
    return QWebEngineView(parent)


class Apercu(QWidget):
    """`montrer(chemin)` charge la page ; une ecriture du fichier la recharge, regroupee
    (DELAI ms) : un editeur ecrit souvent en plusieurs fois. Un enregistrement par renommage
    atomique retire le fichier de la surveillance, et le nouveau peut ne pas etre encore la
    au rechargement : le DOSSIER est donc surveille aussi, et c'est lui qui signale le retour."""

    DELAI = 300

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Aperçu")
        self.resize(900, 700)
        self.chemin = None
        self.vue = fabriquer_vue(self)
        disposition = QVBoxLayout(self)
        disposition.setContentsMargins(0, 0, 0, 0)
        disposition.addWidget(self.vue)
        self._surveillance = QFileSystemWatcher(self)
        self._surveillance.fileChanged.connect(lambda _chemin: self._minuterie.start())
        self._surveillance.directoryChanged.connect(lambda _dossier: self._minuterie.start())
        self._minuterie = QTimer(self)
        self._minuterie.setSingleShot(True)
        self._minuterie.setInterval(self.DELAI)
        self._minuterie.timeout.connect(self.recharger)

    def montrer(self, chemin):
        anciens = self._surveillance.files() + self._surveillance.directories()
        if anciens:
            self._surveillance.removePaths(anciens)
        self.chemin = os.path.abspath(chemin)
        self.setWindowTitle("Aperçu — %s" % os.path.basename(self.chemin))
        self._surveillance.addPath(os.path.dirname(self.chemin))
        self._surveiller()
        self.vue.setUrl(QUrl.fromLocalFile(self.chemin))
        self.show()
        self.raise_()

    def _surveiller(self):
        if os.path.exists(self.chemin) and self.chemin not in self._surveillance.files():
            self._surveillance.addPath(self.chemin)
            return True
        return False

    def recharger(self):
        """reload() et non setUrl() : la meme URL ne force pas toujours un rechargement. Fichier
        absent (renommage en cours) : on garde la page, le dossier rappellera."""
        if not self.chemin or not os.path.exists(self.chemin):
            return
        self._surveiller()
        self.vue.reload()
