"""Load a system prompt from a Markdown file in this folder, without its header comment.

Role in the architecture: keeps prompts as plain files a reviewer can read and diff, apart from
the code. Each prompt file starts with an HTML comment (`<!-- ... -->`) that documents it for
humans; that comment is removed here, so it is never sent to the model.
"""

import re
from functools import cache
from importlib import resources

_HEADER_COMMENT = re.compile(r"\A\s*<!--.*?-->\s*", re.DOTALL)


@cache
def load_prompt(name: str) -> str:
    """The prompt text of `prompts/<name>.md`, header comment stripped."""
    text = (
        resources.files("robofleet_fleet_agent.prompts")
        .joinpath(f"{name}.md")
        .read_text(encoding="utf-8")
    )
    return _HEADER_COMMENT.sub("", text, count=1).strip()
