"""Shared scope-driven guidance and defensive child-item bounds for AI reviews."""

MAX_REVIEW_CHILD_ITEMS = 20

DECOMPOSITION_GUIDANCE = (
    "Choose child-item counts from actual ticket complexity, not a template or quota. "
    "A trivial single-action ticket may need zero subtasks. Complex work may require more than five. "
    "Implementation-oriented tickets need independently verifiable acceptance criteria. "
    "Subtasks are distinct actionable implementation steps with concise titles and useful descriptions "
    "when the work needs context. Do not repeat acceptance criteria as subtasks, fragment work unnecessarily, "
    "or duplicate equivalent existing work, including paraphrases. "
    "Return at most 20 items per child-item category; this is a defensive ceiling, not a target. "
    "If the scope exceeds that ceiling, propose a coherent bounded deliverable and explain the remaining scope. "
)


def normalized_child_text(value: str) -> str:
    """Compare whitespace- and case-equivalent child labels."""
    return " ".join(value.split()).casefold()
