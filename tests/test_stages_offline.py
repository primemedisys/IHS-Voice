"""
Stage rules. Offline: no database, no network.
Run: python tests/test_stages_offline.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.domain import stages as S  # noqa: E402


def test_there_are_exactly_three_stages_and_opd_has_no_episode():
    assert S.ALL_STAGES == ("opd", "pre_op", "post_op")
    assert S.EPISODE_STAGES == ("pre_op", "post_op")
    assert S.OPD not in S.EPISODE_STAGES


def test_allowed_moves_table():
    assert S.can_move(S.OPD, S.PRE_OP)
    assert S.can_move(S.PRE_OP, S.POST_OP)
    assert S.can_move(S.PRE_OP, S.OPD)                # surgery cancelled


def test_forbidden_moves():
    assert not S.can_move(S.OPD, S.POST_OP)           # cannot skip pre-op
    assert not S.can_move(S.POST_OP, S.PRE_OP)
    assert not S.can_move(S.POST_OP, S.OPD)
    assert not S.can_move(S.OPD, S.OPD)
    assert not S.can_move("nonsense", S.PRE_OP)
    assert not S.can_move(S.OPD, "nonsense")


def test_post_op_is_the_end_of_the_journey():
    assert S.ALLOWED_MOVES[S.POST_OP] == ()


def test_every_stage_has_a_label_and_a_move_entry():
    for stage in S.ALL_STAGES:
        assert stage in S.LABELS and stage in S.ALLOWED_MOVES
    assert S.LABELS[S.PRE_OP] == "PRE-OP"


def test_outbound_calling_is_enabled_for_all_three_stages():
    assert S.OUTBOUND_STAGES == ("opd", "pre_op", "post_op")
    assert S.POST_OP in S.OUTBOUND_STAGES            # post-op calling is Stage 3


def test_is_stage():
    assert S.is_stage("opd") and S.is_stage("pre_op") and S.is_stage("post_op")
    assert not S.is_stage(None) and not S.is_stage("") and not S.is_stage("OPD")


def test_status_lists():
    assert S.EPISODE_STATUSES == ("active", "completed", "cancelled")
    assert "planned" in S.PLAN_STATUSES and "completed" in S.PLAN_STATUSES


def test_the_models_and_the_migration_agree_on_the_new_columns():
    from app.models.appointment import Appointment
    from app.models.care_episode import CareEpisode
    from app.models.instruction_question import InstructionQuestion
    from app.models.surgery_plan import SurgeryPlan

    assert {"stage", "care_episode_id", "surgery_plan_id"} <= set(Appointment.__table__.columns.keys())
    assert "stage" in InstructionQuestion.__table__.columns
    assert "uq_care_episode_one_active_per_patient" in {i.name for i in CareEpisode.__table__.indexes}
    assert SurgeryPlan.__table__.columns["care_episode_id"].unique            # one plan per episode
    assert str(Appointment.__table__.columns["stage"].server_default.arg) == "opd"
    migration = (Path(__file__).resolve().parents[1] / "migrations" / "versions"
                 / "f2b8c4d6e1a7_add_stage2_care_episodes.py").read_text(encoding="utf-8")
    assert 'down_revision: Union[str, Sequence[str], None] = "e1a4b7c92d35"' in migration


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
