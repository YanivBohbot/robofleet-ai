"""Does the user's message ask to change how the next answers are displayed? (ADR-0024)

    "Réponds plus court à partir de maintenant"   -> {"answer_length"}
    "Is the battery life shorter?"                -> nothing

Code answers this question, not the model, because `set_user_preference` writes without a human
approval: a poisoned note could ask the model for it. `api/routes/ask_question.py` checks the
CURRENT message; the agent then gets the tool only for the fields found here.

Same method as `refuse_robot_orders.py`: accents removed, the message cut into clauses, and a clause
counts only if it STARTS with the request. The wish must also be for later answers, not for this one
only. The phrases recognised and those missed on purpose are listed in the tests (`tests/safety/`);
a missed one is simply not saved.
"""

import re

from .refuse_robot_orders import CLAUSE_SPLIT, REQUEST_PREFIX, normalize

ANSWER_LENGTH = "answer_length"
LANGUAGE = "language"
BOTH = frozenset({ANSWER_LENGTH, LANGUAGE})

# --- words (lower case, no accents) ---------------------------------------------------------

# "from now on": the wish is for later answers too.
_LASTING = re.compile(
    r"\b(?:from now on|always|every time|by default|in the future|a partir de maintenant"
    r"|desormais|dorenavant|toujours|a chaque fois|par defaut|a l'avenir)\b"
)
# "shorter": compared with the answers so far, so it is for later answers too.
_COMPARED = (
    r"(?:shorter|longer|(?:more|less) (?:brief|concise|detail)\w*"
    r"|(?:plus|moins) (?:courte?s?|long(?:ue)?s?|bref|breves?|brievement|concis\w*|detaille\w*"
    r"|en details?))"
)
_LENGTH = (
    rf"(?:{_COMPARED}|short|brief(?:ly)?|concise(?:ly)?|detailed|in detail|courte?s?|bref|breves?"
    r"|brievement|concis\w*|detaille\w*|en details?)"
)
_ENGLISH_OR_FRENCH = r"(?:english|french|anglais|francais)"
_ANSWERS = r"(?:answers|replies|responses|reponses|preferences?)"  # plural
_ANSWER_VERB = r"(?:answer|reply|respond|speak|talk|be|repond\w*|parle\w*|sois|soyez)"
_CHANGE_VERB = (
    r"(?:i (?:prefer|want|would like)|i'd like|give me|make|keep|go back|switch|set|change|reset"
    r"|clear|forget|je (?:prefere|veux|voudrais)|j'aimerais|donne\w*|fais|faites|garde\w*"
    r"|remet\w*|reviens|revenez|mets|mettez|change\w*|passe\w*|reinitialise\w*|oublie\w*"
    r"|efface\w*)"
)
_FEW_WORDS = r"(?:-moi)?(?: \S+){0,2}? "  # at most 2 words between the verb and the wish

# --- phrases, each at the start of a clause -------------------------------------------------

# "answer shorter", "reponds-moi plus en detail"
_ANSWER_COMPARED = re.compile(rf"^{_ANSWER_VERB}{_FEW_WORDS}{_COMPARED}\b")
# "answer normally", "reponds normalement": a reset
_ANSWER_NORMALLY = re.compile(rf"^{_ANSWER_VERB}{_FEW_WORDS}normal\w*$")
# "keep your answers short", "remets les reponses normales", "reset my preferences"
# At most 3 words in between: "give me the notes about normal sensor responses" is a question.
_CHANGE_ANSWERS = re.compile(rf"^{_CHANGE_VERB}(?:-moi)?(?: \S+){{0,3}}? {_ANSWERS}\b")
# "change the language to english"; not "give me the notes in french language"
_CHANGE_LANGUAGE = re.compile(
    r"^(?:switch|set|change\w*|reset|remet\w*|mets|mettez|passe\w*|reinitialise\w*)"
    r"(?: \S+){0,3}? (?:language|langue)\b"
)
# "switch to english", "passe en anglais"
_SWITCH_LANGUAGE = re.compile(
    rf"^(?:switch|change|go back|passe\w*|reviens|revenez) (?:to |en |a l'|au )"
    rf"{_ENGLISH_OR_FRENCH}\b"
)
# Only with "from now on": "answer in english", "sois bref"
_ANSWER_IN_STYLE = re.compile(rf"^{_ANSWER_VERB}{_FEW_WORDS}(?:{_LENGTH}|{_ENGLISH_OR_FRENCH})\b")
# Only with "from now on", and nothing else in the clause: "in english", "reponses courtes"
_ONLY_STYLE = re.compile(
    rf"^(?:(?:in|en|reponses) )?(?:{_LENGTH}|{_ENGLISH_OR_FRENCH})(?: please| stp| svp)?$"
)


def requested_preferences(message: str) -> frozenset[str]:
    """The preferences the message asks to change; empty for any other message."""
    text = normalize(message)
    lasting = _LASTING.search(text) is not None
    fields: set[str] = set()
    for raw_clause in CLAUSE_SPLIT.split(_LASTING.sub(" ", text)):
        clause = REQUEST_PREFIX.sub("", " ".join(raw_clause.split()))
        if _ANSWER_NORMALLY.search(clause):
            fields |= BOTH
        elif _ANSWER_COMPARED.search(clause):
            fields.add(ANSWER_LENGTH)
        elif (
            _CHANGE_ANSWERS.search(clause)
            or _CHANGE_LANGUAGE.search(clause)
            or _SWITCH_LANGUAGE.search(clause)
            or (lasting and (_ANSWER_IN_STYLE.search(clause) or _ONLY_STYLE.search(clause)))
        ):
            fields |= _fields_named(clause)
    return frozenset(fields)


def _fields_named(clause: str) -> frozenset[str]:
    """The preferences a clause names; "normal" and "preferences" mean both (a reset)."""
    says_length = re.search(r"\b(?:length|longueur)\b", clause) is not None
    if re.search(r"\b(?:normal\w*|preferences?)\b", clause) and not says_length:
        return BOTH
    named = set()
    if says_length or re.search(rf"\b{_LENGTH}\b", clause):
        named.add(ANSWER_LENGTH)
    if re.search(rf"\b(?:{_ENGLISH_OR_FRENCH}|language|langue)\b", clause):
        named.add(LANGUAGE)
    return frozenset(named)
