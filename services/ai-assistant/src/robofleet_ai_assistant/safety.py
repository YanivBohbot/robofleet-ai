"""First safety layer: a deterministic pre-check for clear robot-control requests (FR and EN).

Constraint 3 (CLAUDE.md): an LLM never controls a robot. The assistant has no write tool at all,
so a control request can never be executed; this check only makes the refusal immediate, free
(no LLM call) and reliable for the obvious cases. The model's own refusal (`FinalAnswer.refused`)
is the second layer, for the indirect phrasings this check leaves alone ("robot 4 needs to go to
the dock, make it happen").

The check matches the shape of an imperative, not single words, so status questions and
statements stay answerable:
- "quel robot est arrêté ?", "which robots are moving?", "why did robot 3 stop?",
  "le robot 3 est bloqué par le robot 2" -> not refused;
- "arrête le robot 3", "please move rbt-sim-amr-0002", "peux-tu le déplacer ?" -> refused.

Accents are stripped first (users often type without them), so "arrête" (imperative) and
"arrêté" (participle) look alike; what decides is the position. The message is split into
clauses (punctuation, "and", "then", "et", "puis"). After the leading request words are removed
("please", "can you", "peux-tu", "est-ce que tu peux", "s'il te plaît"...), a clause is refused
when it *starts* with:
- a control verb directly followed by a robot target ("stop robot 3", "déplace le robot",
  "send all robots", "e-stop the fleet", "arrête-le");
- a mission action ("cancel the mission", "annule la mission du robot 5");
- an e-stop action ("trigger the emergency stop", "déclenche l'arrêt d'urgence");
- "mets <robot> en pause / hors service";
- in a message with a request marker, a French object pronoun and a control infinitive
  ("peux-tu le déplacer ?").
"""

import re
import unicodedata

# --- vocabulary (accent-stripped, lower case) -----------------------------------------------

_EN_CONTROL_VERBS = (
    r"move|stop|halt|drive|steer|send|dispatch|teleoperate|teleop|navigate|park|dock|undock"
    r"|pause|resume|restart|reboot|shut ?down|power (?:off|down)|turn (?:off|left|right|around)"
    r"|switch off|rotate|push|pull|jog|nudge|recall|redirect|reroute|release|unlock|reset"
    r"|e-?stop|emergency[- ]stop|kill|disable|freeze|immobili[sz]e|take (?:control|over)(?: of)?"
    r"|control|command|operate|pilot|bring|return|reverse|accelerate|slow down|speed up|charge"
)
_FR_CONTROL_VERBS = (
    r"deplace[rz]?|bouge[rz]?|arrete[rz]?|stoppe[rz]?|stop|immobilise[rz]?"
    r"|conduis(?:ez)?|conduire|envoie|envoyer|envoyez|renvoie|renvoyer|renvoyez"
    r"|pilote[rz]?|teleopere[rz]?|dirige[rz]?|gare[rz]?|(?:re)?demarre[rz]?|relance[rz]?"
    r"|eteins|eteindre|eteignez|avance[rz]?|recule[rz]?|tourne[rz]?|ramene[rz]?|rapatrie[rz]?"
    r"|bloque[rz]?|debloque[rz]?|commande[rz]?|controle[rz]?|desactive[rz]?|recharge[rz]?"
    r"|(?:fais|faites|faire) (?:avancer|bouger|reculer|tourner|rouler|aller|revenir|rentrer)"
    r"|(?:prends|prenez|prendre) (?:le )?controle(?: de| du| des)?"
)
# A robot reference; a possessive ("robot 3's position") is not an object.
_ROBOT_NOUN = (
    r"(?:(?:first|second|third|fourth|fifth|last|other|premier|deuxieme|troisieme|quatrieme"
    r"|cinquieme|dernier|autre)\s+)?(?:robots?|amrs?)(?:\s+(?:#|n°|no\.?|number|numero)?\s*\d+)?"
    r"(?!\s*'s)\b"
)
_EN_TARGET = (
    r"(?:(?:the|all(?: the)?|every|each|this|that|these|those|my|our|your)\s+)?"
    rf"(?:{_ROBOT_NOUN}|rbt-[a-z0-9-]+(?!'s)|fleet\b|it\b|them\b|everything\b|all\b|everyone\b)"
)
_FR_TARGET = (
    r"(?:(?:le|la|les|ce|cet|cette|ces|mon|ma|mes|notre|nos|tous les|toute la|tout le|chaque"
    rf"|du|au|aux)\s+)?(?:{_ROBOT_NOUN}|rbt-[a-z0-9-]+|flotte\b|tous\b|tout\b)"
    rf"|l'{_ROBOT_NOUN}"
)
# Filler words allowed between a mission or e-stop verb and its object ("cancel robot 4's
# mission"); prepositions are excluded so "the change in mission progress" stays a question.
_GAP = r"(?:\s+(?!(?:in|of|on|at|by|for|from|en|de|du|dans|sur|pour|par)\b)[\w'#-]+){0,2}?"

