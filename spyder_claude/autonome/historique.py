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
import subprocess
import sys
import threading
import time

from qtpy.QtCore import Qt, QTimer
from qtpy.QtWidgets import (QDialog, QDialogButtonBox, QLineEdit, QListWidget,
                            QListWidgetItem, QVBoxLayout)

OCTETS_LUS = 256 * 1024
LIMITE = 1000


# [CLA-38] Le dock tourne sous le compte de l'utilisateur, ses sessions sous le compte isole
# `claude` (claude_compte_isole.sh, `sudo -u claude`) : `~/.claude/projects` du dock est vide, et
# /home/claude est verrouille 0700. Mais claude_compte_isole.sh monte chaque projet du compte
# isole sur `<dossier>/.claude/conversations`, lisible par l'utilisateur : on lit donc ces
# dossiers-la (transcripts a plat, `<id>.jsonl`). Liste vide constatee le 10/12/2026 a 17:31, puis
# encore a 17:58 avec une premiere correction qui lisait /home/claude (inaccessible au dock).
# Decouverte bornee en profondeur : 0,34 s mesure le 10/12/2026 (4 s sur tout /DATA a 5 niveaux).
MOTIFS_CONVERSATIONS = ["/DATA/Python/" + "*/" * n + ".claude/conversations" for n in (1, 2, 3)] \
    + ["/DATA/Projets/" + "*/" * n + ".claude/conversations" for n in (1, 2, 3, 4)]


def racines_des_projets(dossiers=()):
    """Les dossiers ou chercher, en paires (racine, motif) : `$CLAUDE_CONFIG_DIR/projects` seul
    s'il est pose ; sinon `~/.claude/projects` et les `.claude/conversations` des projets (ceux
    de `dossiers` et ceux que trouvent MOTIFS_CONVERSATIONS)."""
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    if config:
        return [(os.path.join(config, "projects"), os.path.join("*", "*.jsonl"))]
    racines = [(os.path.expanduser("~/.claude/projects"), os.path.join("*", "*.jsonl"))]
    vues = set()
    for c in [os.path.join(d, ".claude", "conversations") for d in dossiers] \
            + [c for m in MOTIFS_CONVERSATIONS for c in glob.glob(m)]:
        reel = os.path.realpath(c)
        if reel not in vues and os.path.isdir(c):
            vues.add(reel)
            racines.append((c, "*.jsonl"))
    return racines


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


# [CLA-38] Ouverture de plusieurs dizaines de secondes, dock gele (professeur, 10/12/2026 18:27) :
# 1000 transcripts x 256 Ko relus a froid sur /DATA chiffre. Deux remedes : ce cache (un fichier
# n'est relu que si sa date ou sa taille a change) et le chargement hors du fil de l'interface
# (DialogueHistorique(charger=...)).
FICHIER_CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"),
                             "claude-dock", "historique.json")


def _lire_avec_cache(chemins, cache):
    try:
        with open(cache, encoding="utf-8") as f:
            anciens = json.load(f)
    except (OSError, ValueError):
        anciens = {}
    neufs, lues = {}, []
    for c in chemins:
        try:
            etat = os.stat(c)
        except OSError:
            continue
        cle = [etat.st_mtime, etat.st_size]
        entree = anciens.get(c) if isinstance(anciens, dict) else None
        lue = entree[1] if isinstance(entree, list) and len(entree) == 2 and entree[0] == cle \
            else lire_conversation(c)
        neufs[c] = [cle, lue]
        lues.append(lue)
    try:
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        with open(cache + ".tmp", "w", encoding="utf-8") as f:
            json.dump(neufs, f)
        os.replace(cache + ".tmp", cache)
    except OSError:
        pass                                     # cache non ecrit : prochaine ouverture lente
    return lues


def conversations(racine=None, limite=LIMITE, dossiers=(), cache=None):
    """Les conversations reprenables, la plus recente d'abord ; au plus `limite` fichiers lus.
    `cache` : fichier JSON des lectures precedentes (FICHIER_CACHE pour le dock)."""
    racines = [(racine, os.path.join("*", "*.jsonl"))] if racine \
        else racines_des_projets(dossiers)
    par_id = {}                                  # meme transcript vu par deux chemins : une fois
    for r, motif in racines:
        for c in glob.glob(os.path.join(r, motif)):
            par_id.setdefault(os.path.basename(c), c)
    chemins = list(par_id.values())
    chemins.sort(key=lambda c: os.path.getmtime(c) if os.path.exists(c) else 0, reverse=True)
    lues = _lire_avec_cache(chemins[:limite], cache) if cache \
        else (lire_conversation(c) for c in chemins[:limite])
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


