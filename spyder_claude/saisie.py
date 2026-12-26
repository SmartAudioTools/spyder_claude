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
import termios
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
#: [CLA-102] Lecture de l'etat du pty d'une vue sans session qui a le clavier : une invite de mot de
#: passe apparue sans touche (sudo appele par un script au bout de trois minutes) tient le temoin.
VEILLE_INVITE = 0.5
# [CLA-102] Entree dans une vue sans session rend la console (le professeur, 21/12/2026 : « le enter
# il est cense debloquer la console ») ; le temoin reste GRACE_ENTREE s, le temps qu'un sudo ou un ssh
# affiche son invite et que la veille (VEILLE_INVITE) la tienne. Au-dela, une invite plus lente n'est
# plus protegee avant d'etre vue par la veille.
GRACE_ENTREE = 3.0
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


def invite_sans_echo(pid_shell):
    """[CLA-102] Le pty du shell `pid_shell` attend un mot de passe : echo coupe ET mode ligne tenu
    (sudo, getpass, read -s). L'invite du shell (readline) et les programmes en mode brut (ssh, vim,
    less) coupent l'echo aussi, mais quittent le mode ligne : mesure du 20/12/2026 (W228, sonde pty).
    Ce qu'elle attrape a tort : un `read -s` ou un sudo laisse en attente. Ne voit pas un mot de
    passe demande dans une session ssh (le pty local est alors en mode brut)."""
    if not pid_shell:
        return False
    try:
        fd = os.open("/proc/%d/fd/0" % pid_shell, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        lflag = termios.tcgetattr(fd)[3]
    except termios.error:
        return False
    finally:
        os.close(fd)
    return not lflag & termios.ECHO and bool(lflag & termios.ICANON)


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
    """Entree sans Maj ni Alt (envoi ; Alt+Entree = saut de ligne, relecture 6 W260), Echap, Ctrl+C (abandon)."""
    if touche in _TOUCHES_ENTREE:
        return not modificateurs & (Qt.ShiftModifier | Qt.AltModifier)
    if touche == Qt.Key_Escape:
        return True
    return touche == Qt.Key_C and bool(modificateurs & Qt.ControlModifier)


class TemoinDeSaisie(QObject):
    """Pose `saisie.inst` pour la session de `vue` tant que le professeur y ecrit.

    `pid_de_la_session` : appelable sans argument, rend le PID de l'instance Claude de
    cet onglet (etat_instances.pid_de_l_onglet), ou None : console du « + », onglet dont
    claude est sorti. Le temoin porte alors le PID du shell de la vue ([CLA-102] RF-N1 : sans
    lui, la session qui parlait prenait le clavier pendant la frappe d'un mot de passe sudo ;
    claude-voix.sh tient tout PID de saisie.inst pour occupant). Dans une telle vue, Entree ne
    clot pas la saisie : le mot de passe se tape APRES elle ; le temoin vit jusqu'a
    BROUILLON_MAX apres la derniere touche, puis tout se clot (voir _entretenir). Et tant que
    la vue a le clavier, une invite de mot de passe SANS frappe recente (sudo d'un script lance
    il y a trois minutes) tient aussi le temoin : `invite_sans_echo`, relue toutes les
    VEILLE_INVITE s, jusqu'a la fin de l'invite ou la perte du clavier par la vue.
    `dossier` : le registre (tests) ; defaut, etat_instances.dossier_etat().
    `geste` : [CLA-120] appelable(genre) qui remet au jeton du dock chaque geste du professeur dans
    la vue : « clic », « molette » (prennent), « souris », « touche » (gardent), « entree » (rend).
    """

    def __init__(self, vue, pid_de_la_session, dossier=None, geste=None):
        super().__init__(vue)
        self._vue = vue
        self._pid_de_la_session = pid_de_la_session
        self._dossier = dossier
        self._geste = geste or (lambda genre: None)
        # Le PID du temoin pose par cette vue, dans un dict et non un attribut : la vue
        # detruite (onglet ferme en pleine frappe) retire le temoin sans passer par `self`,
        # dont l'enveloppe Python peut deja etre partie. Sinon 45 s de silence.
        self._etat = {"pid": None, "relu": 0.0}
        self.brouillon = False   # meme sans PID connu (shell, session qui demarre)
        self._touche = 0.0       # monotonic de la derniere touche de ce brouillon
        self._entretien = QTimer(self)
        self._entretien.setInterval(BROUILLON_ENTRETIEN * 1000)
        self._entretien.timeout.connect(self._entretenir)
        self._veille = QTimer(self)
        self._veille.setInterval(int(VEILLE_INVITE * 1000))
        self._veille.timeout.connect(self._veiller)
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

    def _pid(self):
        """Le PID de l'instance Claude de l'onglet, a defaut celui de son shell, ou None."""
        pid = self._pid_de_la_session()
        if pid is None:
            pid_shell = getattr(self._vue, "pid_shell", None)
            pid = (pid_shell() if pid_shell is not None else 0) or None
        return pid

    def _sans_session(self):
        """La vue n'a pas d'instance Claude : un shell, ou ce qu'on y lance ([CLA-102])."""
        return self._pid_de_la_session() is None

    def _poser(self):
        # Le PID est relu au plus une fois par seconde : claude relance dans le meme
        # onglet sans Entree ne doit pas laisser un temoin au nom d'une instance morte.
        pid = self._etat["pid"]
        if pid is None or time.monotonic() - self._etat["relu"] >= 1.0:
            nouveau = self._pid()
            self._etat["relu"] = time.monotonic()
            if nouveau != pid and pid is not None:
                etat_instances.retirer_saisie(pid, self._dossier)
            pid = nouveau
        self._etat["pid"] = pid
        if pid is not None:
            etat_instances.poser_saisie(pid, self._dossier)

    def _entretenir(self):
        """Le message n'est pas parti : saisie.inst reste frais, jusqu'a BROUILLON_MAX.
        Retire ensuite, sans attendre ses 45 s de peremption ; le brouillon, lui, reste ouvert,
        sauf dans une vue sans session, ou Entree ne le clot pas : les rouges y attendraient sans
        fin derriere une console laissee au premier plan ([CLA-102])."""
        if time.monotonic() - self._touche < BROUILLON_MAX - 1:   # 1 s : jeu du minuteur
            self._poser()
        elif self._sans_session():
            self.clore()
            if self._etat.get("invite"):
                self._poser()        # l'invite tient le temoin : pas de trou jusqu'a la veille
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
        pid = self._pid_de_la_session()   # survoler une console ne retient pas les voix
        if pid is not None:
            etat_instances.poser_saisie(pid, self._dossier,
                                        fichier_temoin=etat_instances.FICHIER_SOURIS)
            try:
                with open(os.path.join(self._dossier or etat_instances.dossier_etat(),
                                       FICHIER_SOURIS_DUREE), "w", encoding="utf-8") as fichier:
                    fichier.write(f"{int(SOURIS_MAX)}\n")
            except OSError:
                pass   # la voix garde alors ses 10 s : plus lente, jamais sans le focus

    def _veiller(self):
        """[CLA-102] Vue sans session au clavier : l'invite de mot de passe tient le temoin.
        [CLA-107] Fenetre du dock inactive comprise (le professeur va chercher le mot de passe dans
        une autre application) : sans temoin, une voix ou une session en attente deplacait le focus
        du dock inactif, et le mot de passe tape au retour partait dans une session Claude. Le
        professeur, 20/12/2026 : « il faudrait que ces fenetre de konsole, retiennent le focus tant
        qu'on a pas valide avec ENter ». La veille continue donc de lire le pty tant que la vue tient
        le focus de sa fenetre ; l'invite finie sans Entree (Ctrl+C, delai de sudo, shell tue) retire
        le temoin a la passe suivante, la vue fermee par `destroyed`.
        Ce qu'elle attrape a tort : un sudo ou read -s oublie au premier plan du dock fait attendre
        chaque voix jusqu'a ATTENTE_MICRO_MAX (330 s, claude-voix.sh), puis elle parle sans prendre
        le clavier."""
        if self._garde_le_focus() and self._sans_session():
            pid_shell = getattr(self._vue, "pid_shell", lambda: 0)()
            if invite_sans_echo(pid_shell):
                self._geste("touche")      # [CLA-120] l'invite de mot de passe garde le jeton
                self._etat["invite"] = True
                self._poser()
                return
        else:
            self._veille.stop()
        if self._etat.get("invite"):
            self._etat["invite"] = False
            if not self._entretien.isActive():     # aucune frappe recente ne le tient
                self._retirer()

    def _fin_de_grace(self):
        """Apres Entree dans une console : rien n'a ete retape ni aucune invite vue, on rend."""
        if not self.brouillon and not self._etat.get("invite"):
            self._retirer()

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

    def _garde_le_focus(self):
        """[CLA-107] La vue tient le focus de SA fenetre, active ou non : c'est la que vont les
        touches au retour du professeur. QApplication.focusWidget() est None quand le dock est
        inactif, d'ou la lecture sur la fenetre. Mais si une AUTRE fenetre de l'application
        est active (Spyder : editeur, dialogue, dock detache), les touches y vont : plus rien
        a retenir."""
        fenetre = self._vue.window()
        if QApplication.activeWindow() not in (None, fenetre):
            return False
        actif = fenetre.focusWidget()
        return actif is not None and (actif is self._vue or self._vue.isAncestorOf(actif))

    def _focus_parti(self):
        """Clore seulement si le clavier a quitte la VUE : passer d'un enfant du terminal
        a un autre (barre de defilement emulee, clic) n'est pas un changement d'onglet."""
        if not self._a_le_clavier():
            self.clore()

    def eventFilter(self, objet, evenement):  # noqa: N802 - API Qt
        genre = evenement.type()
        # [CLA-120] decision 2a (le professeur, 22/12/2026 23:22) : « il faut cliquer dedans pour le
        # prendre, ou glisser deux doigts, le mouvement servant seulement a garder un focus deja pris ».
        if genre == QEvent.MouseButtonPress:
            self._geste("clic")
        elif genre == QEvent.Wheel:
            self._geste("molette")
        elif genre in _SOURIS and self._a_le_clavier():
            self._geste("souris")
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
            # [CLA-102] Vue sans session : Entree lance une commande (sudo, ssh) dont la suite se
            # tape encore ici ; elle ouvre ou prolonge la saisie au lieu de la clore.
            entree_shell = touche in _TOUCHES_ENTREE and self._sans_session()
            # [CLA-120] Entree (sans Maj) dans une session rend le jeton ; toute autre touche le garde,
            # Entree d'une console aussi (la suite, sudo ou ssh, se tape encore ici).
            self._geste("entree" if (touche in _TOUCHES_ENTREE and not entree_shell
                                     and not mods & (Qt.ShiftModifier | Qt.AltModifier))
                        else "touche")   # Alt+Entree : saut de ligne (relecture 5 W260, m3)
            if entree_shell:
                # La ligne est partie : le brouillon est clos, les rouges ne l'attendent plus.
                self.brouillon = False
                self._entretien.stop()
                self._poser()
                QTimer.singleShot(int(GRACE_ENTREE * 1000), self._fin_de_grace)
            elif touche_close_la_saisie(touche, mods):
                self.clore()
            elif (self.brouillon
                  or touche_ouvre_la_saisie(touche, mods, evenement.text())):
                self.brouillon = True
                self._touche = time.monotonic()
                self._entretien.start()
                # [AUD-20] FO14 : saisie ouverte, toute touche la prolonge (retour arriere,
                # fleches, Maj+Entree), pas seulement les caracteres.
                self._poser()
        elif genre == QEvent.FocusIn and self._sans_session():
            self._veille.start()
        elif (genre == QEvent.FocusOut and self.brouillon
              and evenement.reason() not in _RAISONS_SANS_FIN):
            # Differe : pendant FocusOut, le nouveau detenteur n'est pas encore sur.
            QTimer.singleShot(0, self._focus_parti)
        return False
