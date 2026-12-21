# -*- coding: utf-8 -*-
"""La consommation de quota Claude, vue depuis Spyder.

CE QUE CE MODULE NE FAIT PAS : il n'estime rien depuis les JSONL de conversation et ne
devine aucun mecanisme de reset. Tout ce qu'il lit vient de `claude-statusline.sh`, le
script statusLine qui recoit les VRAIS pourcentages calcules par Anthropic (Claude Code
les passe sur l'entree standard, cf. rate_limits.five_hour / rate_limits.seven_day) et les
recopie dans un fichier par session :

    $XDG_RUNTIME_DIR/claude-windows/usage-<pid_claude>

    CU_PANE=<SPYDER_CLAUDE_PANE, vide hors panneau>
    CU_HORODATAGE=<epoch s de cet echantillon>
    CU_5H_PCT / CU_7J_PCT       0..100 entier, -1 = non mesurable
    CU_5H_FIN / CU_7J_FIN       epoch s de reset, 0 = inconnu
    CU_CENTIMES                 cout cumule de CETTE session, en centimes
    CU_VITESSE                  centimes par heure, -1 = non mesurable
    CU_COUT_PREC / CU_INSTANT_PREC   ancrage interne au script, non relu ici
    CU_SESSION                  identifiant de la conversation (session_id), vide si inconnu
    CU_DOSSIER                  dossier de LANCEMENT de claude (workspace.project_dir)

MEME DOSSIER QUE LE REGISTRE D'ETAT, ET C'EST VOULU : un fichier par PID Claude, la meme
liveness que `etat_instances._vivant()` donne deja pour `inst-<pid>`, sans dupliquer cette
logique. Prefixe `usage-` distinct de `inst-` pour que les deux registres cohabitent sans
ambiguite dans le meme dossier.

FRAICHEUR, PAS GRANDEUR : `rate_limits` est un quota de COMPTE, donc toute session vivante
rapporte le meme chiffre — seul l'age de l'echantillon distingue une valeur d'une autre.
Entre plusieurs sessions, on garde la PLUS FRAICHE, jamais la plus grande : une session
inactive depuis ce matin garderait sinon un pourcentage d'avant le dernier reset, et une
alarme qui ment dans le sens rassurant est pire que pas d'alarme.

Aucun import Qt ni Spyder ici : c'est ce qui permet de derouler tout le protocole dans un
test ordinaire, sans serveur graphique ni Spyder installe — comme etat_instances.py.
"""

import os
import time

from spyder_claude import etat_instances

#: Prefixe des fichiers d'usage, distinct de "inst-" (etat_instances) dans le meme dossier.
PREFIXE = "usage-"

#: Duree (s) sur laquelle le panneau moyenne la depense pour le tachymetre.
#: CU_VITESSE, calculee par claude-statusline.sh sur la derniere minute, ne sert plus a
#: l'aiguille : une minute qui contient une reponse vaut 20 a 60 $/h, la suivante 0, et
#: l'aiguille ne connaissait que ces deux positions (« le tachimetre semble etre toujours a
#: 0 ou 100% sans valeurs intermediaires », utilisateur, 11/10/2026). Cf. `Lisseur`.
FENETRE_LISSAGE = 300

#: Denominateur minimal (s) de la moyenne : deux echantillons a quelques secondes d'ecart,
#: juste apres l'ouverture, donneraient sinon une vitesse enorme.
DUREE_MIN = 60

#: Au-dela de cette duree (s) sans nouvel echantillon pour les jauges globales, la valeur
#: reste affichee mais ESTOMPEE plutot que masquee : un chiffre date est un plancher connu,
#: une absence n'en est pas un. C'est au widget de lire ce seuil sur le champ "age" retourne
#: par fenetres().
PEREMPTION = 15 * 60

#: Seuils de couleur (orange, rouge), par fenetre. LES MEMES que dans
#: claude-statusline.sh — recopies, pas importes (l'un est du bash, l'autre du python) —
#: pour que la ligne de terminal et les jauges du panneau s'alarment au meme moment.
#: cf. tests/test_usage.py::test_les_seuils_sont_ceux_du_script, qui les compare au script.
SEUILS = {"cinq_heures": (50, 80), "sept_jours": (60, 85)}


def _entier(valeur, defaut):
    """Convertit en int, ou rend `defaut` si absent/illisible. Jamais une exception."""
    try:
        return int(valeur)
    except (TypeError, ValueError):
        return defaut


