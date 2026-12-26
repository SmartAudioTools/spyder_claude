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
from qtpy.QtWidgets import (QDockWidget, QHBoxLayout, QLabel, QSizePolicy, QStyle,
                            QToolButton, QVBoxLayout, QWidget)

FILTRE = "Pages (*.html *.htm *.svg *.png *.jpg *.jpeg *.gif *.pdf);;Tout (*)"

try:        # epaisseurs des poignees de la fenetre sans cadre (greffon facultatif)
    from spyder_window_controls.spyder.resize import CORNER, GRIP
except ImportError:
    CORNER, GRIP = 14, 5


def habiller_le_panneau(panneau):
    """[CLA-123] Barre de titre du panneau, boutons ecartes du coin de la fenetre.

    Le professeur, 24/12/2026 : « la croix du dock html ne le ferme pas ». Le panneau est ancre
    a DROITE d'une fenetre sans cadre : la croix de la barre de titre standard tombe dans le
    coin haut-droit, sous la poignee de redimensionnement (CORNER px, toujours remontee
    au-dessus du contenu) - le clic redimensionnait la fenetre. Cette barre garde les memes
    gestes (titre, detacher, fermer ; glisser le titre deplace le panneau, QLabel ignorant la
    souris) avec une marge de CORNER a droite et de GRIP en haut."""
    barre = QWidget(panneau)
    disposition = QHBoxLayout(barre)
    disposition.setContentsMargins(6, GRIP, CORNER + 2, 0)
    disposition.setSpacing(2)
    titre = QLabel(panneau.windowTitle(), barre)
    # Un long nom de page ne doit pas imposer sa largeur au panneau (la barre de Qt elidait) :
    # le titre se coupe plutot que d'ecraser la zone des sessions.
    titre.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    panneau.windowTitleChanged.connect(titre.setText)
    disposition.addWidget(titre, 1)
    for nom, icone, bulle, geste in (
            ("qt_dockwidget_floatbutton", QStyle.SP_TitleBarNormalButton,
             "Détacher / rattacher", lambda: panneau.setFloating(not panneau.isFloating())),
            ("qt_dockwidget_closebutton", QStyle.SP_TitleBarCloseButton,
             "Fermer (le globe le rouvre)", panneau.close)):
        bouton = QToolButton(barre)
        bouton.setObjectName(nom)
        bouton.setAutoRaise(True)
        bouton.setIcon(barre.style().standardIcon(icone))
        bouton.setToolTip(bulle)
        bouton.clicked.connect(lambda *_ignore, g=geste: g())
        disposition.addWidget(bouton)
    panneau.setTitleBarWidget(barre)
    return barre


def fabriquer_vue(parent):
    """Le QWebEngineView, importe ici seulement ; le banc le remplace."""
    from qtpy.QtWebEngineWidgets import QWebEngineView
    return QWebEngineView(parent)


class Apercu(QWidget):
    """`montrer(chemin)` charge la page ; une ecriture du fichier la recharge, regroupee
    (DELAI ms) : un editeur ecrit souvent en plusieurs fois. Un enregistrement par renommage
    atomique retire le fichier de la surveillance, et le nouveau peut ne pas etre encore la
    au rechargement : le DOSSIER est donc surveille aussi, et c'est lui qui signale le retour.

    [CLA-122] (le professeur, 22/12/2026 23:35 : le visualiseur « devrait se recharger tout
    seul ») : la surveillance inotify peut manquer sans rien dire - addPath rend False quand
    la limite de surveillances du compte est atteinte, et le dock ignorait ce refus. Une SONDE
    (SONDE ms) compare donc l'etat du fichier (inode, taille, date) a celui de la version
    chargee, et declenche le meme rechargement. Un fichier VIDE ne se charge jamais : c'est
    une ecriture `open("w")` entre sa troncature et son contenu, la page en place reste."""

    DELAI = 300
    SONDE = 1000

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
        self._chargee = None        # etat du fichier (_etat) a la derniere page chargee
        self._sonde = QTimer(self)
        self._sonde.setInterval(self.SONDE)
        self._sonde.timeout.connect(self._sonder)

    def montrer(self, chemin):
        anciens = self._surveillance.files() + self._surveillance.directories()
        if anciens:
            self._surveillance.removePaths(anciens)
        panneau = self.parentWidget()
        if isinstance(panneau, QDockWidget) and panneau.titleBarWidget() is None:
            habiller_le_panneau(panneau)
        self.chemin = os.path.abspath(chemin)
        self.setWindowTitle("Aperçu — %s" % os.path.basename(self.chemin))
        self._surveillance.addPath(os.path.dirname(self.chemin))
        self._surveiller()
        self._chargee = self._etat()
        self._sonde.start()
        self.vue.setUrl(QUrl.fromLocalFile(self.chemin))
        self.show()
        self.raise_()

    def _surveiller(self):
        if os.path.exists(self.chemin) and self.chemin not in self._surveillance.files():
            self._surveillance.addPath(self.chemin)
            return True
        return False

    def _etat(self):
        """(inode, taille, date en ns) du fichier, None s'il est absent."""
        try:
            etat = os.stat(self.chemin)
        except (OSError, TypeError):
            return None
        return (etat.st_ino, etat.st_size, etat.st_mtime_ns)

    def _sonder(self):
        """Filet de la surveillance : un fichier change depuis la page chargee relance la
        minuterie, sauf si elle court deja (une ecriture en cours la relancera)."""
        etat = self._etat()
        if etat is not None and etat != self._chargee and not self._minuterie.isActive():
            self._minuterie.start()

    def recharger(self):
        """reload() et non setUrl() : la meme URL ne force pas toujours un rechargement. Fichier
        absent (renommage en cours) ou vide (troncature d'un `open("w")`, contenu pas encore
        ecrit) : on garde la page, la surveillance ou la sonde rappellera."""
        etat = self._etat() if self.chemin else None
        if etat is None or etat[1] == 0:
            return
        self._surveiller()
        self._chargee = etat
        self.vue.reload()
