"""Small, validated return links shared by homework cards and uploads."""

from dataclasses import dataclass


@dataclass(frozen=True)
class HomeworkContext:
    section: str = "active"
    page: int = 0
    sort: str = "nearest"
    lesson_id: int = 0

    @classmethod
    def parse(cls, parts: list[str]) -> HomeworkContext:
        if len(parts) != 3:
            raise ValueError("Откройте список домашних заданий заново.")
        if parts[0] == "lesson":
            lesson, page = int(parts[1]), int(parts[2])
            if lesson <= 0 or not 0 <= page <= 100000:
                raise ValueError("Раздел домашки недоступен.")
            return cls(page=page, lesson_id=lesson)
        section, page_text, sort = parts
        page = int(page_text)
        if (
            section not in {"active", "debts", "submitted", "archive"}
            or sort not in {"nearest", "new"}
            or not 0 <= page <= 100000
        ):
            raise ValueError("Раздел домашки недоступен.")
        return cls(section, page, sort)

    @property
    def tail(self) -> str:
        if self.lesson_id:
            return f"lesson:{self.lesson_id}:{self.page}"
        return f"{self.section}:{self.page}:{self.sort}"

    @property
    def back(self) -> str:
        if self.lesson_id:
            return f"c:lessonhwlist:{self.lesson_id}:{self.page}"
        return f"d:hw:0:{self.section}:0:{self.page}:{self.sort}"

    @property
    def back_label(self) -> str:
        if self.lesson_id:
            return "К заданиям урока"
        return {
            "active": "К ближайшим домашкам",
            "debts": "К долгам",
            "submitted": "К работам на проверке",
            "archive": "К архиву",
        }[self.section]
