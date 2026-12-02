"""The work-board schema — ONE source for what a work item IS, for humans and tools alike.

WHY IT EXISTS. On an agent team an item's state is spread over six surfaces (TASKS · the lane's
board.md · the reports/team index · spec · solution note · status file); they lag each other and a
closed item vanishes from TASKS. A human could not answer "which version/phase are we in, who did
which part, who ASSIGNED it, what is unplanned" without reading all six. The importer folds them
into ONE `Board` of these models; the viewer renders it; `board.schema.json` (generated from here,
kept in sync by a test) lets any other tool validate the JSON.

Provenance is a first-class field: every derived value says whether it was RECORDED in a file,
INFERRED from a pattern, or is UNKNOWN — the field data had an explicit assigner on 11-42% of
specs, so a board that printed a guess as a fact would be worse than none (rules §10.37).

Python 3.8-compatible typing on purpose (`typing.List`/`Optional`): pydantic evaluates annotations
at runtime, so PEP 585/604 spellings would break older interpreters projects still run.
"""

from typing import Dict, List, Literal, Optional  # noqa: UP035 — runtime-evaluated, 3.8-safe

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1

Status = Literal[
    "proposed",   # an agent's request / a discovered line — nobody has accepted it yet
    "planned",    # on the backlog (TASKS ## Next), not assigned to anyone working on it
    "assigned",   # in ## Now with an owner, not started (or no "working" signal)
    "working",    # in progress
    "blocked",    # waiting on something (owner, another item)
    "parked",     # deliberately on hold
    "delivered",  # solution note written, waiting for review
    "verified",   # mechanical review done — only the owner's part remains
    "closed",     # accepted
    "rejected",
    "refuted",    # the premise did not hold — a RESULT, not a failure (rules §10.41)
    "unknown",
]
Origin = Literal["owner", "orchestrator", "self", "review_finding", "discovered", "unknown"]
Confidence = Literal["recorded", "inferred", "unknown"]
PersonKind = Literal["owner", "human", "orchestrator", "worker"]
ContributionRole = Literal["spec", "implement", "review", "verify", "owner_test",
                           "comprehension", "report"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Provenance(_Model):
    """A value plus HOW we know it — the UI badges anything not `recorded`."""

    value: Optional[str] = None
    confidence: Confidence = "unknown"
    source: Optional[str] = Field(None, description="file path (+ item id); never a line number")
    note: Optional[str] = Field(None, description="the raw text the value was read or guessed from")


class Person(_Model):
    id: str = Field(..., description="the @tag / agent name, without '@'")
    kind: PersonKind
    display_name: str
    role: Optional[str] = Field(None, description="the charter's Role: line, verbatim")
    now_item: Optional[str] = Field(None, description="from the lane's own status file")
    now_state: Optional[str] = None
    now_at: Optional[str] = None
    now_text: Optional[str] = None


class Artifact(_Model):
    path: str
    kind: Literal["spec", "fix", "review", "report", "evidence"]
    author: Optional[str] = None
    status_raw: Optional[str] = None
    date: Optional[str] = None
    exists: bool = True


class Contribution(_Model):
    """Who did which PART of an item — the answer the git log cannot give (one committer)."""

    who: str
    role: ContributionRole
    artifact: Optional[str] = None
    at: Optional[str] = None
    confidence: Confidence = "recorded"


class Event(_Model):
    at: Optional[str] = None
    by: Optional[str] = None
    kind: str
    text: str
    source: Optional[str] = None


class WorkItem(_Model):
    id: str = Field(..., description="canonical id: rework rounds stripped (me137r2 → me137)")
    title: str
    summary: Optional[str] = Field(None, description="what + why, from the spec's opening section")
    parent: Optional[str] = Field(None, description="ka4/1 → ka4; E-x/3 → E-x")
    epic: Optional[str] = None
    phase: Optional[str] = None
    tier: Optional[str] = None
    rounds: List[str] = Field(default_factory=list, description="rework rounds seen: r2, r9b …")
    status: Status = "unknown"
    status_raw: Optional[str] = None
    status_source: Optional[str] = None
    lane: Optional[str] = None
    assignee: Optional[str] = None
    assigned_by: Provenance = Field(default_factory=Provenance)
    origin: Origin = "unknown"
    requested_by: Optional[str] = None
    done_when: Optional[str] = None
    owner_part: Optional[str] = None
    due: Optional[str] = None
    created_at: Optional[str] = None
    closed_at: Optional[str] = None
    on_board: bool = Field(False, description="present on TASKS.md right now")
    artifacts: List[Artifact] = Field(default_factory=list)
    contributions: List[Contribution] = Field(default_factory=list)
    events: List[Event] = Field(default_factory=list)


class Phase(_Model):
    id: str
    title: str
    status: str
    owners: List[str] = Field(default_factory=list)
    after: List[str] = Field(default_factory=list)
    gate: Optional[str] = None
    since: Optional[str] = None
    version: Optional[str] = Field(None, description="product version the phase belongs to "
                                                     "(v4_1 → v4) — NOT the kit's VERSION file")
    parent: Optional[str] = None


class Release(_Model):
    tag: str
    date: Optional[str] = None


class FixLogEntry(_Model):
    date: Optional[str] = None
    fix: str
    phase: Optional[str] = None


class Warning_(_Model):
    source: str
    message: str


class Stats(_Model):
    items: int = 0
    by_status: Dict[str, int] = Field(default_factory=dict)
    assigner_confidence: Dict[str, int] = Field(default_factory=dict)
    index_lines: int = 0
    index_lines_unparsed: int = 0
    build_seconds: float = 0.0


class Board(_Model):
    schema_version: int = SCHEMA_VERSION
    project: str
    generated_at: str
    kit_version: Optional[str] = Field(None, description="the VERSION file — the KIT's version")
    current_focus: Optional[str] = None
    current_versions: List[str] = Field(default_factory=list,
                                        description="product versions with a wip phase")
    releases: List[Release] = Field(default_factory=list)
    phases: List[Phase] = Field(default_factory=list)
    fix_log: List[FixLogEntry] = Field(default_factory=list)
    people: List[Person] = Field(default_factory=list)
    items: List[WorkItem] = Field(default_factory=list)
    warnings: List[Warning_] = Field(default_factory=list)
    stats: Stats = Field(default_factory=Stats)
