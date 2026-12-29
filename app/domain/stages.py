"""
app/domain/stages.py
────────────────────
Patient care stages and allowed stage transitions.

Patient journey:
    OPD -> PRE_OP -> POST_OP

Special case:
    PRE_OP -> OPD  (surgery cancelled)

Stage changes are performed only by clinic staff.
The voice agent must never change a patient's stage automatically.
"""

# -------------------------------------------------------------------
# Patient stages
# -------------------------------------------------------------------

OPD = "opd"
PRE_OP = "pre_op"
POST_OP = "post_op"

ALL_STAGES = (OPD, PRE_OP, POST_OP)

# OPD does not require a care episode.
EPISODE_STAGES = (PRE_OP, POST_OP)

# Stages that support outbound calls.
OUTBOUND_STAGES = (OPD, PRE_OP, POST_OP)


# -------------------------------------------------------------------
# Care episode statuses
# -------------------------------------------------------------------

EPISODE_ACTIVE = "active"
EPISODE_COMPLETED = "completed"
EPISODE_CANCELLED = "cancelled"

EPISODE_STATUSES = (
    EPISODE_ACTIVE,
    EPISODE_COMPLETED,
    EPISODE_CANCELLED,
)


# -------------------------------------------------------------------
# Surgery plan statuses
# -------------------------------------------------------------------

PLAN_PLANNED = "planned"
PLAN_POSTPONED = "postponed"
PLAN_COMPLETED = "completed"
PLAN_CANCELLED = "cancelled"

PLAN_STATUSES = (
    PLAN_PLANNED,
    PLAN_POSTPONED,
    PLAN_COMPLETED,
    PLAN_CANCELLED,
)


# -------------------------------------------------------------------
# Stage transition rules
# -------------------------------------------------------------------

ALLOWED_MOVES: dict[str, tuple[str, ...]] = {
    OPD: (PRE_OP,),
    PRE_OP: (POST_OP, OPD),
    POST_OP: (),
}


# -------------------------------------------------------------------
# Display labels
# -------------------------------------------------------------------

LABELS = {
    OPD: "OPD",
    PRE_OP: "PRE-OP",
    POST_OP: "POST-OP",
}


# -------------------------------------------------------------------
# Helper functions
# -------------------------------------------------------------------

def is_stage(value: str | None) -> bool:
    """Return True if the value is a valid patient stage."""
    return value in ALL_STAGES


def can_move(from_stage: str, to_stage: str) -> bool:
    """Check whether a patient can move to the requested stage."""
    return to_stage in ALLOWED_MOVES.get(from_stage, ())
