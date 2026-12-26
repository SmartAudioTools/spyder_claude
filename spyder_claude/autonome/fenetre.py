# -*- coding: utf-8 -*-
"""Le dock Claude HORS de Spyder : une fenetre a lui, les memes briques que le panneau.

DEMANDE (11/10/2026) : « Crée une petite application autonome qui lance le dock Claude
seul, hors de Spyder. Elle réutilise les briques Qt pures de spyder_claude (mosaique,
compteurs, etat_instances, usage) et spyder_konsole/konsole_view.py, avec ses propres
onglets et une configuration QSettings. Ne pas toucher au plugin spyder_claude/spyder/ » ;
puis « je voudrais egalement pouvoir reprendre toutes les sessions où elles en sont après
une fermeture / reouverture ».

⚠ RECOPIE, PAS PARTAGE. La logique des sessions (ouverture, voile de lancement, bandeau de
nouvelle session, titres, battement du registre, memorisation et reprise) vit dans
`spyder/main_widget.py`, que la demande interdit de toucher, et ce module-la herite de
PluginMainWidget — il ne s'importe pas sans Spyder. Elle est donc RECOPIEE ici, methode par
methode, avec les memes noms : un correctif a l'une est a reporter a l'autre (la liste des
methodes recopiees est dans la note DONE du 11/10/2026, « dock autonome »).

Ce qui DIFFERE du panneau, et pourquoi :
  - la croix d'onglet est la notre (`CroixDOnglet`), et non celle de Spyder ;
  - le menu contextuel de Dolphin (« Nouveau Claude », « Reprendre Claude ») ouvre un
    onglet ICI quand le dock tourne : cf. `ecouter` et `claude_dolphin.sh` ;
  - la reprise ne relance pas une conversation deja ouverte ailleurs (le dock de Spyder
    rouvre aussi les siennes) : cf. `rouvrir_les_sessions` ;
  - le RENDU est celui de SmartPythonEditor, pris chez lui et non imite (demande du
    11/10/2026 : « Je veux quelque chose de beaucoup plus proche du rendu de
    SmartPythonEditor ! ») : sa feuille d'application, sa palette, la feuille de ses barres
    d'onglets de volets et le fond de son editeur (cf. `theme_smartpythoneditor`), le
    cadre bleu au focus (`_appliquer_cadre`, `_repartir_les_cadres`, recopies), les
    poignees de la mosaique ;
  - pas de barre de titre, comme SmartPythonEditor (demande du 11/10/2026) : ses boutons
    de fenetre et ses poignees (spyder_window_controls) a droite du coin des onglets, apres
    [+][grille], l'icone unique du son (telephone ou cloche, barree en silence
    total ; cf. `SORTIES_SON`) ;
  - la liste des sessions s'ecrit en JSON dans le QSettings : une liste de listes ne
    survit pas telle quelle a un fichier INI.
"""

import ast
import configparser
import json
import os
import re
import shlex
import shutil
import sys
import time
import uuid

import qtawesome as qta
from qtpy.QtCore import QEvent, QProcess, QSettings, QSize, Qt, QTimer
from qtpy.QtDBus import QDBus, QDBusConnection, QDBusMessage
from qtpy.QtGui import QKeySequence, QPainter, QShortcut
from qtpy.QtNetwork import QLocalServer, QLocalSocket
from qtpy.QtWidgets import (QApplication, QDockWidget, QFileDialog,QGraphicsOpacityEffect, QHBoxLayout,
                            QLabel, QMainWindow, QMenu, QMessageBox, QPushButton, QSizePolicy,
                            QTabBar, QTabWidget, QToolButton, QToolTip, QVBoxLayout, QWidget)

from spyder_claude import etat_instances, usage
from spyder_claude.autonome import apercu, filtre_depots, garde_gel, historique, jeton
from spyder_claude.compteurs import BandeauUsage
from spyder_claude.defilement import BarreDefilementEmulee
from spyder_claude.saisie import (TemoinDeSaisie, brouillon_en_cours, clavier_libre_pour,
                                  clavier_protege, etat_change, message_parti, prochain_rouge,
                                  souris_recente, SOURIS_MAX)
from spyder_claude.mosaique import MARGE_CONGE, Cellule, Mosaique
from spyder_claude.teinte_onglets import TeinteDesOnglets
from spyder_konsole import konsole_view

try:   # les controles de fenetre de SmartPythonEditor ; absents : barre de titre du systeme
    from spyder_window_controls.spyder.resize import ResizeGrips
    from spyder_window_controls.spyder.widgets import HoverButton, glyph_icon, hover_icon
except ImportError:
    ResizeGrips = None


def chemin_du_canal():
    """Le socket du dock, ou `claude_dolphin.sh` depose ses demandes (cf. `ecouter`).

    Dans XDG_RUNTIME_DIR, 0700 a l'utilisateur : seul son propre compte peut y ecrire. Un
    port TCP local a ete ecarte pour cette raison — le compte isole claude pourrait s'y
    connecter et faire ouvrir des sessions sous le compte de l'utilisateur.
    """
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "claude-dock.sock")


def _spyder_ini():
    """Le spyder.ini de SmartPythonEditor, lu par configparser — jamais par CONF (cf.
    `police_de_l_editeur`). Fichier absent : un parseur vide."""
    dossier = os.environ.get("SPYDER_CONFDIR") or os.path.expanduser("~/.config/spyder-py3")
    ini = configparser.RawConfigParser()
    ini.read(os.path.join(dossier, "config", "spyder.ini"), encoding="utf-8")
    return ini


def sessions_de_smartpythoneditor():
    """Les conversations que le dock de SmartPythonEditor a memorisees ([session, dossier]).

    `main_widget._memoriser_les_sessions` les ecrit par `set_conf`, dans la section du
    greffon (`claude_pane`), cle `sessions_ouvertes` : CONF y range la repr Python de la
    liste. Lecture seule ; illisible ou absente : liste vide.
    """
    try:
        valeur = ast.literal_eval(_spyder_ini().get("claude_pane", "sessions_ouvertes"))
    except (configparser.Error, ValueError, SyntaxError, OSError):
        return []
    return valeur if isinstance(valeur, list) else []


def police_de_l_editeur():
    """(famille, taille) de l'editeur de SmartPythonEditor, ou (None, None).

    Lue dans son spyder.ini avec configparser, EN LECTURE SEULE : importer `spyder.config`
    instancierait CONF, qui peut reecrire ~/.config/spyder-py3 pendant que Spyder tourne.
    `font/family` y est une liste de repli (comme `get_family` de Spyder : la premiere
    installee gagne)."""
    from qtpy.QtGui import QFontDatabase
    try:
        ini = _spyder_ini()
        familles = ini.get("appearance", "font/family")
        taille = ini.getint("appearance", "font/size")
    except (configparser.Error, ValueError, OSError):
        return None, None
    try:
        familles = ast.literal_eval(familles)
    except (ValueError, SyntaxError):
        pass
    familles = [familles] if isinstance(familles, str) else list(familles)
    installees = set(QFontDatabase.families())
    famille = next((f for f in familles if f in installees), None)
    return famille, (taille if famille else None)


def theme_smartpythoneditor(application):
    """Le rendu de SmartPythonEditor, pris CHEZ LUI : sa feuille d'application (qdarkstyle
    et les retouches SmartOS du fork : separateurs au fond de l'editeur, volets eclaircis
    au focus), sa palette, la feuille de ses barres d'onglets de volets, le fond de son
    editeur et le conge qu'il peint au pied de l'onglet actif.

    ⚠ JAMAIS CONTRE LA VRAIE CONFIGURATION. Ces objets lisent CONF, et instancier CONF peut
    reecrire ~/.config/spyder-py3 — que Spyder, s'il tourne, reecrira a son tour en se
    fermant. CONF est donc instancie sur une COPIE de spyder.ini (SPYDER_CONFDIR, pose avant
    le premier import de spyder), puis la variable est retiree de l'environnement : les
    shells des sessions en heriteraient, et un Spyder lance depuis l'une d'elles prendrait
    la copie. CONF garde ses chemins : il n'en relit plus la variable.

    Rend un dict (palette, fond, feuille_onglets, peindre_conges) ; sans Spyder dans le
    venv, la seule feuille de qdarkstyle (ce que faisait le dock jusqu'ici) ; None sans
    qdarkstyle non plus.
    """
    copie = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"),
                         "claude-dock", "spyder-py3")
    source = os.path.expanduser("~/.config/spyder-py3/config/spyder.ini")
    try:
        os.makedirs(os.path.join(copie, "config"), exist_ok=True)
        if os.path.isfile(source):
            shutil.copyfile(source, os.path.join(copie, "config", "spyder.ini"))
        os.environ["SPYDER_CONFDIR"] = copie
        from spyder.utils import stylesheet
        from spyder.utils.palette import SpyderPalette
        from spyder.widgets import tabs
        application.setStyleSheet(str(stylesheet.APP_STYLESHEET))
        fond = getattr(stylesheet, "smartos_editor_background",
                       lambda: SpyderPalette.COLOR_BACKGROUND_1)()
        return {"palette": SpyderPalette, "fond": fond,
                "feuille_onglets": str(stylesheet.PANES_TABBAR_STYLESHEET),
                # Ajout du fork (patch_spyder_arrondi_onglet.py) : absent d'un Spyder nu.
                "peindre_conges": getattr(tabs, "_smartos_peindre_conges", None)}
    except Exception:   # Spyder absent, ou casse : le dock doit s'ouvrir quand meme
        pass
    finally:
        os.environ.pop("SPYDER_CONFDIR", None)
    try:
        import qdarkstyle
        from qdarkstyle.dark.palette import DarkPalette
    except ImportError:
        return None
    application.setStyleSheet(qdarkstyle.load_stylesheet(palette=DarkPalette))
    return {"palette": DarkPalette, "fond": DarkPalette.COLOR_BACKGROUND_1,
            "feuille_onglets": "", "peindre_conges": None}


class BarreOnglets(QTabBar):
    """La barre d'onglets des volets de SmartPythonEditor : le nom « pane-tabbar » que
    vise sa feuille, et le conge concave au pied de l'onglet actif (`TabBar.paintEvent`
    du fork). Pas `spyder.widgets.tabs.TabBar` lui-meme : il apporte le glisser-deposer
    ENTRE volets de Spyder, branche sur son `ancestor` et sur `sig_move_tab`, qui n'ont
    pas d'equivalent ici.

    Le dernier onglet garde a sa droite une marge de la largeur du conge (`MARGE_CONGE`,
    posee par la feuille de la fenetre) : la barre bute sur les boutons de coin, et un
    conge peint hors de la barre est coupe - le flanc droit du dernier onglet actif
    s'arretait au-dessus du cadre (banc du 12/10/2026). `tabRect` rend le rectangle SANS
    cette marge : c'est lui que lit le conge du fork pour placer le flanc."""

    def __init__(self, parent, peindre_conges=None):
        super().__init__(parent)
        self.setObjectName("pane-tabbar")
        self._peindre_conges = peindre_conges
        #: [CLA-68] Hauteur minimale, posee par la fenetre (celle de la rangee du coin).
        self.hauteur_plancher = 0

    def sizeHint(self):  # noqa: N802 - API Qt
        """[CLA-68] Jamais moins haute que les boutons du coin. Sans onglet VISIBLE (tous
        masques par le filtre des depots), QTabBar rend une hauteur 0, et QTabWidget borne le
        coin a la hauteur de la barre : tout l'en-tete disparaissait, boutons de fenetre
        compris (13/12/2026, filtre sur un seul depot)."""
        taille = super().sizeHint()
        taille.setHeight(self._hauteur(taille.height()))
        return taille

    def minimumSizeHint(self):  # noqa: N802 - API Qt
        taille = super().minimumSizeHint()
        taille.setHeight(self._hauteur(taille.height()))
        return taille

    def _hauteur(self, hauteur):
        """La hauteur des onglets meme caches : celle qu'aurait la barre s'ils etaient
        visibles, pour que l'en-tete ne saute pas de quelques pixels au filtre."""
        if hauteur <= 0 and self.count():
            hauteur = max(self.tabSizeHint(i).height() for i in range(self.count()))
        return max(hauteur, self.hauteur_plancher)

    def tabRect(self, index):  # noqa: N802 - API Qt
        zone = super().tabRect(index)
        if self._peindre_conges is not None and index == self.count() - 1:
            zone.setRight(zone.right() - MARGE_CONGE)
        return zone

    def tabLayoutChange(self):  # noqa: N802 - API Qt
        """La croix du dernier onglet, ramenee dans son cadre : Qt la cale sur le rectangle
        de l'onglet MARGE COMPRISE, elle collait au flanc droit (« la croix touche le
        contour », utilisateur, 12/10/2026 ; ecart croix/flanc -1 px au lieu de 5, banc).
        Idempotent : ne recule que la croix posee sur ou apres le flanc."""
        super().tabLayoutChange()
        dernier = self.count() - 1
        coin = self.tabButton(dernier, QTabBar.RightSide) if dernier >= 0 else None
        if (self._peindre_conges is not None and coin is not None
                and coin.geometry().right() >= self.tabRect(dernier).right()):
            coin.move(coin.x() - MARGE_CONGE, coin.y())

    def paintEvent(self, evenement):  # noqa: N802 - API Qt
        super().paintEvent(evenement)
        if self._peindre_conges is not None:
            peintre = QPainter(self)
            self._peindre_conges(self, peintre)
            peintre.end()