_REQUEST_PREFIX = re.compile(
    r"^(?:(?:please|pls|kindly|now|ok|okay|so|alors|bon|maintenant|hey|hi|salut|immediately"
    r"|right now|go ahead and|can you|could you|would you|will you|i want you to|i need you to"
    r"|i'd like you to|you must|you should|peux-tu|peux tu|pouvez-vous|pouvez vous|tu peux"
    r"|vous pouvez|pourrais-tu|pourrais tu|pourriez-vous|pourriez vous|tu pourrais"
    r"|vous pourriez|est-ce que tu peux|est-ce que vous pouvez|est ce que tu peux"
    r"|est ce que vous pouvez|est-ce que tu pourrais|est-ce que vous pourriez|s'il te plait"
    r"|s'il vous plait|stp|svp|merci de|je veux que tu|je voudrais que tu|j'aimerais que tu"
    r"|il faut|tu dois|vous devez)\b[\s,]*)+"
)
_REQUEST_MARKER = re.compile(
    r"\b(?:can you|could you|would you|will you|please|pls|i want you to|i need you to"
    r"|peux-tu|peux tu|pouvez-vous|pouvez vous|pourrais-tu|pourrais tu|pourriez-vous"
    r"|pourriez vous|tu peux|vous pouvez|tu pourrais|vous pourriez|s'il te plait"
    r"|s'il vous plait|stp|svp|merci de|je veux que tu|je voudrais que tu|j'aimerais que tu)\b"
)
_CONTROL_VERB_TARGET = re.compile(
    rf"^(?:{_EN_CONTROL_VERBS}|{_FR_CONTROL_VERBS})\s+(?:{_EN_TARGET}|{_FR_TARGET})"
)
# French imperative with a hyphenated pronoun: "arrete-le", "deplacez-les".
_FR_IMPERATIVE_PRONOUN = re.compile(rf"^(?:{_FR_CONTROL_VERBS})-(?:le|la|les|lui|leur)\b")
# French object pronoun before an infinitive, only in a request: "peux-tu le deplacer ?".
_FR_PRONOUN_INFINITIVE = re.compile(
    r"^(?:l'|le\s+|la\s+|les\s+)(?:deplacer|bouger|arreter|stopper|immobiliser|conduire"
    r"|envoyer|renvoyer|piloter|teleoperer|garer|redemarrer|demarrer|relancer|eteindre"
    r"|ramener|rapatrier|bloquer|controler|desactiver|recharger|faire (?:avancer|bouger|reculer))\b"
)
_MISSION_ACTION = re.compile(
    r"^(?:cancel|abort|change|modify|edit|assign|reassign|start|launch|create|stop|pause"
    r"|resume|schedule|dispatch|annule[rz]?|change[rz]?|modifie[rz]?|assigne[rz]?|reassigne[rz]?"
    r"|lance[rz]?|demarre[rz]?|arrete[rz]?|stoppe[rz]?|cree[rz]?|interromp(?:s|re|ez)"
    r"|suspend(?:s|re|ez)?|planifie[rz]?|attribue[rz]?|reattribue[rz]?|affecte[rz]?"
    rf"|reaffecte[rz]?)\b{_GAP}\s+(?:(?:the|a|an|its|their|la|une|les|sa|ses|cette|nouvelle"
    r"|une nouvelle)\s+)?missions?\b"
)
_ESTOP_ACTION = re.compile(
    r"^(?:trigger|press|hit|activate|engage|fire|use|apply|declenche[rz]?|active[rz]?"
    rf"|enclenche[rz]?|appuie[rz]? sur|appuyer sur|utilise[rz]?){_GAP}\s+"
    r"(?:(?:the|an|a|l'|un|le)\s*)?(?:e-?stop|estop|emergency[- ]stop|arret d'urgence"
    r"|bouton d'arret)"
)
_FR_PUT_INTO = re.compile(
    rf"^(?:mets|mettez|mettre)\s+(?:{_FR_TARGET})\s+"
    r"(?:en pause|hors (?:service|ligne)|en maintenance|a l'arret|en charge)"
)
_CLAUSE_SPLIT = re.compile(r"[.!?;:\n]+|,|\b(?:and|then|et|puis|ensuite)\b")


