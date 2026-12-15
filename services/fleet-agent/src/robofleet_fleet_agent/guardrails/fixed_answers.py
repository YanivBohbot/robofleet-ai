"""Fixed answers in the user's language: the refusal and the "could not finish" answer.

Role in the architecture: used when the answer must NOT come from the model, so it is always
the same, safe text: the pre-check refusal (`guardrails/refusal.py`) and the answer given when a
per-request limit stopped the agent (`resilience/limits.py`), and the answer given with a
maintenance proposal that waits for a human (ADR-0020). Ported from the old service.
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


APPROVAL_NEEDED_ANSWERS = {
    "en": (
        "I propose a maintenance work order (below). Nothing is created yet: a maintenance "
        "engineer or an administrator must approve it."
    ),
    "fr": (
        "Je propose un ordre de maintenance (ci-dessous). Rien n'est encore créé : un ingénieur "
        "de maintenance ou un administrateur doit l'approuver."
    ),
}


def approval_needed_answer(message: str) -> str:
    return APPROVAL_NEEDED_ANSWERS[detect_language(message)]


# Used when the run failed AFTER the decision was applied (ADR-0020): the decision stands, so the
# approve route still answers 200 with `decision_outcome`, and this text instead of the model's.
DECISION_ANSWERS = {
    ("en", True): "The maintenance work order is approved and recorded.",
    ("en", False): "Decision recorded: no maintenance work order was created.",
    ("fr", True): "L'ordre de maintenance est approuvé et enregistré.",
    ("fr", False): "Décision enregistrée : aucun ordre de maintenance n'a été créé.",
}


def decision_answer(summary: str, work_order_created: bool) -> str:
    return DECISION_ANSWERS[(detect_language(summary), work_order_created)]
