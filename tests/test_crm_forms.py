from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import func, select

from app.database.crm_models import (
    BillingAccount,
    BillingEntry,
    Course,
    Homework,
    Lesson,
    MonthlyPlan,
    ScheduleRule,
    StudentProfile,
    StudentSubject,
    Subject,
    SubjectModule,
    SupervisionNote,
)
from app.handlers import crm as handlers
from app.services.attachments import ATTACHMENT_KINDS
from tests.test_crm import modules as modules
from tests.test_crm import seed_family
from tests.test_handlers import fake_callback, fake_message


class Driver:
    def __init__(self, family: dict[str, Any], role: str = "999") -> None:
        self.family = family
        self.user = family["users"][role]
        self.message = fake_message(self.user.telegram_user_id)
        self.state = FSMContext(
            MemoryStorage(),
            StorageKey(
                bot_id=1, chat_id=self.user.telegram_user_id, user_id=self.user.telegram_user_id
            ),
        )

    async def click(self, data: str) -> None:
        await handlers.navigate(
            fake_callback(self.message, data, self.user.telegram_user_id),
            self.family["app"],
            self.state,
        )

    async def text(self, text: str) -> None:
        message = cast(Any, self.message)
        message.text, message.caption = text, None
        for kind in ATTACHMENT_KINDS:
            setattr(message, kind, None)
        await handlers.form_message(self.message, self.family["app"], self.state)

    async def fill(
        self, values: Mapping[str, str | None], *, photo: bool = False, document: bool = False
    ) -> None:
        while await self.state.get_state() == handlers.Form.value.state:
            data = await self.state.get_data()
            spec = data["fields"][data["index"]]
            value = values.get(spec["key"])
            if spec["kind"] == "work":
                if value:
                    await self.text(value)
                message = cast(Any, self.message)
                if photo or document:
                    message.text, message.caption = None, "Attached work"
                    message.photo = [SimpleNamespace(file_id="photo-file-id")] if photo else None
                    message.document = (
                        SimpleNamespace(file_id="document-file-id", file_name="answer.py")
                        if document
                        else None
                    )
                    await handlers.form_message(self.message, self.family["app"], self.state)
                await self.click("c:workdone")
            elif spec["kind"] == "choice":
                choice = next(
                    i for i, option in enumerate(spec["options"]) if str(option[0]) == value
                )
                await self.click(f"c:pick:{choice}")
            elif value is None:
                await self.click("c:skip")
            elif value == "__default__":
                await self.click("c:default")
            else:
                await self.text(value)
        assert await self.state.get_state() == handlers.Form.confirm.state

    async def save(self) -> None:
        await self.click("c:save")
        assert await self.state.get_state() is None, [
            c.args for c in cast(AsyncMock, self.message.answer).await_args_list[-3:]
        ]