class CroixDOnglet(QToolButton):
    """La croix de fermeture, posee a droite de chaque onglet.

    Elle retrouve SON onglet au clic en parcourant la barre (`tabButton(i) is croix`) :
    l'index d'un onglet change des qu'on en ferme ou deplace un autre.

    Mesures de `CloseTabButton` de Spyder (icone 16 px dans 18 x 22) : QTabBar tire la
    hauteur de l'onglet du `sizeHint` de ce bouton, et celui d'un QToolButton nu sous la
    feuille de Spyder (49 x 56) donnait des onglets de 80 px au lieu de 46 (banc du
    11/10/2026 ; remarque de l'utilisateur : « les onglets sont beaucoup trop grand
    verticalement »).
    """

    TAILLE_ICONE = 16  # CloseTabButton.SIZE

    def __init__(self, barre, fermer, icone, survol=None):
        super().__init__(barre)
        self.setIcon(icone)
        self.setIconSize(QSize(self.TAILLE_ICONE, self.TAILLE_ICONE))
        self.setFixedSize(self.sizeHint())
        self.setStyleSheet(
            "QToolButton { padding: 0px; border: none; border-radius: 3px;"
            " background: transparent; }"
            + ("QToolButton:hover { background: %s; }" % survol if survol else ""))
        self.setAutoRaise(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip("Fermer cette instance")
        self.clicked.connect(lambda: fermer(self))

    def sizeHint(self):  # noqa: N802 - API Qt
        return QSize(self.TAILLE_ICONE + 2, self.TAILLE_ICONE + 6)


class _CoinDesOnglets(QWidget):
    """Le coin [+][grille]...[fermer] des onglets, aligne en HAUT de la barre.

    Qt pose le coin contre le BAS de la barre, a la hauteur de son sizeHint : avec la feuille de
    Spyder (barre de 46 px, boutons de 24) la rangee descendait de 20 px (11/10/2026 : « tout
    descend en vue onglets »). Il prend donc toute la hauteur de la barre, la rangee en haut."""

    def sizeHint(self):
        taille = super().sizeHint()
        taille.setHeight(max(taille.height(), self.parent().tabBar().sizeHint().height()))
        return taille


class FenetreClaude(QMainWindow):
    """Les instances Claude en onglets, ou en mosaique, et les jauges de consommation."""

    COMMANDE_DEFAUT = "claude -r"
    PERIODE_SONDAGE = 500
    CLE_SESSIONS = "sessions_ouvertes"
    CLE_FERMEES = "sessions_fermees"
    # [CLA-108] {session_id: sujet} des conversations memorisees : le registre (tmpfs) perd
    # les sujet-* au redemarrage, le dock les y repose a la reprise.
    CLE_SUJETS = "sujets_sessions"
    # [CLA-108] point 2 : une Konsole (shell nu, [CLA-100]) entre dans `sessions_ouvertes` a sa
    # place, sous ce faux session_id ; seul son dossier courant est garde.
    SESSION_KONSOLE = "konsole"
    # Une copie DATEE de chaque liste ecrite, a cote du fichier de reglages (demande de
    # l'utilisateur, 12/11/2026 : « il ne faudrait pas écraser, mais avoir des fichiers
    # incrementaux avec des dates »). Les plus anciennes partent au-dela de ce nombre.
    DOSSIER_HISTORIQUE = "claude-dock-historique"
    HISTORIQUE_MAXIMUM = 2000
    PERIODE_RELANCE = 100
    PLAFOND_RELANCE = 10000
    PLAFOND_VOILE = 10000
    DELAI_CALME = 250
    TITRE_SELECTEUR = "claude · resume"
    DUREE_MINIMALE = 2.0
    PAUSE_VALIDATION_DICTEE = 300
    #: Les boutons au-dessus du selecteur `claude -r` ; `{depot}` y vaut le nom du dossier de
    #: l'onglet : le Superviseur porte son depot (CLAUDE_supervision.md, « une équipe par
    #: dépôt »). Les entrees Dolphin « Nouvelle équipe » / « Reprendre équipe » du 23/10/2026
    #: ont ete retirees le meme jour ; depuis le 06/11/2026 le menu de Dolphin offre aussi
    #: « Nouveau superviseur Fable » et « Reprendre superviseur Fable » (`demande_du_menu`),
    #: mais jamais de reprise d'EQUIPE : un worker ferme l'a ete contexte plein, le superviseur
    #: en relance un neuf sur l'ETAT.md du precedent (Superviseur SmartTeacher, 06/11/2026).
    #: « session » et non plus « worker » (06/11/2026) : un vrai worker est ouvert par le
    #: superviseur (`claude-dock.sh lancer`, nomme, lie a lui) ; ces boutons-la ouvrent une
    #: session ordinaire, sans nom.
    OPTIONS_SUPERVISEUR = "--model claude-fable-5-1 -n 'Superviseur {depot}' supervise"
    OPTIONS_OPUS = "--model claude-opus-5-5"
    NOUVELLES_SESSIONS = (
        ("Nouveau superviseur Fable", OPTIONS_SUPERVISEUR),
        ("Nouvelle session Fable", "--model claude-fable-5-1"),
        ("Nouvelle session Opus", OPTIONS_OPUS),
    )
    #: Boutons de fenetre : les mesures et le style de spyder_window_controls (plugin.py,
    #: `_NO_HOVER_BG_MODELE`), sans sa marge basse, qui ne sert que dans sa barre d'outils.
    BOITE_BOUTON_FENETRE = 21
    #: Cote de TOUS les boutons de la rangee, onglets comme mosaique : celle des boutons
    #: de fenetre (24, mesure du 11/10/2026).
    COTE_BOUTON = 24
    STYLE_BOUTON_FENETRE = (
        "QToolButton { border: none; background: transparent; width: 21px; height: 21px;"
        " margin: 0px; padding: 0px; }"
        "QToolButton:hover, QToolButton:pressed { background: transparent; border: none; }")
    CERCLE_FERMER = "#C0392B"
    #: L'icone UNIQUE du son ([CLA-89], le professeur, 16/12/2026 : « je préfère une seule icone :
    #: telephone (mSBC et micro activé) < meta+m > cloche (aptx & micro éteint), et le clic qui
    #: active/desactive (avec le trait qui barre) »). La forme dit le mode, choisi par Meta+M
    #: (claude-voix.sh --bascule) ; le clic coupe ou retablit tout, micro compris. Remplace le
    #: bouton de dictee et le menu des sorties au clic droit ([CLA-35]).
    #: « voix » (aptX) ne s'atteint plus que par `claude-voix.sh --son-mode voix`.
    #: sortie -> (icone, icone barree, phrase de l'infobulle)
    SORTIES_SON = {
        "voix": ("mdi.phone-in-talk", "mdi.phone-off", "voix aptX et micro"),
        "voix-msbc": ("mdi.phone-in-talk", "mdi.phone-off", "voix mSBC et micro"),
        "cloche": ("mdi.bell-ring", "mdi.bell-off", "bips seuls, casque en aptX, micro éteint")}
    #: La revue des changements ([CLA-7] point 1, repris de Claude Desktop) : TortoiseHg,
    #: deja installe, et non une visionneuse de diff a nous. Le `thg` du systeme d'abord
    #: (pacman sur CachyOS) ; Commun/scripts/thg.sh, deploye dans ~/.scripts, n'en est que le
    #: repli : il n'a plus de venv sur CachyOS depuis le 11/08/2026 et le dit en sortant 1.
    PROGRAMMES_THG = ("thg", "~/.scripts/thg.sh")

    def _vue_konsole(self, parent):
        vue = konsole_view.VueKonsole(parent, **self._habillage)
        BarreDefilementEmulee(vue)      # rendu plein ecran : defilement tenu par Claude
        TemoinDeSaisie(vue, lambda: etat_instances.pid_de_l_onglet(self._identifiants.get(vue)),
                       geste=lambda genre: self._geste(vue, genre))
        return vue

    def __init__(self, reglages=None, dossier=None, fabrique_vue=None, theme=None,
                 script_voix=None):
        """`reglages` : un QSettings (un fichier jetable dans les tests).
        `dossier` : ou s'ouvrent les nouvelles sessions (defaut : reglage, puis $HOME).
        `fabrique_vue(parent)` : remplace VueKonsole — le banc y met une vue inerte.
        `theme` : celui de SmartPythonEditor (`theme_smartpythoneditor`) ; le terminal en
        prend fond et texte, comme `_habillage` du panneau dans Spyder, et le cadre de
        focus ses couleurs. Sans lui, ni cadre ni teinte des poignees.
        `script_voix` : claude-voix.sh, que les boutons de parole et de dictee appellent
        (le banc y met un script factice).
        """
        super().__init__()
        self._reglages = reglages if reglages is not None else QSettings(
            "SmartOS", "claude-dock")
        self._dossier = (dossier or self._reglages.value("dossier", "")
                         or os.path.expanduser("~"))
        # [CLA-46] Depots masques (filtre d'affichage) et combobox qui le pilotent.
        self._masques = filtre_depots.lire_masques(self._reglages)
        self._combos_depots = []
        # Reglage d'abord, puis la police de l'editeur de SmartPythonEditor (celle que le
        # panneau passe au terminal dans Spyder), puis None : VueKonsole prend le profil.
        famille, taille = police_de_l_editeur()
        self._habillage = {
            "police": self._reglages.value("police", "") or famille,
            "taille_police": int(self._reglages.value("taille_police", 0) or 0) or taille}
        self._theme = theme
        # Les icones a la couleur de celles de Spyder (`ima.MAIN_FG_COLOR`, ICON_1 de sa
        # palette) : la couleur par defaut de qtawesome est un gris sombre, quasi
        # invisible sur le fond (remarque de l'utilisateur, 11/10/2026). La palette de
        # qdarkstyle (repli sans Spyder) n'a pas ICON_1 : son texte en tient lieu.
        self._couleur_icones = theme and getattr(theme["palette"], "ICON_1",
                                                 theme["palette"].COLOR_TEXT_1)
        if theme is not None:
            palette = theme["palette"]
            self._habillage.update(couleur_fond=palette.COLOR_BACKGROUND_1,
                                   couleur_texte=palette.COLOR_TEXT_1,
                                   couleur_fond_intense=palette.COLOR_BACKGROUND_2)
        self._fabrique_vue = fabrique_vue or self._vue_konsole
        self._moteur = fabrique_vue is not None or konsole_view.DISPONIBLE

        self._vues = []
        self._titres = {}           # complets ; affiches par `_titre_affiche`
        self._plusieurs_depots = False
        self._sujets = {}
        self._identifiants = {}
        self._konsoles = set()      # [CLA-100] vues ouvertes en shell nu, sans claude
        self._identifiants_fermes = set()
        self._etats = {}
        self._etats_osc = {}
        self._rouges = []    # vues passees en attente, pas encore servies ([AUD-20] FO11)
        # [CLA-120] Le jeton de focus : l'onglet actif DU DOCK, seul decideur (autonome/jeton.py).
        self._jeton = jeton.etat_initial()
        self._jeton_publie = None
        self._activation_par_le_jeton = False
        self._saisie_du_registre = None     # onglet actif quand saisie.inst est apparu
        self._saisie_ici = False            # un geste d'ici pendant cette saisie : sa fin ne rend pas
        self._apercu = None         # le volet d'apercu, cree au premier usage ([CLA-7] point 5)
        self._dock_apercu = None    # son panneau ancrable, hors du central ([CLA-39])
        self._notifications = {}    # vue -> identifiant de sa bulle « en attente » (notify-send)
        self._dernieres_fenetres = None
        # vue -> son emplacement d'onglet ; la seule vue posee dedans hors de sa cellule
        # (cf. `_suivre_l_onglet_courant`).
        self._emplacements = {}
        self._empruntee = None
        self._bandeaux = {}
        self._relances = {}
        self._calmes = {}
        self._conversations = {}
        self._dossiers = {}         # vue -> dossier de la session
        self._sessions_memorisees = None
        self._reservees = []        # memorisees, non reprises : vivantes dans un autre dock
        self._en_mosaique = False
        self._en_fermeture = False
        self._fermeture_confirmee = False
        self._boite_de_fermeture = None
        self._en_bascule = False     # cf. _suivre_le_focus
        self._debut_derniere_session = 0.0
        self._script_voix = script_voix or os.path.expanduser("~/.scripts/claude-voix.sh")
        self._boutons_max = []
        self._boutons_son = []
        self._etat_vocal = None

        self.setWindowTitle("Claude")
        self.setWindowIcon(self._icone("mdi.robot-outline"))
        # Sans barre de titre seulement si on sait la remplacer : sans spyder_window_controls,
        # la fenetre ne se deplacerait ni ne se redimensionnerait plus.
        if ResizeGrips is not None:
            self.setWindowFlag(Qt.FramelessWindowHint, True)
        centre = QWidget(self)
        disposition = QVBoxLayout(centre)
        disposition.setContentsMargins(0, 0, 0, 0)
        disposition.setSpacing(0)

        self._onglets = QTabWidget(centre)
        self._onglets.setTabBar(BarreOnglets(
            self._onglets, theme and theme["peindre_conges"]))
        self._onglets.setDocumentMode(True)
        self._onglets.setMovable(True)
        self._onglets.tabBar().tabMoved.connect(self._suivre_l_ordre_des_onglets)
        # AVANT le cadre : la vue de l'onglet courant est empruntee a sa cellule.
        self._onglets.currentChanged.connect(self._suivre_l_onglet_courant)
        self._onglets.currentChanged.connect(self._onglet_change_a_la_main)
        # Clic sur le titre de l'onglet deja courant : pas de currentChanged (relecture 5 W260, m4).
        self._onglets.tabBarClicked.connect(self._onglet_change_a_la_main)
        # Le coin du cadre suit le rang de l'onglet actif (cf. main_widget).
        for signal in (self._onglets.currentChanged, self._onglets.tabBar().tabMoved):
            # Pas pendant une bascule : chaque removeTab change l'onglet courant, et
            # `_basculer_mosaique` pose le cadre une fois a la fin (7,5 s -> mesure 12/11).
            signal.connect(lambda *_ignore: self._en_bascule or self._appliquer_cadre(
                bool(self._onglets.tabBar().property("smartos_focus"))))
        # [CLA-109] Pas Ctrl+fleche : elle deplace le curseur mot a mot dans la saisie.
        for touche, pas in (("Alt+Left", -1), ("Alt+Right", 1)):
            QShortcut(QKeySequence(touche), self).activated.connect(
                lambda pas=pas: self.aller_a_l_onglet_voisin(pas))
        # [CLA-110] Actifs en mosaique seulement : en onglets, Alt+haut/bas reste au terminal.
        self._raccourcis_de_rangee = []
        for touche, pas in (("Alt+Up", -1), ("Alt+Down", 1)):
            raccourci = QShortcut(QKeySequence(touche), self)
            raccourci.setEnabled(False)
            raccourci.activated.connect(lambda pas=pas: self.aller_a_la_rangee_voisine(pas))
            self._raccourcis_de_rangee.append(raccourci)
        barre = self._onglets.tabBar()
        self._teinte = TeinteDesOnglets(
            barre,
            lambda index: etat_instances.COULEURS.get(
                self._etats.get(self._vue_a(index))),
            lambda: bool(barre.property("smartos_focus")))
        # Les titres en entier tant qu'ils tiennent tous ; au-dela, Qt les raccourcit tous
        # par la gauche plutot que de faire defiler. Les fleches restent le DERNIER recours :
        # sans elles, a 20 sessions la largeur minimale des onglets (titre raccourci plus
        # boutons de coin) depassait l'ecran et la fenetre avec (12/11/2026).
        self._onglets.tabBar().setElideMode(Qt.ElideLeft)
        self._onglets.setUsesScrollButtons(True)
        coin = _CoinDesOnglets(self._onglets)
        rangee = QHBoxLayout(coin)
        # Memes ecarts que la rangee de la mosaique (Cellule.MARGE entre boutons), et le pixel
        # que `right-corner { top: -1px; right: -1px }` de Spyder retire : les boutons ne
        # bougent pas d'une vue a l'autre (11/10/2026, mesure : x et y identiques).
        rangee.setContentsMargins(0, 1, 1, 0)
        rangee.setSpacing(Cellule.MARGE)
        rangee.setAlignment(Qt.AlignTop)
        # [+][grille][revue][parole][dictee][reduire][agrandir][fermer] (demandes du
        # 11/10/2026 ; revue : [CLA-7] point 1).
        revue, vocaux, de_fenetre = self._fabriquer_boutons_de_titre(coin)
        for icone, infobulle, rappel in (
                ("mdi.plus", "Ouvrir une instance Claude", None),
                ("mdi.view-grid", "Afficher les instances en mosaïque",
                 lambda: self.basculer_mosaique(True))):
            bouton = QToolButton(coin)
            if rappel is None:
                self._bouton_plus = bouton
                rappel = lambda b=bouton: self.demander_un_dossier(b)  # noqa: E731
            bouton.setIcon(self._icone(icone))
            bouton.setAutoRaise(True)
            bouton.setToolTip(infobulle)
            bouton.clicked.connect(lambda checked=False, r=rappel: r())
            rangee.addWidget(bouton)
        # [CLA-46] A cote du « + » qu'il filtre ; les boutons de fenetre restent au bout.
        rangee.addWidget(self._fabriquer_combo_depots(coin))
        for bouton in revue + vocaux + de_fenetre:
            rangee.addWidget(bouton)
        # La feuille de Spyder porte ses QToolButton a 44 x 44 : tous a la taille des
        # boutons de fenetre (11/10/2026 : « les boutons sont 2x trop grands en vue onglets »).
        for i in range(rangee.count()):
            widget = rangee.itemAt(i).widget()
            widget.setFixedSize(self.COTE_BOUTON, self.COTE_BOUTON)
        # [CLA-68] L'en-tete ne depend pas du nombre d'onglets visibles (cf. BarreOnglets).
        barre.hauteur_plancher = rangee.sizeHint().height()
        self._onglets.setCornerWidget(coin, Qt.TopRightCorner)
        disposition.addWidget(self._onglets)

        self._mosaique = Mosaique(centre)
        self._mosaique.hide()
        # Un seul geste de sortie : ici « reduire » et « onglets » reviendraient au meme,
        # il n'y a pas de volet agrandi a rendre. Le bouton de reduction n'est pas pose.
        # Meme rangee que le coin des onglets, dans le meme ordre. Un second jeu : un widget
        # n'a qu'un parent, et la mosaique deplace les siens de cellule en cellule.
        revue, vocaux, de_fenetre = self._fabriquer_boutons_de_titre(self._mosaique)
        for bouton in revue + vocaux + de_fenetre:
            bouton.hide()
        combo = self._fabriquer_combo_depots(self._mosaique)   # [CLA-46] meme rangee
        combo.hide()
        self._mosaique._boutons_de_titre = (
            self._mosaique._bouton_nouveau, self._mosaique._bouton_disposition, combo,
            *revue, *vocaux, *de_fenetre)
        self._mosaique._bouton_reduire.hide()
        # Tout en haut, a la meme hauteur : « + » et grille perdent leurs 44 x 44 pour la
        # taille des autres, et l'onglet de cellule monte sans bandeau au-dessus de lui
        # (11/10/2026 : « tout aligner en haut, et enlever la marge au dessus des titres »).
        self._mosaique.hauteur_bandeau = 0
        for bouton in self._mosaique._boutons_de_titre:
            bouton.setFixedSize(self.COTE_BOUTON, self.COTE_BOUTON)
        self._mosaique.poser_icone_disposition(self._icone("mdi.tab", hflip=True))
        self._mosaique.poser_icone_nouveau(self._icone("mdi.plus"))
        self._mosaique.poser_icone_fermer(self._icone("mdi.close"))
        self._mosaique.sig_disposition_demandee.connect(
            lambda: self.basculer_mosaique(False))
        self._mosaique.sig_nouvelle_demande.connect(
            lambda: self.demander_un_dossier(self._mosaique._bouton_nouveau))
        self._mosaique.sig_fermeture_demandee.connect(self._fermer_session)
        self._mosaique.sig_ordre_demande.connect(self._reordonner)
        disposition.addWidget(self._mosaique)

        self._bandeau = BandeauUsage(centre, cadre=False)  # [CLA-101] sans contour
        disposition.addWidget(self._bandeau)
        self.setCentralWidget(centre)

        # Fond des onglets inactifs : alpha 2, pas transparent (cf. main_widget, meme
        # attribut) — `teinte_onglets` reconnait l'onglet a la couleur de son centre.
        self._feuille_onglets = (
            (theme["feuille_onglets"] if theme else "")
            + "QTabBar#pane-tabbar::tab:!selected:!hover { background: rgba(0, 0, 0, 2); }"
            # Les 12 px que PanesTabBarStyleSheet pose au-dessus des onglets (place des boutons
            # de coin de Spyder) : retires, onglets en haut comme ceux de la mosaique
            # (11/10/2026 : « les onglets doivent remonter dans la vue onglets »).
            + "QTabBar#pane-tabbar::tab { margin-top: 0px; }"
            # ... et la meme marge, posee par la meme feuille sur les QToolButton de la barre,
            # donc sur la croix : sans ce retrait elle tombait 6 px sous le titre (banc du
            # 11/10/2026, croix y 20-25 pour un texte y 7-24).
            + "QTabBar#pane-tabbar QToolButton { margin-top: 0px; }"
            # La place du conge droit du dernier onglet (cf. BarreOnglets) ; un onglet seul
            # n'est pas :last pour Qt, mais :only-one.
            + ("QTabBar#pane-tabbar::tab:last, QTabBar#pane-tabbar::tab:only-one"
               f" {{ margin-right: {MARGE_CONGE}px; }}"
               if theme and theme["peindre_conges"] else ""))
        self._appliquer_cadre(focus=False)
        QApplication.instance().focusChanged.connect(self._suivre_le_focus)

        # Les jeux de couleurs des etats AVANT toute session : qtermwidget met la liste
        # en cache a la premiere lecture (cf. main_widget._preparer_schemas_detat). Pas
        # avec des vues fournies (le banc) : ils s'ecrivent dans le dossier de l'utilisateur.
        if fabrique_vue is None and konsole_view.DISPONIBLE:
            profil = konsole_view.profil_konsole()
            for etat, nom in etat_instances.SCHEMAS.items():
                couleur = etat_instances.COULEURS.get(etat)
                if nom and couleur:
                    konsole_view.preparer_schema(profil, couleur, None, couleur,
                                                 nom_derive=nom)

        geometrie = self._reglages.value("geometrie")
        if geometrie is not None:
            self.restoreGeometry(geometrie)
        else:
            self.resize(900, 700)

        if ResizeGrips is not None:
            self._poignees = ResizeGrips(self)
        self._rafraichir_vocal()

        self._minuteur = QTimer(self)
        self._minuteur.setInterval(self.PERIODE_SONDAGE)
        self._minuteur.timeout.connect(self.relire_le_registre)

        # [CLA-69] etape A : horloge de garde, qui journalise les gels du thread Qt
        # (garde_gel.py) ; CLAUDE_DOCK_SANS_GARDE=1 la retire. Elle lit `_derniere_demande`.
        self._derniere_demande = None
        self._garde_gel = garde_gel.brancher(self)

    def demarrer(self, demande=None):
        """Rouvre les conversations de la derniere fois, puis sonde. `demande` : une ligne du
        menu de Dolphin, quand c'est lui qui a lance le dock (`--menu`, cf. `main`) ; elle
        tient lieu de la session ouverte par defaut quand il n'y a rien a rouvrir.
        """
        self.rouvrir_les_sessions()
        if demande:
            reponse = self.demande_du_menu(demande)
            if reponse.startswith("refus "):
                QMessageBox.warning(self, "Claude", reponse[len("refus "):])
        if not self._vues:
            self.ouvrir_session(geste=False)   # ouverture automatique (relecture 4, defaut 6)
        self._minuteur.start()

    # ------------------------------------------------------------------ reglages

    def commande_claude(self):
        return self._reglages.value("commande", "") or self.COMMANDE_DEFAUT

    def sessions(self):
        return list(self._vues)

    def identifiant_de(self, vue):
        return self._identifiants.get(vue)

    # ------------------------------------------------------------------ sessions

    def ouvrir_session(self, dossier=None, conversation=None, nouvelle=False, options="",
                       nom=None, geste=True, shell=False):
        """main_widget.ouvrir_terminal. `conversation` reprend ce session_id par `-r`,
        `options` apres lui (le premier message d'une reprise : cf. `demande_de_session`) ;
        `nouvelle` lance `claude` sans selecteur (« Nouveau Claude » de Dolphin), avec
        `options` en plus (modele, nom, premier message : cf. `demande_de_session`) ;
        `nom` ne fait que titrer l'onglet. `geste=False` : ouverte par une autre session, elle
        ne prend ni l'ecran ni le clavier si le professeur s'en sert ([AUD-20] FO8).
        [CLA-100] `shell=True` : le shell de la vue reste nu, rien n'y est tape (le professeur,
        20/12/2026 : « une konsole sans session claude [...] pour que je puisse y taper les
        commandes lavande ») ; titre fixe « Konsole : <depot> ». [CLA-108] Memorisee sous
        SESSION_KONSOLE avec son dossier courant, rouverte a la relance sur une invite neuve."""
        if not self._moteur:
            self._etat_vide("Le moteur de Konsole n'est pas construit sur cette machine.\n\n"
                            "Lancer le script qtermwidget_binding/build.sh du dépôt "
                            "spyder_konsole, puis relancer claude-dock.")
            return None
        self._retirer_etat_vide()
        dossier = dossier or self.dossier_par_defaut()
        identifiant = uuid.uuid4().hex[:12]
        variables = etat_instances.variables_de_session(identifiant, os.getpid())

        # [CLA-120] Le jeton decide : un geste du professeur prend (comme un clic) ; ouverte par une
        # autre session, elle ne prend que si rien ne retient (ni bail, ni dictee, ni file d'attente).
        if not geste:
            self._donner_le_clavier()      # saisie, dictee ou brouillon pas encore vus du battement
        if geste:
            self._geste_vu_ici()   # « + » : comme _geste (relecture 4, defaut 4)
        avant_jeton = self._jeton
        self._jeton_synchroniser()
        self._jeton, _ = jeton.arbitrer(self._jeton, {"type": "clic" if geste else "offre",
                                                      "t": time.monotonic(), "onglet": identifiant})
        prend_le_clavier = self._jeton["actif"] == identifiant
        gardienne = None if prend_le_clavier else self._vue_qui_a_le_clavier()
        vue = self._fabrique_vue(self._onglets)
        titre = "%s : %s" % (nom or ("Konsole" if shell else "Claude"),
                             self._nom_du_depot(dossier))
        if shell:
            self._konsoles.add(vue)
        self._vues.append(vue)
        self._dossiers[vue] = dossier
        self._titres[vue] = titre
        self._identifiants[vue] = identifiant
        self._rafraichir_les_titres()
        if self._en_mosaique:
            self._mosaique.disposer(self._elements())
            self._rafraichir_letat_affiche()
        else:
            index = self._ajouter_onglet(vue)
            if prend_le_clavier and not self._est_masquee(vue):    # [CLA-46] masquee : elle tourne, sans se montrer
                self._activation_par_le_jeton = True
                try:
                    self._onglets.setCurrentIndex(index)
                finally:
                    self._activation_par_le_jeton = False
        if prend_le_clavier and self._est_masquee(vue):
            self._jeton = avant_jeton      # [CLA-46] une session masquee ne tient jamais le jeton
            prend_le_clavier = False
        self._publier_le_jeton()

        vue.sig_titre.connect(lambda texte, v=vue: self._titre_change(v, texte))
        vue.sig_sortie.connect(lambda v=vue: self._relancer_calme(v))
        if self._garde_gel is not None:
            vue.sig_sortie.connect(
                lambda i=identifiant, g=self._garde_gel: g.compter_sortie(i))
        vue.sig_fond.connect(lambda couleur, v=vue: self._fond_demande(v, couleur))
        vue.sig_termine.connect(lambda code, v=vue: self._session_terminee(v, code))
        if not shell:   # [CLA-100] un exit rapide de la Konsole n'est pas un echec de claude
            self._debut_derniere_session = time.monotonic()
        # [CLA-100] La Konsole n'a pas SPYDER_CLAUDE_PANE : un `claude` tape dedans ne s'inscrit
        # pas comme session du dock (sinon memorise, retitre et rouvert en « Claude »).
        vue.demarrer(commande=None, repertoire=dossier,
                     environnement=None if shell else variables)
        if shell:
            pass                    # [CLA-100] ni claude, ni selecteur, ni bandeau
        elif conversation:
            self._conversations[vue] = (conversation, dossier)
            self._lancer(vue, self._commande_nouvelle_session(
                " ".join(["-r", conversation] + ([options] if options else []))))
        elif nouvelle:
            self._lancer(vue, self._commande_nouvelle_session(options))
        else:
            self._lancer(vue, self.commande_claude())
            self._poser_bandeau(vue)
        if prend_le_clavier and not self._est_masquee(vue):   # [CLA-102] NFO1 : pas dans une vue cachee
            vue.setFocus()
        elif gardienne is not None:
            actif = self.focusWidget()    # la mosaique refaite a pu le lui retirer
            if actif is None or not (actif is gardienne or gardienne.isAncestorOf(actif)):
                gardienne.setFocus()
        return vue

    # ------------------------------------------------------------------ le « + »

    def dossiers_proposes(self, tous=False):
        """Les dossiers du menu du « + » : ceux des onglets ouverts, dans leur ordre, puis
        ceux des sessions memorisees, puis le dossier par defaut ; sans doublon ni dossier
        disparu. [CLA-46] Sans les depots masques, sauf `tous` (la combobox)."""
        dossiers = self._dossiers_connus()
        return dossiers if tous else filtre_depots.filtrer(dossiers, self._masques)

    def dossier_par_defaut(self):
        """[CLA-46] Le dossier par defaut, ou, s'il est masque, le premier depot affiche."""
        if not filtre_depots.est_masque(self._dossier, self._masques):
            return self._dossier
        affiches = self.dossiers_proposes()
        return affiches[0] if affiches else self._dossier

    # ------------------------------------------------------------------ [CLA-46] filtre

    def _fabriquer_combo_depots(self, parent):
        combo = filtre_depots.ComboDepots(
            lambda: self.dossiers_proposes(tous=True), lambda: self._masques,
            lambda: filtre_depots.lire_jeux(self._reglages), parent,
            icone=self._icone("mdi.eye-outline"))  # [CLA-88] contour et pupille seuls
        # La feuille de Spyder impose la hauteur des QComboBox (28 px) par-dessus
        # setFixedSize : l'oeil tombait 2 px sous ses voisins.
        combo.setStyleSheet("QComboBox { border: 0px; padding: 0px; margin: 0px;"
                            " min-height: %dpx; max-height: %dpx; }"
                            % (self.COTE_BOUTON, self.COTE_BOUTON))
        combo.setFixedSize(self.COTE_BOUTON, self.COTE_BOUTON)
        combo.sig_masques.connect(self.poser_masques)
        combo.sig_enregistrer.connect(
            lambda nom, coches: filtre_depots.enregistrer_jeu(self._reglages, nom, coches))
        self._combos_depots.append(combo)
        return combo

    def _est_masquee(self, vue):
        return filtre_depots.est_masque(self._dossiers.get(vue), self._masques)

    def _vues_affichees(self):
        return [vue for vue in self._vues if not self._est_masquee(vue)]

    def poser_masques(self, masques):
        """Le filtre change : memorise, puis applique aux onglets ou a la mosaique. Les
        sessions masquees continuent de tourner (registre, voix, dictee inchanges)."""
        self._masques = {d for d in map(filtre_depots.normaliser, masques) if d}
        filtre_depots.ecrire_masques(self._reglages, self._masques)
        self._rafraichir_les_titres()
        barre = self._onglets.tabBar()
        for vue in self._vues:
            index = self._onglet_de(vue)
            if index >= 0:
                self._par_le_code(barre.setTabVisible, index, not self._est_masquee(vue))   # R5
        if self._en_mosaique and not self._vues_affichees():
            # Mosaique vide = plus de « + » ni de combo (portes par une cellule) : retour aux
            # onglets, ou la combo du coin reste (relecteur W129).
            self._revenir_aux_onglets()
        elif self._en_mosaique:
            self._mosaique.disposer(self._elements())
            self._rafraichir_letat_affiche()
        elif self._vue_a(self._onglets.currentIndex()) in self._vues \
                and self._est_masquee(self._vue_a(self._onglets.currentIndex())):
            affichees = self._vues_affichees()
            if affichees:
                self._par_le_code(self._onglets.setCurrentIndex, self._onglet_de(affichees[0]))
        for combo in self._combos_depots:
            combo.reconstruire()

    def _dossiers_connus(self):
        candidats = [self._dossiers.get(vue) for vue in self._vues]
        try:
            memorisees = json.loads(self._reglages.value(self.CLE_SESSIONS, "") or "[]")
        except (TypeError, ValueError):
            memorisees = []
        for entree in memorisees if isinstance(memorisees, list) else []:
            if isinstance(entree, list) and len(entree) == 2:
                candidats.append(entree[1])
        candidats.append(self._dossier)
        vus, dossiers = set(), []
        for dossier in candidats:
            if not isinstance(dossier, str) or not dossier:
                continue
            dossier = dossier.rstrip("/") or "/"
            if dossier not in vus and os.path.isdir(dossier):
                vus.add(dossier)
                dossiers.append(dossier)
        return dossiers

    def menu_des_dossiers(self, parent=None):
        """Le menu du « + » (demande du 06/11/2026 : le superviseur partait dans le dossier
        par defaut, donc dans le mauvais depot) : un dossier choisi ouvre l'onglet sur le
        selecteur et son bandeau, dans ce dossier ; « Autre dossier… » passe par QFileDialog."""
        menu = QMenu(parent or self)
        for dossier in self.dossiers_proposes():
            action = menu.addAction("%s  —  %s" % (self._nom_du_depot(dossier), dossier))
            action.triggered.connect(
                lambda checked=False, d=dossier: self.ouvrir_session(d))
        menu.addSeparator()
        # [CLA-100] Un shell nu, dans le dossier de la session courante : en onglet ou en
        # cellule selon l'affichage, comme une session.
        konsole = menu.addAction("Konsole (sans Claude)")
        konsole.triggered.connect(lambda checked=False: self.ouvrir_une_konsole())
        passees = menu.addAction("Conversations passées…")
        passees.triggered.connect(lambda checked=False: self.ouvrir_l_historique())
        autre = menu.addAction("Autre dossier…")
        autre.triggered.connect(lambda checked=False: self._choisir_un_autre_dossier())
        return menu

    def ouvrir_une_konsole(self):
        """[CLA-100] Le shell nu du « + » : dossier de la vue courante, sinon le defaut."""
        vue = self.vue_courante()
        return self.ouvrir_session(self._dossiers.get(vue) if vue is not None else None,
                                   shell=True)

    def demander_un_dossier(self, ancre=None):
        """Le « + » des onglets comme de la mosaique : le menu des dossiers, sous `ancre`."""
        menu = self.menu_des_dossiers(self)
        if ancre is not None and ancre.isVisible():
            menu.exec_(ancre.mapToGlobal(ancre.rect().bottomLeft()))
        else:
            menu.exec_(self.cursor().pos())
        menu.deleteLater()

    def ouvrir_un_apercu(self, chemin=None):
        """[CLA-7] point 5 : une page du disque dans le volet d'apercu (module `apercu`), qui
        la recharge a chaque ecriture. Sans `chemin`, choisie dans le dossier de la session
        courante. Rend le chemin montre, ou None.
        [CLA-39] Panneau ferme (cache) : le globe le remontre tel quel, sans redemander de page
        (le professeur, 20:27 : « le globe n'a pas réouvert le dernier html, il m'a réaffiché
        une fenetre pour chercher un fichier ») ; panneau visible : le globe en choisit une autre."""
        if (chemin is None and self._dock_apercu is not None
                and self._dock_apercu.isHidden() and self._apercu.chemin):
            self._dock_apercu.show()
            self._dock_apercu.raise_()
            return self._apercu.chemin
        if chemin is None:
            vue = self.vue_courante()
            depart = self._dossiers.get(vue) if vue is not None else self._dossier
            chemin = self._choisir_une_page(depart or self._dossier)
        if not chemin:
            return None
        if self._apercu is None:
            # [CLA-39] Panneau ancrable A PART, hors du widget central : la bascule
            # onglets/mosaique ne touche que le central et ne l'emporte donc pas (le
            # professeur, 10/12/2026 : « l'apercu doit etre separe du dock avec les sessions
            # claude, pour ne pas basculer en onglet / mosaique avec lui »). Le fermer le
            # CACHE (comportement de QDockWidget) : la vue survit, le globe la remontre.
            self._apercu = apercu.Apercu()
            self._dock_apercu = QDockWidget(self._apercu.windowTitle(), self)
            self._dock_apercu.setObjectName("apercu")
            self._dock_apercu.setWidget(self._apercu)
            self._apercu.windowTitleChanged.connect(self._dock_apercu.setWindowTitle)
            self.addDockWidget(Qt.RightDockWidgetArea, self._dock_apercu)
        self._apercu.montrer(chemin)
        self._dock_apercu.show()
        self._dock_apercu.raise_()
        return self._apercu.chemin

    def _choisir_une_page(self, dossier):
        """QFileDialog ; le banc le remplace."""
        return QFileDialog.getOpenFileName(self, "Page à prévisualiser", dossier,
                                           apercu.FILTRE)[0]

    def ouvrir_l_historique(self):
        """[CLA-7] point 3 : les conversations de tous les dossiers, avec recherche ; la
        choisie se rouvre dans son dossier (`claude -r <id>`). Rend la session ouverte."""
        dossiers = self.dossiers_proposes()
        dialogue = historique.DialogueHistorique(parent=self, charger=lambda: historique.conversations(
            dossiers=dossiers, cache=historique.FICHIER_CACHE))
        try:
            if not self._executer_le_dialogue(dialogue):     # 0 = Rejected
                return None
            choisie = dialogue.choisie()
        finally:
            dialogue.deleteLater()
        if choisie is None:
            return None
        return self.ouvrir_session(choisie["dossier"], conversation=choisie["id"])

    @staticmethod
    def _executer_le_dialogue(dialogue):
        """`exec_` ; le banc le remplace (pas de boucle modale offscreen)."""
        return dialogue.exec_()

    def _choisir_un_autre_dossier(self):
        dossier = QFileDialog.getExistingDirectory(self, "Dossier de la nouvelle session",
                                                   self._dossier)
        if dossier:
            if filtre_depots.est_masque(dossier, self._masques):
                # [CLA-46] choisi a la main : on veut le voir, il est recoche.
                self.poser_masques(self._masques - {filtre_depots.normaliser(dossier)})
            self.ouvrir_session(dossier)

    # ------------------------------------------------------------------ menu de Dolphin

    def ecouter(self):
        """Recoit les quatre entrees du menu de Dolphin (cf. `demande_du_menu`).

        DEMANDE (11/10/2026) : « les entrée du menu contextuel d'un dossier "Nouveau Claude"
        et "Reprendre Claude" peuvent ouvrir un nouvel onglet dans Claude Dock ? », puis
        « fait le maintenant ». Une ligne par demande, reponse `ok` ou `refus [raison]` ;
        `claude_dolphin.sh` l'envoie par socat, affiche la raison d'un refus qui en porte
        une, lance un dock (`--menu`) quand personne ne repond, sa Konsole sur un `refus` nu. Faux
        si un autre dock ecoute deja : c'est lui qui sert.
        """
        # REPRISE DU CANAL (30/11/2026) : un dock qui n'ecoute pas re-essaie toutes les 5 s, et
        # prend le canal des que celui qui le tenait se ferme (QLocalServer efface alors le
        # socket). Avant, `ecouter` n'etait tente qu'UNE fois, au demarrage : le dock du 29/11
        # 21:31 n'avait plus de canal le 30/11 (aucun socket, un seul dock vivant), et « Nouvelle
        # session Opus » de Dolphin, sans reponse, ouvrait une session dans un SECOND dock.
        # Le minuteur tourne en permanence (un os.path.exists toutes les 5 s) : il rattrape aussi
        # le socket EFFACE sous un dock qui ecoute encore - le dock ecoute alors dans le vide.
        if getattr(self, "_reprise_canal", None) is None:
            self._reprise_canal = QTimer(self)
            self._reprise_canal.setInterval(5000)
            self._reprise_canal.timeout.connect(self.ecouter)
            self._reprise_canal.start()
        chemin = chemin_du_canal()
        serveur = getattr(self, "_serveur", None)
        if serveur is not None and serveur.isListening():
            if os.path.exists(chemin):
                return True
            serveur.close()
        sonde = QLocalSocket(self)
        sonde.connectToServer(chemin)
        if sonde.waitForConnected(200):
            sonde.abort()
            return False
        QLocalServer.removeServer(chemin)   # socket orphelin d'un dock mort
        if serveur is None:
            self._serveur = QLocalServer(self)
            self._serveur.newConnection.connect(self._accepter)
        return self._serveur.listen(chemin)

    def _accepter(self):
        while self._serveur.hasPendingConnections():
            client = self._serveur.nextPendingConnection()
            client.readyRead.connect(lambda c=client: self._lire_demande(c))
            client.disconnected.connect(client.deleteLater)

    def _lire_demande(self, client):
        if not client.canReadLine():
            return
        ligne = bytes(client.readLine()).decode("utf-8", "replace")
        # Reponse AVANT d'ouvrir l'onglet (12/11/2026). Elle partait apres `ouvrir_session`,
        # synchrone et lent a 19 vues : claude_dolphin.sh, sans reponse dans son delai, lancait
        # un second dock pendant que celui-ci ouvrait quand meme la session - deux sessions.
        # Ce qui peut refuser se decide ici, vite (`refus_du_menu`) ; l'ouverture suit, differee.
        refus = self.refus_du_menu(ligne)
        client.write(((refus or "ok") + "\n").encode("utf-8"))
        client.flush()
        client.disconnectFromServer()
        if refus is None:
            QTimer.singleShot(0, lambda: self._servir_le_menu(ligne))

    def _servir_le_menu(self, ligne):
        """L'ouverture differee de `_lire_demande` : le « ok » est deja parti, un refus tardif
        (session devenue vivante entre-temps) ne peut plus que s'afficher ici."""
        reponse = self.demande_du_menu(ligne)
        if reponse.startswith("refus "):
            QMessageBox.warning(self, "Claude", reponse[len("refus "):])

    def refus_du_menu(self, ligne):
        """Ce que `demande_du_menu` refuserait, sans rien ouvrir : `refus [raison]`, ou None."""
        champs = ligne.rstrip("\n").split("\t")
        mode, dossier = (champs + ["", ""])[:2]
        session = champs[2].strip() if len(champs) > 2 else ""
        if mode not in ("lancer", "reprendre", "superviseur") or not os.path.isdir(dossier):
            return "refus"
        if not self._moteur:
            return "refus"      # sans moteur, ouvrir_session rendrait None : la Konsole relaie
        if session and session not in [c for c, _d in self._conversations.values()] \
                and session in usage.sessions_vivantes():
            return ("refus le superviseur de %s (%s) est déjà ouvert dans une autre "
                    "fenêtre" % (self._nom_du_depot(dossier), session))
        return None

    def demande_du_menu(self, ligne):
        """Une entree du menu de Dolphin (06/11/2026) ; rend `ok`, `refus` (la Konsole prend
        le relais) ou `refus <raison>` (montree a l'utilisateur, pas de Konsole).

        `reprendre<TAB>dossier` : « Reprendre une session », le selecteur et son bandeau.
        `lancer<TAB>dossier` : « Nouvelle session Opus ».
        `superviseur<TAB>dossier` : « Nouveau superviseur Fable », session « Superviseur
        <depot> », onglet « Superviseur : <depot> » (memes options que le bouton du bandeau).
        `reprendre<TAB>dossier<TAB>session_id` : « Reprendre superviseur Fable » - la
        derniere session nommee « Superviseur <depot> » de ce dossier, que claude_dolphin.sh
        a cherchee (`claude -r <nom>` est ambigu, cf. `demande_de_session`). Deja dans un
        onglet de ce dock : cet onglet passe devant ; portee par une instance vivante
        ailleurs : refus, deux mains n'ecrivent pas le meme transcript.
        """
        champs = ligne.rstrip("\n").split("\t")
        mode, dossier = (champs + ["", ""])[:2]
        session = champs[2].strip() if len(champs) > 2 else ""
        if mode not in ("lancer", "reprendre", "superviseur") or not os.path.isdir(dossier):
            return "refus"
        depot = self._nom_du_depot(dossier)
        if session:
            for vue, (conversation, _d) in self._conversations.items():
                if conversation == session:
                    self.activer_session(self._identifiants[vue])
                    self._se_montrer()
                    return "ok"
            refus = self.refus_du_menu(ligne)
            if refus:
                return refus
            vue = self.ouvrir_session(dossier, conversation=session,
                                      nom="Superviseur")
        elif mode == "superviseur":
            vue = self.ouvrir_session(dossier, nouvelle=True, nom="Superviseur",
                                      options=self.OPTIONS_SUPERVISEUR.format(depot=depot))
        else:
            vue = self.ouvrir_session(dossier, nouvelle=(mode == "lancer"),
                                      options=self.OPTIONS_OPUS if mode == "lancer" else "")
        if vue is None:
            return "refus"
        self._se_montrer()
        return "ok"

    # ------------------------------------------------------------------ demandes des sessions

    def demande_de_session(self, ligne):
        """Une demande deposee dans le registre par une session (claude-dock.sh) ; rend la
        reponse, « ok ... » ou « refus <raison> ».

        `lancer<TAB>dossier<TAB>nom<TAB>modele<TAB>message` : un onglet neuf dans `dossier`,
        session nommee `nom` (`-n`), sur `modele` (`--model`, vide : celui par defaut), dont
        `message` est le premier message (vide : aucun) - un WORKER ouvert par le Superviseur
        (utilisateur, 23/10/2026 : autant qu'il y a de taches independantes, pas de plafond).
        Le dock le rouvre au prochain lancement comme toute session, et ne se montre pas :
        l'utilisateur n'a rien demande, lui.
        `fermer<TAB>session_id` : la croix de l'onglet qui tient cette conversation - un
        worker qui a rendu ; refus si aucun onglet de ce dock ne la tient (pas encore vue
        par claude-statusline, ou ouverte ailleurs).
        `reprendre<TAB>dossier<TAB>session_id<TAB>nom<TAB>message` : un onglet qui rouvre
        cette conversation par `claude -r <session_id> [message]` - un worker ferme par
        `fermer` et a relancer (utilisateur, 24/10/2026 : « permettre une reprise par le
        superviseur d'une session »). L'identifiant complet et non le nom : `claude -r <nom>`
        est ambigu des qu'un nom a servi deux fois. `nom` ne fait que titrer l'onglet ; refus
        si un onglet de ce dock tient deja cette conversation. Comme `lancer`, sans se montrer.
        """
        champs = ligne.rstrip("\n").split("\t")
        mode = champs[0]
        if mode == "lancer":
            # 6e champ facultatif (08/11/2026) : `claude --effort <niveau>`, workers mecaniques.
            dossier, nom, modele, message, effort = (champs[1:] + [""] * 5)[:5]
            if not os.path.isdir(dossier):
                return "refus dossier introuvable : %s" % dossier
            if not nom.strip():
                return "refus nom de session vide"
            options = []
            if modele:
                options += ["--model", shlex.quote(modele)]
            if effort:
                options += ["--effort", shlex.quote(effort)]
            options += ["-n", shlex.quote(nom)]
            if message:
                options.append(shlex.quote(message))
            if self.ouvrir_session(dossier, nouvelle=True, options=" ".join(options),
                                   nom=nom, geste=False) is None:
                return "refus le dock ne peut pas ouvrir de session"
            return "ok %s" % nom
        if mode == "reprendre":
            dossier, session, nom, message = (champs[1:] + ["", "", "", ""])[:4]
            if not os.path.isdir(dossier):
                return "refus dossier introuvable : %s" % dossier
            if not session.strip():
                return "refus session_id vide"
            if any(c == session for c, _d in self._conversations.values()):
                return "refus la session %s est deja ouverte dans ce dock" % session
            if self.ouvrir_session(dossier, conversation=session, nom=nom or None,
                                   options=shlex.quote(message) if message else "",
                                   geste=False) is None:
                return "refus le dock ne peut pas ouvrir de session"
            return "ok %s" % session
        if mode == "fermer":
            session = champs[1] if len(champs) > 1 else ""
            for vue, (conversation, _dossier) in list(self._conversations.items()):
                if conversation == session:
                    self._fermer_session(vue)
                    return "ok %s" % session
            return "refus aucun onglet de ce dock ne tient la session %s" % session
        if mode == "relever":
            session, message = (champs[1:] + ["", ""])[:2]
            if not message.strip():
                return "refus message de releve vide"
            for vue, (conversation, _dossier) in list(self._conversations.items()):
                if conversation == session:
                    self._relever(vue, session, message)
                    return "ok %s" % session
            return "refus aucun onglet de ce dock ne tient la session %s" % session
        return "refus demande inconnue : %s" % mode

    # Releve d'un Superviseur DANS SON ONGLET (21/11/2026, le professeur : « je préférerais qu'en
    # fait le relais il se fasse dans le même onglet que le superviseur initial » - l'onglet en
    # haut a gauche reste le Superviseur). `relever<TAB>session_id<TAB>message` : le dock tape
    # `/clear` dans l'onglet qui tient cette session, puis, la session NEUVE demarree, le premier
    # message du successeur. Documente (code.claude.com/docs, commands.md et sessions.md) : une
    # commande tapee pendant un tour est MISE EN FILE et jouee a la fin du tour - le Superviseur
    # peut donc demander sa releve depuis son dernier Bash ; /clear sans argument GARDE le nom
    # pose par -n ou /rename (avec un argument, il nommerait l'ANCIENNE session). Le message, lui,
    # ne se tape qu'apres : un message en file part des la fin des outils en cours, il entrerait
    # dans l'ancienne conversation.
    # Signal du « apres » : le hook SessionStart (sans matcher, donc aussi source=clear) de
    # claude-usage-hook.py ecrit le NOUVEAU session_id dans usage-<pid>, sous le CU_PANE de cet
    # onglet ; le dock le lit toutes les SONDE_RELEVE ms. Remplace un premier jet « 5 s sans
    # sortie » (relecture du 21/11 au soir : un tour muet 5 s, une boite de permission, et le
    # message partait dans l'ancienne conversation, emporte ensuite par /clear, sans rattrapage).
    # Ce qu'il attrape A TORT : rien de connu - un autre changement de session dans cet onglet
    # pendant l'attente supposerait un second /clear. Ce qu'il rate : le hook absent ou en echec
    # - abandon au bout de PLAFOND_RELEVE, l'onglet reste vide sur la session neuve (le message
    # se tape alors a la main).
    SONDE_RELEVE = 500
    APRES_DEMARRAGE = 1500
    PLAFOND_RELEVE = 30 * 60 * 1000

    def _relever(self, vue, ancienne, message):
        onglet = str(self._identifiants.get(vue, ""))
        vue.envoyer("/clear")
        sonde = QTimer(vue)
        sonde.setInterval(self.SONDE_RELEVE)
        debut = time.monotonic()

        def sonder():
            neuve = usage.sessions_par_onglet().get(onglet, ("", ""))[0]
            if neuve and neuve != ancienne:
                sonde.stop()
                self._conversations[vue] = (neuve, self._conversations.get(vue, ("", ""))[1])
                self._differer(vue, self.APRES_DEMARRAGE,
                               lambda: self._taper_et_verifier(vue, message))
            elif (time.monotonic() - debut) * 1000 > self.PLAFOND_RELEVE:
                sonde.stop()

        sonde.timeout.connect(sonder)

        def valider_clear():
            vue.envoyer("\r")
            sonde.start()

        self._differer(vue, self.PAUSE_VALIDATION_DICTEE, valider_clear)

    # Verification de l'envoi (30/11/2026) : 4 releves sur 124 (21-30/11) ont laisse le message
    # DANS la zone de saisie - le CR tape 300 ms apres le texte perdu, ou devenu saut de ligne
    # (transcript 186d9fbd : quatre messages colles puis « \n\n\n\n »), le Superviseur neuf
    # muet jusqu'a une notification de tache 12 a 69 min plus tard. Cause probable, non
    # prouvee : machine chargee, Claude Code traite encore le texte comme un collage a
    # l'arrivee du CR. Temoin d'envoi : le hook UserPromptSubmit (claude-usage-hook.py) reecrit
    # CU_HORODATAGE de cet onglet a l'envoi - le meme registre que la sonde du /clear. Toujours
    # celui d'avant la frappe VERIF_ENVOI ms apres le CR : CR retape, RELANCES_ENVOI fois au
    # plus. Ecarte : le titre de l'onglet (temoin anime de Claude Code) - affichage, pas
    # evenement. Ce qu'il attrape A TORT : un hook UserPromptSubmit qui echoue (CR sur saisie
    # vide, sans effet). Ce qu'il rate : rien de connu.
    VERIF_ENVOI = 2000
    RELANCES_ENVOI = 5

    def _taper_et_verifier(self, vue, message):
        onglet = str(self._identifiants.get(vue, ""))
        avant = usage.horodatages_par_onglet().get(onglet, 0)
        self._taper_la_dictee(vue, message, valider=True, geste=False)   # releve automatique (relecture 5, M1)
        self._verifier_envoi(vue, onglet, avant, self.RELANCES_ENVOI)

    def _verifier_envoi(self, vue, onglet, avant, reste):
        def verifier():
            if reste <= 0 or vue not in self._vues \
                    or usage.horodatages_par_onglet().get(onglet, 0) > avant:
                return
            vue.envoyer("\r")
            self._verifier_envoi(vue, onglet, avant, reste - 1)

        self._differer(vue, self.PAUSE_VALIDATION_DICTEE + self.VERIF_ENVOI, verifier)

    @staticmethod
    def _nom_du_depot(dossier):
        return os.path.basename((dossier or "").rstrip("/")) or "/"

    def _se_montrer(self):
        if self.isMinimized():
            self.showNormal()
        # Sous Wayland, raise_/activateWindow de Qt sont sans effet : seul kdotool (KWin)
        # passe au premier plan une fenetre que l'utilisateur n'a pas cliquee.
        QProcess.startDetached("kdotool", ["search", "--class", "claude-dock",
                                           "windowactivate"])

    # ------------------------------------------------------------------ titre de fenetre

    def _fabriquer_boutons_de_titre(self, parent):
        """([revue], [parole][dictee], [reduire][agrandir][fermer]) pour `parent` (le coin des
        onglets ou la mosaique) : [+][grille] a gauche, puis la revue des changements, les
        interrupteurs vocaux, les boutons de fenetre a droite de tout (demandes du 11/10/2026).
        Sans spyder_window_controls, la barre de titre du systeme est gardee, et la derniere
        liste est vide."""
        revue = QToolButton(parent)
        revue.setIcon(self._icone("mdi.source-commit"))
        revue.setAutoRaise(True)
        # Sans focus : en mosaique, c'est la vue qui a le clavier qui designe la session.
        revue.setFocusPolicy(Qt.NoFocus)
        revue.setToolTip("Revoir les changements de cette session (TortoiseHg)")
        revue.clicked.connect(lambda *_ignore, b=revue: self.revoir_les_changements(b))
        page = QToolButton(parent)
        page.setIcon(self._icone("mdi.web"))
        page.setAutoRaise(True)
        page.setFocusPolicy(Qt.NoFocus)
        page.setToolTip("Aperçu d'une page locale, rechargée à chaque modification")
        page.clicked.connect(lambda *_ignore: self.ouvrir_un_apercu())
        de_fenetre = []
        if ResizeGrips is not None:
            de_fenetre = [
                self._bouton_de_fenetre(parent, "min", self.showMinimized, "Réduire"),
                self._bouton_de_fenetre(parent, "max", self._basculer_agrandi,
                                        "Agrandir / restaurer"),
                self._bouton_de_fenetre(parent, "close", self.close, "Fermer",
                                        cercle=self.CERCLE_FERMER, glyphe_survol="white")]
            self._boutons_max.append(de_fenetre[1])
        son = QToolButton(parent)
        son.setAutoRaise(True)
        son.clicked.connect(lambda *_ignore: self.basculer_le_son())
        son.setContextMenuPolicy(Qt.CustomContextMenu)
        son.customContextMenuRequested.connect(lambda *_ignore: self.changer_la_forme())
        self._boutons_son.append(son)
        return [revue, page], [son], de_fenetre

    # ------------------------------------------------------------------ revue des changements

    def vue_courante(self):
        """La session que designe l'interface : l'onglet courant ; en mosaique, la vue qui a
        le clavier (`self.focusWidget()`, comme `_repartir_les_cadres`), None sans elle."""
        if not self._en_mosaique:
            return self._vue_a(self._onglets.currentIndex())
        actif = self.focusWidget()
        for vue in self._vues:
            if actif is not None and (vue is actif or vue.isAncestorOf(actif)):
                return vue
        return None

    @staticmethod
    def depot_mercurial(dossier):
        """La racine du depot Mercurial qui contient `dossier` (lui ou un parent), ou None."""
        if not dossier:
            return None
        courant = os.path.abspath(dossier)
        while True:
            if os.path.isdir(os.path.join(courant, ".hg")):
                return courant
            parent = os.path.dirname(courant)
            if parent == courant:
                return None
            courant = parent

    def programme_thg(self):
        """Le premier de PROGRAMMES_THG qui existe. Les shims de pyenv sont ecartes : le dock
        tourne sous PYENV_VERSION=SmartPythonEditor, ou un shim `thg` (venv TortoiseHg
        d'UbuntuStudio) repondrait « command not found » au lieu de lancer quoi que ce soit."""
        chemin = os.pathsep.join(entree for entree in os.environ.get("PATH", "").split(os.pathsep)
                                 if not entree.rstrip("/").endswith("/shims"))
        for programme in self.PROGRAMMES_THG:
            # Un chemin (« ~/.scripts/thg.sh ») est pris tel quel par `which`, s'il est executable.
            trouve = shutil.which(os.path.expanduser(programme), path=chemin)
            if trouve:
                return trouve
        return None

    def revoir_les_changements(self, ancre=None):
        """Le bouton de revue : `thg commit` sur le depot de la session courante, detache
        (il survit au dock). Rend le depot ouvert, ou le motif du refus, montre en infobulle
        sous `ancre` : sans session, hors d'un depot Mercurial, sans TortoiseHg."""
        vue = self.vue_courante()
        dossier = self._dossiers.get(vue) if vue is not None else None
        depot = self.depot_mercurial(dossier)
        programme = self.programme_thg()
        if vue is None:
            refus = "Aucune session désignée : cliquez d'abord dans un terminal."
        elif depot is None:
            refus = "Pas de dépôt Mercurial dans %s ni au-dessus." % dossier
        elif programme is None:
            refus = "TortoiseHg introuvable (ni thg, ni ~/.scripts/thg.sh)."
        else:
            lance = self._demarrer_detache(programme, ["-R", depot, "commit"], depot)
            if lance[0] if isinstance(lance, tuple) else lance:   # PySide6 : (ok, pid)
                return depot
            refus = "Impossible de lancer %s." % programme
        if ancre is not None:
            QToolTip.showText(ancre.mapToGlobal(ancre.rect().bottomLeft()), refus, ancre)
        return refus

    @staticmethod
    def _demarrer_detache(programme, arguments, dossier):
        """QProcess.startDetached ; le banc le remplace, pour ne jamais ouvrir TortoiseHg."""
        return QProcess.startDetached(programme, arguments, dossier)

    def _couleurs_de_fenetre(self):
        """(glyphe, rond de survol) : ICON_1 et COLOR_BACKGROUND_5, ceux que
        spyder_window_controls prend dans SmartPythonEditor."""
        palette = self._theme and self._theme["palette"]
        return (self._couleur_icones or self.palette().windowText().color().name(),
                getattr(palette, "COLOR_BACKGROUND_5", "#54687A"))

    def _bouton_de_fenetre(self, parent, genre, rappel, infobulle, cercle=None,
                           glyphe_survol=None):
        glyphe, gris = self._couleurs_de_fenetre()
        bouton = HoverButton(glyph_icon(genre, glyphe),
                             hover_icon(genre, glyphe_survol or glyphe, cercle or gris), parent)
        bouton.setIconSize(QSize(self.BOITE_BOUTON_FENETRE, self.BOITE_BOUTON_FENETRE))
        bouton.setAutoRaise(True)
        bouton.setStyleSheet(self.STYLE_BOUTON_FENETRE)
        bouton.setFocusPolicy(Qt.NoFocus)
        bouton.setToolTip(infobulle)
        # `clicked` passe un booleen : il ne doit atteindre aucun parametre du rappel.
        bouton.clicked.connect(lambda *_ignore: rappel())
        return bouton

    def _basculer_agrandi(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def changeEvent(self, evenement):  # noqa: N802 - API Qt
        """L'icone agrandir / restaurer suit l'etat reel : il change aussi par le
        double-clic, par KWin (raccourci, bord d'ecran) et par `restoreGeometry`."""
        super().changeEvent(evenement)
        if evenement.type() == QEvent.WindowStateChange and self._boutons_max:
            genre = "restore" if self.isMaximized() else "max"
            glyphe, gris = self._couleurs_de_fenetre()
            for bouton in self._boutons_max:
                bouton.set_icons(glyph_icon(genre, glyphe), hover_icon(genre, glyphe, gris))

    def mousePressEvent(self, evenement):  # noqa: N802 - API Qt
        """Sans barre de titre, on deplace la fenetre par les vides de la barre d'onglets,
        du coin et du bandeau : les clics que leurs widgets ignorent remontent jusqu'ici."""
        if (ResizeGrips is not None and evenement.button() == Qt.LeftButton
                and self.windowHandle() is not None
                and self.windowHandle().startSystemMove()):
            evenement.accept()
            return
        super().mousePressEvent(evenement)

    def mouseDoubleClickEvent(self, evenement):  # noqa: N802 - API Qt
        if ResizeGrips is not None and evenement.button() == Qt.LeftButton:
            self._basculer_agrandi()
            evenement.accept()
            return
        super().mouseDoubleClickEvent(evenement)

    # ------------------------------------------------------------------ parole et dictee

    @staticmethod
    def etat_vocal():
        """{"parole": "voix"|"voix-msbc"|"cloche"|"muet", "sortie": "voix"|"voix-msbc"|"cloche",
        "dictee": bool}, lu dans le registre partage. `sortie` est celle que le silence garde et
        qu'un clic retablira ([CLA-35]) : `parole` vaut "muet" en silence, `sortie` jamais.
        voix-active est l'interrupteur maitre de claude-voix.sh ; chaque moitie s'y coupe par
        un temoin a part (`--dictee off` -> dictee-coupee), sons-coupes est le silence total.
        ⚠ L'etat sonore est le MEME calcul que mode_son() de claude-voix.sh, refait ici parce
        que ce sondage tourne toutes les 500 ms (un fork de bash a ce rythme est exclu) ;
        test_claude_dock.sh compare les deux sur les 16 combinaisons. Changer l'un = l'autre."""
        dossier = etat_instances.dossier_etat()
        present = lambda nom: os.path.exists(os.path.join(dossier, nom))
        actif = present("voix-active")
        if actif and not present("parole-coupee"):
            sortie = "voix-msbc" if present("voix-msbc") else "voix"
        else:
            sortie = "cloche"
        son = "muet" if present("sons-coupes") else sortie
        return {"parole": son, "sortie": sortie,
                "dictee": actif and not present("dictee-coupee")}

    def basculer_le_son(self):
        """Le clic : tout le son, micro compris <-> silence total. Par claude-voix.sh, jamais en
        ecrivant le registre ici : couper doit aussi faire taire la voix en cours et fermer
        le micro, et tous les autres lecteurs du registre passent deja par lui."""
        QProcess.startDetached(self._script_voix, ["--son-mode", "bascule"])

    def changer_la_forme(self):
        """Le clic droit ([CLA-89], le professeur, 20/12/2026 13:25 : « un clic droit passe de
        cloche a telephone ») : cloche <-> telephone, barre ou non garde ; seul chemin vers la
        cloche depuis que Meta+M ouvre et ferme le telephone (accord du professeur, meme jour)."""
        QProcess.startDetached(self._script_voix, ["--son-mode", "forme"])

    def _rafraichir_vocal(self):
        etat = self.etat_vocal()
        if etat == self._etat_vocal:
            return
        self._etat_vocal = etat
        icone, barree, phrase = self.SORTIES_SON[etat["sortie"]]
        muet = etat["parole"] == "muet"
        if muet:
            infobulle = "Sons coupés : ni voix, ni bips, ni micro.\nClic : rétablir (" + phrase + ")."
        else:
            infobulle = "Son : " + phrase + ".\nClic : tout couper."
        if etat["sortie"] != "cloche" and not etat["dictee"]:
            infobulle += "\nDictée coupée à part : couper puis rétablir la rallume."
        infobulle += ("\nClic droit : cloche (bips) ou téléphone (voix et micro)."
                      "\nMeta+M : ouvre le téléphone, ou le ferme s'il est ouvert.")
        for bouton in self._boutons_son:
            bouton.setIcon(self._icone(barree if muet else icone))
            bouton.setToolTip(infobulle)

    def _icone(self, nom, **options):
        """Les MEMES icones que le panneau dans Spyder (main_widget : `mdi.view-grid`
        plein, `mdi.tab` retournee), a sa couleur."""
        if self._couleur_icones is not None:
            options["color"] = self._couleur_icones
        return qta.icon(nom, **options)

    def _ajouter_onglet(self, vue):
        """Un onglet pour `vue`, avec sa croix. Rend son index.

        La croix est refaite a chaque ajout : `removeTab` (passage en mosaique) detruit les
        boutons de l'onglet retire.

        L'onglet porte un EMPLACEMENT, pas la vue (12/11/2026, « ne pas toucher aux fenetres
        en vue onglet tant qu'on ne les rouvre pas ») : une vue qui a sa cellule y reste, et
        n'en sort que le temps d'etre l'onglet courant (`_suivre_l_onglet_courant`). Sans
        cellule (aucune mosaique encore construite, session neuve), l'emplacement est sa
        place a demeure.
        """
        titre = self._titre_affiche(vue)
        emplacement = self._emplacements.get(vue)
        if emplacement is None:
            emplacement = QWidget(self._onglets)
            emplacement.vue_claude = vue
            pile = QVBoxLayout(emplacement)
            pile.setContentsMargins(0, 0, 0, 0)
            pile.setSpacing(0)
            self._emplacements[vue] = emplacement
        if self._mosaique.cellule_de(vue) is None and vue.parentWidget() is not emplacement:
            emplacement.layout().addWidget(vue)
            vue.show()
        index = self._par_le_code(self._onglets.addTab, emplacement, titre or "Claude")
        self._onglets.setTabToolTip(index, self._titres.get(vue, ""))
        if self._est_masquee(vue):                  # [CLA-46]
            self._onglets.tabBar().setTabVisible(index, False)
        self._onglets.tabBar().setTabButton(
            index, QTabBar.RightSide,
            CroixDOnglet(self._onglets.tabBar(), self._fermer_par_croix,
                         self._icone("mdi.close"),
                         self._theme and self._theme["palette"].COLOR_BACKGROUND_6))
        return index

    def _fermer_par_croix(self, croix):
        barre = self._onglets.tabBar()
        for index in range(barre.count()):
            if barre.tabButton(index, QTabBar.RightSide) is croix:
                self._fermer_session(self._vue_a(index))
                return

    # ------------------------------------------------------------------ emplacements

    def _vue_a(self, index):
        """La vue de l'onglet `index` (son emplacement la designe) ; None hors limites ou
        pour l'onglet d'etat vide."""
        return getattr(self._onglets.widget(index), "vue_claude", None)

    def aller_a_l_onglet_voisin(self, pas):
        """[CLA-109] Clavier a la session voisine (`pas` : -1 ou 1), dans l'ordre des onglets
        ou des cellules ; en boucle, sans les depots masques."""
        vues = self._vues_affichees()
        if not vues:
            return
        actuelle = self._vue_qui_a_le_clavier()
        vue = vues[(vues.index(actuelle) + pas) % len(vues)] if actuelle in vues else vues[0]
        if not self._en_mosaique:
            self._onglets.setCurrentIndex(self._onglet_de(vue))
        vue.setFocus()

    def aller_a_la_rangee_voisine(self, pas):
        """[CLA-110] Mosaique : clavier a la cellule du dessus (-1) ou du dessous (1)."""
        vue = self._mosaique.vue_de_la_rangee_voisine(self._vue_qui_a_le_clavier(), pas)
        if vue is not None:
            vue.setFocus()

    def _onglet_de(self, vue):
        emplacement = self._emplacements.get(vue)
        return -1 if emplacement is None else self._onglets.indexOf(emplacement)

    def _suivre_l_onglet_courant(self, index):
        """`currentChanged` : la vue montree retourne dans sa cellule (cachee), celle du
        nouvel onglet en est empruntee. Seules les vues ainsi affichees changent de parent
        et de taille ; les autres ne bougent pas d'un aller-retour avec la mosaique.

        Qt a deja change de page quand ce signal arrive : si le clavier etait dans
        l'ancienne vue, il l'a pose sur le nouvel emplacement, encore vide - il passe a la
        vue empruntee."""
        if self._en_mosaique:
            return
        vue = self._vue_a(index)
        if vue is not None and vue is self._empruntee:
            return
        ancienne = self._empruntee
        clavier = self.focusWidget()
        suivre = clavier is not None and (
            clavier is self._emplacements.get(vue)
            or (ancienne is not None and (clavier is ancienne or ancienne.isAncestorOf(clavier))))
        self._rendre_l_empruntee()
        if vue is not None:
            self._emprunter(vue)
            if suivre:
                vue.setFocus()

    def _emprunter(self, vue):
        """`vue` dans son emplacement, sortie de sa cellule s'il y en a une. Son cadre (gris
        ou bleu, coin) est remis a jour par `_appliquer_cadre`, que `currentChanged` appelle
        juste apres : les vues cachees ne sont jamais touchees."""
        emplacement = self._emplacements.get(vue)
        if emplacement is None:
            return
        cellule = self._mosaique.cellule_de(vue)
        if cellule is not None:
            cellule.preter_la_vue()
        if vue.parentWidget() is not emplacement:
            emplacement.layout().addWidget(vue)
            vue.show()
        self._empruntee = vue

    def _rendre_l_empruntee(self):
        """La vue empruntee retourne dans sa cellule ; sans cellule, elle reste dans son
        emplacement, cache par la pile des onglets."""
        vue, self._empruntee = self._empruntee, None
        if vue is None:
            return
        cellule = self._mosaique.cellule_de(vue)
        if cellule is not None:
            emplacement = self._emplacements.get(vue)
            if emplacement is not None:
                emplacement.layout().removeWidget(vue)
            cellule.reprendre_la_vue()

    def _fermer_session(self, vue):
        """Croix d'onglet ou de cellule : on ARRETE, `_session_terminee` fait le reste."""
        if vue is not None and hasattr(vue, "arreter"):
            vue.arreter()

    def _commande_est_le_selecteur(self):
        return bool({"-r", "--resume"} & set(self.commande_claude().split()))

    def _commande_nouvelle_session(self, options):
        mots = [m for m in self.commande_claude().split()
                if m not in ("-r", "--resume")] or ["claude"]
        return " ".join(mots + options.split())

    def _poser_bandeau(self, vue):
        """Les boutons de nouvelle session au-dessus du selecteur `claude -r`."""
        if not self._commande_est_le_selecteur():
            return
        bandeau = QWidget(vue)
        pile = QVBoxLayout(bandeau)
        pile.setContentsMargins(0, 0, 0, 0)
        for libelle, options in self.NOUVELLES_SESSIONS:
            bouton = QPushButton(libelle, bandeau)
            bouton.clicked.connect(
                lambda checked=False, v=vue, o=options: self._nouvelle_session(v, o))
            pile.addWidget(bouton)
        bandeau.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        vue.layout().insertWidget(0, bandeau)
        self._bandeaux[vue] = bandeau

    def _lancer(self, vue, commande):
        if vue not in self._calmes:
            self._voiler(vue)
        vue.envoyer("clear; " + commande + "\n")

    @staticmethod
    def _ecran(vue):
        disposition = vue.layout()
        return disposition.itemAt(disposition.count() - 1).widget()

    def _voiler(self, vue):
        ecran = self._ecran(vue)
        effet = QGraphicsOpacityEffect(ecran)
        effet.setOpacity(0)
        ecran.setGraphicsEffect(effet)
        calme = QTimer(self)
        calme.setSingleShot(True)
        calme.setInterval(self.DELAI_CALME)
        calme.timeout.connect(lambda v=vue: self._fin_du_calme(v))
        self._calmes[vue] = calme
        self._differer(vue, self.PLAFOND_VOILE, lambda v=vue, c=calme: self._lever_si_meme(v, c))

    def _relancer_calme(self, vue):
        calme = self._calmes.get(vue)
        if calme is not None and calme.isActive():
            calme.start()

    def _lever_si_meme(self, vue, calme):
        """Le plafond d'un voile, pas celui d'un voile precedent deja leve (selecteur puis
        session choisie avant 10 s : la mesure se serait vue)."""
        if self._calmes.get(vue) is calme:
            self._lever_voile(vue)

    def _fin_du_calme(self, vue):
        """Claude a fini de dessiner : la barre mesure l'etendue, ENCORE voilee, puis le voile
        tombe (cf. BarreDefilementEmulee.mesurer). Jamais dans le selecteur : ses PgUp y
        deplaceraient la selection."""
        barre = vue.findChild(BarreDefilementEmulee)
        if barre is None or vue in self._bandeaux:
            self._lever_voile(vue)
            return
        # plafond neuf, compte d'ici : celui de _voiler, chargement de Claude compris,
        # tomberait en pleine mesure. Le jeton, jamais demarre,
        # n'est pas relance par la sortie de la mesure.
        ancien = self._calmes.pop(vue, None)
        if ancien is not None:
            ancien.stop()
            ancien.deleteLater()
        self._calmes[vue] = jeton = QTimer(self)
        self._differer(vue, self.PLAFOND_VOILE, lambda v=vue, c=jeton: self._lever_si_meme(v, c))
        barre.mesurer(lambda v=vue: self._lever_voile(v))

    def _lever_voile(self, vue):
        calme = self._calmes.pop(vue, None)
        if calme is not None:
            calme.stop()
            calme.deleteLater()
        try:
            self._ecran(vue).setGraphicsEffect(None)
        except RuntimeError:
            pass

    def _suivre_titre(self, vue, texte):
        pid_shell = vue.pid_shell()
        if pid_shell <= 0 or vue.pid_premier_plan() == pid_shell:
            return
        calme = self._calmes.get(vue)
        if calme is not None:
            calme.start()
        if texte != self.TITRE_SELECTEUR:
            if vue in self._bandeaux and vue not in self._calmes:
                self._voiler(vue)       # session choisie dans le selecteur : sa mesure, voilee
                self._calmes[vue].start()
            self._retirer_bandeau(vue)

    def _retirer_bandeau(self, vue):
        bandeau = self._bandeaux.pop(vue, None)
        if bandeau is not None:
            bandeau.setParent(None)
            bandeau.deleteLater()

    def _nouvelle_session(self, vue, options=""):
        """Un bouton du bandeau : `options` s'ajoutent a `claude`, `{depot}` y vaut le nom
        du dossier de l'onglet (cf. `NOUVELLES_SESSIONS`)."""
        options = options.format(depot=self._nom_du_depot(self._dossiers.get(vue)
                                                           or self._dossier))
        self._retirer_bandeau(vue)
        self._voiler(vue)
        vue.envoyer("\x1b")
        minuteur = QTimer(self)
        minuteur.setInterval(self.PERIODE_RELANCE)
        minuteur.timeout.connect(lambda v=vue: self._relancer_si_prete(v))
        self._relances[vue] = [minuteur, 0, options]
        minuteur.start()

    def _relancer_si_prete(self, vue):
        suivi = self._relances.get(vue)
        if suivi is None:
            return
        pid_shell = vue.pid_shell()
        if pid_shell > 0 and vue.pid_premier_plan() == pid_shell:
            self._arreter_relance(vue)
            self._lancer(vue, self._commande_nouvelle_session(suivi[2]))
            if self._jeton["actif"] == self._identifiants.get(vue):   # [CLA-120] vue du jeton
                vue.setFocus()
            return
        suivi[1] += self.PERIODE_RELANCE
        if suivi[1] >= self.PLAFOND_RELANCE:
            self._arreter_relance(vue)

    def _arreter_relance(self, vue):
        suivi = self._relances.pop(vue, None)
        if suivi is not None:
            suivi[0].stop()
            suivi[0].deleteLater()

    @staticmethod
    def _differer(parent, delai, rappel):
        """Un minuteur ENFANT de `parent` : il meurt avec lui (cf. main_widget._differer)."""
        minuteur = QTimer(parent)
        minuteur.setSingleShot(True)
        minuteur.timeout.connect(rappel)
        minuteur.timeout.connect(minuteur.deleteLater)
        minuteur.start(delai)

    # ------------------------------------------------------------------ titres

    @staticmethod
    def _sans_temoin(texte):
        if texte and (texte[0] == "✳" or "⠀" <= texte[0] <= "⣿"
                      or "◐" <= texte[0] <= "◓"):
            return texte[1:].lstrip()
        return texte

    def _titre_change(self, vue, texte):
        if not texte or vue in self._konsoles:   # [CLA-100] le shell ne retitre pas l'onglet
            return
        self._suivre_titre(vue, texte)
        self._afficher_titre(vue, self._sujets.get(vue) or self._sans_temoin(texte))

    def _titre_affiche(self, vue):
        """[CLA-114] Sans le nom du depot tant qu'un seul depot est affiche, sauf pour le
        Superviseur ([CLA-118], « pour le superviseur je ne veux pas que tu retire le nom du
        dépot », le professeur, 22/12/2026) ; [CLA-113] ⭐ pour « Superviseur ». A l'affichage
        seul : claude-profil.sh lit le mot dans le fichier sujet."""
        titre = self._titres.get(vue, "")
        if not self._plusieurs_depots and not titre.startswith("Superviseur"):
            depot = re.escape(self._nom_du_depot(self._dossiers.get(vue)))
            titre = re.sub(r"^(Superviseur|Worker \S+) %s(?= - | : |$)" % depot, r"\1", titre)
            titre = re.sub(r" [-:] %s(?= - | : |$)" % depot, "", titre)
        return re.sub(r"^Superviseur\b", "⭐", titre)

    def _rafraichir_les_titres(self):
        """Session ouverte, fermee, ou filtre change : un ou plusieurs depots affiches ?"""
        plusieurs = len({self._nom_du_depot(self._dossiers.get(vue))
                         for vue in self._vues_affichees()}) > 1
        if plusieurs != self._plusieurs_depots:
            self._plusieurs_depots = plusieurs
            for vue in self._vues:
                self._afficher_titre(vue, self._titres.get(vue, ""))

    def _afficher_titre(self, vue, texte):
        """Le sujet annonce par la session (`usage.sujets_par_onglet`) l'emporte sur le titre
        de Claude Code, qui reecrit le sien a chaque image de son temoin anime."""
        self._titres[vue] = texte
        complet, texte = texte, self._titre_affiche(vue)
        index = self._onglet_de(vue)
        # Texte inchange (le cas courant, temoin retire) : setTabText remettrait en page et
        # reteindrait TOUTE la barre, a chaque image de chaque session - O(N^2), 12/11/2026.
        if index >= 0 and self._onglets.tabText(index) != texte:
            self._onglets.setTabText(index, texte)
            self._onglets.setTabToolTip(index, complet)
        if self._en_mosaique:
            self._mosaique.poser_titre(vue, texte)

    # ------------------------------------------------------------------ fin de session

    def _oublier(self, vue):
        if vue in self._vues:
            self._vues.remove(vue)
        self._konsoles.discard(vue)
        self._titres.pop(vue, None)
        self._sujets.pop(vue, None)
        identifiant = self._identifiants.pop(vue, None)
        if identifiant:
            self._identifiants_fermes.add(identifiant)
        self._etats.pop(vue, None)
        self._etats_osc.pop(vue, None)
        if vue in self._rouges:
            self._rouges.remove(vue)
        self._notifications.pop(vue, None)
        self._conversations.pop(vue, None)
        self._dossiers.pop(vue, None)
        self._bandeaux.pop(vue, None)
        self._arreter_relance(vue)

    def _session_terminee(self, vue, _code=0):
        if self._en_fermeture:
            return
        self._marquer_fermee(vue)
        self._oublier(vue)
        self._rafraichir_les_titres()
        if self._empruntee is vue:
            self._empruntee = None      # ne pas la rendre a sa cellule au changement d'onglet
        emplacement = self._emplacements.pop(vue, None)
        if self._en_mosaique:
            restent = bool(self._vues_affichees())     # [CLA-46] pas une mosaique vide
            if restent:
                self._mosaique.disposer(self._elements())   # [SPE-15] rend `vue`, garde les autres
            else:
                self._mosaique.liberer()
            vue.setParent(None)
            vue.deleteLater()
            if emplacement is not None:
                emplacement.deleteLater()
            if restent:
                self._rafraichir_letat_affiche()
                return
            self._revenir_aux_onglets()
        else:
            # Sa cellule, dans la mosaique cachee, ne doit plus la designer : la mosaique ne
            # correspond plus a `_vues`, elle sera refaite au prochain passage.
            cellule = self._mosaique.cellule_de(vue)
            if cellule is not None:
                cellule.liberer()
            index = self._onglets.indexOf(emplacement) if emplacement is not None else -1
            if index >= 0:
                self._par_le_code(self._onglets.removeTab, index)
            vue.deleteLater()
            if emplacement is not None:
                emplacement.deleteLater()
        self._rouvrir_si_vide()
        if self._vues and not self._vues_affichees() \
                and not filtre_depots.est_masque(self.dossier_par_defaut(), self._masques):
            # [CLA-46] La derniere session affichee fermee, il ne reste que des cachees :
            # comme sans filtre, jamais rien a l'ecran (relecteur W129). Suite d'une fermeture : un geste.
            self.ouvrir_session()

    def _rouvrir_si_vide(self):
        """Jamais zero session ; garde-fou contre la relance en boucle d'un shell casse."""
        if self._vues or self._onglets.count():
            return
        if time.monotonic() - self._debut_derniere_session < self.DUREE_MINIMALE:
            self._etat_vide(
                "L'instance s'est terminée aussitôt après son ouverture.\n\n"
                "Le bouton + en ouvre une autre ; si le problème persiste, vérifier que "
                "la commande « %s » existe dans le shell." % self.commande_claude())
            return
        self._differer(self, 0, lambda: self.ouvrir_session(geste=False))

    def _etat_vide(self, texte):
        if self._onglets.count():
            return
        message = QLabel(texte, self._onglets)
        message.setAlignment(Qt.AlignCenter)
        message.setWordWrap(True)
        message.setObjectName("etat_vide")
        self._par_le_code(self._onglets.addTab, message, "—")

    def _retirer_etat_vide(self):
        for index in reversed(range(self._onglets.count())):
            widget = self._onglets.widget(index)
            if widget is not None and widget.objectName() == "etat_vide":
                self._par_le_code(self._onglets.removeTab, index)
                widget.deleteLater()

    def closeEvent(self, evenement):  # noqa: N802 - API Qt
        """Le battement s'arrete AVANT les sessions : la liste memorisee reste celle
        d'avant la fermeture, c'est elle qui sera reprise (cf. main_widget.on_close).

        [SPE-16] Des sessions ouvertes : la fermeture se confirme d'abord. Le 15/12/2026 une
        simple demande du gestionnaire de fenetres les a toutes arretees."""
        if not self._fermeture_confirmee and self.sessions():
            extinction = self._extinction_en_cours()
            etat_instances.tracer_dictee(
                "dock autonome : fermeture demandee par %s, %d sessions, fenetre %s, extinction %s" % (
                    "le bureau" if evenement.spontaneous() else "le dock", len(self.sessions()),
                    "reduite" if self.isMinimized() else
                    "active" if self.isActiveWindow() else "au fond", extinction))
            if not extinction:
                evenement.ignore()
                self._demander_la_fermeture()
                return
        self._minuteur.stop()
        self._en_fermeture = True
        if self._apercu is not None:     # detache, le panneau survivrait a la fenetre
            self._dock_apercu.close()
            self._dock_apercu.deleteLater()
            self._apercu = self._dock_apercu = None
        self._reglages.setValue("geometrie", self.saveGeometry())
        self._reglages.sync()
        for vue in list(self._vues):
            if hasattr(vue, "arreter"):
                vue.arreter(force=True)
        super().closeEvent(evenement)

    @staticmethod
    def _extinction_en_cours():
        """KDE ferme-t-il la session ? Sous Wayland Qt n'en previent pas l'application
        (commitDataRequest est propre a X11) : on le demande a ksmserver. Sans reponse en
        0,5 s, vrai : mieux vaut fermer sans demander que retenir une extinction."""
        message = QDBusMessage.createMethodCall(
            "org.kde.ksmserver", "/KSMServer", "org.kde.KSMServerInterface", "isShuttingDown")
        reponse = QDBusConnection.sessionBus().call(message, QDBus.CallMode.Block, 500)
        if reponse.type() != QDBusMessage.MessageType.ReplyMessage or not reponse.arguments():
            return True
        return bool(reponse.arguments()[0])

    def _demander_la_fermeture(self):
        """Boite NON modale, et c'est voulu : Qt refuse toute fermeture d'une fenetre qu'une
        boite modale bloque, donc une boite oubliee retiendrait l'extinction."""
        self._se_montrer()                    # fermee depuis la barre des taches : reduite
        if self._boite_de_fermeture is None:
            boite = QMessageBox(self)
            boite.setIcon(QMessageBox.Warning)
            boite.setWindowTitle("Fermer Claude Dock")
            boite.setText(self.question_de_fermeture())
            fermer = boite.addButton("Fermer", QMessageBox.DestructiveRole)
            annuler = boite.addButton("Annuler", QMessageBox.RejectRole)
            boite.setDefaultButton(annuler)
            boite.setEscapeButton(annuler)
            boite.setWindowModality(Qt.NonModal)
            boite.finished.connect(lambda *_ignore: self._repondre_a_la_fermeture(
                boite, boite.clickedButton() is fermer))
            self._boite_de_fermeture = boite
        self._boite_de_fermeture.show()
        self._boite_de_fermeture.raise_()
        self._boite_de_fermeture.activateWindow()

    def question_de_fermeture(self):
        """[CLA-100] Les Konsoles sont nommees a part : une commande root en cours y serait
        tuee avec le dock ; [CLA-108] elles reviennent a la relance, sur une invite neuve."""
        konsoles = [v for v in self.sessions() if v in self._konsoles]
        nombre = len(self.sessions()) - len(konsoles)
        parties = []
        if nombre:
            parties.append("la session ouverte" if nombre == 1
                           else "les %d sessions ouvertes" % nombre)
        if konsoles:
            parties.append(("la Konsole" if len(konsoles) == 1
                            else "les %d Konsoles" % len(konsoles))
                           + " (commande en cours tuée, rouverte vide à la relance)")
        return "Fermer le dock et arrêter %s ?" % (" et ".join(parties) or "les 0 sessions ouvertes")

    def _repondre_a_la_fermeture(self, boite, accord):
        self._boite_de_fermeture = None
        boite.deleteLater()
        if accord:
            self._fermeture_confirmee = True
            self.close()

    # ------------------------------------------------------------------ mosaique

    def _elements(self):
        return [(vue, self._titre_affiche(vue)) for vue in self._vues_affichees()]

    def _suivre_l_ordre_des_onglets(self, *_ignore):
        """Un onglet tire a la souris (`setMovable`) : `_vues` prend l'ordre de la barre.
        Sans cela, l'ordre se perdait au passage en mosaique, que `_vues` dispose, et a la
        reprise, qui rouvre dans l'ordre memorise (« reorganiser les onglet par glisse /
        deposser », utilisateur, 19/10/2026)."""
        barre = [self._vue_a(i) for i in range(self._onglets.count())]
        self._vues = [vue for vue in barre if vue in self._vues]
        self._memoriser_les_sessions()

    def _reordonner(self, vues):
        """`Mosaique.sig_ordre_demande` : une cellule tiree sur une autre. `vues` n'a que les
        cellules AFFICHEES : une session masquee garde sa place dans `_vues`. [CLA-87] Elle en
        sortait : elle tournait encore, mais plus aucune case ne la montrait, et elle n'etait
        plus memorisee pour la reprise (15/12/2026, 27 sessions devenues 6)."""
        ordre = [vue for vue in vues if vue in self._vues]
        suite = iter(ordre)
        self._vues = [next(suite) if vue in ordre else vue for vue in self._vues]
        self._mosaique.disposer(self._elements())
        self._rafraichir_letat_affiche()
        self._memoriser_les_sessions()

    def en_mosaique(self):
        return self._en_mosaique

    def basculer_mosaique(self, actif=None):
        # MESURE TEMPORAIRE (12/11/2026, « c'est tres long pour basculer ») : avec
        # CLAUDE_DOCK_PROFIL=<dossier>, profil de la bascule ET de la boucle d'evenements
        # jusqu'au premier repos, ecrit dans <dossier>/bascule-<heure>.txt.
        dossier_profil = os.environ.get("CLAUDE_DOCK_PROFIL")
        if dossier_profil:
            import cProfile, io, pstats
            profil = cProfile.Profile()
            debut = time.perf_counter()
            profil.enable()
            self._basculer_mosaique(actif)
            synchrone = time.perf_counter() - debut

            def _fin():
                profil.disable()
                total = time.perf_counter() - debut
                texte = io.StringIO()
                texte.write("vers %s, %d vues : synchrone %.3f s, jusqu'au repos %.3f s\n\n" % (
                    "mosaique" if self._en_mosaique else "onglets", len(self._vues),
                    synchrone, total))
                pstats.Stats(profil, stream=texte).sort_stats("cumulative").print_stats(45)
                pstats.Stats(profil, stream=texte).sort_stats("tottime").print_stats(25)
                with open(os.path.join(dossier_profil, time.strftime("bascule-%H-%M-%S.txt")),
                          "w", encoding="utf-8") as f:
                    f.write(texte.getvalue())
            QTimer.singleShot(0, _fin)
            return
        self._basculer_mosaique(actif)

    def _basculer_mosaique(self, actif=None):
        actif = (not self._en_mosaique) if actif is None else bool(actif)
        if actif == self._en_mosaique or (actif and not self._vues_affichees()):
            return
        # Les vues changent de parent une a une : le focus saute a chaque fois, et chaque
        # saut reposait le cadre de TOUTES les vues (8 fois, 6 s a 20 sessions, mesure du
        # 12/11/2026). Le cadre est pose une seule fois, a la fin.
        self._en_bascule = True
        # Une seule repeinture, a la fin, plutot qu'une par vue deplacee.
        centre = self.centralWidget()
        centre.setUpdatesEnabled(False)
        try:
            try:
                self._basculer_mosaique_sans_cadre(actif)
            finally:
                self._en_bascule = False
            nouveau = QApplication.focusWidget()
            self._appliquer_cadre(bool(nouveau is not None and self.isAncestorOf(nouveau)))
        finally:
            centre.setUpdatesEnabled(True)

    def _basculer_mosaique_sans_cadre(self, actif):
        # Relevee AVANT : retirer l'onglet courant (ou liberer une cellule) cache la vue
        # qui a le clavier, et Qt le donne a la barre d'onglets ou a personne (07/11/2026,
        # « le focus ne reste pas sur le bon onglet quand on change de vue »).
        vue = self._vue_qui_a_le_clavier()
        if actif:
            self._passer_en_mosaique()
        else:
            self._revenir_aux_onglets(vue)
        if vue is not None:
            vue.setFocus()
            if self._en_mosaique:
                self._repartir_les_cadres()

    def _vue_qui_a_le_clavier(self):
        """La vue qui contient `self.focusWidget()` (il survit a la desactivation de la
        fenetre), a defaut l'onglet courant."""
        actif = self.focusWidget()
        for vue in self._vues:
            if actif is not None and (vue is actif or vue.isAncestorOf(actif)):
                return vue
        vue = None if self._en_mosaique else self._vue_a(self._onglets.currentIndex())
        return vue if vue in self._vues else None

    def _passer_en_mosaique(self):
        """La mosaique cachee est MONTREE telle quelle si elle tient encore `_vues`, dans
        leur ordre : seule la vue de l'onglet courant y retourne (12/11/2026, « ne pas
        toucher aux fenetres en vue onglet tant qu'on ne les rouvre pas »). Sinon (session
        ouverte, fermee ou deplacee entre-temps, premier passage) : refaite en entier.

        Les onglets, eux, RESTENT (13/11/2026, demande de l'utilisateur) : la barre est
        seulement cachee, avec leurs croix. Les retirer pour les recreer au retour coutait,
        a chaque bascule, une croix neuve par session (feuille de style, reparentage,
        PaletteChange en cascade). Leur titre continue d'etre tenu a jour
        (`_afficher_titre`)."""
        self._rendre_l_empruntee()
        self._en_mosaique = True
        for raccourci in self._raccourcis_de_rangee:
            raccourci.setEnabled(True)
        self._retirer_etat_vide()
        self._onglets.hide()
        self._mosaique.show()
        if [cellule.vue for cellule in self._mosaique.cellules()] != self._vues_affichees():
            self._mosaique.disposer(self._elements())
        else:   # les titres ont pu changer en onglets
            for vue in self._vues_affichees():
                self._mosaique.poser_titre(vue, self._titre_affiche(vue))
        self._rafraichir_letat_affiche()

    def _retirer_les_onglets(self):
        """Tous les onglets, et leurs croix avec eux (`removeTab` detruit ses boutons) ;
        les emplacements des vues sont gardes (`_emplacements`), le reste detruit."""
        for index in reversed(range(self._onglets.count())):
            widget = self._onglets.widget(index)
            self._par_le_code(self._onglets.removeTab, index)
            if getattr(widget, "vue_claude", None) is None:
                widget.setParent(None)
                widget.deleteLater()

    def _revenir_aux_onglets(self, active=None):
        """La mosaique est CACHEE, pas defaite : ses vues restent dans leurs cellules, les
        onglets portent des emplacements (`_ajouter_onglet`) et seule la vue de l'onglet
        courant en sort.

        Les onglets gardes pendant la mosaique sont REPRIS tels quels s'ils designent
        encore `_vues` dans leur ordre ; sinon (session ouverte ou fermee en mosaique)
        refaits en entier, comme avant le 13/11/2026."""
        self._mosaique.hide()
        # `_en_mosaique` encore vrai : chaque `addTab`/`removeTab` change l'onglet courant,
        # aucune vue ne doit etre empruntee pour rien.
        if [self._vue_a(i) for i in range(self._onglets.count())] != self._vues:
            self._retirer_les_onglets()
            for vue in self._vues:
                self._ajouter_onglet(vue)
        self._onglets.show()
        if active is None or self._est_masquee(active):         # [CLA-46]
            affichees = self._vues_affichees()
            active = affichees[0] if affichees else active
        courant = max(0, self._onglet_de(active)) if active is not None else 0
        self._en_mosaique = False
        for raccourci in self._raccourcis_de_rangee:
            raccourci.setEnabled(False)
        if self._onglets.count():
            self._onglets.setCurrentIndex(courant)
            self._suivre_l_onglet_courant(courant)   # sans signal si l'index n'a pas change
        self._rafraichir_letat_affiche()

    def _rafraichir_letat_affiche(self):
        self._mosaique.poser_couleur_poignees(self._habillage.get("couleur_fond"))
        for vue in self._vues:
            self._appliquer_etat(vue, self._etats.get(vue))
        # Les cellules renaissent a chaque `disposer` : leurs onglets de titre n'ont pas
        # encore la couleur du cadre de leur vue.
        if self._en_mosaique:
            self._repartir_les_cadres()

    # ------------------------------------------------------------------ cadre de focus

    def _appliquer_cadre(self, focus):
        """main_widget._appliquer_cadre : gris au repos, BLEU quand le dock a le clavier.

        Les feuilles sont posees seulement si elles CHANGENT : cette methode suit
        QApplication.focusChanged, et reposer une feuille identique repolit quand meme
        (5 ms, mesure du 05/10/2026 dans Spyder)."""
        if self._theme is None:
            return
        palette = self._theme["palette"]
        # Feuilles FIXES, posees une fois : gris/bleu et coin passent par des proprietes
        # dynamiques (`_poser_cadre_de_vue`, `smartos_focus` de la barre). Une feuille
        # changee sur le widget central repolissait TOUTES les vues et leurs terminaux
        # (30 a 100 ms par bascule, 12/11/2026) ; une propriete ne repolit que son widget.
        feuille = self._feuille_cadre()
        centre = self.centralWidget()
        if feuille != centre.styleSheet():
            centre.setStyleSheet(feuille)
        onglets = self._feuille_onglets_du_cadre()
        if onglets != self._onglets.styleSheet():
            self._onglets.setStyleSheet(onglets)
        # Ce que `_smartos_suivre_focus` du fork pose sur la barre du volet actif : lu par
        # PanesTabBarStyleSheet et par le conge. Il n'est branche que par les onglets de
        # Spyder (BaseTabs), jamais construits ici.
        barre = self._onglets.tabBar()
        if bool(barre.property("smartos_focus")) != focus:
            barre.setProperty("smartos_focus", focus)
            barre.style().unpolish(barre)
            barre.style().polish(barre)
            barre.update()
        # En mosaique, `_repartir_les_cadres` pose le liseret vue par vue : le poser
        # d'abord partout le faisait basculer deux fois par vue inactive, et chaque
        # bascule rechange le jeu de couleurs du terminal (15 ms, mesure du 12/11/2026).
        # En onglets, seule la vue de l'onglet courant est affichee : c'est la seule qu'on
        # touche. Les autres (cellules cachees) gardent leur etat jusqu'a ce qu'elles
        # redeviennent visibles - emprunt suivi de ce meme appel, ou retour en mosaique
        # (`_repartir_les_cadres`). Les mettre toutes au focus faisait changer de jeu de
        # couleurs chaque terminal cache a chaque bascule (15 ms piece, 12/11/2026).
        if self._en_mosaique:
            self._repartir_les_cadres()
        else:
            vue = self._vue_a(self._onglets.currentIndex())
            if vue in self._vues:
                self._poser_cadre_de_vue(vue, focus,
                                         coin_carre=self._onglets.currentIndex() <= 0)
                vue.poser_liseret(palette.COLOR_ACCENT_3 if focus else None, double=False)

    def _feuille_cadre(self):
        """Le cadre des vues, pour le widget central : gris au repos, bleu sous
        `smartos_cadre="focus"` ; coin haut gauche carre sous `smartos_coin="carre"` (quand
        l'onglet actif s'y raccorde, le premier ; toujours en mosaique), arrondi sinon (cf.
        main_widget._appliquer_cadre). Les proprietes : `_poser_cadre_de_vue`."""
        palette = self._theme["palette"]
        return ("QFrame#terminal_smartos {"
                f" border: 1px solid {palette.COLOR_BACKGROUND_4};"
                f" border-radius: {palette.SIZE_BORDER_RADIUS}; }}"
                ' QFrame#terminal_smartos[smartos_cadre="focus"] {'
                f" border-color: {palette.COLOR_ACCENT_3}; }}"
                ' QFrame#terminal_smartos[smartos_coin="carre"] {'
                " border-top-left-radius: 0px; }")

    def _feuille_onglets_du_cadre(self):
        """Les onglets, et le contour de l'onglet actif : gris, bleu (fond eclairci) quand
        la barre porte `smartos_focus` - la meme regle que PanesTabBarStyleSheet du fork,
        repetee pour le repli sur qdarkstyle qui ne l'a pas."""
        palette = self._theme["palette"]
        actif = "QTabBar#pane-tabbar%s::tab:selected, QTabBar#pane-tabbar%s::tab:selected:hover"
        focus = '[smartos_focus="true"]'
        return (self._feuille_onglets
                + (actif % ("", "")) + f" {{ border-color: {palette.COLOR_BACKGROUND_4}; }}"
                + (actif % (focus, focus))
                + f" {{ border-color: {palette.COLOR_ACCENT_3};"
                f" background-color: {konsole_view.eclaircir(self._theme['fond'])}; }}")

    @staticmethod
    def _poser_cadre_de_vue(vue, focus, coin_carre):
        """Proprietes lues par `_feuille_cadre`, et repolissage de CETTE vue seulement
        (pas de ses enfants : la regle ne vise qu'elle), seulement si elles changent."""
        cadre, coin = ("focus" if focus else "repos"), ("carre" if coin_carre else "arrondi")
        if vue.property("smartos_cadre") == cadre and vue.property("smartos_coin") == coin:
            return
        vue.setProperty("smartos_cadre", cadre)
        vue.setProperty("smartos_coin", coin)
        vue.style().unpolish(vue)
        vue.style().polish(vue)
        vue.update()

    def _suivre_le_focus(self, _ancien, nouveau):
        if self._en_bascule:
            return
        self._appliquer_cadre(bool(nouveau is not None and self.isAncestorOf(nouveau)))

    def _repartir_les_cadres(self):
        """main_widget._repartir_les_cadres : en mosaique, bleu sur la SEULE vue qui a le
        clavier. `self.focusWidget()`, pas celui de l'application : il survit a la
        desactivation de la fenetre."""
        if self._theme is None:
            return
        palette = self._theme["palette"]
        actif = self.focusWidget()
        for vue in self._vues:
            a_le_clavier = bool(actif is not None
                                and (vue is actif or vue.isAncestorOf(actif)))
            couleur = palette.COLOR_ACCENT_3 if a_le_clavier else palette.COLOR_BACKGROUND_4
            self._poser_cadre_de_vue(vue, a_le_clavier, coin_carre=True)
            liseret = palette.COLOR_ACCENT_3 if a_le_clavier else None
            vue.poser_liseret(liseret)
            self._mosaique.poser_cadre(vue, couleur, self._theme["fond"], liseret)

    # ------------------------------------------------------------------ registre

    def relire_le_registre(self):
        """Un battement : etats, demande de focus, dictees, consommation."""
        etats = etat_instances.etats_par_onglet()
        for vue, identifiant in list(self._identifiants.items()):
            etat = etats.get(identifiant, self._etats_osc.get(vue))
            if etat != self._etats.get(vue):
                self._changer_etat(vue, etat)

        self._rafraichir_vocal()
        for identifiant, ligne in etat_instances.demandes_au_dock():
            etat_instances.repondre_au_dock(identifiant, self.demande_de_session(ligne))
            self._derniere_demande = (identifiant, ligne.split("\t", 1)[0].strip(),
                                      time.strftime("%H:%M:%S"))
        self._publier_les_cadres()
        self._donner_le_clavier()

        dictees = etat_instances.dictees_a_taper(
            set(self._identifiants.values()) | self._identifiants_fermes)
        for vue, identifiant in list(self._identifiants.items()):
            if identifiant in dictees:
                if etat_instances.claude_a_quitte(vue):    # [AUD-20] K1
                    texte, _valider = dictees.pop(identifiant)
                    etat_instances.garder_dictee_refusee(   # [CLA-102] NFO8
                        identifiant, texte, "dock autonome")
                    continue
                self._taper_la_dictee(vue, *dictees.pop(identifiant))
        for identifiant, (texte, _valider) in dictees.items():   # [CLA-103] ND1
            etat_instances.garder_dictee_refusee(
                identifiant, texte, "dock autonome", motif="ferme avant l'arrivee de la dictee")

        fenetres = usage.fenetres()
        if fenetres != self._dernieres_fenetres:
            self._dernieres_fenetres = fenetres
            self._bandeau.poser_fenetres(fenetres)

        self._memoriser_les_sessions()

        sujets = usage.sujets_par_onglet()
        for vue, identifiant in list(self._identifiants.items()):
            sujet = sujets.get(identifiant)
            if sujet and sujet != self._sujets.get(vue):
                self._sujets[vue] = sujet
                self._afficher_titre(vue, sujet)
        self._memoriser_les_sujets(sujets)

    def _memoriser_les_sessions(self):
        """Ecrit les conversations ouvertes A CHAQUE CHANGEMENT (un plantage ne laisse pas
        le temps d'ecrire a la fermeture). Muet tant que la reprise n'est pas passee."""
        # [CLA-108] _en_fermeture : la liste d'avant la fermeture reste celle reprise (un
        # onglet deplace pendant que les vues s'arretent ne la reecrit pas).
        if self._sessions_memorisees is None or self._en_fermeture:
            return
        connues = usage.sessions_par_onglet()
        for vue, identifiant in self._identifiants.items():
            if identifiant in connues:
                self._conversations[vue] = connues[identifiant]
        liste = [[self.SESSION_KONSOLE, self._dossier_de_konsole(vue)]
                 if vue in self._konsoles else list(self._conversations[vue])
                 for vue in self._vues if vue in self._konsoles or vue in self._conversations]
        # Celles qu'un AUTRE dock portait a la reprise restent dans la liste : sans elles,
        # un second dock (lance par Dolphin quand le premier, occupe, n'a pas repondu a
        # temps) ecrasait la liste du premier par la sienne, et le premier plante, ses
        # 19 sessions etaient perdues (12/11/2026). Seule une fermeture voulue les retire.
        if self._reservees:
            portees = {session for session, _ in liste}
            fermees = set(self._sessions_fermees())
            liste += [list(e) for e in self._reservees
                      if e[0] not in portees and e[0] not in fermees]
        if liste != self._sessions_memorisees:
            self._sessions_memorisees = liste
            self._reglages.setValue(self.CLE_SESSIONS, json.dumps(liste))
            self._archiver_la_liste(liste)
            # Reprise volontaire (« Reprendre Claude », selecteur) : plus une fermeture.
            ouvertes = {session for session, _ in liste}
            self._ecrire_les_fermees(
                [s for s in self._sessions_fermees() if s not in ouvertes])
            self._reglages.sync()

    def _dossier_de_konsole(self, vue):
        """[CLA-108] Le dossier courant du shell d'une Konsole (/proc/<pid>/cwd, meme compte
        que le dock) ; illisible, ou dossier efface : celui de son ouverture. Rien d'autre
        n'est garde : ni commande en vol, ni historique."""
        pid = vue.pid_shell() if hasattr(vue, "pid_shell") else 0
        if pid > 0:
            try:
                dossier = os.readlink("/proc/%d/cwd" % pid)
            except OSError:
                dossier = ""
            if dossier and os.path.isdir(dossier):
                return dossier      # pas dans _dossiers : un cd ne change pas son filtre [CLA-46]
        return self._dossiers.get(vue) or self._dossier

    def _sujets_memorises(self):
        """[CLA-108] {session: sujet} de la cle `sujets_sessions` ; illisible : vide."""
        try:
            valeur = json.loads(self._reglages.value(self.CLE_SUJETS, "") or "{}")
        except (TypeError, ValueError):
            return {}
        if not isinstance(valeur, dict):
            return {}
        return {s: t for s, t in valeur.items() if isinstance(s, str) and isinstance(t, str)}

    def _memoriser_les_sujets(self, sujets):
        """[CLA-108] Garde le sujet de chaque conversation memorisee, lu dans le REGISTRE
        (`sujets` = usage.sujets_par_onglet, donc celui de la session qui porte l'onglet, pas
        un titre herite d'avant un /clear). Une entree sort avec sa conversation de
        `sessions_ouvertes` (un /clear change le session_id : l'ancien part au battement
        ou l'onglet passe au nouveau). Ecrit seulement si la table a change."""
        if self._sessions_memorisees is None:
            return
        gardes = self._sujets_memorises()
        portees = {session for session, _ in self._sessions_memorisees}
        nouveaux = {s: t for s, t in gardes.items() if s in portees}
        for vue, identifiant in self._identifiants.items():
            conversation = self._conversations.get(vue)
            sujet = sujets.get(identifiant)
            if conversation and sujet and conversation[0] in portees:
                nouveaux[conversation[0]] = sujet
        if nouveaux != gardes:
            self._reglages.setValue(self.CLE_SUJETS, json.dumps(nouveaux, ensure_ascii=False))
            self._reglages.sync()

    def _archiver_la_liste(self, liste):
        """Copie datee de la liste dans DOSSIER_HISTORIQUE, a cote du fichier de reglages :
        `sessions-AAAA-MM-JJ_HH-MM-SS-mmm.json`, une par changement. Pour revenir a l'une, la
        recopier dans la cle `sessions_ouvertes`, dock ferme. Une ecriture impossible ne
        doit pas arreter le dock : elle est sautee."""
        dossier = os.path.join(os.path.dirname(self._reglages.fileName()),
                               self.DOSSIER_HISTORIQUE)
        maintenant = time.time()
        nom = "sessions-%s-%03d.json" % (
            time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(maintenant)),
            int(maintenant * 1000) % 1000)
        try:
            os.makedirs(dossier, exist_ok=True)
            with open(os.path.join(dossier, nom), "w", encoding="utf-8") as fichier:
                json.dump(liste, fichier, ensure_ascii=False, indent=1)
            anciens = sorted(n for n in os.listdir(dossier)
                             if n.startswith("sessions-") and n.endswith(".json"))
            for ancien in anciens[:-self.HISTORIQUE_MAXIMUM]:
                os.remove(os.path.join(dossier, ancien))
        except OSError:
            pass

    def _sessions_fermees(self):
        """Les conversations fermees dans CE dock, cle `sessions_fermees` ; illisible : vide."""
        try:
            valeur = json.loads(self._reglages.value(self.CLE_FERMEES, "") or "[]")
        except (TypeError, ValueError):
            return []
        return [s for s in valeur if isinstance(s, str)] if isinstance(valeur, list) else []

    def _ecrire_les_fermees(self, fermees):
        if fermees != self._sessions_fermees():
            self._reglages.setValue(self.CLE_FERMEES, json.dumps(fermees))
            self._reglages.sync()

    def _marquer_fermee(self, vue):
        """Une session qui se termine dans le dock (croix, /exit, sortie du shell - tout
        sauf la fermeture de la fenetre) sort de sa liste au battement suivant ; elle ne
        doit pas revenir non plus par celles de SmartPythonEditor, que le dock lit sans
        pouvoir les modifier (« il se souvient de sessions que j'ai pourtant fermées et
        qui me rouvrent à chaque fois », utilisateur, 23/10/2026)."""
        conversation = self._conversations.get(vue)
        if not conversation:
            return
        fermees = self._sessions_fermees()
        if conversation[0] not in fermees:
            self._ecrire_les_fermees(fermees + [conversation[0]])

    def rouvrir_les_sessions(self):
        """Rouvre les conversations memorisees, et arme la memorisation.

        ⚠ UNE CONVERSATION DEJA PORTEE PAR UNE INSTANCE VIVANTE N'EST PAS REPRISE : le
        dock de Spyder rouvre lui aussi les siennes, et deux `claude -r` sur la meme
        conversation ecriraient le meme transcript a deux mains. Elle reste dans la liste
        memorisee (l'autre dock peut la fermer d'ici le prochain lancement) et l'omission
        est dite dans la barre d'etat.

        Les sessions memorisees par SmartPythonEditor s'y AJOUTENT, apres les siennes et
        sans doublon (remarque de l'utilisateur, 11/10/2026 : « les sessions de
        SmartPythonEditor ne sont pas réouvertes ») ; meme regle pour celles qu'un Spyder
        ouvert porte deja. ⚠ L'inverse n'est pas garde : `main_widget.rouvrir_les_sessions`
        ne saute pas les conversations vivantes, donc un SmartPythonEditor lance APRES le
        dock reprendrait aussi celles que le dock lui a reprises.

        Celles que l'utilisateur a FERMEES dans le dock (`sessions_fermees`, cf.
        `_marquer_fermee`) ne sont pas reprises de SmartPythonEditor, dont la liste ne
        bouge qu'a ses propres fermetures (23/10/2026). La liste des fermees suit la
        sienne : une conversation qu'il ne memorise plus n'y reste pas. Ce que cela
        attrape a tort : une conversation fermee ici, puis rouverte et gardee DANS
        SmartPythonEditor, ne revient dans le dock que par le selecteur.
        """
        try:
            entrees = json.loads(self._reglages.value(self.CLE_SESSIONS, "") or "[]")
        except (TypeError, ValueError):
            entrees = []
        if not isinstance(entrees, list):
            entrees = []
        a_rouvrir = []

        def retenir(entree, ignorees=(), du_dock=False):
            try:
                session, dossier = entree
            except (TypeError, ValueError):
                return None
            if session == self.SESSION_KONSOLE:     # [CLA-108] plusieurs ; du dock seul
                if du_dock:
                    a_rouvrir.append([session, dossier])
                return None
            if session and session not in ignorees \
                    and session not in (s for s, _ in a_rouvrir):
                a_rouvrir.append([session, dossier])
            return session

        for entree in entrees:
            retenir(entree, du_dock=True)
        fermees = self._sessions_fermees()
        importees = set()
        for entree in sessions_de_smartpythoneditor():
            session = retenir(entree, fermees)
            if session:
                importees.add(session)
        if importees:
            self._ecrire_les_fermees([s for s in fermees if s in importees])
        if not self._moteur:
            # Sans moteur, aucun onglet ne s'ouvre : armer la memorisation ecrirait une liste
            # VIDE par-dessus celle d'avant ([KDE-12], 10/12/2026 : workers perdus apres une
            # mise a jour de Qt). On laisse la liste intacte et on affiche le message.
            self.ouvrir_session(geste=False)
            return
        self._sessions_memorisees = a_rouvrir
        vivantes = usage.sessions_vivantes()
        sujets_gardes = self._sujets_memorises()
        deja_ouvertes, replis = [], []
        for session, dossier in a_rouvrir:
            if session == self.SESSION_KONSOLE:
                # [CLA-108] Invite neuve dans son dossier ; dossier disparu ou volume non monte :
                # le dossier par defaut, et la barre d'etat le dit.
                if not (isinstance(dossier, str) and os.path.isdir(dossier)):
                    replis.append(str(dossier))
                    dossier = None
                if self.ouvrir_session(dossier, shell=True, geste=False) is None:
                    break
                continue
            if session in vivantes:
                deja_ouvertes.append(session)
                self._reservees.append([session, dossier])
                continue
            vue = self.ouvrir_session(dossier, conversation=session, geste=False)   # reprise, pas un geste
            if vue is None:
                break
            # [CLA-108] Le sujet revient au registre (s'il n'y est plus) et a l'onglet ; celui
            # du registre, s'il existe, l'emporte (restaurer_sujet le rend). Registre pas encore
            # recree (dock lance avant claude_acces_session.service) : l'onglet seul.
            sujet = (usage.restaurer_sujet(session, sujets_gardes.get(session))
                     or sujets_gardes.get(session))
            if sujet:
                self._sujets[vue] = sujet
                self._afficher_titre(vue, sujet)
        messages = []
        if deja_ouvertes:
            messages.append("Déjà ouverte(s) ailleurs, non reprise(s) : %s"
                            % ", ".join(deja_ouvertes))
        if replis:
            messages.append("Konsole rouverte dans le dossier par défaut, introuvable : %s"
                            % ", ".join(replis))
        if messages:
            self.statusBar().showMessage(" ; ".join(messages))

    # ------------------------------------------------------------------ etats

    def _fond_demande(self, vue, couleur):
        """OSC 11 : seul signal d'etat du compte isole (cf. main_widget._fond_demande)."""
        connues = {c.lower(): e for e, c in etat_instances.COULEURS.items() if c}
        self._etats_osc[vue] = etat = connues.get(couleur.lower(), "busy")
        if (self._identifiants.get(vue) not in etat_instances.etats_par_onglet()
                and etat != self._etats.get(vue)):
            self._changer_etat(vue, etat)
            # [CLA-41] Pas pendant une saisie : une session qui passe en attente (fond rouge)
            # prenait le clavier a celle ou le professeur tape (« le focus change encore alors
            # que je suis en train d'ecrire a une session », 10/12/2026 18:12). Meme garde que
            # _donner_le_clavier ([CLA-28]) ; l'onglet rouge reste visible.
            # [AUD-20] FO2 : ni pendant la voix d'une autre session, ni avant son micro.
            if etat == "waiting":
                if vue not in self._rouges:
                    self._rouges.append(vue)
                self._donner_le_clavier()      # [CLA-120] le jeton sert la file

    DELAI_PROMESSE = 3

    def _servir_les_rouges(self):
        """Le clavier a la plus ancienne session en attente, des qu'il est libre ([AUD-20] FO11).

        Pas dans les DELAI_PROMESSE s apres l'avoir donne a une voix ou a la demande de l'arbitre :
        tant que voix.pid ou le micro ne sont pas ecrits, rien d'autre ne dit qu'il est pris."""
        if time.monotonic() - getattr(self, "_clavier_promis", -60) < self.DELAI_PROMESSE:
            return
        active = self._vue_qui_a_le_clavier()
        vue = prochain_rouge(self._rouges, self._etats, active)
        if vue is not None and not brouillon_en_cours(active) \
                and clavier_libre_pour(self._identifiants.get(vue)):
            self._rouges.remove(vue)
            donne = self.activer_session(self._identifiants.get(vue))
            etat_instances.tracer_dictee(
                "dock autonome : session en attente %s -> clavier %s (pris a %s)" % (
                    self._identifiants.get(vue), "donne" if donne else "REFUSE",
                    self._identifiants.get(active)))

    def _changer_etat(self, vue, etat):
        """Un changement d'etat (registre ou OSC 11) : couleur, et bulle KDE si la session
        passe EN ATTENTE alors que le dock n'est pas au premier plan ([CLA-7] point 2 : la
        couleur des onglets ne se voit que fenetre visible). Pas de bulle pour le premier etat
        connu d'une vue : au lancement du dock, chaque session reprise annoncerait sinon son
        etat. « Connu » = deja passe ici, meme a None (entree du registre perdue puis revenue)."""
        connu = vue in self._etats
        etat_change(vue, self._etats.get(vue), etat)
        self._etats[vue] = etat
        self._appliquer_etat(vue, etat)
        if etat != "waiting":
            return
        au_fond = self.isMinimized() or not self.isActiveWindow()
        # [CLA-37] : la decision se trace, une ligne par passage en attente (dictee.log).
        etat_instances.tracer_dictee(
            "dock autonome : %s en attente - connu=%s reduit=%s active=%s etat=%s -> %s"
            % (self._identifiants.get(vue), connu, self.isMinimized(),
               self.isActiveWindow(), self.windowState(),
               "bulle" if connu and au_fond else "pas de bulle"))
        if connu and au_fond:
            self._notifier_l_attente(vue)

    def _notifier_l_attente(self, vue):
        """`notify-send`, comme claude-voix.sh et claude-dictee.sh (application « Claude »),
        avec une action « Afficher » qui ramene le dock sur la session. Une bulle par session,
        remplacee (`-r`) a la question suivante au lieu de s'empiler ; l'identifiant vient de
        `-p`, premiere ligne de la sortie, l'action choisie (`-A`) de la suivante."""
        titre = self._sujets.get(vue) or self._titres.get(vue) or "Claude"
        arguments = ["-a", "Claude", "-i", "dialog-question", "-p",
                     "-A", "afficher=Afficher"]
        if self._notifications.get(vue):
            arguments += ["-r", self._notifications[vue]]
        arguments += ["Claude attend votre réponse", titre]
        processus = QProcess(self)
        processus.readyReadStandardOutput.connect(
            lambda p=processus, v=vue: self._lire_la_notification(p, v))
        processus.finished.connect(
            lambda code, *_ignore, p=processus: code and etat_instances.tracer_dictee(
                "dock autonome : notify-send a rendu %s : %s" % (code, bytes(
                    p.readAllStandardError()).decode(errors="replace").strip())))
        processus.finished.connect(processus.deleteLater)
        processus.errorOccurred.connect(
            lambda *_ignore, p=processus: etat_instances.tracer_dictee(
                "dock autonome : notify-send impossible : %s" % p.errorString()))
        processus.errorOccurred.connect(processus.deleteLater)   # notify-send absent : pas de finished
        processus.start("notify-send", arguments)
        return arguments

    def _lire_la_notification(self, processus, vue):
        for ligne in bytes(processus.readAllStandardOutput()).decode(errors="replace").split():
            if ligne.isdigit() and vue in self._vues:
                self._notifications[vue] = ligne
            elif ligne == "afficher" and vue in self._vues:
                self._se_montrer()
                self._geste(vue, "clic")       # [CLA-120] le professeur l'a demandee : il prend

    def _appliquer_etat(self, vue, etat):
        if hasattr(vue, "appliquer_schema"):
            vue.appliquer_schema(etat_instances.SCHEMAS.get(etat))
        self._onglets.tabBar().update()
        if self._en_mosaique:
            self._mosaique.poser_couleur(vue, etat_instances.COULEURS.get(etat))

    # ------------------------------------------------------------------ jeton de focus [CLA-120]

    #: A TRANCHER n. 2 (professeur) : il est dans une AUTRE application quand la tete de file obtient le
    #: jeton. True, choix prudent (W259) et comportement d'avant : l'onglet change dans le dock inactif, la
    #: voix y parle, la dictee va a l'onglet actif du dock (decision 5 : jamais d'activation KWin, et sans
    #: cela toute voix attendrait son retour). False : le jeton ne change pas d'onglet tant que la fenetre
    #: du dock n'est pas active.
    ONGLET_DONNE_DOCK_INACTIF = True
    #: Temoin du registre ecrit a chaque changement : « <pid du dock>\n<identifiant de l'onglet actif> ».
    #: claude-voix.sh et claude-dictee.sh devront le lire (modification SOUMISE, non faite) pour attendre
    #: le jeton et s'arreter a sa perte ; sans elle, l'arret et la redite ne sont PAS obtenus.
    FICHIER_JETON = "dock-jeton"
    #: Signal « dialogue non fini » ([CLA-117], decision 3) : ABSENT du registre. Tant qu'il manque, Entree
    #: rend toujours le jeton (signalements 19:52 et 20:05) ; la regle « jusqu'a la derniere question »
    #: n'est tenue qu'une fois ce signal pose (etape 5).
    SIGNAL_DIALOGUE = None

    def _jeton_synchroniser(self):
        """Premier passage : le jeton part de l'onglet courant, sans bail."""
        if self._jeton["actif"] is None:
            self._jeton = {**self._jeton,
                           "actif": self._identifiants.get(self._vue_qui_a_le_clavier())}

    def _par_le_code(self, fonction, *args):
        """addTab/removeTab emettent currentChanged : pas un geste du professeur (relecture W259, D5)."""
        precedent, self._activation_par_le_jeton = self._activation_par_le_jeton, True
        try:
            return fonction(*args)
        finally:
            self._activation_par_le_jeton = precedent

    def _geste_vu_ici(self, frappe=False):
        """Un geste d'ici a decide : la fin de la saisie en cours ne rend pas l'onglet. Une frappe d'ici
        precede son propre saisie.inst : celle-la non plus (relecture 4 W260, defauts 3 a 5 ; relecture 5, M2)."""
        self._saisie_du_registre = None
        if frappe or etat_instances.saisie_en_cours() is not None:
            self._saisie_ici = True

    def _geste(self, vue, genre):
        """Un geste du professeur dans `vue` (TemoinDeSaisie, onglet, bulle) : clic, molette,
        souris, touche, entree."""
        if vue is not None and vue in self._identifiants and self._est_masquee(vue):
            return                                  # [CLA-46] depot masque : pas de jeton (W259, D6)
        # Un geste d'ici a deja decide : la fin de saisie qui suit (Entree, Echap, Ctrl+C, FocusOut d'un
        # clic ou de « + ») ne rend pas une seconde fois ; seule une saisie sans aucun geste vu d'ici (autre
        # fenetre) rend a sa disparition (relecture W259, D2, D3 ; relecture 4 W260, defauts 3, 4, 5).
        if genre != "souris":                       # le mouvement garde, il ne decide rien
            self._geste_vu_ici(frappe=genre in ("touche", "entree"))
        self._jeton_evenement(genre, self._identifiants.get(vue))

    def _onglet_change_a_la_main(self, index):
        """Un changement d'onglet que le jeton n'a pas fait : le professeur l'a pris (clic sur
        l'onglet, raccourci clavier)."""
        if self._activation_par_le_jeton or self._en_mosaique:
            return
        vue = self._vue_a(index)
        if vue is not None and not self._est_masquee(vue):
            self._geste_vu_ici()   # comme _geste (R1)
            self._jeton_evenement("clic", self._identifiants.get(vue))

    def _jeton_evenement(self, genre, onglet=None, **champs):
        self._jeton_synchroniser()
        t = time.monotonic()
        if genre == "entree":
            self._jeton_entree_t = t     # la souris d'avant l'Entree ne regarde plus (relecture 4, defaut 1)
        self._jeton, actions = jeton.arbitrer(
            self._jeton, {"type": genre, "t": t, "onglet": onglet, **champs})
        self._jeton_appliquer(actions)

    def _jeton_appliquer(self, actions):
        for action, onglet in actions:
            if action == "activer_onglet" and onglet is not None:
                if not self.ONGLET_DONNE_DOCK_INACTIF and not self.isActiveWindow():
                    self._onglet_a_montrer = onglet      # montre au retour (R4)
                    continue
                self._onglet_a_montrer = None
                self._activation_par_le_jeton = True
                try:
                    donne = self.activer_session(onglet)
                finally:
                    self._activation_par_le_jeton = False
                etat_instances.tracer_dictee("dock autonome : jeton -> %s : clavier %s" % (
                    onglet, "donne" if donne else "REFUSE (masque, ou onglet inconnu ici)"))
            elif action == "couper_voix_et_dictee":
                etat_instances.tracer_dictee("dock autonome : jeton perdu par %s" % onglet)
        self._publier_le_jeton()

    def _publier_le_jeton(self):
        actif = self._jeton["actif"]
        if actif != self._jeton_publie and etat_instances._ecrire_temoin(
                self.FICHIER_JETON, "%d\n%s\n" % (os.getpid(), actif or "")):
            self._jeton_publie = actif

    def _pid_vers_onglet(self, pid):
        for identifiant in self._identifiants.values():
            if identifiant and etat_instances.pid_de_l_onglet(identifiant) == pid:
                return identifiant
        return None

    def _jeton_mettre_en_file(self, voulus, parle, voix=()):
        """Les voix (demande de l'arbitre, cadre, echange, promesse) entrent en file devant le premier
        rouge deja en file, les rouges a la fin ; ordre d'avant ([AUD-20] FO11)."""
        rouges = {self._identifiants[v] for v in self._rouges}
        ordre = sorted(voulus, key=lambda i: (i != parle, i != self._jeton["actif"]))
        # Une voix passe devant les rouges, meme si sa session est rouge elle aussi (relecture W259, R2).
        devants = [i for i in ordre if i not in rouges or i in voix]
        for identifiant in devants:                    # devant le premier rouge deja en file
            file = [i for i in self._jeton["file"] if i != identifiant]
            # La voix qui PARLE passe en tete : une demande plus ancienne attend qu'elle finisse
            # (ancien code, [CLA-102] NFO2 ; relecture 3 W259, defaut 2 ; W260).
            rang = 0 if identifiant == parle else next(
                (k for k, i in enumerate(file) if i in rouges and i not in voix), len(file))
            if identifiant not in self._jeton["file"] or self._jeton["file"].index(identifiant) > rang:
                self._jeton_evenement("veut_parler", identifiant, rang=rang)
        for identifiant in ordre:
            if identifiant not in self._jeton["file"]:
                self._jeton_evenement("veut_parler", identifiant)

    def _donner_le_clavier(self):
        """[CLA-120] Le battement du jeton, SEUL decideur du clavier du dock.

        Le registre devient des evenements de l'arbitre (autonome/jeton.py) : la file des sessions
        qui veulent l'onglet (rouges, plus anciennes d'abord ; voix qui attend son cadre ; demande
        de l'arbitre ; voix qui parle ; echange vocal en cours), la dictee ouverte (retient comme une
        touche), puis le temps. Les anciens mecanismes n'en sont plus que des VUES : le cadre est
        donne a la voix, la demande consommee, quand le jeton est a leur onglet.
        """
        par_id = {i: v for v, i in self._identifiants.items() if i}
        if self._jeton["actif"] is not None and self._jeton["actif"] not in par_id:
            self._jeton = jeton.etat_initial()      # sa session est fermee : on repart du courant
        self._jeton_synchroniser()
        visibles = {i for i, v in par_id.items() if not self._est_masquee(v)}
        self._rouges[:] = [v for v in self._rouges
                           if self._etats.get(v) == "waiting" and v in self._identifiants]
        voulus = [self._identifiants[v] for v in self._rouges]
        cadre = etat_instances.cadre_voulu()
        cible = etat_instances.demande_de_focus(consommer=False)
        parle = etat_instances.onglet_qui_parle()
        actif = self._jeton["actif"]
        # [AUD-20] FO2/FO4 : le trou entre la voix et le micro (micro-a-venir) tient l'onglet qui parle.
        echange = actif if actif and etat_instances.echange_d_un_autre(vers="-") \
            and not etat_instances.echange_d_un_autre(vers=actif) else None
        # Ordre d'avant : la demande de l'arbitre, la voix qui parle ou attend son cadre, l'echange
        # vocal, puis les rouges (servies seulement onglet libre, [AUD-20] FO1/FO2).
        voulus = [i for i in (cible, parle, cadre and cadre[1], echange) if i] + voulus
        if time.monotonic() - getattr(self, "_clavier_promis", -60) < self.DELAI_PROMESSE:
            voulus.insert(0, self._promis)
        voulus = [i for i in dict.fromkeys(voulus) if i in visibles]
        voix = {i for i in (cible, parle, cadre and cadre[1], echange) if i}
        if time.monotonic() - getattr(self, "_clavier_promis", -60) < self.DELAI_PROMESSE:
            voix.add(self._promis)
        for identifiant in list(self._jeton["file"]):
            if identifiant not in voulus:
                self._jeton_evenement("fini", identifiant)
        # Le focus deplace par le professeur sans geste vu (clic dans une cellule de la mosaique hors
        # filtre, raccourci) : il l'a pris.
        id_focus = self._identifiants.get(self._vue_qui_a_le_clavier())
        if id_focus in visibles and id_focus != self._jeton["actif"] \
                and (self.ONGLET_DONNE_DOCK_INACTIF or self.isActiveWindow()):       # W259, D8
            if getattr(self, "_onglet_a_montrer", None) == self._jeton["actif"]:
                # Fenetre de retour au premier plan : montrer l'onglet que le jeton a donne pendant
                # son absence (ONGLET_DONNE_DOCK_INACTIF = False), pas le reprendre (relecture W259, R4).
                self._jeton_appliquer([("activer_onglet", self._jeton["actif"])])
            elif self._jeton["actif"] in visibles:
                self._saisie_du_registre = None     # comme _geste (R1) ; focus vu au battement, ordre
                                                    # inconnu avec la saisie : pas de _saisie_ici
                self._jeton_evenement("clic", id_focus)
            else:
                # L'onglet du jeton a disparu (session terminee, depot masque) : Qt a montre le voisin,
                # ce n'est pas un geste, pas de bail (relecture W259, D5).
                self._jeton = {**self._jeton, "actif": id_focus, "bail_fin": None}
        # Le registre partage : une saisie (saisie.inst, ecrite par tout temoin, d'ici ou d'une autre
        # fenetre) garde comme une touche, sa disparition rend comme Entree ; la souris (souris.inst) garde.
        if etat_instances.saisie_en_cours() is not None:
            if self._saisie_du_registre is None and not self._saisie_ici:
                self._saisie_du_registre = self._jeton["actif"]
            self._jeton_evenement("touche", self._jeton["actif"])
        elif self._saisie_du_registre is not None:
            ecrivante = par_id.get(self._saisie_du_registre)
            if ecrivante is not None and brouillon_en_cours(ecrivante):
                # saisie.inst retire a BROUILLON_MAX sans touche, brouillon encore ouvert : ce n'est
                # pas une Entree (Entree clot le brouillon) ; la garde du brouillon ci-dessous tient
                # l'onglet (relecture 3 W259, defaut 1 ; W260).
                pass
            elif self._jeton["actif"] == self._saisie_du_registre:
                # Le jeton n'a pas change d'onglet depuis la frappe : sinon, l'Entree rendrait un onglet
                # ou l'on n'a pas tape (relecture 4 W260, defaut 5).
                # La voix arrivee dans ce meme passage entre en file AVANT l'Entree, devant les rouges
                # deja en file : l'Entree lui rend l'onglet (ancien ordre, [AUD-20] FO11).
                self._jeton_mettre_en_file(voulus, parle, voix)
                self._jeton_evenement("entree", self._jeton["actif"])
            self._saisie_du_registre = None
        if etat_instances.saisie_en_cours() is None:
            self._saisie_ici = False   # saisie d'ici (temoin) : aucune n'arme le rendu par sa fin (relecture 5, M2)
        # souris.inst reste vrai SOURIS_MAX s : une Entree le rend tout de suite, ce mouvement d'avant
        # ne rouvre pas le bail (relecture 4 W260, defaut 1).
        entree_t = getattr(self, "_jeton_entree_t", None)
        if souris_recente() and (entree_t is None or time.monotonic() - entree_t >= SOURIS_MAX):
            self._jeton_evenement("souris", self._jeton["actif"])
        dicte = etat_instances.dictee_d_un_autre(vers="-")
        if dicte is not None and self._jeton["dictee"] is None:
            onglet = self._pid_vers_onglet(dicte) if dicte != "fenetre" else None
            self._jeton_evenement("dictee_debut", onglet or "hors-dock")   # W259, D7
        elif dicte is None and self._jeton["dictee"] is not None:
            self._jeton_evenement("dictee_fin", self._jeton["dictee"])
        tenante = par_id.get(self._jeton["actif"])
        if tenante is not None and brouillon_en_cours(tenante):
            self._jeton_evenement("touche", self._jeton["actif"])
        self._jeton_mettre_en_file(voulus, parle, voix)
        self._jeton_evenement("tic", devant=voix)
        # Vues du jeton : le cadre a la voix, la demande consommee, quand l'onglet est le sien.
        actif = self._jeton["actif"]
        if cadre is not None and actif == cadre[1] and jeton.peut_parler(self._jeton, actif):
            etat_instances.donner_cadre(cadre[0])
            self._promis, self._clavier_promis = actif, time.monotonic()
        # Session masquee : elle ne prendra jamais l'onglet ([CLA-46]), sa demande se consomme tout de
        # suite, comme l'ancien code (relecture 3 W259, defaut 3 ; W260).
        if cible and (actif == cible or (cible in par_id and cible not in visibles)
                      or (cible not in par_id and etat_instances.demande_de_focus_perimee())):
            etat_instances.demande_de_focus()
            if actif == cible:
                self._promis, self._clavier_promis = actif, time.monotonic()

    def _donner_le_clavier_ancien(self):
        """[CLA-120] PLUS APPELEE (patch 3) ; retiree au patch 4 avec _servir_les_rouges et
        _servir_le_cadre_voulu. La demande de l'arbitre, puis la session qui se met a parler ([CLA-28]).

        Jamais pendant une saisie (temoin saisie.inst vivant) : la demande de l'arbitre
        n'est alors pas consommee, elle attend l'Entree. Puis le professeur, 08/12/2026 :
        « une fois que j'ai fait le enter, le focus part sur la session qui commence a me
        parler juste apres » - une prise de parole vue pendant la saisie n'est donc pas
        notee, elle donne le clavier des que la saisie est close.
        """
        # [CLA-41] la souris qui bouge aussi ; [CLA-63] micro ouvert : le clavier ne va
        # qu'a la session dictee, la demande de l'arbitre attend la fermeture du micro.
        protege = clavier_protege()
        cible = etat_instances.demande_de_focus(consommer=False)
        if cible:
            dicte = etat_instances.dictee_d_un_autre(vers=cible)
            # [CLA-102] NFO2 : ni la voix ni le micro a venir d'une AUTRE session (echange vocal)
            if protege or dicte is not None or etat_instances.echange_d_un_autre(vers=cible):
                if cible != getattr(self, "_cible_retenue", None):
                    self._cible_retenue = cible
                    etat_instances.tracer_dictee(
                        "dock autonome : arbitre -> %s : clavier RETENU (saisie=%s dictee=%s)"
                        % (cible, etat_instances.saisie_en_cours() is not None, dicte))
            else:
                donne = self.activer_session(cible)
                if donne:
                    self._clavier_promis = time.monotonic()
                # [AUD-20] FO13 : onglet inconnu ici, la demande reste un moment pour le panneau.
                if donne or cible in self._identifiants.values() \
                        or etat_instances.demande_de_focus_perimee():
                    etat_instances.demande_de_focus()
                    self._cible_retenue = None
                    etat_instances.tracer_dictee(
                        "dock autonome : arbitre -> %s : clavier %s" % (
                            cible, "donne" if donne else "REFUSE (masque, ou onglet inconnu ici)"))
        parle = etat_instances.onglet_qui_parle()
        dicte = etat_instances.dictee_d_un_autre(vers=parle) if parle else None
        if protege or dicte is not None:
            # Un locuteur qui se tait pendant la saisie est oublie : s'il reparle apres
            # Entree, c'est une nouvelle prise de parole, le clavier doit le suivre.
            if parle is None:
                self._parle_avant = self._parle_retenu = None
            elif parle != getattr(self, "_parle_avant", None) \
                    and parle != getattr(self, "_parle_retenu", None):
                # [CLA-41] trace du retard : une voix suivie 6 a 15 s apres son debut (21:39)
                self._parle_retenu = parle
                etat_instances.tracer_dictee(
                    "dock autonome : voix de %s -> clavier RETENU (saisie=%s dictee=%s)"
                    % (parle, etat_instances.saisie_en_cours() is not None, dicte))
            return
        if parle != getattr(self, "_parle_avant", None):
            # [AUD-20] FO12 : notee seulement si le clavier est donne ; sinon (masque, inconnu)
            # reessayee a chaque battement tant qu'elle parle, tracee une seule fois.
            donne = bool(parle) and self.activer_session(parle)
            if parle and (donne or parle != getattr(self, "_parle_refuse", None)):
                # [CLA-41] trace : « le worker 1339 vient de me parler sans avoir le focus »
                # (le professeur, 21:26), aucune saisie en cours, decision invisible jusque-la.
                etat_instances.tracer_dictee(
                    "dock autonome : voix de %s -> clavier %s (active=%s)"
                    % (parle, "donne" if donne else "REFUSE (masque, ou onglet inconnu ici)",
                       self.isActiveWindow()))
            self._parle_refuse = None if donne else parle
            self._parle_avant = parle if donne else None
        self._servir_le_cadre_voulu(parle)
        self._servir_les_rouges()

    def _publier_les_cadres(self):
        """[AUD-20] FO1 : quelles sessions ont un cadre ici, ecrit seulement au changement."""
        cadres = ([i for v, i in self._identifiants.items() if i and not self._est_masquee(v)],
                  [i for v, i in self._identifiants.items() if i and self._est_masquee(v)])
        if cadres != getattr(self, "_cadres_publies", None) \
                and etat_instances.publier_cadres(*cadres):
            self._cadres_publies = cadres

    def _servir_le_cadre_voulu(self, parle):
        """[AUD-20] FO1 : une voix attend le cadre pour commencer. Appele hors de toute saisie ;
        jamais pendant la voix ou la dictee d'une autre session."""
        voulu = etat_instances.cadre_voulu()
        if voulu is None or parle not in (None, voulu[1]) \
                or etat_instances.dictee_d_un_autre(vers=voulu[1]) is not None:
            return
        # [CLA-102] NFO5-cadre (le professeur, 21/12/2026 : « La voix attend ») : un message tape et non
        # envoye dans une AUTRE session garde le clavier, la voix attend qu'il parte ou soit efface.
        active = self._vue_qui_a_le_clavier()
        if brouillon_en_cours(active) and self._identifiants.get(active) != voulu[1]:
            return
        if self.activer_session(voulu[1]):
            self._clavier_promis = time.monotonic()
            etat_instances.donner_cadre(voulu[0])

    def activer_session(self, identifiant):
        for vue, identifiant_vue in self._identifiants.items():
            if identifiant_vue != identifiant:
                continue
            if self._est_masquee(vue):
                # [CLA-46] depot masque : la session parle, mais ne prend pas le clavier.
                return False
            if not self._en_mosaique:
                index = self._onglet_de(vue)
                if index >= 0:
                    self._onglets.setCurrentIndex(index)
            vue.setFocus()
            # focusChanged se tait quand la fenetre n'est pas active (cf. main_widget).
            self._appliquer_cadre(True)
            return True
        return False

    def _taper_la_dictee(self, vue, texte, valider=True, geste=True):
        """Texte, puis un CR SEUL 300 ms plus tard (cf. main_widget._taper_la_dictee). `geste=False` :
        message automatique (releve), pas une Entree du professeur (relecture 5 W260, M1)."""
        if texte:
            vue.envoyer(texte)
        if valider:
            self._differer(vue, self.PAUSE_VALIDATION_DICTEE,
                           lambda: (vue.envoyer("\r"), message_parti(vue),
                                    geste and self._geste(vue, "entree")))


def dossier_de_la_ligne_de_commande(argv):
    """`claude-dock [dossier]` : le dossier des nouvelles sessions, ou None."""
    reste = list(argv[1:])
    if "--menu" in reste:
        del reste[reste.index("--menu"):reste.index("--menu") + 2]
    return os.path.abspath(reste[0]) if reste else None


def demande_de_la_ligne_de_commande(argv):
    """`claude-dock --menu <ligne>` : la demande du menu de Dolphin qui a LANCE le dock
    (06/11/2026, « fais que ça lance Claude Dock s'il n'est pas ouvert », puis « je ne veux
    pas attendre ») - portee par la ligne de commande, elle n'attend pas que le dock ecoute
    son socket ; None sans `--menu`.
    """
    if "--menu" in argv[1:-1]:
        return argv[argv.index("--menu", 1) + 1]
    return None


def transmettre_au_dock(demande, delai_ms=15000):
    """Passe `demande` (une ligne du menu de Dolphin) au dock qui ecoute deja ; rend sa reponse,
    ou None si aucun dock ne repond (c'est alors a l'appelant d'en etre un)."""
    client = QLocalSocket()
    client.connectToServer(chemin_du_canal())
    if not client.waitForConnected(200):
        return None
    client.write((demande.rstrip("\n") + "\n").encode("utf-8"))
    client.flush()
    reponse = b""
    while client.waitForReadyRead(delai_ms):
        reponse += bytes(client.readAll())
        if b"\n" in reponse:
            break
    client.abort()
    return reponse.decode("utf-8", "replace").strip() or None


def main(argv=None):
    argv = sys.argv if argv is None else argv
    application = QApplication.instance() or QApplication(argv)
    application.setApplicationName("claude-dock")
    application.setDesktopFileName("claude-dock")
    from spyder_claude.autonome import echantillonneur
    echantillonneur.installer()
    dossier = dossier_de_la_ligne_de_commande(argv)
    demande = demande_de_la_ligne_de_commande(argv)
    # Un dock ecoute deja : c'est lui qui sert la demande du menu, et celui-ci s'arrete AVANT
    # `demarrer` (12/11/2026). Sinon il rouvrait toutes les sessions du registre en double et
    # reecrivait la liste du premier ; `ecouter` ne faisait que constater qu'il n'etait pas seul.
    if demande:
        reponse = transmettre_au_dock(demande)
        if reponse is not None:
            if reponse.startswith("refus "):
                QMessageBox.warning(None, "Claude", reponse[len("refus "):])
            return 0
    theme = theme_smartpythoneditor(application)
    fenetre = FenetreClaude(dossier=dossier, theme=theme)
    fenetre.show()
    fenetre.demarrer(demande)
    fenetre.ecouter()
    # [SPE-15] Ici et non en tete de `main` : la fenetre a charge le reste des bibliotheques.
    try:
        from spyder_claude.autonome import verrou_memoire
        verrou_memoire.lancer()
    except Exception as erreur:             # un confort : le dock s'ouvre sans lui
        print("verrou memoire : absent, %r" % erreur, file=sys.stderr)
    code = application.exec_()
    # [SPE-16] Sortie sans closeEvent (quit, derniere fenetre fermee) : la seule trace qui la
    # distingue d'une fermeture demandee, et d'un plantage, qui n'arrive jamais ici.
    etat_instances.tracer_dictee("dock autonome : fin de la boucle Qt, code %s, %s" % (
        code, "apres une fermeture" if fenetre._en_fermeture else "SANS fermeture demandee"))
    return code
