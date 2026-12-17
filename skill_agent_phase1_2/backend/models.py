"""Validated request types for the standalone research workspace."""
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ResearchCreate(StrictModel):
    study_purpose: Literal["RESEARCH", "QA_DEMO"] = "RESEARCH"
    name: str = Field(min_length=1, max_length=160)
    target_accession: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    display_name: str | None = Field(default=None, min_length=1, max_length=160)
    species: str = Field(default="", max_length=160)
    target_name: str = Field(default="", max_length=160)
    objective: str = Field(default="", max_length=2000)
    description: str = Field(default="", max_length=4000)
    duplicate_action: Literal["continue", "create_separate"] | None = None
    existing_research_id: UUID | None = None
