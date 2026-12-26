"""Allow lesson materials to become visible at their scheduled lesson start."""

from alembic import op

revision = "20261226_0017"
down_revision = "20261223_0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    name = op.f("ck_subject_materials_material_visibility")
    op.drop_constraint(name, "subject_materials", type_="check")
    op.create_check_constraint(
        name, "subject_materials", "visibility IN ('family', 'teacher', 'lesson_start')"
    )


def downgrade() -> None:
    name = op.f("ck_subject_materials_material_visibility")
    op.drop_constraint(name, "subject_materials", type_="check")
    op.create_check_constraint(name, "subject_materials", "visibility IN ('family', 'teacher')")
