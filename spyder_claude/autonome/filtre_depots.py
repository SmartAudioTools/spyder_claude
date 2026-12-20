"""[CLA-46] Un seul dock, des depots coches : le filtre d'affichage du dock autonome.

Le professeur, 11/12/2026 00:25 (guichet W123) : « Un seul + cases » - UN seul dock, une
combobox de depots cochables qui filtre l'affichage ; registre claude-windows, voix, dictee
et focus restent uniques. Cahier (Superviseur SmartOS, 10/12 22:18) : le filtre s'applique
aux sessions, aux conversations passees et au depot par defaut du « + » ; deux jeux de cases
memorises, « pro » et « perso », rappelables d'un clic.

Alternative ecartee : deux docks paralleles (un par usage), refusee par le professeur a
00:25 - registre, voix, dictee et focus auraient du etre partages entre deux processus.

Un depot = un dossier de session, tel que le menu du « + » les nomme (chemin sans « / »
final). Le filtre retient les depots MASQUES, pas les coches : un depot jamais vu (session
ouverte ailleurs, « Autre dossier… ») est donc visible par defaut. Un jeu, lui, retient ses
depots COCHES : le rappeler masque tout le reste, y compris ce qui est apparu depuis.

Rien ici ne tue ni ne suspend une session : une session masquee tourne, parle, dicte ;
seul son onglet (ou sa cellule) n'est pas montre.
"""

import json
import os

from qtpy.QtCore import QEvent, Qt, Signal
from qtpy.QtGui import QPainter, QStandardItem, QStandardItemModel
from qtpy.QtWidgets import QComboBox

CLE_MASQUES = "depots_masques"
CLE_JEUX = "jeux_de_depots"
JEUX = ("pro", "perso")
#: [CLA-68] La case est DANS le libelle : sous la feuille de Spyder, l'indicateur de
#: Qt.CheckStateRole ne dessine rien pour un depot coche et un carre sombre a peine visible
#: pour un decoche, que le professeur lisait comme une coche (filtre « inverse », 13/12/2026).
COCHE = "\u2611"      # ☑
DECOCHE = "\u2610"    # ☐


def normaliser(dossier):
    """Le dossier tel que le compare le filtre, ou None s'il n'en est pas un."""
    if not isinstance(dossier, str) or not dossier:
        return None
    return dossier.rstrip("/") or "/"


def _liste_json(reglages, cle):
    try:
        valeur = json.loads(reglages.value(cle, "") or "[]")
    except (TypeError, ValueError):
        return []
    return valeur


def lire_masques(reglages):
    valeur = _liste_json(reglages, CLE_MASQUES)
    return {d for d in map(normaliser, valeur if isinstance(valeur, list) else []) if d}


def ecrire_masques(reglages, masques):
    reglages.setValue(CLE_MASQUES, json.dumps(sorted(masques)))
    reglages.sync()


def lire_jeux(reglages):
    """{nom: [depots coches]} pour les jeux enregistres ; un jeu absent n'y est pas."""
    valeur = _liste_json(reglages, CLE_JEUX)
    if not isinstance(valeur, dict):
        return {}
    jeux = {}
    for nom, depots in valeur.items():
        if nom in JEUX and isinstance(depots, list):
            jeux[nom] = [d for d in map(normaliser, depots) if d]
    return jeux


def enregistrer_jeu(reglages, nom, coches):
    jeux = lire_jeux(reglages)
    jeux[nom] = sorted({d for d in map(normaliser, coches) if d})
    reglages.setValue(CLE_JEUX, json.dumps(jeux))
    reglages.sync()


def masques_du_jeu(jeu, connus):
    """Les depots a masquer pour rappeler `jeu` (liste de coches) parmi `connus`."""
    coches = set(jeu)
    return {d for d in map(normaliser, connus) if d and d not in coches}


def est_masque(dossier, masques):
    return normaliser(dossier) in masques


