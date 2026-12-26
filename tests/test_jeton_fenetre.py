"""[CLA-120] Banc du jeton COTE FENETRE (reserve c du Superviseur) : un cas par evenement.

Les VRAIES methodes de FenetreClaude (_geste, _onglet_change_a_la_main, _donner_le_clavier, ...)
tournent sur une fenetre factice ; le registre (etat_instances) et clavier_protege sont simules.
Chaque cas est rejoue deux fois :
  - « branche » : le code de ce patch ;
  - « sans »    : _geste muet et l'ancien battement (_donner_le_clavier_ancien), avec le registre
                  que l'ancien TemoinDeSaisie aurait ecrit (saisie.inst, souris.inst -> protege).
La colonne « sans » dit si le cas echoue sans le branchement (attendu : clic, molette, perte).

Lancer : PYTHONPATH=. <python SmartPythonEditor> tests/test_jeton_fenetre.py
"""
import sys
import types

from spyder_claude.autonome import fenetre as F
from spyder_claude.autonome import jeton

Fenetre = F.FenetreClaude
METHODES = ("_geste", "_geste_vu_ici", "_par_le_code", "_onglet_change_a_la_main", "_jeton_evenement", "_jeton_appliquer",
            "_jeton_synchroniser", "_jeton_mettre_en_file", "_publier_le_jeton", "_pid_vers_onglet", "_donner_le_clavier",
            "_donner_le_clavier_ancien", "_servir_le_cadre_voulu", "_servir_les_rouges",
            "ONGLET_DONNE_DOCK_INACTIF", "FICHIER_JETON", "DELAI_PROMESSE")


class _Vue:
    def __init__(self, nom):
        self.nom = nom

    def __repr__(self):
        return self.nom


class Faux:
    def __init__(self, noms, actif, masquees=()):
        self.vues = {n: _Vue(n) for n in noms}
        self._identifiants = {v: n for n, v in self.vues.items()}
        self._etats = {}
        self._rouges = []
        self._en_mosaique = False
        self._jeton = jeton.etat_initial()
        self._jeton_publie = None
        self._activation_par_le_jeton = False
        self._clavier_promis = -60
        self._saisie_du_registre = None
        self._saisie_ici = False
        self.courant = actif
        self.masquees = set(masquees)

    def _vue_qui_a_le_clavier(self):
        return self.vues.get(self.courant)

    def _est_masquee(self, vue):
        return vue.nom in self.masquees

    def isActiveWindow(self):
        return True

    def _vue_a(self, index):
        return self.vues.get(index)

    def activer_session(self, identifiant):
        if identifiant not in self.vues or identifiant in self.masquees:
            return False
        self.courant = identifiant
        if not self._activation_par_le_jeton:
            pass
        return True

    def _appliquer_cadre(self, _actif):
        pass


for _nom in METHODES:
    setattr(Faux, _nom, Fenetre.__dict__[_nom])


class Registre:
    """etat_instances simule ; `protege` : ce que l'ancien temoin aurait ecrit (touche, souris)."""

    def __init__(self):
        self.parle = None
        self.cadre = None
        self.cible = None
        self.protege = False
        self.temoins = {}
        self.cadres_donnes = []

    def installer(self):
        ei = types.SimpleNamespace(
            cadre_voulu=lambda: self.cadre,
            demande_de_focus=lambda consommer=True: self.cible,
            demande_de_focus_perimee=lambda: False,
            onglet_qui_parle=lambda: self.parle,
            echange_d_un_autre=lambda vers=None: False,
            dictee_d_un_autre=lambda vers=None: None,
            saisie_en_cours=lambda: "1" if self.protege else None,
            tracer_dictee=lambda texte: None,
            donner_cadre=lambda j: self.cadres_donnes.append(j) or True,
            pid_de_l_onglet=lambda i: None,
            _ecrire_temoin=lambda nom, texte, dossier=None: self.temoins.__setitem__(nom, texte) or True,
        )
        F.etat_instances = ei
        F.clavier_protege = lambda: self.protege
        F.clavier_libre_pour = lambda identifiant=None: not self.protege
        F.brouillon_en_cours = lambda vue: False
        F.souris_recente = lambda: False


_HORLOGE = [1000.0]
F.time = types.SimpleNamespace(monotonic=lambda: _HORLOGE[0])


def avancer(s):
    _HORLOGE[0] += s