def _lire_usages(dossier=None):
    """{pid: {cle: valeur}} pour chaque fichier usage-<pid> d'une session VIVANTE.

    Reutilise `etat_instances._vivant()` et `_lire_fichier_shell()` : meme liveness, meme
    parseur non executant que le registre d'etat — un fichier `usage-<pid>` vit dans le
    meme dossier world-writable-ish et merite la meme mefiance (cf.
    tests/test_usage.py::test_le_fichier_n_est_pas_execute).
    """
    dossier = dossier or etat_instances.dossier_etat()
    # Un battement du dock appelle cette lecture 4 fois (fenetres, sessions_par_onglet x2,
    # Lisseur) : 35 fichiers ouverts et 35 kill chacune, dans le fil GUI (12/11/2026). Meme
    # dossier, meme mtime (le mv de claude-statusline.sh le change) et moins de FRAICHEUR s :
    # le resultat precedent vaut encore. Le dict rendu n'est jamais modifie par les appelants.
    try:
        mtime = os.stat(dossier).st_mtime_ns
    except OSError:
        return {}
    cle, instant, precedent = _CACHE
    if cle == (dossier, mtime) and time.monotonic() - instant < FRAICHEUR:
        return precedent
    resultat = {}
    try:
        noms = os.listdir(dossier)
    except OSError:
        return resultat
    for nom in noms:
        if not nom.startswith(PREFIXE):
            continue
        try:
            pid = int(nom[len(PREFIXE):])
        except ValueError:
            continue
        if not etat_instances._vivant(pid):
            continue
        chemin = os.path.join(dossier, nom)
        resultat[pid] = etat_instances._lire_fichier_shell(chemin)
    _CACHE[:] = [(dossier, mtime), time.monotonic(), resultat]
    return resultat


#: Duree de validite du dernier `_lire_usages` (s) : sous le battement de 500 ms du dock,
#: au-dessus de la duree d'un battement - les 4 lectures d'un meme battement n'en font qu'une.
FRAICHEUR = 0.25
_CACHE = [None, 0.0, None]


def fenetres(dossier=None, maintenant=None):
    """{"cinq_heures": .., "sept_jours": ..}, chacune un dict ou None si non mesurable.

    Chaque valeur presente est {"pct": 0..100, "fin": epoch ou None, "age": secondes}.
    JAMAIS 0 quand la donnee manque : une fenetre non mesurable (rate_limits absent, ou
    deja perimee) vaut None, distinct d'un vrai 0 % — afficher 0 % la ou l'on n'a rien
    mesure ferait passer une absence de mesure pour une mesure rassurante.

    Une fenetre dont FIN est deja passee est traitee comme perimee (le quota a tourne, le
    chiffre ne veut plus rien dire) MEME si c'est le plus recent echantillon disponible :
    on garde alors None jusqu'a ce qu'une session se resynchronise apres le vrai reset.
    """
    maintenant = maintenant if maintenant is not None else time.time()
    meilleur = {"cinq_heures": None, "sept_jours": None}
    prefixes = {"cinq_heures": "CU_5H", "sept_jours": "CU_7J"}
    for valeurs in _lire_usages(dossier).values():
        horodatage = _entier(valeurs.get("CU_HORODATAGE"), 0)
        for cle, prefixe in prefixes.items():
            pct = _entier(valeurs.get(prefixe + "_PCT"), -1)
            if pct < 0:
                continue
            fin = _entier(valeurs.get(prefixe + "_FIN"), 0)
            if fin and fin <= maintenant:
                continue
            actuel = meilleur[cle]
            if actuel is not None and actuel["_horodatage"] >= horodatage:
                continue
            meilleur[cle] = {"pct": pct, "fin": fin or None,
                             "age": maintenant - horodatage,
                             "_horodatage": horodatage}
    for cle, valeur in meilleur.items():
        if valeur is not None:
            del valeur["_horodatage"]
    return meilleur


