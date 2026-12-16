# -*- coding: utf-8 -*-
"""Temoin de saisie : taper dans une session, c'est prendre le micro ([CLA-28]).

Le professeur, 08/12/2026 : « le fait d'ecrire doit etre considere comme une prise micro,
les autres sessions attendent qu'on ait valide le message avant de nous parler, car je suis
incapable d'ecrire en ecoutant une voix qui est sur un autre sujet ». Et : « une fois que
j'ai fait le enter, le focus part sur la session qui commence a me parler juste apres ».

Ce filtre d'evenements, pose sur chaque vue comme BarreDefilementEmulee, tient le temoin
`saisie.inst` du registre (etat_instances.poser_saisie / retirer_saisie) :
  - une touche IMPRIMABLE (sans Ctrl ni Alt) ou un collage le pose ; toute touche le rafraichit ;
  - Entree (sans Maj), Echap, Ctrl+C le retirent : le message est valide ou abandonne ;
  - la perte du clavier par l'onglet le retire aussi (changement d'onglet, clic dans une
    autre session), SAUF le passage a une autre application : la ligne tapee attend.
claude-voix.sh met alors toute parole en file (contrat : SmartOS_essais/equipe/w102/
contrat_saisie.md), et le panneau ne deplace plus le clavier tant que le temoin vit.

Tant que le message n'est pas parti, le dock entretient le temoin ([CLA-63]) : sa date ne dit
plus « derniere touche », et une pause de reflexion ne rend ni la parole ni le clavier.

Ce que ce temoin attrape a tort : une ligne effacee au retour arriere, ou laissee la sans
Entree, garde le micro jusqu'a BROUILLON_MAX apres la derniere touche, et les sessions en attente
(rouges) jusqu'a Entree, Echap ou un changement d'onglet.
"""

import os
import time

from qtpy.QtCore import QEvent, QObject, Qt, QTimer
from qtpy.QtWidgets import QApplication

from spyder_claude import etat_instances

#: Les touches qui closent une saisie : validee (Entree) ou abandonnee (Echap, Ctrl+C).
_TOUCHES_ENTREE = (Qt.Key_Return, Qt.Key_Enter)
#: Perte du clavier qui NE close PAS la saisie : la fenetre passe derriere une autre
#: application, ou un menu surgit ; la ligne tapee est toujours la, en attente.
_RAISONS_SANS_FIN = (Qt.ActiveWindowFocusReason, Qt.PopupFocusReason)

#: [CLA-41] La souris qui bouge (ou la molette) sur la session qui a le clavier : le professeur y est, le
#: clavier ne doit pas partir ailleurs. Le professeur, 10/12/2026 : « on peux aussi prendre
#: en compte les mouvements de souris dans la session active ». En memoire SEULEMENT, pas
#: dans saisie.inst : bouger la souris garde le clavier, mais ne fait pas taire les voix.
#: 3 s et non plus 10 (le professeur, 15/12/2026 16:35) : les voix s'enchainent plus vite. Le dock
#: l'ecrit dans souris.duree : claude-voix.sh attend ainsi toujours autant que le dock QUI TOURNE
#: retient le clavier (10 s sans ce fichier), sinon une voix partirait sans le focus.
SOURIS_MAX = 3.0
FICHIER_SOURIS_DUREE = "souris.duree"
#: [CLA-63] Un message commence et pas envoye fait attendre les voix tout ce temps apres la derniere
#: touche, puis saisie.inst est RETIRE. Une minute : le professeur, 16/12/2026 (« 5 min c'est trop
#: long »). Reste sous les 330 s de claude-voix.sh (ATTENTE_MICRO_MAX), ou une voix retenue se force.
BROUILLON_MAX = 60
#: Rafraichissement de saisie.inst pendant une pause, bien sous etat_instances.SAISIE_MAX (45 s) :
#: un dock tue en pleine saisie ne fait donc taire les voix que 45 s.
BROUILLON_ENTRETIEN = 10
_SOURIS = (QEvent.MouseMove, QEvent.HoverMove, QEvent.Wheel)
_derniere_souris = {"t": None}


def souris_recente(maintenant=None):
    """La souris a bouge sur une session il y a moins de SOURIS_MAX secondes."""
    t = _derniere_souris["t"]
    maintenant = time.monotonic() if maintenant is None else maintenant
    return t is not None and maintenant - t < SOURIS_MAX


