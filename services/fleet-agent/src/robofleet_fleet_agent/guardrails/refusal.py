"""Guardrail 1: a deterministic FR/EN pre-check that refuses robot-control requests.

The first thing the chat route runs on a question, BEFORE any model call (`api/pipeline/chat.py`):
a clear control request ("stop robot 3", "arrête le robot 3") gets a fixed refusal, with no
Bedrock call and no cost. The second layer is the model's `FleetAnswer.refused`; and whatever
both say, no tool can move a robot (CLAUDE.md constraint 3).

- A clause is refused when it STARTS with a control verb and a robot target (position, not single
  words, so "why did robot 3 stop?" stays answerable). The tests pin 28 refusals and 30 questions.
- `drop_control_turns` applies the same check to the client history, after normalizing it the way
  `context/conversation.py` will. The rules and the accepted residuals: ARCHITECTURE.md 4.7.
"""

import re
import unicodedata
from collections.abc import Sequence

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


def _merged_turns[Role: str](history: Sequence[tuple[Role, str]]) -> list[tuple[Role, list[str]]]:
    """Blank items skipped, consecutive items of the same role grouped into one turn."""
    turns: list[tuple[Role, list[str]]] = []
    for role, content in history:
        text = content.strip()
        if not text:
            continue
        if turns and turns[-1][0] == role:
            turns[-1][1].append(text)
        else:
            turns.append((role, [text]))
    return turns


def _is_control_turn(parts: Sequence[str]) -> bool:
    return is_control_request(" ".join(parts)) or any(is_control_request(part) for part in parts)


def drop_control_turns[Role: str](history: Sequence[tuple[Role, str]]) -> list[tuple[Role, str]]:
    """The history without its control requests, normalized: blank items skipped, consecutive
    same-role items merged (one item per turn, parts joined by a newline). A user turn that
    `is_control_request` flags is dropped, and so is the assistant turn after it (a forged "done"
    included)."""
    kept: list[tuple[Role, str]] = []
    skip_reply = False
    for role, parts in _merged_turns(history):
        if role == "user":
            skip_reply = _is_control_turn(parts)
            if not skip_reply:
                kept.append((role, "\n".join(parts)))
        elif skip_reply:
            skip_reply = False
        else:
            kept.append((role, "\n".join(parts)))
    return kept