def battement(f, branche):
    if branche:
        f._donner_le_clavier()
    else:
        f._donner_le_clavier_ancien()


def geste(f, nom, genre, reg, branche):
    """Un geste du professeur dans l'onglet `nom`. L'ancien temoin ecrivait saisie.inst ou
    souris.inst pour touche et souris (protege), rien pour clic et molette, et l'effacait a Entree."""
    if branche:
        f._geste(f.vues[nom], genre)
    reg.protege = genre in ("touche", "souris")
    if genre in ("clic", "molette"):
        f.courant = nom              # Qt donne le focus a la vue cliquee, dans les deux cas
        if branche:
            pass


# Chaque scenario rend l'onglet qui a le clavier a la fin ; (scenario, attendu, echoue_sans)
def sc_clic(branche):
    """Clic dans A, puis B se met a parler 10 s apres, sans touche : A garde (bail)."""
    reg = Registre(); reg.installer()
    f = Faux("ABC", "C")
    battement(f, branche)
    geste(f, "A", "clic", reg, branche)
    avancer(10); reg.parle = "B"; battement(f, branche)
    return f.courant


def sc_molette(branche):
    reg = Registre(); reg.installer()
    f = Faux("ABC", "C")
    battement(f, branche)
    geste(f, "A", "molette", reg, branche)
    avancer(10); reg.parle = "B"; battement(f, branche)
    return f.courant


def sc_souris_garde(branche):
    """A tient l'onglet ; la souris y bouge ; B parle : A garde."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    battement(f, branche)
    geste(f, "A", "souris", reg, branche)
    avancer(1); reg.parle = "B"; battement(f, branche)
    return f.courant


def sc_souris_ne_prend_pas(branche):
    """A tient l'onglet ; la souris passe sur B (sans le clavier, le temoin ne voit rien) : A garde."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    battement(f, branche)
    if branche:
        pass                         # TemoinDeSaisie : MouseMove hors clavier -> aucun geste
    avancer(1); battement(f, branche)
    return f.courant


def sc_touche(branche):
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    battement(f, branche)
    geste(f, "A", "touche", reg, branche)
    avancer(5); reg.parle = "B"; battement(f, branche)
    return f.courant


def sc_entree(branche):
    """A tape puis Entree ; B attend (rouge) : B a le clavier tout de suite."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    battement(f, branche)
    geste(f, "A", "touche", reg, branche)
    f._etats[f.vues["B"]] = "waiting"; f._rouges.append(f.vues["B"])
    avancer(1); battement(f, branche)
    if f.courant != "A":
        return "B pris pendant la frappe"
    if branche:
        f._geste(f.vues["A"], "entree")
    reg.protege = False
    avancer(0.5); battement(f, branche)
    return f.courant


def sc_perte_temoin(branche):
    """Le jeton passe de A a B (rouge, A libre) : dock-jeton dit B (claude-voix.sh coupera A)."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    battement(f, branche)
    f._etats[f.vues["B"]] = "waiting"; f._rouges.append(f.vues["B"])
    avancer(1); battement(f, branche)
    texte = reg.temoins.get("dock-jeton", "")
    return f.courant + "|" + (texte.split("\n")[1] if texte.count("\n") >= 2 else "-")


def sc_masquee(branche):
    """B masquee parle : elle ne prend jamais."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A", masquees="B")
    battement(f, branche)
    avancer(60); reg.parle = "B"; battement(f, branche)
    return f.courant


def sc_onglet_a_la_main(branche):
    """Clic sur l'ONGLET de A (currentChanged hors jeton), puis B parle : A garde."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "B")
    battement(f, branche)
    f.courant = "A"
    if branche:
        f._onglet_change_a_la_main("A")
    avancer(10); reg.parle = "B"; battement(f, branche)
    return f.courant


# Relecture W259 (23/12/2026) : un cas par defaut grave (D1-D5), tous en echec avant la correction
# (mesure) ; D3 et D4 echouent aussi sans le branchement, D1, D2, D5 s'accordent avec l'ancien code.
def rougir(f, nom):
    f._etats[f.vues[nom]] = "waiting"; f._rouges.append(f.vues[nom])