def clavier_protege():
    """Ni une saisie en cours (saisie.inst), ni une souris qui bouge sur une session."""
    return etat_instances.saisie_en_cours() is not None or souris_recente()


def clavier_libre_pour(identifiant=None):
    """L'onglet peut prendre le clavier sans geste du professeur : ni saisie ni souris en cours,
    ni echange vocal d'une autre session ([AUD-20] FO2, FO4, FO8)."""
    return not clavier_protege() and not etat_instances.echange_d_un_autre(vers=identifiant)


def brouillon_en_cours(vue):
    """Un texte tape dans `vue` et ni envoye ni abandonne, sans limite de temps ([CLA-63]).

    saisie.inst expire 45 s apres la derniere touche (il fait taire les voix) : passe ce delai,
    une session au rouge prenait le clavier au milieu d'un message. Un rouge, lui, peut attendre.
    """
    temoin = getattr(vue, "temoin_de_saisie", None)
    return temoin is not None and temoin.brouillon


def message_parti(vue):
    """La ligne de `vue` est partie sans touche Entree : dictee validee par le dock ([CLA-63])."""
    temoin = getattr(vue, "temoin_de_saisie", None)
    if temoin is not None:
        temoin.clore()


def etat_change(vue, avant, apres):
    """Une session qui quitte l'attente a recu sa reponse : un choix se valide par son seul
    chiffre, sans Entree, et laisserait sinon un brouillon ouvert ([CLA-63]).
    Etat inconnu (None : entree du registre absente un instant) : rien n'est dit parti."""
    if avant == "waiting" and apres not in (None, "waiting"):
        message_parti(vue)


def prochain_rouge(rouges, etats, active):
    """La session passee en attente qui doit recevoir le clavier, ou None ([AUD-20] FO11).

    `rouges` : vues en attente, la plus ancienne en tete (epuree ici de celles qui ne le sont
    plus, et de celle qui a deja le clavier). Aucune tant que la session au clavier est elle-meme
    en attente : deux rouges se prenaient le clavier, et la premiere restait sans reponse.
    """
    rouges[:] = [v for v in rouges if v is not active and etats.get(v) == "waiting"]
    if active is not None and etats.get(active) == "waiting":
        return None
    return rouges[0] if rouges else None


def touche_ouvre_la_saisie(touche, modificateurs, texte):
    """Une touche qui ecrit un caractere dans la ligne de saisie, ou qui y colle un texte."""
    if touche == Qt.Key_V and modificateurs & Qt.ControlModifier \
            and modificateurs & Qt.ShiftModifier:
        return True
    if touche == Qt.Key_Insert and modificateurs & Qt.ShiftModifier:
        return True
    if modificateurs & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
        return False
    return bool(texte) and texte.isprintable()


def touche_close_la_saisie(touche, modificateurs):
    """Entree sans Maj (envoi), Echap, Ctrl+C (abandon)."""
    if touche in _TOUCHES_ENTREE:
        return not modificateurs & Qt.ShiftModifier
    if touche == Qt.Key_Escape:
        return True
    return touche == Qt.Key_C and bool(modificateurs & Qt.ControlModifier)