def filtrer(dossiers, masques):
    """`dossiers` sans les masques, dans leur ordre."""
    return [d for d in dossiers if not est_masque(d, masques)]


class ComboDepots(QComboBox):
    """Le bouton en oeil du coin ([CLA-88], le professeur, 16/12/2026 : « juste une icone avec un
    oeil qui ouvre le menu ») ; toujours une QComboBox, dont seul le dessin change : le menu et
    ses gestes restent ceux de [CLA-46]. La liste : une ligne de titre (« 3/5 » depots affiches,
    ou le jeu en vigueur), les jeux, les depots a cocher, puis « Enregistrer … ». Cocher ou decocher garde la liste
    ouverte (plusieurs cases d'un coup) ; un jeu ou un enregistrement la ferme.

    Le dock fournit `connus()` (tous les depots a proposer) et lit/ecrit le filtre par les
    signaux ; la combobox ne garde aucun etat propre au-dela de son modele."""

    #: l'ensemble des depots masques, apres un geste de l'utilisateur
    sig_masques = Signal(object)
    #: (nom du jeu, liste des depots coches) a enregistrer
    sig_enregistrer = Signal(str, object)

    ROLE_DEPOT = Qt.UserRole + 1
    ROLE_ACTION = Qt.UserRole + 2
    ROLE_COCHE = Qt.UserRole + 3     # [CLA-68] bool ; jamais Qt.CheckStateRole (cf. COCHE)

    def __init__(self, connus, masques, jeux, parent=None, icone=None):
        super().__init__(parent)
        self._icone = icone            # QIcon ; None : la combobox ordinaire
        self._connus = connus          # callable -> liste de dossiers
        self._masques = masques        # callable -> ensemble
        self._jeux = jeux              # callable -> {nom: coches}
        self.setModel(QStandardItemModel(self))
        self.setToolTip("Dépôts affichés : cocher ce que ce dock montre "
                        "(sessions, conversations passées, « + »)")
        self.setAttribute(Qt.WA_Hover)
        # Etroite dans le coin (le dock fixe sa taille) ; la liste, elle, s'elargit.
        self.view().setMinimumWidth(320)
        self.view().viewport().installEventFilter(self)
        # Clavier (Entree sur une ligne) : meme geste que la souris, la ligne de titre reste.
        self.activated.connect(self._au_clavier)
        self.reconstruire()

    def _au_clavier(self, rangee):
        if rangee > 0:
            self.activer_ligne(rangee)
        self.setCurrentIndex(0)

    # -------------------------------------------------------------- modele

    def _titre(self, masques, connus):
        visibles = [d for d in connus if not est_masque(d, masques)]
        masques_connus = masques & {normaliser(d) for d in connus}
        for nom, coches in self._jeux().items():
            if connus and masques_connus == masques_du_jeu(coches, connus):
                return nom
        return "%d/%d" % (len(visibles), len(connus))

    def reconstruire(self):
        """Refait les lignes depuis l'etat du dock (a l'ouverture de la liste, et apres
        chaque geste)."""
        modele = self.model()
        modele.clear()
        connus, masques, jeux = list(self._connus()), set(self._masques()), self._jeux()
        titre = QStandardItem(self._titre(masques, connus))
        titre.setFlags(Qt.ItemIsEnabled)
        modele.appendRow(titre)
        for nom in JEUX:
            ligne = QStandardItem("★ Jeu « %s »" % nom)
            ligne.setData(("jeu", nom), self.ROLE_ACTION)
            if nom not in jeux:
                ligne.setFlags(Qt.NoItemFlags)
                ligne.setToolTip("Pas encore enregistré")
            modele.appendRow(ligne)
        self.insertSeparator(modele.rowCount())
        for dossier in connus:
            ligne = QStandardItem()
            ligne.setToolTip(dossier)
            ligne.setData(dossier, self.ROLE_DEPOT)
            ligne.setFlags(Qt.ItemIsEnabled)
            self._cocher(ligne, not est_masque(dossier, masques))
            modele.appendRow(ligne)
        self.insertSeparator(modele.rowCount())
        for nom in JEUX:
            ligne = QStandardItem("Enregistrer ces cases comme « %s »" % nom)
            ligne.setData(("enregistrer", nom), self.ROLE_ACTION)
            modele.appendRow(ligne)
        self.setCurrentIndex(0)

    @staticmethod
    def _nom(dossier):
        return os.path.basename(dossier.rstrip("/")) or "/"

    def _cocher(self, ligne, coche):
        ligne.setData(bool(coche), self.ROLE_COCHE)
        ligne.setText("%s %s" % (COCHE if coche else DECOCHE,
                                 self._nom(ligne.data(self.ROLE_DEPOT))))

    def _est_coche(self, ligne):
        return bool(ligne.data(self.ROLE_COCHE))

    def coches(self):
        modele = self.model()
        return [modele.item(i).data(self.ROLE_DEPOT) for i in range(modele.rowCount())
                if modele.item(i) is not None and modele.item(i).data(self.ROLE_DEPOT)
                and self._est_coche(modele.item(i))]

    def _masques_absents(self):
        """Les masques des depots que la liste ne montre pas (sessions fermees, dossier
        demonte) : un clic ailleurs ne doit pas les effacer (relecteur W129)."""
        connus = set(map(normaliser, self._connus()))
        return {m for m in map(normaliser, self._masques()) if m and m not in connus}

    def masques_coches(self):
        """Les depots decoches dans le modele (l'etat que la liste montre), plus les masques
        des depots absents de la liste."""
        modele = self.model()
        return self._masques_absents() | {normaliser(modele.item(i).data(self.ROLE_DEPOT))
                for i in range(modele.rowCount())
                if modele.item(i) is not None and modele.item(i).data(self.ROLE_DEPOT)
                and not self._est_coche(modele.item(i))}

    # -------------------------------------------------------------- dessin

    def paintEvent(self, evenement):
        """L'oeil seul, sans cadre ni fleche ; un voile au survol, comme ses voisins."""
        if self._icone is None:
            super().paintEvent(evenement)
            return
        peintre = QPainter(self)
        if self.underMouse():
            voile = self.palette().windowText().color()
            voile.setAlpha(40)
            peintre.fillRect(self.rect(), voile)
        cadre = self.iconSize()
        zone = self.rect()
        zone.setSize(cadre)
        zone.moveCenter(self.rect().center())
        self._icone.paint(peintre, zone)

    # -------------------------------------------------------------- gestes

    def wheelEvent(self, evenement):
        """Une QComboBox fermee change de ligne a la molette, donc cocherait un depot."""
        evenement.ignore()

    def showPopup(self):
        self.reconstruire()
        super().showPopup()

    def activer_ligne(self, rangee):
        """Le geste sur la ligne `rangee` ; rend True si la liste doit rester ouverte.
        Separe de l'evenement souris pour etre appele par les tests."""
        item = self.model().item(rangee)
        if item is None:
            return True
        if item.data(self.ROLE_DEPOT):
            self._cocher(item, not self._est_coche(item))
            self.sig_masques.emit(self.masques_coches())
            self.model().item(0).setText(self._titre(set(self._masques()),
                                                     list(self._connus())))
            return True
        action = item.data(self.ROLE_ACTION)
        if not action or not (item.flags() & Qt.ItemIsEnabled):
            return True
        genre, nom = action
        if genre == "jeu":
            self.sig_masques.emit(self._masques_absents()
                                  | masques_du_jeu(self._jeux().get(nom, []), self._connus()))
        else:
            self.sig_enregistrer.emit(nom, self.coches())
        self.reconstruire()
        return False

    def eventFilter(self, objet, evenement):
        if objet is self.view().viewport() and evenement.type() == QEvent.MouseButtonRelease:
            index = self.view().indexAt(evenement.pos())
            if index.isValid():
                if not self.activer_ligne(index.row()):
                    self.hidePopup()
                return True
        return super().eventFilter(objet, evenement)
