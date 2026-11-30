"""Compact native Telegram tables, with a readable regular-message fallback."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from html import escape

from aiogram.exceptions import TelegramBadRequest, TelegramNotFound
from aiogram.types import InlineKeyboardMarkup, InputRichMessage, Message

logger = logging.getLogger(__name__)
LIMIT = 3500


@dataclass
class BoldRow:
    cells: tuple[str, ...]


@dataclass
class Table:
    headers: tuple[str, ...]
    rows: Sequence[tuple[str, ...] | BoldRow]
    caption: str = ""
    collapsed: bool = False
    cell_limit: int | None = 120


def short(value: str, limit: int = 80) -> str:
    value = " ".join(value.split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def table_blocks(table: Table, *, limit: int = LIMIT) -> list[tuple[str, str]]:
    """Split only between rows; repeat the header in each complete table."""
    caption = f"<caption>{escape(table.caption)}</caption>" if table.caption else ""
    head = (
        "<table bordered striped compact>"
        + caption
        + "<tr>"
        + "".join(f"<th>{escape(h)}</th>" for h in table.headers)
        + "</tr>"
    )
    blocks: list[tuple[str, str]] = []
    current = head
    plain: list[str] = []
    for row in table.rows:
        values = row.cells if isinstance(row, BoldRow) else row
        if len(values) != len(table.headers):
            raise ValueError("Table column count does not match its header")
        cells = [
            short(value, table.cell_limit)
            if table.cell_limit is not None
            else " ".join(value.split())
            for value in values
        ]
        content = [escape(cell) for cell in cells]
        if isinstance(row, BoldRow):
            content = [f"<b>{cell}</b>" for cell in content]
        html = "<tr>" + "".join(f"<td>{cell}</td>" for cell in content) + "</tr>"
        if len(current) + len(html) + 8 > limit and plain:
            blocks.append((current + "</table>", "\n".join(plain)))
            current, plain = head, []
        current += html
        plain.append(" · ".join(f"{h}: {v}" for h, v in zip(table.headers, cells, strict=True)))
    if plain:
        blocks.append((current + "</table>", "\n".join(plain)))
    return blocks


def render_tables(
    title: str,
    tables: list[Table],
    *,
    summary: str = "",
    details: list[tuple[str, str]] | None = None,
    limit: int = LIMIT,
) -> list[tuple[str, str]]:
    blocks = [(f"<p><b>{escape(title)}</b></p>", title)]
    if summary:
        blocks.append((f"<p>{escape(summary)}</p>", summary))
    for table in tables:
        if table.caption and not table.collapsed:
            # Also retain captions when the API needs regular messages.
            blocks.append((f"<p><b>{escape(table.caption)}</b></p>", table.caption))
        rendered = table_blocks(
            Table(table.headers, table.rows, cell_limit=table.cell_limit), limit=limit - 200
        )
        if table.collapsed:
            for html, plain in rendered:
                blocks.append(
                    (
                        f"<details><summary>{escape(table.caption)}</summary>{html}</details>",
                        f"{table.caption}\n{plain}",
                    )
                )
        else:
            blocks.extend(rendered)
    for label, value in details or []:
        if not value:
            continue
        # Each disclosure is independently well formed, including for long notes.
        for index in range(0, len(value), 450):
            part = value[index : index + 450]
            blocks.append(
                (
                    f"<details><summary>{escape(label)}</summary><p>{escape(part)}</p></details>",
                    f"{label}\n{part}",
                )
            )
    packets: list[tuple[str, str]] = []
    html, plain = "", ""
    for rich_block, text_block in blocks:
        if html and len(html) + len(rich_block) > limit:
            packets.append((html, plain))
            html, plain = "", ""
        html += rich_block
        plain += ("\n\n" if plain else "") + text_block
    if html:
        packets.append((html, plain))
    return packets


async def send_panel(
    message: Message,
    title: str,
    tables: list[Table],
    markup: InlineKeyboardMarkup,
    *,
    summary: str = "",
    replace: bool = False,
) -> None:
    """Keep bounded navigation panels in one message, including the text fallback."""
    packets = render_tables(title, tables, summary=summary, limit=7000)
    if len(packets) != 1:
        raise ValueError("Слишком много записей. Выберите одного ученика.")
    html, plain = packets[0]
    assert message.bot is not None
    try:
        if replace:
            await message.bot.edit_message_text(
                chat_id=message.chat.id,
                message_id=message.message_id,
                rich_message=InputRichMessage(html=html),
                parse_mode=None,
                reply_markup=markup,
            )
        else:
            await message.bot.send_rich_message(
                chat_id=message.chat.id,
                rich_message=InputRichMessage(html=html),
                reply_markup=markup,
            )
        return
    except (TelegramBadRequest, TelegramNotFound) as exc:
        reason = exc.message.lower()
        if "message is not modified" in reason:
            return
        unavailable = any(
            s in reason
            for s in (
                "message to edit not found",
                "message can't be edited",
                "message_id_invalid",
            )
        )
        if replace and unavailable:
            await send_panel(message, title, tables, markup, summary=summary)
            return
        if not any(s in reason for s in ("rich", "parse", "unsupported", "method")):
            raise
    text = escape(plain)
    if len(text) > 4096:
        raise ValueError("Слишком много записей. Выберите одного ученика.")
    if replace:
        try:
            await message.bot.edit_message_text(
                chat_id=message.chat.id,
                message_id=message.message_id,
                text=text,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except TelegramBadRequest as exc:
            if "message is not modified" in exc.message.lower():
                return
            if not any(
                s in exc.message.lower()
                for s in (
                    "message to edit not found",
                    "message can't be edited",
                    "message_id_invalid",
                )
            ):
                raise
            await message.answer(text, parse_mode="HTML", reply_markup=markup)
    else:
        await message.answer(text, parse_mode="HTML", reply_markup=markup)


async def send_tables(
    message: Message,
    title: str,
    tables: list[Table],
    markup: InlineKeyboardMarkup,
    *,
    summary: str = "",
    details: list[tuple[str, str]] | None = None,
    limit: int = LIMIT,
) -> None:
    packets = render_tables(title, tables, summary=summary, details=details, limit=limit)
    for index, (html, plain) in enumerate(packets):
        reply_markup = markup if index == len(packets) - 1 else None
        try:
            assert message.bot is not None
            await message.bot.send_rich_message(
                chat_id=message.chat.id,
                message_thread_id=getattr(message, "message_thread_id", None),
                rich_message=InputRichMessage(html=html),
                reply_markup=reply_markup,
            )
        except (TelegramBadRequest, TelegramNotFound) as exc:
            reason = exc.message.lower()
            if not any(word in reason for word in ("rich", "parse", "unsupported", "method")):
                raise
            logger.warning("Rich-message formatting unavailable; using regular text")
            # Pack ordinary replies as well; short tables need only one message.
            pieces: list[str] = []
            current = ""
            for char in plain:
                escaped = escape(char)
                if len(current) + len(escaped) > LIMIT:
                    pieces.append(current)
                    current = ""
                current += escaped
            if current:
                pieces.append(current)
            for part, piece in enumerate(pieces):
                await message.answer(
                    piece,
                    reply_markup=reply_markup if part == len(pieces) - 1 else None,
                )