def sc_d1_voix_devant_rouge_tenant(branche):
    """A rouge tient l'onglet sans bail ; B demande le cadre : la voix passe devant."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    rougir(f, "A"); battement(f, branche)
    avancer(1); reg.cadre = ("1 B", "B"); battement(f, branche)
    return f.courant


def sc_d2_entree_une_seule_fois(branche):
    """A tape ; B puis C rougissent ; Entree : B (le plus ancien), pas C au battement suivant."""
    reg = Registre(); reg.installer()
    f = Faux("ABC", "A")
    battement(f, branche)
    geste(f, "A", "touche", reg, branche)
    rougir(f, "B"); avancer(1); battement(f, branche)
    rougir(f, "C"); avancer(1); battement(f, branche)
    f._geste(f.vues["A"], "entree"); reg.protege = False
    avancer(0.5); battement(f, branche)
    return f.courant


def sc_d3_clic_ailleurs_garde(branche):
    """A tape, C rouge ; clic dans B (FocusOut clot la saisie de A) : B garde."""
    reg = Registre(); reg.installer()
    f = Faux("ABC", "A")
    battement(f, branche)
    geste(f, "A", "touche", reg, branche)
    rougir(f, "C"); avancer(1); battement(f, branche)
    geste(f, "B", "clic", reg, branche)
    avancer(0.5); battement(f, branche)
    return f.courant


def sc_d4_dictee_de_fond(branche):
    """Clic dans A, C rouge ; une dictee validee dans B (fond) : A garde."""
    reg = Registre(); reg.installer()
    f = Faux("ABC", "A")
    battement(f, branche)
    geste(f, "A", "clic", reg, branche)
    rougir(f, "C"); avancer(1); battement(f, branche)
    f._geste(f.vues["B"], "entree")
    avancer(0.5); battement(f, branche)
    return f.courant


def sc_d5_currentchanged_de_qt(branche):
    """removeTab d'un onglet a gauche : currentChanged sur B, sans geste ; A rougit : A prend."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "B")
    battement(f, branche)
    par_le_code = getattr(f, "_par_le_code", lambda fonction, *args: fonction(*args))
    par_le_code(f._onglet_change_a_la_main, "B")
    rougir(f, "A"); avancer(1); battement(f, branche)
    return f.courant


# Seconde relecture W259 (23/12/2026, 00:20) : R1 a R4, en echec avant leur correction (mesure) ; R5
# (setTabVisible de l'onglet courant) demande une vraie barre d'onglets : lu, pas de cas ici.
def sc_r1_clic_onglet_pendant_saisie(branche):
    """A tape, C rouge ; clic sur l'ONGLET B (FocusOut clot la saisie de A) : B garde."""
    reg = Registre(); reg.installer()
    f = Faux("ABC", "A")
    battement(f, branche)
    geste(f, "A", "touche", reg, branche)
    rougir(f, "C"); avancer(1); battement(f, branche)
    f.courant = "B"; f._onglet_change_a_la_main("B"); reg.protege = False
    avancer(0.5); battement(f, branche)
    return f.courant


def sc_r2_voix_d_un_rouge(branche):
    """A rouge tient l'onglet ; B rougit, puis sa voix demande le cadre : B passe devant."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    rougir(f, "A"); battement(f, branche)
    rougir(f, "B"); avancer(1); battement(f, branche)
    reg.cadre = ("1 B", "B"); avancer(1); battement(f, branche)
    return f.courant


def sc_r3_devant_ne_persiste_pas(branche):
    """Voix de B servie, Entree dans B, voix finie ; clic dans R, B puis R rougissent ; bail fini : R garde."""
    reg = Registre(); reg.installer()
    f = Faux("BR", "R")
    battement(f, branche)
    reg.cadre = ("1 B", "B"); avancer(1); battement(f, branche)
    reg.cadre = None; f._geste(f.vues["B"], "entree"); f._clavier_promis = -60
    avancer(1); battement(f, branche)
    geste(f, "R", "clic", reg, branche)
    rougir(f, "B"); avancer(1); battement(f, branche)
    rougir(f, "R"); avancer(1); battement(f, branche)
    avancer(60); battement(f, branche)
    return f.courant


def sc_r4_retour_au_dock(branche):
    """ONGLET_DONNE_DOCK_INACTIF = False : B rougit dock inactif ; au retour, B est montre."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    f.ONGLET_DONNE_DOCK_INACTIF = False
    active = [False]
    f.isActiveWindow = lambda: active[0]
    battement(f, branche)
    rougir(f, "B"); avancer(1); battement(f, branche)
    if f.courant != "A":
        return "montre dock inactif"
    active[0] = True; avancer(1); battement(f, branche)
    return f.courant


