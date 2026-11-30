"""Split generated Telegram HTML without breaking tags, entities or code indentation."""

from html import escape
from html.parser import HTMLParser


class _Chunks(HTMLParser):
    def __init__(self, limit: int) -> None:
        super().__init__(convert_charrefs=False)
        self.limit = limit
        self.stack: list[tuple[str, str]] = []
        self.parts: list[str] = []
        self.result: list[str] = []
        self.length = 0
        self.visible = False

    def closing(self) -> str:
        return "".join(f"</{tag}>" for tag, _ in reversed(self.stack))

    def flush(self) -> None:
        if self.visible:
            self.result.append("".join(self.parts) + self.closing())
        self.parts = [token for _, token in self.stack]
        self.length = sum(len(p.encode("utf-16-le")) // 2 for p in self.parts)
        self.visible = False

    def write(self, value: str, *, visible: bool = False, reserve: int = 0) -> None:
        size = len(value.encode("utf-16-le")) // 2
        if self.visible and self.length + size + len(self.closing()) + reserve > self.limit:
            self.flush()
        self.parts.append(value)
        self.length += size
        self.visible = self.visible or visible

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        token = self.get_starttag_text() or f"<{tag}>"
        self.write(token, reserve=len(tag) + 3)
        self.stack.append((tag, token))

    def handle_endtag(self, tag: str) -> None:
        self.write(f"</{tag}>")
        if self.stack and self.stack[-1][0] == tag:
            self.stack.pop()

    def handle_data(self, data: str) -> None:
        for char in data:
            self.write(char, visible=True)

    def handle_entityref(self, name: str) -> None:
        self.write(f"&{name};", visible=True)

    def handle_charref(self, name: str) -> None:
        self.write(f"&#{name};", visible=True)


def html_chunks(value: str, limit: int = 3700) -> tuple[str, ...]:
    parser = _Chunks(limit)
    parser.feed(value)
    parser.close()
    parser.flush()
    return tuple(parser.result)


def button_labels(rows: list[list[str]]) -> str:
    return "\n".join(" ".join(f"[{escape(label)}]" for label in row) for row in rows)
