from __future__ import annotations

from datetime import date, time
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.crm import ui
from app.database.crm_models import (
    Course,
    Homework,
    HomeworkAttachment,
    HomeworkSubmission,
    Lesson,
    ScheduleRule,
    TeacherScheduleAccess,
)
from app.database.models import User
from app.services import crm
from app.services.sessions import start_session
from tests.test_crm import history_fingerprint, seed_family
from tests.test_crm import modules as modules
from tests.test_crm_forms import Driver
from tests.test_handlers import fake_message
from tests.test_integration import seed_student


@pytest.mark.asyncio
async def test_family_homework_reader_sees_work_but_cannot_manage_foreign_courses(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher, admin = f["teacher"], f["users"]["999"]
    student_id = f["users"]["100"].id
    async with db_sessions() as session, session.begin():
        session.add(
            TeacherScheduleAccess(
                teacher_id=teacher.id, student_id=student_id, can_read_homework=True
            )
        )
        submission = HomeworkSubmission(
            homework_id=f["foreign_hw"].id,
            author_id=student_id,
            text="CHILD_WORK",
            feedback="PUBLIC_FEEDBACK",
        )
        session.add(submission)
        await session.flush()
        session.add_all(
            [
                HomeworkAttachment(
                    homework_id=f["foreign_hw"].id, file_id="TASK_FILE", kind="document"
                ),
                HomeworkAttachment(
                    homework_id=f["foreign_hw"].id,
                    submission_id=submission.id,
                    file_id="SUBMISSION_FILE",
                    kind="document",
                ),
            ]
        )
    async with db_sessions() as session, session.begin():
        message = fake_message(771)
        cast(Any, message).answer_document = AsyncMock()
        await ui.homework_list(message, session, teacher)
        for h in (f["foreign_hw"], f["legacy_hw"]):
            await ui.homework_page(message, session, teacher, h.id)
        await ui.files_page(message, session, teacher, f["foreign_hw"].id)
        await ui.files_page(message, session, teacher, f["foreign_hw"].id, submission.id)
        await ui.subjects_page(message, session, teacher, student_id)
        await ui.subject_page(message, f["app"], session, teacher, f["foreign"].subject_id)
        await ui.course_page(message, session, teacher, f["foreign"].id)
        rendered = "".join(
            c.kwargs["rich_message"].html
            for c in cast(Any, message.bot).send_rich_message.await_args_list
        ) + "".join(c.args[0] for c in cast(AsyncMock, message.answer).await_args_list)
        assert all(
            text in rendered
            for text in ("FOREIGN_HOMEWORK", "UNSCOPED_HOMEWORK", "CHILD_WORK", "PUBLIC_FEEDBACK")
        )
        assert "FOREIGN_KEY" not in rendered
        assert [c.args[0] for c in cast(AsyncMock, message.answer_document).await_args_list] == [
            "TASK_FILE",
            "SUBMISSION_FILE",
        ]
        # Read permission cannot leak into any write endpoint, even forged callbacks.
        for action in (
            lambda: crm.require_homework(session, teacher, f["foreign_hw"].id),
            lambda: crm.mark_homework_submitted(session, teacher, f["foreign_hw"].id, None),
            lambda: crm.review_homework(
                session, teacher, f["foreign_hw"].id, submission.id, True, "Forged"
            ),
            lambda: crm.create_homework(
                session,
                teacher,
                f["foreign"].subject_id,
                "Forged",
                "",
                None,
                course_id=f["foreign"].id,
            ),
            lambda: crm.report_lesson(session, teacher, f["foreign_lesson"].id, "completed"),
            lambda: ui.accounts_page(message, session, teacher),
        ):
            with pytest.raises(crm.AccessDenied):
                await action()
        await crm.require_homework(session, admin, f["foreign_hw"].id)
        grant = await session.get(TeacherScheduleAccess, (teacher.id, student_id))
        assert grant
        grant.can_read_homework = False
        await session.flush()
        with pytest.raises(crm.AccessDenied):
            await crm.require_homework(session, teacher, f["foreign_hw"].id, read_only=True)


@pytest.mark.asyncio
async def test_teacher_start_and_my_courses_open_only_owned_courses(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    message = fake_message(771)
    await ui.home(message, f["app"], f["teacher"])
    calls = cast(AsyncMock, message.answer).await_args_list
    assert "Мои курсы" in {b.text for row in calls[0].kwargs["reply_markup"].keyboard for b in row}
    daily = cast(Any, message.bot).send_rich_message.await_args
    assert "Сегодня" in daily.kwargs["rich_message"].html
    assert any(
        b.text == "✓ Мои" for row in daily.kwargs["reply_markup"].inline_keyboard for b in row
    )
    driver = Driver(f, "771")
    await driver.click("c:mycourses:0")
    buttons = cast(AsyncMock, driver.message.answer).await_args.kwargs["reply_markup"]
    assert any(
        b.callback_data == f"c:course:{f['primary'].id}"
        for row in buttons.inline_keyboard
        for b in row
    )


async def teacher_family(db_sessions: Any, modules: Any) -> dict[str, Any]:
    f = await seed_family(db_sessions, modules)
    async with db_sessions() as session, session.begin():
        primary = Course(
            subject_id=f["subjects"][(f["users"]["100"].id, "math")],
            teacher_name="Grisha",
            notes="OWN_COURSE",
            timezone="Europe/Podgorica",
        )
        foreign = Course(
            subject_id=primary.subject_id, teacher_name="Other", notes="FOREIGN_COURSE"
        )
        younger = Course(
            subject_id=f["subjects"][(f["users"]["200"].id, "programming")],
            teacher_name="Grisha",
            notes="YOUNGER_COURSE",
        )
        session.add_all([primary, foreign, younger])
        await session.flush()
        teacher = await crm.assign_course_teacher(
            session, f["users"]["999"], primary.id, 771, "Grisha"
        )
        other = await crm.assign_course_teacher(
            session, f["users"]["999"], foreign.id, 772, "Other"
        )
        await crm.assign_course_teacher(session, f["users"]["999"], younger.id, 771, "Grisha")
        assert teacher and other
        own_lesson = await crm.create_lesson(
            session, teacher, primary.id, date(2026, 11, 4), time(10)
        )
        foreign_lesson = await crm.create_lesson(
            session, other, foreign.id, date(2026, 11, 4), time(11)
        )
        own_hw = await crm.create_homework(
            session,
            teacher,
            primary.subject_id,
            "OWN_HOMEWORK",
            "Own",
            None,
            course_id=primary.id,
            lesson_id=own_lesson.id,
        )
        foreign_hw = await crm.create_homework(
            session,
            other,
            foreign.subject_id,
            "FOREIGN_HOMEWORK",
            "Foreign",
            None,
            course_id=foreign.id,
        )
        legacy_hw = await crm.create_homework(
            session,
            f["users"]["999"],
            primary.subject_id,
            "UNSCOPED_HOMEWORK",
            "Private to owner",
            None,
        )
        own_hw.teacher_notes, foreign_hw.teacher_notes = "OWN_KEY", "FOREIGN_KEY"
        session.add(
            ScheduleRule(
                course_id=foreign.id,
                weekday=4,
                local_start=time(12),
                valid_from=date(2026, 11, 1),
                certainty="confirmed",
            )
        )
    f.update(
        primary=primary,
        foreign=foreign,
        younger=younger,
        teacher=teacher,
        other_teacher=other,
        own_lesson=own_lesson,
        foreign_lesson=foreign_lesson,
        own_hw=own_hw,
        foreign_hw=foreign_hw,
        legacy_hw=legacy_hw,
    )
    f["users"].update({"771": teacher, "772": other})
    return f


@pytest.mark.asyncio
async def test_teacher_course_scope_filters_calendars_and_same_subject_homework(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda timezone, now=None: date(2026, 11, 4))
    teacher = f["teacher"]
    async with db_sessions() as session, session.begin():
        assert {s.student_id for s in await crm.visible_students(session, teacher)} == {
            f["users"]["100"].id,
            f["users"]["200"].id,
        }
        with pytest.raises(crm.AccessDenied):
            await crm.require_student(session, teacher, f["users"]["300"].id)
        with pytest.raises(crm.AccessDenied):
            await crm.require_subject(
                session, teacher, f["subjects"][(f["users"]["100"].id, "english")]
            )
        resources: list[tuple[Any, int]] = [
            (crm.require_course, f["foreign"].id),
            (crm.require_lesson, f["foreign_lesson"].id),
            (crm.require_homework, f["foreign_hw"].id),
            (crm.require_homework, f["legacy_hw"].id),
        ]
        for resource, ident in resources:
            with pytest.raises(crm.AccessDenied):
                await cast(Any, resource)(session, teacher, ident)
        views = await crm.list_lessons(session, teacher, date(2026, 11, 1), date(2026, 11, 30))
        assert views and all(v.course.teacher_user_id == teacher.id for v in views)
        # Reading a teacher's calendar cannot even generate another teacher's lessons.
        assert (
            await session.scalar(
                select(func.count(Lesson.id)).where(Lesson.course_id == f["foreign"].id)
            )
            == 1
        )
        message = fake_message(771)
        await ui.week_page(message, f["app"], session, teacher)
        await ui.homework_list(message, session, teacher)
        await ui.homework_page(message, session, teacher, f["own_hw"].id)
        await ui.subject_page(message, f["app"], session, teacher, f["primary"].subject_id)
        await ui.student_page(message, session, teacher, f["users"]["100"].id)
        rendered = "".join(
            c.kwargs["rich_message"].html
            for c in cast(Any, message.bot).send_rich_message.await_args_list
        )
        rendered += "".join(c.args[0] for c in cast(AsyncMock, message.answer).await_args_list)
        assert "OWN_HOMEWORK" in rendered and "OWN_KEY" in rendered
        assert all(
            secret not in rendered
            for secret in (
                "FOREIGN_HOMEWORK",
                "UNSCOPED_HOMEWORK",
                "FOREIGN_KEY",
                "FOREIGN_COURSE",
                "Father",
            )
        )
        markup_text = " ".join(
            b.text
            for c in cast(AsyncMock, message.answer).await_args_list
            if c.kwargs.get("reply_markup")
            for row in c.kwargs["reply_markup"].inline_keyboard
            for b in row
        )
        assert "Ревизии" not in markup_text and "Прогресс:" not in markup_text
        with pytest.raises(crm.AccessDenied):
            await ui.notes_page(message, session, teacher, f["users"]["100"].id)
        with pytest.raises(crm.AccessDenied):
            await ui.accounts_page(message, session, teacher)


@pytest.mark.asyncio
async def test_teacher_can_conduct_own_lessons_and_owner_can_override_everyone(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher, admin = f["teacher"], f["users"]["999"]
    async with db_sessions() as session, session.begin():
        before = await history_fingerprint(session)
        await crm.move_lesson(session, teacher, f["own_lesson"].id, date(2026, 11, 5), time(19))
        await crm.report_lesson(session, teacher, f["own_lesson"].id, "completed")
        assert (await crm.require_lesson(session, admin, f["own_lesson"].id)).status == "completed"
        for action in [
            lambda: crm.move_lesson(
                session, teacher, f["foreign_lesson"].id, date(2026, 11, 5), time(9)
            ),
            lambda: crm.report_lesson(session, teacher, f["foreign_lesson"].id, "completed"),
            lambda: crm.create_lesson(
                session, teacher, f["foreign"].id, date(2026, 11, 5), time(9)
            ),
            lambda: crm.replace_rule(
                session,
                teacher,
                f["foreign"].id,
                weekday=1,
                local_start=time(9),
                valid_from=date(2026, 11, 5),
            ),
            lambda: crm.set_course_active(session, teacher, f["primary"].id, False),
            lambda: crm.assign_course_teacher(session, teacher, f["primary"].id, 773, "Forged"),
        ]:
            with pytest.raises(crm.AccessDenied):
                await cast(Any, action)()
        await crm.report_lesson(session, admin, f["own_lesson"].id, "unknown", "Owner revision")
        assert (await crm.require_lesson(session, admin, f["own_lesson"].id)).status == "unknown"
        await crm.replace_rule(
            session,
            teacher,
            f["primary"].id,
            weekday=1,
            local_start=time(9),
            valid_from=date(2026, 11, 10),
        )
        assert await history_fingerprint(session) == before


@pytest.mark.asyncio
async def test_teacher_can_mark_offline_homework_submitted_and_accepted_separately(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher, parent = Driver(f, "771"), Driver(f, "500")
    homework_id = f["own_hw"].id
    await teacher.click(f"c:hwaccept:{homework_id}:0")
    await parent.click(f"c:hwsubmitted:{homework_id}:0")
    await teacher.click(f"c:hwsubmitted:{f['foreign_hw'].id}:0")
    async with db_sessions() as session:
        assert (await session.get(Homework, homework_id)).status == "assigned"

    await teacher.click(f"c:hwsubmitted:{homework_id}:0")
    await teacher.click(f"c:hwsubmitted:{homework_id}:0")
    card = cast(AsyncMock, teacher.message.answer).await_args
    assert card and "Сдана: Да\nПринята: Нет" in card.args[0]
    async with db_sessions() as session:
        attempt = (
            await session.scalars(
                select(HomeworkSubmission).where(HomeworkSubmission.homework_id == homework_id)
            )
        ).one()
        assert attempt.author_id == teacher.user.id and attempt.status == "pending"
    await parent.click(f"c:hwaccept:{homework_id}:{attempt.id}")
    async with db_sessions() as session:
        assert (await session.get(Homework, homework_id)).status == "submitted"

    await teacher.click(f"c:hwaccept:{homework_id}:{attempt.id}")
    await teacher.click(f"c:hwaccept:{homework_id}:{attempt.id}")
    await parent.click(f"c:homework:{homework_id}")
    card = cast(AsyncMock, parent.message.answer).await_args
    assert card and "Сдана: Да\nПринята: Да" in card.args[0]
    async with db_sessions() as session:
        stored = await session.get(HomeworkSubmission, attempt.id)
        assert stored and stored.status == "accepted" and stored.reviewed_by_id == teacher.user.id
        assert (await session.get(Homework, homework_id)).status == "checked"


@pytest.mark.asyncio
async def test_schedule_grant_allows_reads_without_other_course_actions(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda timezone, now=None: date(2026, 11, 4))
    teacher = f["teacher"]
    child = f["users"]["100"]
    lesson_id, course_id = f["foreign_lesson"].id, f["foreign"].id
    message = fake_message(771)
    async with db_sessions() as session, session.begin():
        session.add(TeacherScheduleAccess(teacher_id=teacher.id, student_id=child.id))
        await session.flush()
        views = await crm.list_lessons(session, teacher, date(2026, 11, 2), date(2026, 11, 8))
        assert any(v.lesson.id == lesson_id for v in views)
        own_views = await crm.list_lessons(
            session, teacher, date(2026, 11, 2), date(2026, 11, 8), own_only=True
        )
        assert all(v.course.teacher_user_id == teacher.id for v in own_views)
        await ui.lesson_page(message, session, teacher, lesson_id)
        await ui.course_page(message, session, teacher, course_id)
        regular = cast(AsyncMock, message.answer).await_args_list[-1]
        rich = cast(Any, message.bot).send_rich_message.await_args
        assert "11:00" in regular.args[0]
        for sent in (regular, rich):
            buttons = {
                button.callback_data
                for row in sent.kwargs["reply_markup"].inline_keyboard
                for button in row
            }
            assert all(
                data.startswith(
                    ("c:lessonweek:", "c:upcominglesson:", "c:course:", "c:week:", "c:home")
                )
                for data in buttons
            )
            assert not any(data.startswith("c:upcominghw:") for data in buttons)
        with pytest.raises(crm.AccessDenied):
            await crm.confirm_lesson_schedule(session, teacher, lesson_id)
        with pytest.raises(crm.AccessDenied):
            await crm.report_lesson(session, teacher, lesson_id, "completed")
        with pytest.raises(crm.AccessDenied):
            await crm.require_homework(session, teacher, f["foreign_hw"].id)
        with pytest.raises(crm.AccessDenied):
            await crm.require_student(session, teacher, f["users"]["300"].id, schedule=True)


@pytest.mark.asyncio
async def test_assign_existing_practice_user_keeps_same_progress(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    person = await seed_student(db_sessions, 774)
    async with db_sessions() as session, session.begin():
        user = await session.get(User, person.id)
        assert user
        attempt_session = await start_session(session, modules, user, "quick", "practice")
        teacher = await crm.assign_course_teacher(
            session, f["users"]["999"], f["primary"].id, 774, "Nikita"
        )
        assert teacher and teacher.id == attempt_session.user_id == person.id
        assert teacher.role == "teacher"
        with pytest.raises(ValueError, match="кабинете ученика"):
            await crm.assign_course_teacher(
                session, f["users"]["999"], f["primary"].id, 100, "Enrolled child"
            )


@pytest.mark.asyncio
async def test_teacher_forms_homework_review_and_forged_admin_buttons(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher, owner, child = Driver(f, "771"), Driver(f), Driver(f, "100")
    await teacher.click(f"c:onelesson:{f['primary'].id}")
    await teacher.fill(
        {"day": "2026-11-04", "clock": "19:00", "certainty": "confirmed", "topic": "History"}
    )
    await teacher.save()
    async with db_sessions() as session:
        lesson = await session.scalar(select(Lesson).where(Lesson.topic == "History"))
        assert lesson and lesson.course_id == f["primary"].id
    await teacher.click(f"c:topic:{lesson.id}")
    await teacher.fill({"topic": "New topic"})
    await teacher.save()
    await teacher.click(f"c:newlessonhw:{lesson.id}")
    await teacher.fill(
        {"title": "Teacher homework", "work": "Read chapter", "due_date": None, "topic_id": "none"}
    )
    await teacher.save()
    async with db_sessions() as session:
        h = await session.scalar(select(Homework).where(Homework.title == "Teacher homework"))
        assert h and h.course_id == f["primary"].id and h.lesson_id == lesson.id
    await child.click(f"c:submit:{h.id}")
    await child.fill({"work": "Done"}, document=True)
    await child.save()
    async with db_sessions() as session:
        submission = await session.scalar(
            select(HomeworkSubmission).where(HomeworkSubmission.homework_id == h.id)
        )
        assert submission
    await teacher.click(f"c:review:{h.id}:{submission.id}")
    await teacher.fill({"verdict": "accept", "feedback": "Good work"})
    await teacher.save()
    async with db_sessions() as session:
        assert (await crm.require_homework(session, f["users"]["999"], h.id)).status == "checked"
    for callback in [
        "c:newstudent",
        f"c:assignteacher:{f['primary'].id}",
        f"c:editcourse:{f['primary'].id}",
        f"c:archiveyes:{f['primary'].id}",
        f"c:review:{f['foreign_hw'].id}:1",
        f"c:newnote:{f['users']['100'].id}",
        f"c:parent:{f['users']['100'].id}",
        f"c:account:{f['account'].id}:0",
        f"c:moduleprogress:{f['primary'].subject_id}:0",
    ]:
        await teacher.click(callback)
        assert await teacher.state.get_state() is None
    await owner.click(f"c:assignteacher:{f['primary'].id}")
    await owner.fill({"telegram_id": "773", "name": "Future teacher"})
    await owner.save()
    async with db_sessions() as session:
        new_teacher = await session.scalar(select(User).where(User.telegram_user_id == 773))
        assert new_teacher and new_teacher.role == "teacher"
        assert (await crm.require_homework(session, new_teacher, h.id)).id == h.id
        with pytest.raises(crm.AccessDenied):
            await crm.require_homework(session, f["teacher"], h.id)


@pytest.mark.asyncio
async def test_pending_teacher_form_rechecks_revoked_course_access(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    driver = Driver(f, "771")
    await driver.click(f"c:onelesson:{f['primary'].id}")
    await driver.fill(
        {"day": "2026-11-04", "clock": "19:00", "certainty": "confirmed", "topic": "Must not save"}
    )
    async with db_sessions() as session, session.begin():
        # Keep another course in the same subject so the exact course check matters.
        spare = Course(
            subject_id=f["primary"].subject_id,
            teacher_name="Grisha",
            teacher_user_id=f["teacher"].id,
        )
        session.add(spare)
        await crm.assign_course_teacher(session, f["users"]["999"], f["primary"].id, None, "")
    await driver.click("c:save")
    async with db_sessions() as session:
        assert (
            await session.scalar(
                select(func.count(Lesson.id)).where(Lesson.topic == "Must not save")
            )
            == 0
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("existing_id", [100, 500, 999])
async def test_teacher_assignment_cannot_convert_existing_roles(
    db_sessions: Any, modules: Any, existing_id: int
) -> None:
    f = await seed_family(db_sessions, modules)
    async with db_sessions() as session, session.begin():
        with pytest.raises(ValueError, match="Telegram ID"):
            await crm.assign_course_teacher(
                session, f["users"]["999"], f["course"].id, existing_id, "Bad"
            )
        original = await session.scalar(select(User).where(User.telegram_user_id == existing_id))
        assert original and original.role == f["users"][str(existing_id)].role


@pytest.mark.asyncio
async def test_teacher_homework_requires_matching_course_and_lesson(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    async with db_sessions() as session, session.begin():
        for kwargs in (
            {},
            {"course_id": f["foreign"].id},
            {"course_id": f["younger"].id},
            {"course_id": f["primary"].id, "lesson_id": f["foreign_lesson"].id},
        ):
            with pytest.raises(crm.AccessDenied):
                await crm.create_homework(
                    session, f["teacher"], f["primary"].subject_id, "Bad", "Bad", None, **kwargs
                )
        assert (
            await session.scalar(select(func.count(Homework.id)).where(Homework.title == "Bad"))
            == 0
        )
