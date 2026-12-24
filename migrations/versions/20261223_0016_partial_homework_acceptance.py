"""Allow a final partial acceptance for homework and its review history."""

from alembic import op

revision = "20261223_0016"
down_revision = "20261223_0015"
branch_labels = None
depends_on = None

CHECKS = (
    (
        "homework",
        "ck_homework_homework_status",
        "status IN ('assigned', 'submitted', 'revision', 'checked', 'cancelled'",
    ),
    (
        "homework_submissions",
        "ck_homework_submissions_submission_status",
        "status IN ('pending', 'accepted', 'revision'",
    ),
    (
        "homework_reviews",
        "ck_homework_reviews_review_decision",
        "decision IN ('accepted', 'revision', 'reopened', 'cancelled', 'graded'",
    ),
)


def upgrade() -> None:
    for table, name, condition in CHECKS:
        op.drop_constraint(op.f(name), table, type_="check")
        op.create_check_constraint(op.f(name), table, condition + ", 'partial')")


def downgrade() -> None:
    for table, name, condition in reversed(CHECKS):
        op.drop_constraint(op.f(name), table, type_="check")
        op.create_check_constraint(op.f(name), table, condition + ")")
