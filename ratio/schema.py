"""Pydantic v2 models for the case brief and its quote-checked fields."""

from typing import Literal

from pydantic import BaseModel, Field as PydField


class Field(BaseModel):
    """One brief field: a claim plus the paragraph number and quote that back it."""

    value: str
    para_no: int
    quote: str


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
    """Outcome of the quote check for one field."""

    field_name: str
    para_no: int
    status: str  # "verified" | "verified (fuzzy)" | "unverified: ..."
    fuzzy_score: int | None = None


class DocumentReport(BaseModel):
    file: str
    case_name: str
    numbering: str  # "judgment" | "app"
    paragraph_count: int
    field_results: list[VerifyResult]
    verified: int
    total: int
    pass_rate: float  # 0..1

    @property
    def passed_gate(self) -> bool:
        return self.pass_rate >= 0.5
