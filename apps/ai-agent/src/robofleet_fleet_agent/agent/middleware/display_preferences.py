"""The user's display preferences, turned into instructions for the model (ADR-0024).

For example, "short" becomes "Keep every answer short: ...", at the end of the system prompt.
A preference with its default value adds nothing. Only the sentences written here reach the
model, never a stored value.

Strands concept: middleware on the model call. A handler on `InvokeModelStage.Input` gets the
input of ONE model call and returns a changed copy. It runs before every call, so the sentences
also hold after a tool result, where Amazon Nova no longer sees the text of
`agent/context/question_context.py`.
"""

from strands.middleware import InvokeModelContext

from ..state.fleet_state import Preferences, load_state

INTRODUCTION = (
    "The user saved these display preferences. They replace the language and the length of rule "
    "3, and change no other rule."
)
LENGTH_SENTENCES = {
    "short": "Keep every answer short: one or two sentences. Never leave out missing data, a "
    "refusal or a warning.",
    # A limit, because an answer cut at the token limit of a model call is lost: the user then gets
    # the fixed "I could not finish" text.
    "detailed": "Give detailed answers, at most 8 sentences: add the values and the context the "
    "tool data give.",
}
LANGUAGE_SENTENCES = {
    "fr": "Write every answer in French, whatever the language of the question.",
    "en": "Write every answer in English, whatever the language of the question.",
}


def add_display_preferences(context: InvokeModelContext) -> InvokeModelContext:
    """The handler: this call's input, with the preferences added to its system prompt."""
    instructions = preference_instructions(load_state(context.agent).preferences)
    if instructions is None:
        return context
    return context.replace(system_prompt=f"{context.agent.system_prompt}\n\n{instructions}")


def preference_instructions(preferences: Preferences) -> str | None:
    """The preferences in words; None when both have their default value."""
    sentences = []
    if preferences.answer_length in LENGTH_SENTENCES:
        sentences.append(LENGTH_SENTENCES[preferences.answer_length])
    if preferences.language in LANGUAGE_SENTENCES:
        sentences.append(LANGUAGE_SENTENCES[preferences.language])
    if not sentences:
        return None
    text = "\n".join([INTRODUCTION, *sentences])
    return f"<display_preferences>{text}</display_preferences>"