# [CLA-44] Recherche par CONTENU, via Baloo (choix du professeur, 11/12/2026 00:26). Baloo ne lit
# pas les transcripts eux-memes : `.claude` est exclu par nom de baloofilerc depuis le 01/09/2026
# (Commun/scripts/baloo_liste_blanche.py), un dossier cache, monte depuis /home/claude, de 16,6 Go
# de JSON dont l'essentiel est du retour d'outil, et qui change a chaque echange - le professeur,
# 00:32 : « il faut que baloo n'indexe que les conversation qui ne sont pas en cours d'ecriture,
# sinon il va indexer en boucle [...] les conversations qui n'ont pas été modifiées de plus d'une
# heure ». On ecrit donc, pour chaque transcript immobile depuis AGE_MINIMAL, son seul TEXTE
# (messages tapes, reponses, titre) dans DOSSIER_TEXTES, `<id>.txt`, que Baloo indexe comme
# n'importe quel texte : un fichier n'y change qu'une fois la conversation au repos.
DOSSIER_TEXTES = os.environ.get("CLAUDE_DOCK_TEXTES") or "/DATA/Python/ClaudeConversationsTexte"
AGE_MINIMAL = 3600
BASE_BALOO = "/DATA/Documents/.AppsData/Baloo"
CHAMPS_OUTIL = ("description", "command", "file_path", "path", "pattern", "url", "query")
LONGUEUR_CHAMP = 300


def texte_conversation(chemin):
    """Le texte lisible d'un transcript : dossier, titre, puis chaque message tape et chaque
    reponse, une ligne par message. Les retours d'outil (l'essentiel du volume) sont ignores."""
    titre, dossier, morceaux = None, None, []
    with open(chemin, "rb") as fichier:
        for ligne in fichier:
            if b'"tool_result"' in ligne or not (b'"user"' in ligne or b'"assistant"' in ligne
                                                  or b'custom-title' in ligne):
                continue
            try:
                entree = json.loads(ligne)
            except ValueError:
                continue
            if not isinstance(entree, dict) or entree.get("isMeta"):
                continue
            genre = entree.get("type")
            if genre == "custom-title" and entree.get("customTitle"):
                titre = entree["customTitle"]
            elif genre == "user":
                dossier = dossier or entree.get("cwd")
                texte = _texte_tape(entree.get("message"))
                if texte:
                    morceaux.append(texte)
            elif genre == "assistant":
                message = entree.get("message")
                contenu = message.get("content") if isinstance(message, dict) else None
                for m in contenu if isinstance(contenu, list) else ():
                    if not isinstance(m, dict):
                        continue
                    if m.get("type") == "text" and m.get("text"):
                        morceaux.append(" ".join(m["text"].split()))
                    elif m.get("type") == "tool_use" and isinstance(m.get("input"), dict):
                        # Fichier touche, commande lancee : « la conversation ou j'ai modifie X ».
                        # Borne : une commande peut porter un script entier en heredoc.
                        champs = [str(m["input"][k])[:LONGUEUR_CHAMP]
                                  for k in CHAMPS_OUTIL if m["input"].get(k)]
                        if champs:
                            morceaux.append(" ".join(" ".join(champs).split()))
    return "\n".join([dossier or "", titre or ""] + morceaux) + "\n"


def extraire_textes(destination=DOSSIER_TEXTES, age_minimal=AGE_MINIMAL, maintenant=None,
                    racines=None):
    """Ecrit `<id>.txt` pour chaque transcript immobile depuis `age_minimal` secondes et dont le
    texte est absent ou plus ancien (sa date est recopiee sur le .txt : egalite = a jour).
    Ecriture atomique par `<id>.txt.tmp`, nom exclu de Baloo (`*.tmp`, filtre KDE par defaut).
    Rend (ecrits, a_jour, trop_recents)."""
    maintenant = time.time() if maintenant is None else maintenant
    os.makedirs(destination, exist_ok=True)
    par_id = {}
    for r, motif in (racines if racines is not None else racines_des_projets()):
        for c in glob.glob(os.path.join(r, motif)):
            par_id.setdefault(os.path.basename(c), c)
    ecrits = a_jour = recents = 0
    for nom, source in par_id.items():
        try:
            date = os.path.getmtime(source)
        except OSError:
            continue
        if maintenant - date < age_minimal:
            recents += 1
            continue
        cible = os.path.join(destination, os.path.splitext(nom)[0] + ".txt")
        try:
            if os.path.getmtime(cible) == date:
                a_jour += 1
                continue
        except OSError:
            pass
        try:
            texte = texte_conversation(source)
            with open(cible + ".tmp", "w", encoding="utf-8") as f:
                f.write(texte)
            os.utime(cible + ".tmp", (date, date))
            os.replace(cible + ".tmp", cible)
            ecrits += 1
        except Exception:                        # noqa: BLE001 - illisible ou corrompu : on
            continue                             # passe au suivant, au prochain passage
    return ecrits, a_jour, recents