class Lisseur:
    """La vitesse de depense par onglet, MOYENNEE sur FENETRE_LISSAGE.

    Tient l'historique (horodatage, CU_CENTIMES) de chaque onglet, puisque le registre ne
    garde que le dernier echantillon. La vitesse est la depense entre l'echantillon
    d'ancrage — le plus recent qui date d'au moins FENETRE_LISSAGE — et le dernier, divisee
    par le temps ecoule jusqu'a MAINTENANT : une conversation qui se tait voit donc son
    aiguille redescendre d'elle-meme, sans regle de decroissance a part.

    Le cout cumule qui BAISSE (/clear, nouvelle session dans l'onglet) repart d'un
    historique vide : on ne sait pas ce qui a ete depense entre les deux. Un onglet sans
    deux echantillons rend None (non mesurable), jamais 0.

    Ecarte : moyenner CU_VITESSE elle-meme. Ses valeurs sont deja des moyennes sur des
    intervalles inegaux (60 s au moins, bien plus pour une session au repos), et leur
    moyenne arithmetique ne serait pas une depense par heure.
    """

    def __init__(self):
        self._historiques = {}

    def vitesses(self, dossier=None, maintenant=None):
        """{identifiant d'onglet (CU_PANE): centimes/heure, ou None si non mesurable}.

        Ignore les sessions sans CU_PANE (hors panneau Spyder) : elles comptent pour les
        fenetres globales, mais n'ont pas d'onglet a colorer.
        """
        maintenant = maintenant if maintenant is not None else time.time()
        resultat = {}
        for valeurs in _lire_usages(dossier).values():
            pane = valeurs.get("CU_PANE") or ""
            if not pane:
                continue
            resultat[pane] = self._moyenne(
                pane, _entier(valeurs.get("CU_HORODATAGE"), 0),
                _entier(valeurs.get("CU_CENTIMES"), -1), maintenant)
        for pane in list(self._historiques):
            if pane not in resultat:
                del self._historiques[pane]
        return resultat

    def _moyenne(self, pane, horodatage, centimes, maintenant):
        if centimes < 0 or horodatage <= 0:
            self._historiques.pop(pane, None)
            return None
        historique = self._historiques.setdefault(pane, [])
        if historique and centimes < historique[-1][1]:
            historique.clear()
        if not historique or horodatage > historique[-1][0]:
            historique.append((horodatage, centimes))
        # Garde UN echantillon au-dela de la fenetre : c'est lui l'ancrage.
        limite = maintenant - FENETRE_LISSAGE
        while len(historique) > 1 and historique[1][0] <= limite:
            historique.pop(0)
        if len(historique) < 2:
            return None
        (debut, cout_debut), (_, cout_fin) = historique[0], historique[-1]
        duree = max(maintenant - debut, DUREE_MIN)
        return (cout_fin - cout_debut) * 3600.0 / duree


def sessions_par_onglet(dossier=None):
    """{identifiant d'onglet (CU_PANE): (session_id, dossier de lancement)}.

    Ce qu'il faut pour rouvrir chaque conversation par `claude -r` au prochain demarrage
    de Spyder (cf. main_widget._memoriser_les_sessions). Le dossier est celui de
    LANCEMENT et non le dossier courant : `claude -r` cherche la conversation dans le
    projet du dossier ou il est lance. Un onglet sans CU_SESSION (statusline pas encore
    passee, ou ancienne version du script) est absent : rien a rouvrir.
    """
    resultat = {}
    for valeurs in _lire_usages(dossier).values():
        pane = valeurs.get("CU_PANE") or ""
        session = valeurs.get("CU_SESSION") or ""
        if pane and session:
            resultat[pane] = (session, valeurs.get("CU_DOSSIER") or "")
    return resultat



def horodatages_par_onglet(dossier=None):
    """{identifiant d'onglet (CU_PANE): CU_HORODATAGE} - le dernier passage d'un hook
    (SessionStart, UserPromptSubmit, Stop) dans cet onglet. Sert au dock a savoir qu'un
    message tape est bien PARTI : UserPromptSubmit le reecrit a l'envoi (30/11/2026)."""
    resultat = {}
    for valeurs in _lire_usages(dossier).values():
        pane = valeurs.get("CU_PANE") or ""
        if pane:
            resultat[pane] = max(resultat.get(pane, 0), _entier(valeurs.get("CU_HORODATAGE"), 0))
    return resultat

#: Prefixe du sujet annonce par une session (claude-sujet.sh), suivi de son session_id.
PREFIXE_SUJET = "sujet-"

#: Au-dela, le sujet est tronque : un onglet ne l'afficherait pas, l'infobulle si.
SUJET_MAX = 120


def sujets_par_onglet(dossier=None):
    """{identifiant d'onglet (CU_PANE): sujet} des sessions qui ont annonce le leur.

    `claude-sujet.sh` ecrit une ligne dans `sujet-<session_id>` (demande de l'utilisateur,
    24/10/2026 : « les workers doivent contenir dans le titre d'onglet ce sur quoi ils sont
    en train de travailler »). Par fichier et non par OSC 2 sur le pty : Claude Code
    reecrit son propre titre a chaque image de son temoin anime, et le dock a besoin de ce
    titre-la pour suivre l'activite (cf. FenetreClaude._suivre_titre). Une ligne, lue comme
    du texte, jamais executee.
    """
    dossier = dossier or etat_instances.dossier_etat()
    resultat = {}
    for pane, (session, _) in sessions_par_onglet(dossier).items():
        if os.sep in session or session.startswith("."):
            continue
        sujet = _premiere_ligne(os.path.join(dossier, PREFIXE_SUJET + session))
        if sujet:
            resultat[pane] = sujet[:SUJET_MAX]
    return resultat


