# -*- coding: utf-8 -*-
"""Le registre d'etat des instances Claude, vu depuis Spyder.

CE QUE CE MODULE NE FAIT PAS : il n'invente aucun etat. Tout ce qu'il lit est ecrit par
`claude-window.sh`, le hook qui arbitre deja les fenetres Konsole — un fichier par
instance dans `$XDG_RUNTIME_DIR/claude-windows/inst-<pid>`, format shell :

    CW_STATE=waiting|idle|busy      ce que fait l'instance
    CW_SINCE=<nanosecondes>         depuis quand (sert a ordonner la file d'attente)
    CW_KONSOLE=<pid de fenetre>     la fenetre a activer ; pour un panneau, le PID de Spyder
    CW_SVC=<service D-Bus>          « spyder » quand l'instance vit dans un panneau
    CW_SESSION=<numero>             l'onglet ; pour un panneau, son identifiant

POURQUOI LE MEME REGISTRE, ET PAS UN A NOUS. C'est la seule facon de garder « tout le
travail fait sur le comportement des instances de Claude » : l'arbitre compare les
instances ENTRE ELLES (qui attend depuis le plus longtemps, qui a la parole, qui a le
focus). Un panneau Spyder qui tiendrait son propre registre serait invisible de cet
arbitrage, et deux dispositifs concurrents se disputeraient le focus. Ici, un onglet du
panneau est une instance comme une autre : elle prend son rang dans les memes files.

CE QUI CHANGE POUR UN PANNEAU, ET C'EST TOUT : la fenetre a activer est celle de Spyder
(une seule pour toutes les sessions), donc « donner le focus » ne peut plus se resumer a
la remonter. Il faut aussi designer l'ONGLET. claude-window.sh sait le faire pour Konsole
(`Window.setCurrentSession` par D-Bus) ; un panneau n'a pas de service D-Bus, alors
l'arbitre depose une DEMANDE dans le fichier `focus-pane` et c'est le panneau qui s'active
lui-meme. Le sens de circulation est le meme, le transport seul differe.

Aucun import Qt ni Spyder ici : c'est ce qui permet de derouler tout le protocole dans un
test ordinaire, sans serveur graphique ni Spyder installe.
"""

import fcntl
import os
import subprocess
import time


def dossier_etat():
    """Le repertoire ou claude-window.sh tient son registre.

    Lu a CHAQUE APPEL et non fige dans une constante de module : les tests le deplacent
    par XDG_RUNTIME_DIR, et une valeur calculee a l'import serait celle du processus de
    test, pas celle du cas.
    """
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "claude-windows")


#: Nom du fichier par lequel l'arbitre demande l'activation d'un onglet du panneau.
FICHIER_FOCUS = "focus-pane"

#: Valeur de CW_SVC qui distingue une instance hebergee par un panneau Spyder d'une
#: instance en fenetre Konsole. Ecrite par claude-window.sh, relue ici.
SERVICE_SPYDER = "spyder"

#: Les couleurs de fond des trois etats. LES MEMES que celles de claude-window.sh, qui
#: les pose par sequence OSC sur le pty d'une fenetre Konsole — ici c'est le jeu de
#: couleurs du terminal embarque qui les porte, mais l'utilisateur doit voir exactement
#: la meme chose : rouge sombre « on t'attend », vert sombre « c'est fini ».
#: None = fond normal de l'IDE (etat « busy » : Claude travaille, rien a signaler).
COULEURS = {"waiting": "#3a1414", "idle": "#14351f", "busy": None}

#: Nom du jeu de couleurs derive, par etat (cf. konsole_view.preparer_schema).
SCHEMAS = {"waiting": "ClaudeAttente", "idle": "ClaudeDisponible", "busy": None}


def _lire_fichier_shell(chemin):
    """Lit un fichier `CLE=valeur` (format de claude-window.sh). {} si illisible.

    Ce n'est PAS un parseur shell : le hook n'ecrit que des affectations simples, sans
    guillemets ni substitution (cf. le bloc `printf` de claude-window.sh). Executer ce
    fichier serait donner les droits de Spyder a n'importe qui sachant ecrire dans
    $XDG_RUNTIME_DIR.

    Un fichier inchange (meme inode, mtime, taille - les hooks ecrivent par mv, donc un
    inode neuf a chaque ecriture) n'est pas relu : le dock relit tout le registre toutes
    les 500 ms, ~100 fichiers avec 23 sessions (12/11/2026). Rendu en copie.
    """
    try:
        etat = os.stat(chemin)
    except OSError:
        return {}
    signature = (etat.st_ino, etat.st_mtime_ns, etat.st_size)
    connu = _FICHIERS_LUS.get(chemin)
    if connu is not None and connu[0] == signature:
        return dict(connu[1])
    valeurs = {}
    try:
        with open(chemin, "r", encoding="utf-8", errors="replace") as fichier:
            for ligne in fichier:
                cle, separateur, valeur = ligne.partition("=")
                if separateur:
                    valeurs[cle.strip()] = valeur.strip()
    except OSError:
        return {}
    if len(_FICHIERS_LUS) > 1024:       # fichiers d'instances mortes : borne la memoire
        _FICHIERS_LUS.clear()
    _FICHIERS_LUS[chemin] = (signature, valeurs)
    return dict(valeurs)


