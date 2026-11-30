"""Reusable subject resources, with attachments stored by Telegram file ID."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261113_0011"
down_revision: str | None = "20261111_0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "subject_materials",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "subject_id",
            sa.Integer(),
            sa.ForeignKey("student_subjects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("course_id", sa.Integer(), sa.ForeignKey("courses.id", ondelete="SET NULL")),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_subject_materials_subject_id", "subject_materials", ["subject_id"])
    op.create_index("ix_subject_materials_course_id", "subject_materials", ["course_id"])
    op.create_table(
        "material_attachments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "material_id",
            sa.Integer(),
            sa.ForeignKey("subject_materials.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("file_id", sa.String(512), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("filename", sa.String(256), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('photo','document')",
            name=op.f("ck_material_attachments_material_attachment_kind"),
        ),
    )
    op.create_index("ix_material_attachments_material_id", "material_attachments", ["material_id"])


def downgrade() -> None:
    op.drop_table("material_attachments")
    op.drop_table("subject_materials")