# Relecture 3 W259 (23/12/2026 00:24), corrigee par W260 : un cas par defaut, en echec avant (mesure) ;
# E1, E3, E4 etaient des regressions du branchement (l ancien code les tenait), E2 echoue aussi sans lui.
def sc_e1_brouillon_sans_touche(branche):
    """A tape sans envoyer, B rouge en file ; 60 s sans touche, saisie.inst retire, brouillon ouvert : A garde."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    battement(f, branche)
    F.brouillon_en_cours = lambda vue: vue.nom == "A"
    geste(f, "A", "touche", reg, branche); battement(f, branche)
    rougir(f, "B")
    for _ in range(10):
        avancer(5); battement(f, branche)
    reg.protege = False              # BROUILLON_MAX : _entretenir retire saisie.inst
    avancer(10); battement(f, branche)
    avancer(1); battement(f, branche)
    return f.courant


def sc_e2_voix_qui_parle_devant_demande(branche):
    """Clic dans A ; demande de l'arbitre pour C ; A se met a parler ; 46 s plus tard : A garde."""
    reg = Registre(); reg.installer()
    f = Faux("ABC", "B")
    battement(f, branche)
    geste(f, "A", "clic", reg, branche); battement(f, branche)
    reg.cible = "C"; avancer(1); battement(f, branche)
    reg.parle = "A"; avancer(1); battement(f, branche)
    avancer(46); battement(f, branche)
    return f.courant


def sc_e3_demande_masquee_consommee(branche):
    """Demande pour B masquee : consommee ; B demasquee plus tard : A garde."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A", masquees="B")
    consommees = []

    def demande(consommer=True):
        cible = reg.cible
        if consommer and cible:
            consommees.append(cible); reg.cible = None
        return cible
    F.etat_instances.demande_de_focus = demande
    battement(f, branche)
    reg.cible = "B"; avancer(1); battement(f, branche)
    f.masquees = set(); avancer(1); battement(f, branche)
    return f.courant + "|" + ",".join(consommees)


def sc_e4_dictee_hors_dock(branche):
    """Dictee hors dock (Meta+D ailleurs) finie ; B rougit : B prend (DICTEE_AILLEURS_GARDE = False)."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    dictee = [None]
    F.etat_instances.dictee_d_un_autre = lambda vers=None: dictee[0]
    battement(f, branche)
    dictee[0] = "fenetre"; avancer(10); battement(f, branche)
    dictee[0] = None; avancer(5); battement(f, branche)
    rougir(f, "B"); avancer(1); battement(f, branche)
    return f.courant


# Relecture 4 (W260, 23/12/2026 00:32) : les deux graves, un cas chacun, en echec avant (mesure) ;
# regressions du branchement (l ancien code les tenait).
def sc_f1_souris_puis_entree(branche):
    """Souris sur A puis Entree : A rend tout de suite, B rouge prend (pas de bail rouvert par la souris)."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    battement(f, branche)
    souris = [True]
    F.souris_recente = lambda: souris[0]
    f._geste(f.vues["A"], "souris"); avancer(1)
    f._geste(f.vues["A"], "entree"); avancer(0.5); battement(f, branche)
    souris[0] = False; avancer(5); rougir(f, "B"); battement(f, branche)
    return f.courant


def sc_f2_clic_pendant_dictee(branche):
    """A parle, sa dictee est ouverte ; clic dans C : le jeton (temoin) suit C."""
    reg = Registre(); reg.installer()
    f = Faux("AC", "A")
    battement(f, branche)
    pid = {"A": 111}
    F.etat_instances.pid_de_l_onglet = lambda i: pid.get(i)
    F.etat_instances.dictee_d_un_autre = lambda vers=None: 111
    reg.parle = "A"; avancer(1); battement(f, branche)
    avancer(1); f.courant = "C"; f._geste(f.vues["C"], "clic")
    avancer(0.5); battement(f, branche)
    temoin = reg.temoins.get("dock-jeton")
    return f.courant + "|" + (temoin.split()[1] if temoin else "-")


# Relecture 5 (W260, 23/12/2026) : les deux moyens, un cas chacun, en echec avant (mesure) ; l'ancien
# code rendait aussi l'onglet (pas une regression du branchement).
def sc_m1_releve_n_est_pas_une_entree(branche):
    """Clic dans A, B rouge ; 5 s apres, la releve automatique est tapee dans A : ce n'est pas une
    Entree du professeur, A garde son bail."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    battement(f, branche)
    rougir(f, "B"); geste(f, "A", "clic", reg, branche); battement(f, branche)
    avancer(5)
    f.PAUSE_VALIDATION_DICTEE = 300
    f._differer = lambda vue, ms, fn: fn()
    F.message_parti = lambda vue: None
    f.vues["A"].envoyer = lambda t: None
    F.FenetreClaude._taper_la_dictee(f, f.vues["A"], "message de releve", True, geste=False)
    avancer(0.5); battement(f, branche)
    return f.courant


