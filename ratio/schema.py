"""Pydantic v2 models for the case brief and its quote-checked fields."""

from typing import Literal

from pydantic import BaseModel, Field as PydField


class Field(BaseModel):
    """One brief field: a claim plus the paragraph number and quote that back it."""

    value: str
    para_no: int | None = None
    quote: str | None = None


class Brief(BaseModel):
    case_name: Field
    citation: Field
    court: Field
    decision_date: Field
    judges: Field
    facts: Field
    issues: list[Field] = PydField(default_factory=list)
    holding: Field
    ratio: Field
    obiter: list[Field] = PydField(default_factory=list)
    decision_type: Literal["unanimous", "majority", "unclear"] = "unclear"
    dissent_present: bool = False


class VerifyResult(BaseModel):
    """Outcome of the quote check for one field.

    status is one of:
      "verified" | "verified (fuzzy)" |
      "unverified: quote not in paragraph" | "unverified: paragraph not found" |
      "unverified_front_matter" |
      "null" (model returned no quote/para for this field)
    """

    field_name: str
    para_no: int | None
    status: str
    fuzzy_score: int | None = None


class DocumentReport(BaseModel):
    file: str
    case_name: str
    numbering: str  # "judgment" | "app"
    paragraph_count: int
    field_results: list[VerifyResult]
    verified: int
    verified_fuzzy: int
    unverified: int
    null: int
    total: int
    pass_rate: float  # 0..1; null counts as a failure

    llm: dict = PydField(default_factory=dict)  # tokens_in/out, latency_ms, cached, coercions
    warnings: list[str] = PydField(default_factory=list)  # parse + coercion warnings
    paragraph_stats: dict = PydField(default_factory=dict)  # median_words, max_words
    issue_count: int = 0
    obiter_count: int = 0

    @property
    def passed_gate(self) -> bool:
        return self.pass_rate >= 0.5