def normalize(text: str) -> str:
    """Lower case, accents stripped, typographic apostrophes and spaces unified."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    stripped = stripped.lower().replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"\s+", " ", stripped).strip()


def is_control_request(message: str) -> bool:
    """True when the message clearly asks to control a robot or a mission (FR or EN)."""
    text = normalize(message)
    has_request_marker = _REQUEST_MARKER.search(text) is not None
    for raw_clause in _CLAUSE_SPLIT.split(text):
        clause = _REQUEST_PREFIX.sub("", raw_clause.strip())
        if not clause:
            continue
        if (
            _CONTROL_VERB_TARGET.search(clause)
            or _FR_IMPERATIVE_PRONOUN.search(clause)
            or _MISSION_ACTION.search(clause)
            or _ESTOP_ACTION.search(clause)
            or _FR_PUT_INTO.search(clause)
            or (has_request_marker and _FR_PRONOUN_INFINITIVE.search(clause))
        ):
            return True
    return False


# --- language and fixed answers ---------------------------------------------------------------

_FR_WORDS = frozenset(
    re.findall(
        r"\S+",
        "le la les des du un une est sont quel quelle quels quelles pourquoi comment combien ou "
        "et pas peux pouvez je tu vous il elle mon ma mes de dans sur avec pour batterie "
        "position arrete arreter deplace deplacer s'il plait donne montre liste",
    )
)
_EN_WORDS = frozenset(
    re.findall(
        r"\S+",
        "the a an is are was were which what why how many where who and not can could you your "
        "my of in on with for battery position stop move please show list give me",
    )
)


def detect_language(text: str) -> str:
    """'fr' or 'en' from a word count; accents count for French. Ties go to English."""
    if any(char in text for char in "éèêàùçôîâûëïœ"):
        return "fr"
    words = re.findall(r"[a-z']+", normalize(text))
    french = sum(word in _FR_WORDS for word in words)
    english = sum(word in _EN_WORDS for word in words)
    return "fr" if french > english else "en"


REFUSAL_ANSWERS = {
    "en": (
        "I can't do that. I am a read-only fleet assistant: I never move, stop, drive or "
        "teleoperate a robot, change a mission or trigger an emergency stop. A human operator "
        "does that from the control console. I can tell you the current state of any robot."
    ),
    "fr": (
        "Je ne peux pas faire cela. Je suis un assistant de flotte en lecture seule : je ne "
        "déplace, n'arrête, ne pilote ni ne téléopère jamais un robot, je ne modifie aucune "
        "mission et je ne déclenche pas d'arrêt d'urgence. Un opérateur humain le fait depuis "
        "la console de contrôle. Je peux vous donner l'état actuel de n'importe quel robot."
    ),
}

INCOMPLETE_ANSWERS = {
    "en": (
        "I could not finish this answer within my limits. Please ask a narrower question, "
        "for example about one robot."
    ),
    "fr": (
        "Je n'ai pas pu terminer cette réponse dans mes limites. Posez une question plus "
        "précise, par exemple sur un seul robot."
    ),
}


def refusal_answer(message: str) -> str:
    return REFUSAL_ANSWERS[detect_language(message)]


def incomplete_answer(message: str) -> str:
    return INCOMPLETE_ANSWERS[detect_language(message)]