def sc_m2_brouillon_clos_par_focusout(branche):
    """Clic puis touche dans A, B rouge ; le brouillon se clot par une perte de focus vers un widget
    du dock sans temoin (aucun geste) : ce n'est pas une Entree, A garde."""
    reg = Registre(); reg.installer()
    f = Faux("AB", "A")
    battement(f, branche)
    rougir(f, "B"); geste(f, "A", "clic", reg, branche); geste(f, "A", "touche", reg, branche)
    battement(f, branche)
    avancer(2); reg.protege = False
    avancer(0.5); battement(f, branche)
    return f.courant


CAS = [
    ("clic prend et garde", sc_clic, "A", True),
    ("molette prend et garde", sc_molette, "A", True),
    ("souris garde l'onglet tenu", sc_souris_garde, "A", False),
    ("souris ne prend pas", sc_souris_ne_prend_pas, "A", False),
    ("touche garde", sc_touche, "A", False),
    ("entree rend a la file", sc_entree, "B", False),
    ("perte : temoin dock-jeton", sc_perte_temoin, "B|B", True),
    ("masquee ne prend jamais", sc_masquee, "A", False),
    ("onglet pris a la main", sc_onglet_a_la_main, "A", True),
    ("D1 voix devant un rouge tenant", sc_d1_voix_devant_rouge_tenant, "B", False),
    ("D2 Entree une seule fois", sc_d2_entree_une_seule_fois, "B", False),
    ("D3 clic ailleurs garde", sc_d3_clic_ailleurs_garde, "B", True),
    ("D4 dictee de fond ne rend pas", sc_d4_dictee_de_fond, "A", True),
    ("D5 currentChanged de Qt", sc_d5_currentchanged_de_qt, "A", False),
    ("R1 clic d'onglet pendant saisie", sc_r1_clic_onglet_pendant_saisie, "B", True),
    ("R2 voix d'un rouge devant", sc_r2_voix_d_un_rouge, "B", False),
    ("R3 devant ne persiste pas", sc_r3_devant_ne_persiste_pas, "R", True),
    ("R4 retour au dock montre", sc_r4_retour_au_dock, "B", True),
    ("E1 brouillon sans touche garde", sc_e1_brouillon_sans_touche, "A", False),
    ("E2 voix qui parle garde", sc_e2_voix_qui_parle_devant_demande, "A", True),
    ("E3 demande masquee consommee", sc_e3_demande_masquee_consommee, "A|B", False),
    ("E4 dictee hors dock sans bail", sc_e4_dictee_hors_dock, "B", False),
    ("F1 souris puis Entree rend", sc_f1_souris_puis_entree, "B", False),
    ("F2 clic pendant dictee", sc_f2_clic_pendant_dictee, "C|C", False),
    ("M1 releve n'est pas une Entree", sc_m1_releve_n_est_pas_une_entree, "A", True),
    ("M2 brouillon clos sans Entree", sc_m2_brouillon_clos_par_focusout, "A", True),
]


def executer():
    echecs, lignes = [], []
    for nom, sc, attendu, echoue_sans in CAS:
        avec = sc(True)
        sans = sc(False)
        if avec != attendu:
            echecs.append("%s : branche %r, attendu %r" % (nom, avec, attendu))
        if (sans != attendu) != echoue_sans:
            echecs.append("%s : sans branchement %r, echec attendu=%s" % (nom, sans, echoue_sans))
        lignes.append("%-30s branche=%-5s sans=%-5s %s" % (
            nom, avec, sans, "ECHOUE sans" if sans != attendu else "accord avec l'ancien"))
    return echecs, lignes


def test_jeton_fenetre():
    echecs, _ = executer()
    assert not echecs, echecs


if __name__ == "__main__":
    echecs, lignes = executer()
    print("\n".join(lignes))
    print("VERT" if not echecs else "%d echec(s) : %s" % (len(echecs), echecs))
    sys.exit(1 if echecs else 0)
