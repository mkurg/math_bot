"""Small, validated return links shared by homework cards and uploads."""

from dataclasses import dataclass

LIST_LINKS = {
    "subject": "c:hwlist:0:{id}:{page}",
    "course": "c:coursehwlist:{id}:{page}",
    "student": "c:hwlist:{id}:0:{page}",
    "issued": "c:issuedhwlist:{id}:{page}",
}


@dataclass(frozen=True)
class HomeworkContext:
    section: str = "active"
    page: int = 0
    sort: str = "nearest"
    lesson_id: int = 0
    scope_id: int = 0

    @classmethod
    def parse(cls, parts: list[str]) -> HomeworkContext:
        if len(parts) != 3:
            raise ValueError("Откройте список домашних заданий заново.")
        if parts[0] == "lesson" or parts[0] in LIST_LINKS:
            scope, page = int(parts[1]), int(parts[2])
            if scope < 0 or (scope == 0 and parts[0] != "student") or not 0 <= page <= 100000:
                raise ValueError("Раздел домашки недоступен.")
            if parts[0] == "lesson":
                return cls(page=page, lesson_id=scope)
            return cls(section=parts[0], page=page, scope_id=scope)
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
        if self.section in LIST_LINKS:
            return f"{self.section}:{self.scope_id}:{self.page}"
        return f"{self.section}:{self.page}:{self.sort}"

    @property
    def back(self) -> str:
        if self.lesson_id:
            return f"c:lessonhwlist:{self.lesson_id}:{self.page}"
        if self.section in LIST_LINKS:
            return LIST_LINKS[self.section].format(id=self.scope_id, page=self.page)
        return f"d:hw:0:{self.section}:0:{self.page}:{self.sort}"

    @property
    def back_label(self) -> str:
        if self.lesson_id:
            return "К заданиям урока"
        return {
            "subject": "К заданиям по предмету",
            "course": "К заданиям курса",
            "student": "К списку заданий",
            "issued": "К выданным на уроке",
            "active": "К ближайшим домашкам",
            "debts": "К долгам",
            "submitted": "К работам на проверке",
            "archive": "К архиву",
        }[self.section]
