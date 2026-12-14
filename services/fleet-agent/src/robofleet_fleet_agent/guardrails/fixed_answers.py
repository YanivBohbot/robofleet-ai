"""Fixed answers in the user's language: the refusal and the "could not finish" answer.

Role in the architecture: used when the answer must NOT come from the model, so it is always
the same, safe text: the pre-check refusal (`guardrails/refusal.py`) and the answer given when a
per-request limit stopped the agent (`resilience/limits.py`). Ported from the old service.
"""

import re

from .refusal import normalize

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