@pytest.mark.asyncio
async def test_teacher_child_parent_homework_flow_uses_real_forms(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    teacher, child, parent = Driver(f), Driver(f, "100"), Driver(f, "500")
    subject_id = f["subjects"][(f["users"]["100"].id, "math")]
    await teacher.click(f"c:newhw:{subject_id}")
    await teacher.fill(
        {
            "title": "Brackets homework",
            "work": "Simplify a(b+c)",
            "due_date": None,
            "topic_id": "algebraic_expressions",
        },
        photo=True,
    )
    await teacher.save()
    async with db_sessions() as session:
        h = await session.scalar(select(Homework).where(Homework.title == "Brackets homework"))
        assert h and h.due_kind == "lesson" and h.due_lesson_id is not None
        assert h.topic_id == "algebraic_expressions"
    await child.click(f"c:submit:{h.id}")
    await child.fill({"work": "ab+c"}, document=True)
    await child.save()
    await parent.click(f"c:homework:{h.id}")
    text = " ".join(str(c.args[0]) for c in cast(AsyncMock, parent.message.answer).await_args_list)
    assert "ab+c" in text
    async with db_sessions() as session:
        from app.database.crm_models import HomeworkSubmission

        submission_id = await session.scalar(select(func.max(HomeworkSubmission.id)))
    await teacher.click(f"c:review:{h.id}:{submission_id}")
    await teacher.fill({"verdict": "revision", "feedback": "Multiply a by both terms"})
    await teacher.save()
    await child.click(f"c:submit:{h.id}")
    await child.fill({"work": "ab+ac"})
    await child.save()
    async with db_sessions() as session:
        submission_id = await session.scalar(select(func.max(HomeworkSubmission.id)))
    await teacher.click(f"c:review:{h.id}:{submission_id}")
    await teacher.fill({"verdict": "accept", "feedback": "Correct"})
    await teacher.save()
    await teacher.click(f"c:hwdate:{h.id}")
    await teacher.fill({"due_date": "10.11.2026"})
    await teacher.save()
    await teacher.click(f"c:cancelhw:{h.id}")
    await teacher.save()
    async with db_sessions() as session:
        stored = await session.get(Homework, h.id)
        assert stored and stored.status == "cancelled" and stored.due_date == date(2026, 11, 10)


@pytest.mark.asyncio
async def test_course_rules_single_moves_and_attendance_forms(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    teacher, parent = Driver(f), Driver(f, "500")
    subject_id = f["subjects"][(f["users"]["100"].id, "math")]
    await teacher.click(f"c:newcourse:{subject_id}")
    await teacher.fill(
        {
            "teacher_kind": "external",
            "teacher_name": "New teacher",
            "format": "offline",
            "timezone": "Europe/Podgorica",
            "notes": "Geometry",
        }
    )
    await teacher.save()
    async with db_sessions() as session:
        course = await session.scalar(select(Course).where(Course.teacher_name == "New teacher"))
        assert course and course.teacher_user_id is None
    await teacher.click(f"c:addrule:{course.id}")
    values = {
        "weekday": "0",
        "clock": "16:00",
        "valid_from": "09.11.2026",
        "interval": "1",
        "certainty": "confirmed",
        "duration": "60",
    }
    await teacher.fill(values)
    await teacher.save()
    await teacher.click(f"c:addrule:{course.id}")
    await teacher.fill({**values, "weekday": "3", "clock": "17:00"})
    await teacher.save()
    await teacher.click(f"c:rule:{course.id}")
    assert (
        await teacher.state.get_state() is None
    )  # A choice of individual slots, not an implicit replacement.
    async with db_sessions() as session:
        rules = list(
            (
                await session.scalars(
                    select(ScheduleRule)
                    .where(ScheduleRule.course_id == course.id)
                    .order_by(ScheduleRule.id)
                )
            ).all()
        )
        assert len(rules) == 2
    await teacher.click(f"c:editrule:{course.id}:{rules[0].id}")
    await teacher.fill({**values, "clock": "15:00", "valid_from": "16.11.2026"})
    await teacher.save()
    async with db_sessions() as session:
        untouched = await session.get(ScheduleRule, rules[1].id)
        assert untouched and untouched.valid_until is None and untouched.local_start.hour == 17
    await teacher.click(f"c:onelesson:{course.id}")
    await teacher.fill(
        {"day": "07.11.2026", "clock": None, "certainty": "tentative", "topic": "First meeting"}
    )
    await teacher.save()
    async with db_sessions() as session:
        lesson = await session.scalar(
            select(Lesson).where(Lesson.course_id == course.id, Lesson.rule_id.is_(None))
        )
        assert lesson and lesson.local_start is None
    await teacher.click(f"c:move:{lesson.id}")
    await teacher.fill({"day": "08.11.2026", "clock": "11:30"})
    await teacher.save()
    await teacher.click(f"c:topic:{lesson.id}")
    await teacher.fill({"topic": "Triangles"})
    await teacher.save()
    await parent.click(f"c:report:{lesson.id}:completed")
    await parent.save()
    async with db_sessions() as session:
        stored = await session.get(Lesson, lesson.id)
        assert stored and stored.status == "planned" and stored.topic == "Triangles"
    await teacher.click(f"c:report:{lesson.id}:completed")
    await teacher.save()
    await teacher.click(f"c:coursenote:{course.id}")
    await teacher.fill({"notes": "__default__"})
    await teacher.save()
    await teacher.click(f"c:editcourse:{course.id}")
    await teacher.fill(
        {
            "teacher_kind": "external",
            "teacher_name": "Confirmed teacher",
            "format": "online",
            "timezone": "Europe/Zurich",
            "planning_status": "active",
        }
    )
    await teacher.save()
    async with db_sessions() as session:
        stored = await session.get(Lesson, lesson.id)
        assert (
            stored and stored.status == "completed" and stored.scheduled_date == date(2026, 11, 8)
        )
        assert stored.timezone == "Europe/Podgorica"
        updated_course = await session.get(Course, course.id)
        assert updated_course and updated_course.teacher_name == "Confirmed teacher"
        # Course settings preserve the stored zone without a visual timezone step.
        assert updated_course.timezone == "Europe/Podgorica"


@pytest.mark.asyncio
async def test_student_parent_subject_account_and_revision_management_forms(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    teacher = Driver(f)
    await teacher.click("c:newstudent")
    await teacher.fill({"telegram_id": "700", "name": "New child", "timezone": "Europe/Zurich"})
    await teacher.save()
    async with db_sessions() as session:
        profile = await session.scalar(
            select(StudentProfile).where(StudentProfile.name == "New child")
        )
        assert profile
    await teacher.click(f"c:parent:{profile.student_id}")
    await teacher.fill({"telegram_id": "800", "name": "New father"})
    await teacher.save()
    await teacher.click(f"c:addsubject:{profile.student_id}")
    await teacher.fill({"code": "new", "name": "Химия"})
    await teacher.save()
    async with db_sessions() as session:
        ss = await session.scalar(
            select(StudentSubject)
            .join(Subject)
            .where(StudentSubject.student_id == profile.student_id, Subject.name == "Химия")
        )
        assert ss
    await teacher.click(f"c:modules:{ss.id}")
    await teacher.click(f"c:moduleaccess:{ss.id}:0")
    await teacher.save()
    async with db_sessions() as session:
        assert await session.get(SubjectModule, (ss.id, "times_tables"))
    await teacher.click(f"c:newaccount:{profile.student_id}")
    async with db_sessions() as session:
        from app.services.users import get_user

        new_parent = await get_user(session, 800)
        assert new_parent
    await teacher.fill({"title": "__default__", "payer_id": str(new_parent.id)})
    await teacher.save()
    async with db_sessions() as session:
        account = await session.scalar(
            select(BillingAccount).where(BillingAccount.payer_id == new_parent.id)
        )
        assert account
    await teacher.click(f"c:accountchild:{account.id}")
    await teacher.fill({"student_id": str(profile.student_id)})
    await teacher.save()
    await teacher.click(f"c:newnote:{profile.student_id}")
    await teacher.fill(
        {
            "task": "Show notebook",
            "evidence": None,
            "next_step": "Finish one exercise",
            "due_date": None,
        }
    )
    await teacher.save()
    async with db_sessions() as session:
        note = await session.scalar(
            select(SupervisionNote).where(SupervisionNote.student_id == profile.student_id)
        )
        assert note and note.status == "unverified"
    await teacher.click(f"c:editnote:{note.id}")
    await teacher.fill(
        {
            "task": "__default__",
            "evidence": "Showed solved exercise",
            "next_step": "Next topic",
            "due_date": "12.11.2026",
        }
    )
    await teacher.save()
    async with db_sessions() as session:
        updated = await session.get(SupervisionNote, note.id)
        assert updated and updated.status == "checked" and updated.due_date == date(2026, 11, 12)


@pytest.mark.asyncio
async def test_billing_forms_require_explicit_agreement_and_confirmation(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    teacher, parent = Driver(f), Driver(f, "500")
    account_id = f["account"].id
    await parent.click(f"c:payment:{account_id}")
    await parent.fill({"amount": "48,00", "day": "04.11.2026", "description": "Bank transfer"})
    await parent.save()
    async with db_sessions() as session:
        entry = await session.scalar(
            select(BillingEntry).where(BillingEntry.description == "Bank transfer")
        )
        assert entry and entry.status == "pending"
    await teacher.click(f"c:entrystatus:{entry.id}:confirmed")
    await teacher.save()
    await teacher.click(f"c:newplan:{account_id}")
    await teacher.fill(
        {"amount": "300", "valid_from": "12.2026", "description": "Agreed load from December"}
    )
    await teacher.save()
    async with db_sessions() as session:
        plan = await session.scalar(select(MonthlyPlan).where(MonthlyPlan.amount == 300))
        assert plan and plan.status == "proposed"
    await parent.click(f"c:agreeplan:{plan.id}")
    await parent.save()
    await teacher.click(f"c:month:{plan.id}")
    await teacher.fill({"period": "12.2026"})
    await teacher.save()
    await teacher.click(f"c:month:{plan.id}")
    await teacher.fill({"period": "12.2026"})
    await teacher.save()
    async with db_sessions() as session:
        entries = list(
            (
                await session.scalars(
                    select(BillingEntry).where(BillingEntry.period == date(2026, 12, 1))
                )
            ).all()
        )
        assert len(entries) == 1 and entries[0].amount == Decimal(300)
    await teacher.click(f"c:entrystatus:{entry.id}:void")
    await teacher.save()


@pytest.mark.parametrize(
    ("kind", "value", "optional", "expected"),
    [
        ("date", "07.11.2026", False, "2026-11-07"),
        ("date", "7.11", False, "2026-11-07"),
        ("deadline", "9.11", False, "2026-11-09"),
        ("date", "29.02", False, "2028-02-29"),
        ("month", "11.2026", False, "2026-11-01"),
        ("time", "09:00", False, "09:00"),
        ("time", "9", False, "09:00"),
        ("time", "0", False, "00:00"),
        ("date", "-", True, None),
        ("money", "12,50", False, "12.50"),
        ("zone", "Europe/Podgorica", False, "Europe/Podgorica"),
    ],
)
def test_form_date_time_and_money_parsing(
    kind: str, value: str, optional: bool, expected: str | None
) -> None:
    assert (
        handlers.parse_value(
            handlers.field("test", "test", kind, optional=optional),
            value,
            current_year=2028 if value == "29.02" else 2026,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("date", "31.02.2026"),
        ("date", "31.02"),
        ("date", "01.01.1900"),
        ("month", "2026-13"),
        ("time", "25:00"),
        ("time", "24"),
        ("time", "09:00:30"),
        ("time", "09:00+02:00"),
        ("integer", "-2"),
        ("zone", "Europe/Nowhere"),
        ("text", ""),
        ("choice", "not-an-option"),
    ],
)
def test_form_invalid_values_are_rejected(kind: str, value: str) -> None:
    with pytest.raises(ValueError):
        handlers.parse_value(handlers.field("test", "test", kind), value)


@pytest.mark.asyncio
async def test_invalid_input_cancellation_and_duplicate_buttons_do_not_write(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    teacher = Driver(f)
    h = f["homework"]
    await teacher.click(f"c:hwdate:{h.id}")
    await teacher.text("31.02.2026")
    assert await teacher.state.get_state() == handlers.Form.value.state
    await teacher.click("c:save")
    assert await teacher.state.get_state() == handlers.Form.value.state
    await teacher.click("c:cancel")
    await teacher.click("c:save")
    assert await teacher.state.get_state() is None
    async with db_sessions() as session:
        stored = await session.get(Homework, h.id)
        assert stored and stored.due_date is None
    await teacher.click(f"c:hwdate:{h.id}")
    await teacher.fill({"due_date": "12.11.2026"})
    await teacher.save()
    await teacher.click("c:save")
    assert await teacher.state.get_state() is None
