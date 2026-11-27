"""Content expectations for a probe.

A monitor may require the response body to contain (or not contain) a piece of
text. The rule is deliberately tiny — one substring, two modes — because the
body is only ever read as a bounded prefix and never stored: anything richer
(Regex, JSONPath) would invite rules that cannot be decided within that cap.

Keeping the rule shape and its validator here lets the API schema, the engine
and the tests speak the same vocabulary.
"""

from __future__ import annotations

from typing import Literal, TypedDict

from pydantic import BaseModel, Field

# A match string longer than the read cap could never succeed, so reject it up
# front instead of failing every check with a confusing "unverified".
MAX_MATCH_TEXT = 2_048

ContentMatch = Literal["contains", "absent"]


class ContentConditionModel(BaseModel):
    """Validated form of the monitor's ``content_condition`` JSON column."""

    model_config = {"extra": "forbid"}

    match: ContentMatch
    text: str = Field(min_length=1, max_length=MAX_MATCH_TEXT)

    def as_condition(self) -> "ContentCondition":
        return ContentCondition(match=self.match, text=self.text)


class ContentCondition(TypedDict):
    match: ContentMatch
    text: str


def validate_content_condition(value: dict | None) -> ContentCondition | None:
    """Return a normalized rule, or None when content checking is disabled.

    None and an empty dict both mean "no rule": existing monitors keep the
    status-only behavior without any data migration.
    """
    if value is None or value == {}:
        return None
    return ContentConditionModel.model_validate(value).as_condition()


class ContentVerdict:
    """Outcome of evaluating a rule against the bytes that were read."""

    __slots__ = ("matched", "decided", "truncated")

    def __init__(self, *, matched: bool, decided: bool, truncated: bool) -> None:
        self.matched = matched        # the text was found in the read prefix
        self.decided = decided        # True when the rule can be answered
        self.truncated = truncated    # the read cap was hit before the body ended


def evaluate_content(body: bytes, condition: ContentCondition, *, truncated: bool) -> ContentVerdict:
    """Apply the rule to a bounded body prefix.

    ``truncated`` says whether more bytes remained after the cap. That matters:
    "contains" cannot be refuted from a prefix that ended early (the text might
    be further down), and "absent" cannot be confirmed in the same situation.
    In either undecidable case the caller reports *unverified*, never a guess.
    """
    needle = condition["text"].encode("utf-8", errors="ignore")
    matched = needle in body

    if condition["match"] == "contains":
        # A hit is conclusive wherever it occurs; a miss is only conclusive
        # once the whole body has been read.
        decided = matched or not truncated
        return ContentVerdict(matched=matched, decided=decided, truncated=truncated)

    # "absent": a hit violates the rule immediately. With no hit, the whole
    # body must have been read before the absence can be trusted.
    decided = not matched and not truncated
    return ContentVerdict(matched=matched, decided=decided, truncated=truncated)