#: {chemin: ((inode, mtime_ns, taille), premiere ligne)} : un sujet-* par session, relu
#: toutes les 500 ms par le dock ; meme principe que etat_instances._lire_fichier_shell.
_SUJETS_LUS = {}


def _premiere_ligne(chemin):
    """La premiere ligne de `chemin`, sans blancs ; "" si illisible. Relue s'il a change."""
    try:
        etat = os.stat(chemin)
    except OSError:
        return ""
    signature = (etat.st_ino, etat.st_mtime_ns, etat.st_size)
    connu = _SUJETS_LUS.get(chemin)
    if connu is not None and connu[0] == signature:
        return connu[1]
    try:
        with open(chemin, encoding="utf-8", errors="replace") as fichier:
            ligne = fichier.readline().strip()
    except OSError:
        return ""
    if len(_SUJETS_LUS) > 1024:
        _SUJETS_LUS.clear()
    _SUJETS_LUS[chemin] = (signature, ligne)
    return ligne


def restaurer_sujet(session, sujet, dossier=None):
    """[CLA-108] Repose `sujet-<session>` dans le registre s'il est ABSENT, et rend le sujet en
    vigueur ("" si aucun).

    Le registre vit sous XDG_RUNTIME_DIR, un tmpfs vide a chaque redemarrage : les sujets
    s'y perdaient, et avec eux le titre d'onglet, le profil Superviseur (claude-profil.sh), la
    reconnaissance d'un worker (claude-garde-vert.sh) et claude-fermer-worker.sh. Creation
    exclusive (O_EXCL) : un sujet que la session vient de poser l'emporte toujours sur la
    memoire du dock, et c'est lui qui est rendu. Une ligne, blancs ecrases, jamais executee."""
    if not session or os.sep in session or session.startswith("."):
        return ""
    sujet = " ".join(str(sujet or "").split())[:SUJET_MAX]
    if not sujet:
        return ""
    dossier = dossier or etat_instances.dossier_etat()
    chemin = os.path.join(dossier, PREFIXE_SUJET + session)
    try:
        descripteur = os.open(chemin, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o664)
    except FileExistsError:
        return _premiere_ligne(chemin)[:SUJET_MAX]
    except (OSError, ValueError):  # ValueError : octet NUL dans une liste corrompue
        return ""
    try:
        with os.fdopen(descripteur, "w", encoding="utf-8") as fichier:
            fichier.write(sujet + "\n")
    except OSError:
        # tmpfs plein : ne pas laisser un sujet-<id> VIDE que les hooks liraient comme « aucun ».
        try:
            os.unlink(chemin)
        except OSError:
            pass
        return ""
    return sujet


def sessions_vivantes(dossier=None):
    """Les session_id portes par une instance Claude VIVANTE, d'ou qu'elle soit lancee.

    Sert a ne pas reprendre deux fois la meme conversation : le dock autonome et le dock
    de Spyder memorisent chacun leurs sessions et les rouvrent au demarrage (remarque du
    Superviseur, 11/10/2026). Toutes les instances comptent, onglet ou fenetre : une
    conversation reprise ailleurs est deja prise.
    """
    return {valeurs.get("CU_SESSION") for valeurs in _lire_usages(dossier).values()
            if valeurs.get("CU_SESSION")}


def deposer_usage(pid, valeurs, dossier=None):
    """Ecrit un fichier usage-<pid>. N'existe que pour les tests et le diagnostic.

    En fonctionnement, c'est claude-statusline.sh qui l'ecrit, par le meme idiome
    ecriture-temporaire-puis-mv (cf. etat_instances.deposer_demande_de_focus, meme
    principe : un lecteur ne doit jamais tomber sur un fichier a moitie ecrit).
    """
    dossier = dossier or etat_instances.dossier_etat()
    os.makedirs(dossier, exist_ok=True)
    chemin = os.path.join(dossier, "%s%s" % (PREFIXE, pid))
    provisoire = chemin + ".tmp"
    with open(provisoire, "w", encoding="utf-8") as fichier:
        for cle, valeur in valeurs.items():
            fichier.write("%s=%s\n" % (cle, valeur))
    os.replace(provisoire, chemin)
