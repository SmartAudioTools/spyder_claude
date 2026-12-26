"""[CLA-120] Arbitre du focus du dock, en fonction pure (W256, 22/12/2026, brouillon hors greffon).

Regles du professeur (22/12, citees dans TODO - Claude.txt, section [CLA-120]) :
  - le focus est celui de l'onglet actif DU DOCK, jamais celui de la fenetre (aucune activation KWin) ;
  - voix et dictee attendent le focus, s'arretent a sa perte, la voix redit alors toute la phrase ;
  - clic ou defilement deux doigts PRENNENT le focus ; mouvement de souris et touche ne font que le GARDER (bail) ;
  - le bail humain dure BAIL s apres le dernier geste (45 s = « quelques secondes » pour lui) ;
  - Entree rend le focus tout de suite, sauf dialogue non fini de cet onglet (jusqu'a la derniere question) ;
  - la dictee en cours retient comme une touche ;
  - sans bail, le focus va a la plus ancienne session de la file (son tour).
Le temps est une ENTREE (champ t de chaque evenement) : aucune horloge n'est lue ici.
"""

BAIL = 45.0
#: [CLA-120] A TRANCHER n. 1 (professeur) : il tape ou bouge la souris dans l'onglet qu'une SESSION a pris
#: (aucun clic : pas de bail humain). True, choix prudent (W259) et comportement d'avant (SOURIS_MAX, saisie.inst) :
#: la touche et le mouvement y ouvrent un bail, l'onglet ne part pas sous ses mains. False : seul un clic ou
#: une molette ouvrent un bail, le mouvement ne garde rien (lecture stricte de la decision 2a).
GESTE_GARDE_ONGLET_DE_SESSION = True
#: [CLA-120] A TRANCHER n. 4 (professeur) : une dictee qui ne visait PAS l'onglet actif (Meta+D dans une
#: autre application, ou vers un onglet de fond) retient l'onglet pendant qu'elle dure (decision 1) ;
#: donne-t-elle ensuite un bail de BAIL s, comme une touche ? False, choix prudent (W260) : non, le bail
#: ne suit qu'une dictee dans l'onglet actif, une voix ou un rouge n'attendent pas 45 s pour une dictee
#: faite ailleurs. True : toute fin de dictee donne le bail a l'onglet actif.
DICTEE_AILLEURS_GARDE = False


def etat_initial(actif=None):
    return {"actif": actif, "bail_fin": None, "dictee": None, "dialogue": set(), "file": [], "devant": set(),
            "dictee_cedee": False}


def tenu(etat, t):
    """Le jeton est retenu par le professeur (bail ou dictee) a l'instant t."""
    return etat["dictee"] is not None or (etat["bail_fin"] is not None and t < etat["bail_fin"])


def _garder(e, t):
    if e["actif"] is not None:
        e["bail_fin"] = t + BAIL


def arbitrer(etat, evt):
    """(etat, evenement) -> (nouvel etat, actions). evt = dict(type=..., t=..., onglet=...)."""
    e = {**etat, "dialogue": set(etat["dialogue"]), "file": list(etat["file"]),
         "devant": set(etat.get("devant", ()))}
    t, o, ty = evt["t"], evt.get("onglet"), evt["type"]
    avant = e["actif"]
    if ty in ("clic", "molette"):                     # prennent
        e["actif"] = o
        e["bail_fin"] = t + BAIL
        # Un clic ailleurs pendant une dictee : le micro ne ramene plus l'onglet (relecture 4 W260, defaut 2).
        e["dictee_cedee"] = e["dictee"] is not None and e["dictee"] != o
    elif ty == "souris":                              # garde seulement, et seulement dans l'onglet actif
        bail = e["bail_fin"] is not None and t < e["bail_fin"]
        if o is not None and o == e["actif"] and (bail or GESTE_GARDE_ONGLET_DE_SESSION):
            e["bail_fin"] = t + BAIL
    elif ty == "touche":                              # la touche arrive a l'onglet actif : elle garde
        if GESTE_GARDE_ONGLET_DE_SESSION or (e["bail_fin"] is not None and t < e["bail_fin"]):
            _garder(e, t)
    elif ty == "entree" and o in (None, e["actif"]):   # d'un onglet de fond : rien (W259, D4)
        if e["actif"] in e["dialogue"]:
            _garder(e, t)
        else:
            e["bail_fin"] = None
            if e["actif"] in e["file"]:
                e["file"].remove(e["actif"])
            e["devant"].discard(e["actif"])
    elif ty == "dictee_debut":
        e["dictee"] = o
        e["dictee_cedee"] = False
    elif ty == "dictee_fin":
        if DICTEE_AILLEURS_GARDE or e["dictee"] == e["actif"]:
            _garder(e, t)
        e["dictee"] = None
        e["dictee_cedee"] = False
    elif ty == "dialogue":                            # signal « dialogue non fini » : MANQUANT au registre
        (e["dialogue"].add if evt["ouvert"] else e["dialogue"].discard)(o)
    elif ty == "veut_parler":
        # « rang » : une voix (cadre, demande de l'arbitre) se place devant les rouges deja en file,
        # comme l'ancien _donner_le_clavier ([AUD-20] FO11, relecture du 15/12/2026) ; sinon, a la fin.
        if "rang" in evt:                             # une voix, meme deja en file (rouge) : devant
            if o in e["file"]:
                e["file"].remove(o)
            e["file"].insert(min(evt["rang"], len(e["file"])), o)
            e["devant"].add(o)
        elif o not in e["file"]:
            e["file"].append(o)
    elif ty == "fini":
        if o in e["file"]:
            e["file"].remove(o)
        e["devant"].discard(o)
    elif ty == "offre":                               # onglet neuf ouvert sans geste : seulement si libre
        if not tenu(e, t) and not e["file"]:
            e["actif"] = o
    elif ty == "tic" and "devant" in evt:             # les voix de ce battement, et elles seules (R3)
        e["devant"] = set(evt["devant"]) & set(e["file"])
    # « tic » : rien d'autre que la reevaluation ci-dessous
    if not tenu(e, t):
        e["bail_fin"] = None
        # Une session de la file qui tient deja l'onglet le garde jusqu'a sa reponse (W259, etape 2 :
        # l'ancien prochain_rouge, [AUD-20] FO11 ; sans cela, deux rouges se prenaient l'onglet et la
        # premiere restait sans reponse).
        # Une voix placee devant (rang) passe pourtant devant ce rouge (relecture W259, D1).
        if e["file"] and (e["actif"] not in e["file"]
                          or (e["file"][0] in e["devant"] and e["actif"] != e["file"][0])):
            e["actif"] = e["file"][0]
    elif (e["dictee"] is not None and e["dictee"] != e["actif"] and e["dictee"] in e["file"]
          and not e.get("dictee_cedee")):
        # Micro ouvert pour une session qui demande l'onglet : il va a elle, et a elle seule
        # ([CLA-63] ; tant que claude-voix.sh n'attend pas le jeton, sa dictee peut preceder l'onglet).
        e["actif"] = e["dictee"]
    actions = []
    if e["actif"] != avant:
        actions.append(("activer_onglet", e["actif"]))
        if avant is not None:
            actions.append(("couper_voix_et_dictee", avant))   # la voix redira toute la phrase
    return e, actions


def peut_parler(etat, onglet):
    return etat["actif"] == onglet and etat["dictee"] in (None, onglet)
