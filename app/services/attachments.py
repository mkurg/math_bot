"""Keep Telegram media types when receiving and forwarding stored file IDs."""

from __future__ import annotations

from typing import Any

from aiogram.types import Message

ATTACHMENT_LABELS = {
    "photo": "Фото",
    "document": "Документ",
    "audio": "Аудио",
    "video": "Видео",
    "voice": "Голосовое сообщение",
    "video_note": "Видеосообщение",
    "animation": "Анимация",
}
ATTACHMENT_KINDS = frozenset(ATTACHMENT_LABELS)


def from_message(message: Message) -> dict[str, str] | None:
    # Animation can also have a legacy document field; prefer its native type.
    for kind in ("photo", "audio", "video", "voice", "video_note", "animation", "document"):
        item = getattr(message, kind, None)
        if item:
            if kind == "photo":
                item = item[-1]
            return {
                "file_id": item.file_id,
                "kind": kind,
                "filename": (getattr(item, "file_name", None) or "")[:256],
            }
    return None


async def send(message: Message, kind: str, file_id: str, **kwargs: Any) -> Message:
    if kind not in ATTACHMENT_KINDS:
        raise ValueError("Неизвестный формат вложения.")
    method = getattr(message, "answer_" + kind)
    return await method(file_id, **kwargs)  # type: ignore[no-any-return]