#: {chemin: ((inode, mtime_ns, taille), valeurs)} de `_lire_fichier_shell`.
_FICHIERS_LUS = {}


def _demarre_apres(pid, temoin):
    """[CLA-102] NFO9 : le processus `pid` a demarre APRES la derniere ecriture de `temoin` (avec 2 s
    de marge) : ce n'est pas son ecrivain, le PID a ete recycle. Faux quand on ne peut pas savoir
    (/proc illisible, autre espace de noms) : on retombe alors sur la seule existence, comme avant."""
    try:
        with open("/proc/%d/stat" % pid, "rb") as fichier:
            depart = int(fichier.read().rsplit(b")", 1)[1].split()[19])
        with open("/proc/stat", "rb") as fichier:
            demarrage = next(int(l.split()[1]) for l in fichier if l.startswith(b"btime "))
        debut = demarrage + depart / os.sysconf("SC_CLK_TCK")
        return debut > os.stat(temoin).st_mtime + 2
    except (OSError, ValueError, IndexError, StopIteration):
        return False


def _vivant(pid, temoin=None):
    """Le processus existe-t-il encore ? Avec `temoin` (le fichier qui porte ce PID) : et n'est-il
    pas un PID recycle depuis ([CLA-102] NFO9, `_demarre_apres`) ?

    ⚠ `os.kill(pid, 0)` et non `pgrep` : depuis le bac a sable de Claude, l'espace de
    noms des PID est isole et `pgrep` est aveugle aux processus de la machine. Ici, on
    tourne DANS Spyder — donc hors bac a sable — mais la regle vaut pour les tests, qui
    eux peuvent y tourner. os.kill(0) interroge le noyau directement.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass                    # le processus existe, il ne nous appartient pas (dock / compte claude)
    except (OSError, OverflowError, ValueError):
        return True
    return temoin is None or not _demarre_apres(pid, temoin)


def lire_instances(dossier=None):
    """Les instances Claude actuellement declarees, indexees par identifiant d'onglet.

    Ne retourne que les instances hebergees par un panneau Spyder (CW_SVC=spyder) : ce
    sont les seules que ce panneau-ci peut colorer ou activer. Les instances en fenetre
    Konsole appartiennent a l'arbitre, qui les traite par D-Bus.

    Les instances mortes sont ignorees mais PAS supprimees : la
    purge du registre appartient a claude-window.sh, qui la fait sous verrou. Deux
    processus qui nettoient le meme registre sans se coordonner, c'est exactement la
    course que l'arbitre unique evite.

    Retourne {identifiant: {"pid": int, "etat": str, "depuis": int, "fenetre": str}}.
    """
    dossier = dossier or dossier_etat()
    instances = {}
    try:
        noms = os.listdir(dossier)
    except OSError:
        return instances

    for nom in noms:
        if not nom.startswith("inst-"):
            continue
        try:
            pid = int(nom[5:])
        except ValueError:
            continue
        if not _vivant(pid, os.path.join(dossier, nom)):
            continue
        valeurs = _lire_fichier_shell(os.path.join(dossier, nom))
        if valeurs.get("CW_SVC") != SERVICE_SPYDER:
            continue
        identifiant = valeurs.get("CW_SESSION") or ""
        if not identifiant:
            continue
        try:
            depuis = int(valeurs.get("CW_SINCE") or 0)
        except ValueError:
            depuis = 0
        instances[identifiant] = {"pid": pid,
                                  "etat": valeurs.get("CW_STATE") or "",
                                  "depuis": depuis,
                                  "fenetre": valeurs.get("CW_KONSOLE") or ""}
    return instances


def etats_par_onglet(dossier=None):
    """{identifiant d'onglet: etat}. La forme dont le panneau a besoin, et rien de plus."""
    return {identifiant: donnees["etat"]
            for identifiant, donnees in lire_instances(dossier).items()}


def demande_de_focus(dossier=None, consommer=True):
    """L'onglet que l'arbitre demande d'activer, ou None. Le consomme au passage.

    UNE DEMANDE SE CONSOMME, elle ne se relit pas. Sans cela, le panneau reprendrait le
    focus a chaque battement de son minuteur — l'utilisateur ne pourrait plus changer
    d'onglet a la main, et le clavier lui serait repris en pleine frappe. C'est le meme
    principe que le garde-fou « arbitrer seulement sur un VRAI changement d'etat » de
    claude-window.sh.
    """
    dossier = dossier or dossier_etat()
    chemin = os.path.join(dossier, FICHIER_FOCUS)
    try:
        with open(chemin, "r", encoding="utf-8", errors="replace") as fichier:
            identifiant = fichier.read().strip()
    except OSError:
        return None
    if consommer:
        try:
            os.unlink(chemin)
        except OSError:
            pass
    return identifiant or None


#: Une demande pour un onglet inconnu ici est laissee ce temps a l'autre lecteur (dock et
#: panneau lisent le meme fichier), puis retiree : elle volerait sinon le clavier plus tard.
FOCUS_INCONNU_PLAFOND = 3


def demande_de_focus_perimee(dossier=None):
    """Vrai si la demande attend depuis plus de FOCUS_INCONNU_PLAFOND secondes ([AUD-20] FO13)."""
    return not _temoin_frais(os.path.join(dossier or dossier_etat(), FICHIER_FOCUS),
                             FOCUS_INCONNU_PLAFOND)


def deposer_demande_de_focus(identifiant, dossier=None):
    """Ecrit une demande d'activation. N'existe que pour les tests et le diagnostic.

    En fonctionnement, c'est claude-window.sh qui ecrit ce fichier : le panneau ne se
    donne pas le focus tout seul, il obeit a l'arbitre — sinon deux instances qui
    finissent en meme temps se le disputeraient, ce que la file d'attente existe
    justement pour empecher.
    """
    dossier = dossier or dossier_etat()
    os.makedirs(dossier, exist_ok=True)
    provisoire = os.path.join(dossier, FICHIER_FOCUS + ".tmp")
    with open(provisoire, "w", encoding="utf-8") as fichier:
        fichier.write("%s\n" % identifiant)
    os.replace(provisoire, os.path.join(dossier, FICHIER_FOCUS))


# ---------------------------------------------------------------------------------------
# SAISIE = MICRO PRIS ([CLA-28], le professeur, 08/12/2026 : « le fait d'ecrire doit etre
# considere comme une prise micro, les autres sessions attendent qu'on ait valide le message
# avant de nous parler, car je suis incapable d'ecrire en ecoutant une voix qui est sur un
# autre sujet »). Contrat complet : SmartOS_essais/equipe/w102/contrat_saisie.md.
# Le dock pose le temoin, claude-voix.sh le lit comme un micro ouvert (bloc_occupant_pour).
# ---------------------------------------------------------------------------------------

#: Une ligne, le PID de l'instance dont l'onglet recoit la frappe. Le mtime date la
#: derniere touche (rafraichi au plus une fois par seconde).
FICHIER_SAISIE = "saisie.inst"
#: [CLA-63] La souris qui bouge sur une session (pid), rafraichi au plus une fois par seconde :
#: claude-voix.sh ne COMMENCE pas la voix d'une autre session tant qu'il a moins de 10 s (le
#: professeur, 14/12/2026 19:05 : « soit la voix commence et elle prend le focus, soit elle ne
#: commence pas et elle attend de pouvoir avoir le focus »). Ne coupe pas une voix en cours.
FICHIER_SOURIS = "souris.inst"
#: Au-dela, le temoin est perime : une ligne abandonnee ne bloque pas la voix plus longtemps.
SAISIE_MAX = 45
#: Rafraichissement du mtime au plus une fois par seconde : une touche = un stat, pas une ecriture.
SAISIE_RAFRAICHIR = 1.0
#: Ecrits par claude-voix.sh : le lecteur qui parle (preuve de vie) et l'instance pour qui.
FICHIER_VOIX_PID = "voix.pid"
FICHIER_VOIX_POUR = "voix.pour"
FICHIER_DOCK_CADRE = "dock-cadre"


def poser_saisie(pid, dossier=None, maintenant=None, fichier_temoin=FICHIER_SAISIE):
    """Pose ou rafraichit le temoin de saisie (ou de souris) pour l'instance `pid`. Rend True s'il a ecrit."""
    dossier = dossier or dossier_etat()
    chemin = os.path.join(dossier, fichier_temoin)
    maintenant = time.time() if maintenant is None else maintenant
    try:
        with open(chemin, "r", encoding="utf-8", errors="replace") as fichier:
            meme = fichier.read().strip() == str(pid)
        if meme and maintenant - os.stat(chemin).st_mtime < SAISIE_RAFRAICHIR:
            return False
    except OSError:
        pass
    try:
        provisoire = "%s.%d" % (chemin, os.getpid())
        with open(provisoire, "w", encoding="utf-8") as fichier:
            fichier.write("%s\n" % pid)
        os.replace(provisoire, chemin)
    except OSError:
        return False
    return True


def _ecrire_temoin(nom, texte, dossier=None):
    """Ecrit d'un bloc un temoin du registre. Rend True s'il est ecrit."""
    chemin = os.path.join(dossier or dossier_etat(), nom)
    try:
        provisoire = "%s.%d" % (chemin, os.getpid())
        with open(provisoire, "w", encoding="utf-8") as fichier:
            fichier.write(texte)
        os.replace(provisoire, chemin)
    except OSError:
        return False
    return True


def publier_cadres(affiches, masques, dossier=None):
    """[AUD-20] FO1 : les sessions dont CE dock porte le cadre. Lu par claude-voix.sh, qui ne fait
    attendre le cadre qu'a celles-la."""
    return _ecrire_temoin(FICHIER_DOCK_CADRE, "%d\n%s" % (os.getpid(), "".join(
        ["%s affiche\n" % i for i in affiches] + ["%s masque\n" % i for i in masques])), dossier)


def cadre_voulu(dossier=None):
    """(jeton, identifiant d'onglet) d'une voix qui attend le cadre, ou None. Servie ou morte : None."""
    dossier = dossier or dossier_etat()
    try:
        with open(os.path.join(dossier, "cadre-voulu"), encoding="utf-8") as fichier:
            jeton = fichier.read().strip()
        pid, identifiant = jeton.split()
        pid = int(pid)
    except (OSError, ValueError):
        return None
    try:
        with open(os.path.join(dossier, "cadre-donne"), encoding="utf-8") as fichier:
            if fichier.read().strip() == jeton:
                return None
    except OSError:
        pass
    return (jeton, identifiant) if _vivant(pid) else None


def donner_cadre(jeton, dossier=None):
    return _ecrire_temoin("cadre-donne", jeton + "\n", dossier)


def retirer_saisie(pid, dossier=None):
    """Retire le temoin s'il porte encore `pid` (une autre fenetre a pu le reprendre)."""
    dossier = dossier or dossier_etat()
    chemin = os.path.join(dossier, FICHIER_SAISIE)
    try:
        with open(chemin, "r", encoding="utf-8", errors="replace") as fichier:
            if fichier.read().strip() != str(pid):
                return False
        os.unlink(chemin)
    except OSError:
        return False
    return True


def saisie_en_cours(dossier=None, maintenant=None):
    """Le PID (int) de l'instance dont une saisie est en cours, ou None (absent ou perime)."""
    dossier = dossier or dossier_etat()
    chemin = os.path.join(dossier, FICHIER_SAISIE)
    maintenant = time.time() if maintenant is None else maintenant
    try:
        if maintenant - os.stat(chemin).st_mtime >= SAISIE_MAX:
            return None
        with open(chemin, "r", encoding="utf-8", errors="replace") as fichier:
            return int(fichier.read().strip())
    except (OSError, ValueError):
        return None


#: Age au-dela duquel un temoin micro-ouvert est perime : DUREE_MAX de claude-dictee.sh (300 s,
#: ffmpeg -t) plus 30 s de marge. Une dictee tuee sans son trap laisse le temoin ; sans ce
#: plafond, plus aucun clavier ne changerait de session jusqu'a la dictee suivante.
MICRO_OUVERT_PLAFOND = 330

#: micro-demande ([AUD-20] FO3) est pose AVANT l'ouverture du micro : jusqu'a ~35 s de preparation
#: (pause des lecteurs, bascule HFP, delegation) s'ajoutent aux 330 s.
MICRO_DEMANDE_PLAFOND = MICRO_OUVERT_PLAFOND + 60


def dictee_d_un_autre(vers=None, dossier=None):
    """Le PID de l'instance dont une dictee est ouverte (micro-ouvert present, dictee.inst),
    si le clavier irait a un AUTRE onglet que le sien (`vers`) ; sinon None.

    Le clavier ne change pas tant qu'un micro est ouvert, sauf pour aller a la session
    dictee elle-meme. [CLA-41] le professeur, 10/12/2026 21:50 : « j'etais en train de te
    parler et le focus est parti sur le worker 1241 » ; [CLA-63] 12/12/2026 18:58 : « il y a
    eu un changement de focus sur un autre worker alors que je suis en train de te parler
    [...] Le changement de focus devrait au moins attendre la fermeture du micro. » Jusque-la
    la dictee de la session qui parle (voix.pour) ne protegeait rien : une demande de
    l'arbitre ou un fond rouge vers un TROISIEME onglet passait.

    `vers` : identifiant d'onglet ; None = on ne sait pas ou irait le clavier, donc retenu.
    Temoin : micro-ouvert (micro REELLEMENT ouvert), ignore au-dela de MICRO_OUVERT_PLAFOND, et
    dictee.pid vivant. dictee.pid seul ne suffit pas : il vit encore pendant la transcription.
    [AUD-20] FO3 (12/12/2026) : micro-demande, pose par claude-dictee.sh avec dictee.inst et
    retire a la fermeture du micro, couvre le trou entre le lancement et le premier son (pause des
    lecteurs, bascule HFP, delegation : jusqu'a ~35 s).
    [AUD-20] FO6 : dictee.inst = « fenetre » (Meta+D, texte tape dans la fenetre ACTIVE) rend
    la chaine "fenetre" - aucun onglet n'est alors la session dictee, tout est retenu.
    """
    dossier = dossier or dossier_etat()
    try:
        with open(os.path.join(dossier, "dictee.inst"), encoding="utf-8") as fichier:
            dicte = fichier.read().strip()
        dicte = dicte if dicte == "fenetre" else int(dicte)
    except (OSError, ValueError):
        return None
    if not _temoin_frais(os.path.join(dossier, "micro-ouvert"), MICRO_OUVERT_PLAFOND) \
            and not _temoin_frais(os.path.join(dossier, "micro-demande"), MICRO_DEMANDE_PLAFOND):
        return None
    # [AUD-20] FO12, J5 : une dictee tuee sans son trap laisse ses temoins ; sans cette preuve de
    # vie, le clavier restait retenu jusqu'a 330 s.
    try:
        with open(os.path.join(dossier, "dictee.pid"), encoding="utf-8") as fichier:
            if not _vivant(int(fichier.read().strip()), fichier.name):
                return None
    except (OSError, ValueError):
        return None
    # pid_de_l_onglet et non lire_instances : sous le compte isole l'onglet n'est que dans CW_PANE.
    # Sans lui la session qui parle passait pour « un autre » que sa propre dictee, ouverte des le
    # debut de sa voix (CLA-40) : le cadre restait ailleurs (le professeur, 15/12/2026 19:47).
    if vers is not None and pid_de_l_onglet(vers, dossier) == dicte:
        return None
    return dicte


#: micro-a-venir (claude-voix.sh) : au-dela, le micro annonce ne s'est pas ouvert.
MICRO_A_VENIR_PLAFOND = 10


def echange_d_un_autre(vers=None, dossier=None):
    """Vrai si une session AUTRE que l'onglet `vers` est en echange vocal : sa dictee est
    ouverte, sa voix parle, ou son micro va s'ouvrir (trou entre les deux, micro-a-venir).

    Garde des prises de clavier que le professeur n'a pas demandees ([AUD-20] FO2, FO8, FO4) :
    sans elle, la reponse tapee partait a la session passee au rouge pendant la voix d'une autre.
    """
    dossier = dossier or dossier_etat()
    if dictee_d_un_autre(vers=vers, dossier=dossier) is not None:
        return True
    parle = onglet_qui_parle(dossier)
    if parle is not None and parle != vers:
        return True
    chemin = os.path.join(dossier, "micro-a-venir")
    if not _temoin_frais(chemin, MICRO_A_VENIR_PLAFOND):
        return False
    try:
        with open(chemin, encoding="utf-8") as fichier:
            attendu = int(fichier.read().strip())
    except (OSError, ValueError):
        return False
    return vers is None or pid_de_l_onglet(vers, dossier) != attendu


def claude_a_quitte(vue):
    """Vrai si le shell de `vue` est revenu au premier plan : une dictee y serait EXECUTEE
    comme une commande ([AUD-20] K1). Shell inconnu (0) : on ne sait pas, donc faux."""
    pid_shell = vue.pid_shell()
    return pid_shell > 0 and vue.pid_premier_plan() == pid_shell


def _temoin_frais(chemin, plafond):
    """Le temoin existe et date de moins de `plafond` secondes."""
    try:
        return time.time() - os.path.getmtime(chemin) <= plafond
    except OSError:
        return False


def onglet_qui_parle(dossier=None):
    """L'identifiant d'onglet de l'instance dont la voix parle en ce moment, ou None.

    Meme preuve que `claude-voix.sh --occupe` (raison « parle ») : voix.pid vivant, et
    voix.pour = PID de l'instance ; le PID se traduit en onglet par son inst-<pid>.
    """
    dossier = dossier or dossier_etat()
    try:
        with open(os.path.join(dossier, FICHIER_VOIX_PID), encoding="utf-8") as fichier:
            lecteur = int(fichier.read().strip())
        with open(os.path.join(dossier, FICHIER_VOIX_POUR), encoding="utf-8") as fichier:
            pour = int(fichier.read().strip())
    except (OSError, ValueError):
        return None
    if not _vivant(lecteur, os.path.join(dossier, FICHIER_VOIX_PID)):
        return None
    for identifiant, donnees in lire_instances(dossier).items():
        if donnees["pid"] == pour:
            return identifiant
    # [CLA-41] Compte isole : l'onglet n'est que dans CW_PANE de inst-<pid> (claude-parole.sh).
    # Sans ce repli, le clavier ne suivait pas la session qui parle (le professeur, 20:50).
    try:
        with open(os.path.join(dossier, "inst-%d" % pour), encoding="utf-8") as fichier:
            for ligne in fichier:
                if ligne.startswith("CW_PANE="):
                    return ligne[8:].strip() or None
    except OSError:
        pass
    return None


def pid_de_l_onglet(identifiant, dossier=None):
    """Le PID de l'instance Claude qui tourne dans l'onglet `identifiant`, ou None."""
    donnees = lire_instances(dossier).get(identifiant)
    if donnees:
        return donnees["pid"]
    # [CLA-41] Compte isole : pas de CW_SVC/CW_SESSION (claude-parole.sh), l'onglet est dans
    # CW_PANE. Sans ce repli, saisie.inst n'etait jamais pose et les voix parlaient pendant
    # la frappe (le professeur, 10/12/2026 20:28).
    if not identifiant:
        return None
    dossier = dossier or dossier_etat()
    try:
        noms = os.listdir(dossier)
    except OSError:
        return None
    for nom in noms:
        if not nom.startswith("inst-") or not nom[5:].isdigit():
            continue
        try:
            with open(os.path.join(dossier, nom)) as fichier:
                if "CW_PANE=%s\n" % identifiant in fichier.read():
                    # _vivant, pas os.kill nu : le dock (compte principal) n'a pas le droit de
                    # signaler une session du compte claude, EPERM la faisait croire morte et la
                    # voix de W122 a parle pendant la frappe (le professeur, 21:01).
                    pid = int(nom[5:])
                    if _vivant(pid, fichier.name):
                        return pid
        except (OSError, ValueError):
            continue
    return None


#: Prefixe des dictees deposees pour un onglet du panneau, ecrites par claude-dictee.sh
#: (compte isole) quand la session porte SPYDER_CLAUDE_PANE — hors du motif `injecter-*` de
#: claude_injection.sh, qui ne sait atteindre que des onglets Konsole et supprimait la dictee
#: faute d'en trouver. Deux formes :
#:   `dictee-pane-<identifiant>`                : texte a taper PUIS valider (forme d'origine) ;
#:   `dictee-pane-<identifiant>@<NNNN>[.valider]` : depuis la dictee en flux (23/10/2026), un
#:     morceau tape SANS valider, ou (vide, `.valider`) la seule validation ; le numero fixe
#:     l'ordre, les morceaux arrivant pendant que l'utilisateur parle encore.
PREFIXE_DICTEE = "dictee-pane-"
SUFFIXE_VALIDER = ".valider"


#: [AUD-20] K2 : au-dela, aucun panneau vivant (battement de 500 ms) ne viendra lire ce depot.
#: Ce qu'il attrape a tort : un autre panneau fige plus d'une minute ; son texte est garde.
AGE_ORPHELINE = 60


def _garder_le_texte(nom, texte, dossier):
    """Ajoute une dictee non tapee a `dictees-orphelines.txt` (leve OSError)."""
    with open(os.path.join(dossier, "dictees-orphelines.txt"), "a", encoding="utf-8") as garde:
        garde.write("%s %s : %s\n" % (time.strftime("%d/%m %H:%M:%S"), nom, texte))


def prevenir_dictee_non_remise(motif, texte):
    """[CLA-103] ND1 : claude-dictee.sh a deja compte « envoi=ok », le dire a l'ecran revient a celui
    qui jette. Rend la main sans attendre ; notify-send absent : pas de bulle, le texte reste garde."""
    try:
        subprocess.Popen(
            ["notify-send", "-a", "Claude", "-u", "critical", "-i", "audio-input-microphone",
             "-h", "boolean:suppress-sound:true", "Claude - dictee non remise",
             "%s. Ce que tu as dit : %s" % (motif, texte[:400])],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
    except OSError:
        pass


def garder_dictee_refusee(identifiant, texte, qui, dossier=None,
                          motif="sans Claude (shell au premier plan)"):
    """[CLA-102] NFO8 : dictee refusee par K1 (Claude parti de l'onglet), deja retiree de sa boite :
    le texte va dans `dictees-orphelines.txt`, comme K2, au lieu de n'en tracer que la longueur.
    [CLA-103] ND1 : de meme pour un onglet ferme ; et une bulle le dit."""
    if not texte:
        return
    dossier = dossier or dossier_etat()
    try:
        _garder_le_texte("refusee-%s" % identifiant, texte, dossier)
        garde = "gardes dans dictees-orphelines.txt"
    except OSError:
        garde = "PERDUS (dictees-orphelines.txt inecrivable)"
    tracer_dictee("%s : onglet %s %s - %d caracteres NON tapes, %s"
                  % (qui, identifiant, motif, len(texte), garde), dossier)
    prevenir_dictee_non_remise("Onglet " + motif, texte)


def _ranger_si_orpheline(chemin, dossier):
    """Dictee destinee a un onglet disparu (dock relance pendant la dictee) : le texte passe dans
    `dictees-orphelines.txt` et le journal le dit, au lieu de rester la sans que rien ne le signale.
    Rend le texte range ("" sinon) : la bulle est a l'appelant, une par passage."""
    try:
        if time.time() - os.stat(chemin).st_mtime < AGE_ORPHELINE:
            return ""
        with open(chemin, "r", encoding="utf-8", errors="replace") as fichier:
            texte = fichier.read()
        if texte:
            _garder_le_texte(os.path.basename(chemin), texte, dossier)
        os.unlink(chemin)
    except OSError:
        return ""
    if texte:
        tracer_dictee("%s : onglet disparu, %d caracteres NON tapes, gardes dans dictees-orphelines.txt"
                      % (os.path.basename(chemin), len(texte)), dossier)
    return texte


def dictees_a_taper(identifiants, dossier=None):
    """{identifiant: (texte, valider)} des dictees deposees pour CES onglets, consommees.

    `texte` met bout a bout, dans l'ordre des numeros, ce qui est arrive depuis le
    battement precedent ; `valider` dit si une validation suit. Seulement les notres : un
    fichier d'un identifiant inconnu appartient a un autre panneau (une seconde instance de
    Spyder) et reste en place pour lui. Une dictee se consomme comme une demande de focus —
    relue, elle serait retapee a chaque battement.

    Une validation clot la livraison : ce qui la suit (une autre dictee, commencee pendant
    que le panneau ne lisait pas) reste en place pour le battement suivant, au lieu d'etre
    valide en cours de phrase ([AUD-20] K9).
    """
    dossier = dossier or dossier_etat()
    voulus = set(identifiants)
    depots = {}
    orphelines = []
    try:
        noms = sorted(os.listdir(dossier))
    except OSError:
        return {}
    for nom in noms:
        if not nom.startswith(PREFIXE_DICTEE):
            continue
        identifiant, arobase, numero = nom[len(PREFIXE_DICTEE):].partition("@")
        if identifiant not in voulus:
            orphelines.append(_ranger_si_orpheline(os.path.join(dossier, nom), dossier))
            continue
        if any(fin for _, fin in depots.get(identifiant, ())):
            continue
        valider = not arobase or numero.endswith(SUFFIXE_VALIDER)
        chemin = os.path.join(dossier, nom)
        try:
            with open(chemin, "r", encoding="utf-8", errors="replace") as fichier:
                texte = fichier.read()
            os.unlink(chemin)
        except OSError:
            continue
        depots.setdefault(identifiant, []).append((texte, valider))
    if any(orphelines):
        prevenir_dictee_non_remise("Onglet disparu", "".join(orphelines))
    return {identifiant: ("".join(texte for texte, _ in liste), liste[-1][1])
            for identifiant, liste in depots.items()}


def tracer_dictee(message, dossier=None):
    """Une ligne dans le journal des dictees (dictee.log), au format des scripts.

    Sous le meme verrou que tous ses ecrivains (dictee.log.lock, cf. l'audit du
    04/08/2026 dans claude-dictee.sh) : une ligne ecrite pendant la rotation du journal
    par un autre processus serait perdue. Silencieux si le journal est inaccessible —
    c'est un journal, pas la fonction.
    """
    dossier = dossier or dossier_etat()
    try:
        with open(os.path.join(dossier, "dictee.log.lock"), "a") as verrou:
            fcntl.flock(verrou, fcntl.LOCK_EX)
            with open(os.path.join(dossier, "dictee.log"), "a",
                      encoding="utf-8") as journal:
                journal.write("%s %s\n" % (time.strftime("%H:%M:%S"), message))
    except OSError:
        pass


def deposer_dictee(identifiant, texte, dossier=None, suffixe=""):
    """Ce qu'ecrit claude-dictee.sh pour un onglet du panneau. Pour les tests.

    `suffixe` : "" pour la forme d'origine, "@0001" pour un morceau, "@0002.valider"
    (texte vide) pour la validation seule.
    """
    dossier = dossier or dossier_etat()
    os.makedirs(dossier, exist_ok=True)
    nom = PREFIXE_DICTEE + identifiant + suffixe
    provisoire = os.path.join(dossier, "." + nom + ".tmp")
    with open(provisoire, "w", encoding="utf-8") as fichier:
        fichier.write(texte)
    os.replace(provisoire, os.path.join(dossier, nom))


def variables_de_session(identifiant, pid_fenetre):
    """Les variables d'environnement a donner a une session Claude d'un panneau.

    C'est par elles, et par elles seules, que claude-window.sh reconnait une instance
    hebergee : il lit `/proc/<pid>/environ` du processus claude. Rien d'autre ne le
    distingue — le pty, le shell et l'arbre des processus sont ceux d'un terminal
    ordinaire.

    Le rendu classique n'est plus force (CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN, du
    10/10/2026 au 19/10/2026) : le plein ecran place le curseur au clic, et sa barre de
    defilement est emulee par spyder_claude.defilement.
    """
    return {"SPYDER_CLAUDE_PANE": str(identifiant),
            "SPYDER_CLAUDE_WINDOW": str(pid_fenetre)}


# ---------------------------------------------------------------- boite aux lettres du dock
#
# Une SESSION Claude (compte isole, bac a sable) demande au dock d'ouvrir ou de fermer un
# onglet (utilisateur, 23/10/2026 : « l'architecte decide d'ouvrir lui-meme des nouveaux
# onglets [...] ou en fermer si un worker a fini le travail »). Le socket du dock
# (claude-dock.sock) lui est inaccessible : AF_UNIX est bloque dans le bac a sable, et il vit
# dans le XDG_RUNTIME_DIR du compte principal. Le registre, lui, est ecrit par les sessions
# depuis le debut (ACL claude:rw) : une demande est un fichier `dock-demande-<id>`, une ligne
# de la forme du menu de Dolphin (`lancer<TAB>dossier<TAB>nom<TAB>modele<TAB>message`,
# `fermer<TAB>session_id`) ; le dock la CONSOMME au battement suivant et repond dans
# `dock-reponse-<id>` (« ok ... » / « refus ... »), que le demandeur lit puis efface.
# Meme principe que la demande de focus : une demande se consomme, elle ne se relit pas.

PREFIXE_DEMANDE_DOCK = "dock-demande-"
PREFIXE_REPONSE_DOCK = "dock-reponse-"


def demandes_au_dock(dossier=None):
    """[(identifiant, ligne)] des demandes deposees, dans l'ordre des noms, CONSOMMEES."""
    dossier = dossier or dossier_etat()
    try:
        noms = sorted(os.listdir(dossier))
    except OSError:
        return []
    demandes = []
    for nom in noms:
        if not nom.startswith(PREFIXE_DEMANDE_DOCK) or nom.endswith(".tmp"):
            continue
        chemin = os.path.join(dossier, nom)
        try:
            with open(chemin, "r", encoding="utf-8", errors="replace") as fichier:
                ligne = fichier.read()
            os.unlink(chemin)
        except OSError:
            continue
        demandes.append((nom[len(PREFIXE_DEMANDE_DOCK):], ligne))
    return demandes


def repondre_au_dock(identifiant, texte, dossier=None):
    """Ecrit la reponse du dock a la demande `identifiant` (atomique : .tmp puis rename)."""
    dossier = dossier or dossier_etat()
    provisoire = os.path.join(dossier, PREFIXE_REPONSE_DOCK + identifiant + ".tmp")
    try:
        with open(provisoire, "w", encoding="utf-8") as fichier:
            fichier.write(texte.rstrip("\n") + "\n")
        os.replace(provisoire, os.path.join(dossier, PREFIXE_REPONSE_DOCK + identifiant))
    except OSError:
        pass


def deposer_demande_au_dock(identifiant, ligne, dossier=None):
    """Ce que fait claude-dock.sh cote session ; ici pour les tests et le diagnostic."""
    dossier = dossier or dossier_etat()
    os.makedirs(dossier, exist_ok=True)
    provisoire = os.path.join(dossier, PREFIXE_DEMANDE_DOCK + identifiant + ".tmp")
    with open(provisoire, "w", encoding="utf-8") as fichier:
        fichier.write(ligne.rstrip("\n") + "\n")
    os.replace(provisoire, os.path.join(dossier, PREFIXE_DEMANDE_DOCK + identifiant))


def reponse_du_dock(identifiant, dossier=None):
    """La reponse a `identifiant`, consommee ; None tant que le dock n'a pas repondu."""
    dossier = dossier or dossier_etat()
    chemin = os.path.join(dossier, PREFIXE_REPONSE_DOCK + identifiant)
    try:
        with open(chemin, "r", encoding="utf-8", errors="replace") as fichier:
            texte = fichier.read()
        os.unlink(chemin)
    except OSError:
        return None
    return texte.rstrip("\n")
