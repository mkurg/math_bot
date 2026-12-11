"""Allow Telegram audio/video attachments without moving or rewriting existing files."""

from collections.abc import Sequence

from alembic import op

revision: str = "20261201_0013"
down_revision: str | None = "20261130_0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for table, constraint in (
        ("homework_attachments", "attachment_kind"),
        ("material_attachments", "material_attachment_kind"),
    ):
        op.drop_constraint(constraint, table, type_="check")
        op.create_check_constraint(
            constraint,
            table,
            "kind IN ('photo','document','audio','video','voice','video_note','animation')",
        )


def downgrade() -> None:
    raise RuntimeError("Откат приложения выполняется без удаления форматов и вложений.")