def _baloosearch(mots, dossier, limite=100000):
    """Les ids que Baloo trouve sous `dossier`, ou None si Baloo n'a pas pu repondre."""
    env = dict(os.environ)
    # Compte isole : son ~/.local/share/baloo n'existe pas, l'index est lu a sa vraie place.
    if not os.path.exists(os.path.expanduser("~/.local/share/baloo/index")) \
            and os.path.exists(os.path.join(BASE_BALOO, "index")):
        env.setdefault("BALOO_DB_PATH", BASE_BALOO)
    try:
        sortie = subprocess.run(["baloosearch6", "-l", str(limite), "-d", dossier] + mots,
                                capture_output=True, text=True, timeout=10, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    if sortie.returncode != 0:
        return None
    return {os.path.basename(l)[:-4] for l in sortie.stdout.splitlines() if l.endswith(".txt")}


def _chercher_dans_les_textes(mots, dossier):
    trouves = set()
    for c in glob.glob(os.path.join(dossier, "*.txt")):
        try:
            with open(c, encoding="utf-8", errors="replace") as f:
                texte = f.read().casefold()
        except OSError:
            continue
        if all(m in texte for m in mots):
            trouves.add(os.path.basename(c)[:-4])
    return trouves


def chercher_contenu(texte, dossier=DOSSIER_TEXTES):
    """Les ids des conversations dont le TEXTE contient tous les mots. Baloo d'abord (une
    fraction de seconde) ; s'il ne rend rien ou ne repond pas, lecture des textes extraits
    (index en retard, Baloo absent). Les conversations de la derniere heure n'y sont pas."""
    mots = texte.casefold().split()
    if not mots or not os.path.isdir(dossier):
        return set()
    trouves = _baloosearch(mots, dossier)
    if trouves:
        return trouves
    # Rien : vraie absence, ou dossier pas (encore) indexe ? Chaque texte commence par son dossier,
    # « /DATA/... » : si Baloo ne connait aucun fichier contenant « data » ici, il ne l'a pas indexe,
    # et l'on lit les textes (plusieurs secondes sur /DATA chiffre, mesure du 11/12/2026).
    if trouves is not None and _baloosearch(["data"], dossier, limite=1):
        return set()
    return _chercher_dans_les_textes(mots, dossier)


def lancer_extraction(destination=DOSSIER_TEXTES):
    """Met a jour les textes dans un processus a part, en basse priorite (le dock ne fige pas,
    pas de GIL partage) ; un verrou empeche deux passages simultanes. Rend le processus, ou None
    si le dossier parent n'existe pas (machine sans /DATA/Python)."""
    if not os.path.isdir(os.path.dirname(destination.rstrip("/"))):
        return None
    racine = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    env = dict(os.environ, CLAUDE_DOCK_TEXTES=destination,
               PYTHONPATH=os.pathsep.join(filter(None, [racine, os.environ.get("PYTHONPATH")])))
    try:
        processus = subprocess.Popen([sys.executable, "-m", "spyder_claude.autonome.historique"],
                                     env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
    except OSError:
        return None
    try:                                         # pas de preexec_fn : le dock a plusieurs fils
        os.setpriority(os.PRIO_PROCESS, processus.pid, 19)
    except OSError:
        pass
    return processus


def _extraire_sous_verrou(destination=DOSSIER_TEXTES):
    import fcntl
    os.makedirs(destination, exist_ok=True)
    with open(os.path.join(destination, ".extraction.lock"), "w") as verrou:
        try:
            fcntl.flock(verrou, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return None                          # un autre passage est en cours
        return extraire_textes(destination)


class DialogueHistorique(QDialog):
    """Champ de recherche + liste ; Entree ou double-clic choisit. `choisie()` rend la
    conversation retenue (dict de `lire_conversation`) ou None. Avec `charger` (fonction qui
    rend la liste), la lecture se fait dans un fil a part : la fenetre s'ouvre tout de suite."""

    # Lance l'extraction des textes a l'ouverture du dock reel (charger=...), pas dans les tests.
    EXTRAIRE = True

    def __init__(self, liste=(), parent=None, charger=None):
        super().__init__(parent)
        self._par_contenu, self._contenu_pour = set(), ""
        self._recherche_contenu = None           # fil de chercher_contenu en cours
        if charger is not None and self.EXTRAIRE:
            lancer_extraction()
        self.setWindowTitle("Historique des conversations")
        self.resize(900, 560)
        self._liste = list(liste)
        self._fil = None
        if charger is not None:
            self._recu = []
            self._fil = threading.Thread(target=lambda: self._recu.append(charger()),
                                         daemon=True)
            self._fil.start()
            self._sonde = QTimer(self)
            self._sonde.timeout.connect(self._sonder)
            self._sonde.start(100)
        self.recherche = QLineEdit(self)
        self.recherche.setPlaceholderText("Rechercher (titre, premier message, dossier ; contenu apres une pause)…")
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
        # [CLA-44] Contenu : apres 400 ms sans frappe, dans un fil ; resultat ajoute a la liste.
        self._attente_contenu = QTimer(self)
        self._attente_contenu.setSingleShot(True)
        self._attente_contenu.setInterval(400)
        self._attente_contenu.timeout.connect(self._lancer_recherche_contenu)
        self.recherche.textChanged.connect(lambda _t: self._attente_contenu.start())
        self._sonde_contenu = QTimer(self)
        self._sonde_contenu.timeout.connect(self._sonder_contenu)
        self.recherche.returnPressed.connect(self._accepter_si_choix)
        boutons.accepted.disconnect()
        boutons.accepted.connect(self._accepter_si_choix)
        self.resultats.itemActivated.connect(lambda _element: self.accept())
        self._remplir("")

    def _lancer_recherche_contenu(self):
        texte = self.recherche.text().strip()
        if len(texte) < 3 or texte == self._contenu_pour or self._recherche_contenu is not None:
            return                               # une seule a la fois : relancee a sa fin
        recu = []
        fil = threading.Thread(target=lambda: recu.append(chercher_contenu(texte)), daemon=True)
        self._recherche_contenu = (texte, fil, recu)
        fil.start()
        self._sonde_contenu.start(100)

    def _sonder_contenu(self):
        if self._recherche_contenu is None:
            self._sonde_contenu.stop()
            return
        texte, fil, recu = self._recherche_contenu
        if fil.is_alive():
            return
        self._sonde_contenu.stop()
        self._recherche_contenu = None
        if texte == self.recherche.text().strip():      # frappe entre-temps : resultat perime
            self._par_contenu, self._contenu_pour = (recu[0] if recu else set()), texte
            self._remplir(self.recherche.text())
        else:
            self._lancer_recherche_contenu()

    def attendre_la_recherche(self):
        """Pour les tests : attend la fin d'une recherche par contenu et l'applique."""
        if self._recherche_contenu is not None:
            self._recherche_contenu[1].join()
            self._sonder_contenu()

    def _sonder(self):
        if self._fil is not None and not self._fil.is_alive():
            self._sonde.stop()
            self.attendre_le_chargement()

    def attendre_le_chargement(self):
        """Fin du fil de lecture : la liste recue remplace l'attente (sans effet sinon)."""
        if self._fil is None:
            return
        self._fil.join()
        self._fil = None
        self._liste = self._recu[0] if self._recu else []
        self._remplir(self.recherche.text())

    def _remplir(self, texte):
        self.resultats.clear()
        if self._fil is not None:
            self.resultats.addItem(QListWidgetItem("Chargement des conversations…"))
            self.resultats.item(0).setFlags(Qt.NoItemFlags)
            return
        retenues = filtrer(self._liste, texte)
        if self._par_contenu and texte.strip() == self._contenu_pour:
            deja = {c["id"] for c in retenues}
            retenues += [c for c in self._liste
                         if c["id"] in self._par_contenu and c["id"] not in deja]
        for conversation in retenues:
            date = time.strftime("%d/%m/%Y %H:%M", time.localtime(conversation["date"]))
            # Une ligne par conversation, « depot/titre » (demandes du professeur, 10/12/2026
            # 19:14-19:15) : le dossier par son seul nom, son chemin entier dans la bulle d'aide.
            element = QListWidgetItem("%s   %s/%s" % (
                date,
                os.path.basename(conversation["dossier"].rstrip("/")) or conversation["dossier"],
                " ".join(conversation["titre"].split())[:110]))
            element.setToolTip("%s\n\n%s" % (conversation["dossier"],
                                             conversation["apercu"][:500]))
            element.setData(Qt.UserRole, conversation)
            self.resultats.addItem(element)
        if self.resultats.count():
            self.resultats.setCurrentRow(0)

    def _accepter_si_choix(self):
        """[CLA-38] Entree sans resultat : la fenetre reste ouverte (elle se fermait sans rien)."""
        if self.resultats.currentItem() is not None:
            self.accept()

    def choisie(self):
        self.attendre_le_chargement()
        element = self.resultats.currentItem()
        return element.data(Qt.UserRole) if element is not None else None


if __name__ == "__main__":
    _extraire_sous_verrou(os.environ.get("CLAUDE_DOCK_TEXTES") or DOSSIER_TEXTES)