class TemoinDeSaisie(QObject):
    """Pose `saisie.inst` pour la session de `vue` tant que le professeur y ecrit.

    `pid_de_la_session` : appelable sans argument, rend le PID de l'instance Claude de
    cet onglet (etat_instances.pid_de_l_onglet), ou None (shell nu : pas de temoin).
    `dossier` : le registre (tests) ; defaut, etat_instances.dossier_etat().
    """

    def __init__(self, vue, pid_de_la_session, dossier=None):
        super().__init__(vue)
        self._vue = vue
        self._pid_de_la_session = pid_de_la_session
        self._dossier = dossier
        # Le PID du temoin pose par cette vue, dans un dict et non un attribut : la vue
        # detruite (onglet ferme en pleine frappe) retire le temoin sans passer par `self`,
        # dont l'enveloppe Python peut deja etre partie. Sinon 45 s de silence.
        self._etat = {"pid": None, "relu": 0.0}
        self.brouillon = False   # meme sans PID connu (shell, session qui demarre)
        self._touche = 0.0       # monotonic de la derniere touche de ce brouillon
        self._entretien = QTimer(self)
        self._entretien.setInterval(BROUILLON_ENTRETIEN * 1000)
        self._entretien.timeout.connect(self._entretenir)
        vue.temoin_de_saisie = self
        etat, dossier_ = self._etat, dossier
        vue.destroyed.connect(
            lambda *_: etat["pid"] is not None
            and etat_instances.retirer_saisie(etat["pid"], dossier_))
        self._widgets = set(vue.widgets_du_terminal())
        for widget in self._widgets:
            widget.installEventFilter(self)

    @property
    def en_saisie(self):
        return self._etat["pid"] is not None

    def _poser(self):
        # Le PID est relu au plus une fois par seconde : claude relance dans le meme
        # onglet sans Entree ne doit pas laisser un temoin au nom d'une instance morte.
        pid = self._etat["pid"]
        if pid is None or time.monotonic() - self._etat["relu"] >= 1.0:
            nouveau = self._pid_de_la_session()
            self._etat["relu"] = time.monotonic()
            if nouveau != pid and pid is not None:
                etat_instances.retirer_saisie(pid, self._dossier)
            pid = nouveau
        self._etat["pid"] = pid
        if pid is not None:
            etat_instances.poser_saisie(pid, self._dossier)

    def _entretenir(self):
        """Le message n'est pas parti : saisie.inst reste frais, jusqu'a BROUILLON_MAX.
        Retire ensuite, sans attendre ses 45 s de peremption ; le brouillon, lui, reste ouvert."""
        if time.monotonic() - self._touche < BROUILLON_MAX - 1:   # 1 s : jeu du minuteur
            self._poser()
        else:
            self._entretien.stop()
            self._retirer()

    def _poser_souris(self):
        # [CLA-63] souris.inst : la voix d'une autre session attend au lieu de parler sans le
        # focus. Une recherche du PID au plus par seconde (MouseMove arrive en rafale).
        maintenant = time.monotonic()
        if maintenant - self._etat.get("souris", 0.0) < 1.0:
            return
        self._etat["souris"] = maintenant
        pid = self._pid_de_la_session()
        if pid is not None:
            etat_instances.poser_saisie(pid, self._dossier,
                                        fichier_temoin=etat_instances.FICHIER_SOURIS)
            try:
                with open(os.path.join(self._dossier or etat_instances.dossier_etat(),
                                       FICHIER_SOURIS_DUREE), "w", encoding="utf-8") as fichier:
                    fichier.write(f"{int(SOURIS_MAX)}\n")
            except OSError:
                pass   # la voix garde alors ses 10 s : plus lente, jamais sans le focus

    def clore(self):
        self.brouillon = False
        self._entretien.stop()
        self._retirer()

    def _retirer(self):
        pid = self._etat["pid"]
        if pid is not None:
            etat_instances.retirer_saisie(pid, self._dossier)
            self._etat["pid"] = None

    def _a_le_clavier(self):
        actif = QApplication.focusWidget()
        return actif is not None and (actif is self._vue or self._vue.isAncestorOf(actif))

    def _focus_parti(self):
        """Clore seulement si le clavier a quitte la VUE : passer d'un enfant du terminal
        a un autre (barre de defilement emulee, clic) n'est pas un changement d'onglet."""
        if not self._a_le_clavier():
            self.clore()

    def eventFilter(self, objet, evenement):  # noqa: N802 - API Qt
        genre = evenement.type()
        if genre in _SOURIS:
            # Seule la session qui a le clavier compte : en survoler une autre, ou le dock
            # derriere une autre application, ne retient ni clavier ni voix. Le professeur,
            # 15/12/2026 : « c'est pas sur une session du doc, c'est sur LA session qui
            # retient le focus ».
            if not self._a_le_clavier():
                return False
            _derniere_souris["t"] = time.monotonic()
            self._poser_souris()
        elif genre == QEvent.KeyPress:
            touche, mods = evenement.key(), evenement.modifiers()
            if touche_close_la_saisie(touche, mods):
                self.clore()
            elif self.brouillon or touche_ouvre_la_saisie(touche, mods, evenement.text()):
                self.brouillon = True
                self._touche = time.monotonic()
                self._entretien.start()
                # [AUD-20] FO14 : saisie ouverte, toute touche la prolonge (retour arriere,
                # fleches, Maj+Entree), pas seulement les caracteres.
                self._poser()
        elif (genre == QEvent.FocusOut and self.brouillon
              and evenement.reason() not in _RAISONS_SANS_FIN):
            # Differe : pendant FocusOut, le nouveau detenteur n'est pas encore sur.
            QTimer.singleShot(0, self._focus_parti)
        return False
