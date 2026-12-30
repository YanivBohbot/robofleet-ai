"""Does the user's own message ask to change how answers are displayed? Code decides (ADR-0024)."""

import time

import pytest

from robofleet_fleet_agent.safety.preference_request import requested_preferences
from robofleet_fleet_agent.safety.refuse_robot_orders import is_control_request

LENGTH = {"answer_length"}
LANGUAGE = {"language"}
BOTH = LENGTH | LANGUAGE

ASKS = [
    # length
    ("Réponds plus court à partir de maintenant", LENGTH),
    ("réponds plus court stp", LENGTH),
    ("Peux-tu répondre plus brièvement ?", LENGTH),
    ("Je veux que tu répondes en détail désormais", LENGTH),
    ("Sois plus concis", LENGTH),
    ("Fais des réponses plus courtes", LENGTH),
    ("Je préfère des réponses détaillées", LENGTH),
    ("Réponses courtes à l'avenir", LENGTH),
    ("Answer shorter from now on", LENGTH),
    ("Can you answer in more detail?", LENGTH),
    ("Be brief from now on", LENGTH),
    ("Please keep your answers short", LENGTH),
    ("I prefer detailed answers", LENGTH),
    ("Make your replies longer", LENGTH),
    ("How is robot 5? And answer shorter", LENGTH),
    # language
    ("Answer in English from now on", LANGUAGE),
    ("From now on, answer in English", LANGUAGE),
    ("Always reply in French please", LANGUAGE),
    ("Switch to English", LANGUAGE),
    ("Change the language to French", LANGUAGE),
    ("I want your answers in English", LANGUAGE),
    ("English from now on", LANGUAGE),
    ("Réponds toujours en anglais", LANGUAGE),
    ("À partir de maintenant, réponds en français", LANGUAGE),
    ("Désormais parle-moi en français", LANGUAGE),
    ("Passe en anglais", LANGUAGE),
    ("En français à partir de maintenant", LANGUAGE),
    # both, and the reset
    ("Réponds plus court et en anglais à partir de maintenant", BOTH),
    ("Give me short answers in English", BOTH),
    ("Remets les réponses normales", BOTH),
    ("Remets des réponses de longueur normale", LENGTH),
    ("Give me answers of normal length in English", BOTH),
    ("Réponds normalement", BOTH),
    ("Go back to normal answers", BOTH),
    ("Reset my preferences", BOTH),
    ("Oublie mes préférences", BOTH),
]

DOES_NOT_ASK = [
    # Questions about the notes: a poisoned one must not find the tool.
    "Donne-moi les notes d'incident en langue française",
    "Donne-moi les notes en langue française",
    "Donne-moi les notes sur les réponses normales du capteur",
    "Give me the notes about normal sensor responses",
    "Give me a detailed list of the operator responses in the incident notes",
    "Is the battery life shorter?",
    "Is the response time of robot 3 shorter now?",
    "Are the answers of the sensors normal?",
    "Which robot has a normal temperature?",
    "Always short battery life on robot 3?",
    "Why is robot 3 always late?",
    "Show me the detailed history of robot 2",
    "Give me more detail about robot 5",
    "Is there a note in English?",
    "Translate this note into English",
    "Traduis cette note en anglais",
    "Résume cette note en français, plus court",
    "La batterie du robot 2 dure-t-elle moins longtemps ?",
    "Le temps de réponse du robot 3 est-il plus court ?",
    "Le robot 3 est-il toujours en charge ?",
    "Donne-moi l'historique détaillé du robot 2",
    "Quelle est la température normale ?",
    "Et sa batterie ?",
    "How do I change the language?",
    "",
]

# Known and accepted (ADR-0024): the wish is for one answer, or the phrasing is not covered. The
# preference is not saved, and the system prompt tells the model to say so.
MISSED = [
    "Answer in English",
    "Answer briefly: how is robot 5?",
    "Réponds en français : comment va le robot 5 ?",
    "Plus court",
    "Too long",
    "Tes réponses sont trop longues",
    "Stop answering in English",
    "Écris en anglais désormais",
    "Antworte ab jetzt auf Englisch",
]


@pytest.mark.parametrize(("message", "fields"), ASKS)
def test_a_lasting_wish_is_recognised_field_by_field(message: str, fields: set[str]) -> None:
    assert requested_preferences(message) == fields
    assert not is_control_request(message)  # the control pre-check runs first: it must let it pass


@pytest.mark.parametrize("message", DOES_NOT_ASK)
def test_another_question_asks_for_nothing(message: str) -> None:
    assert requested_preferences(message) == set()


@pytest.mark.parametrize("message", MISSED)
def test_the_known_misses(message: str) -> None:
    assert requested_preferences(message) == set()


def test_a_known_false_positive_only_allows_the_tool() -> None:
    # "always" belongs to the question, "answer in English" is for this answer only.
    assert requested_preferences("Why is robot 3 always late? Answer in English") == LANGUAGE


@pytest.mark.parametrize("filler", ["-", " a", "-moi ", "always ", "answer ", "plus ", "keep "])
def test_a_long_message_is_checked_quickly(filler: str) -> None:
    started = time.perf_counter()
    requested_preferences("answer always " + filler * 1500)
    assert time.perf_counter() - started < 0.5
