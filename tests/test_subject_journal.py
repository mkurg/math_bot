from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.crm import journal as screens
from app.database.crm_models import (
    Homework,
    HomeworkReview,
    HomeworkSubmission,
    Lesson,
    LessonOutcome,
    LessonTopic,
    SubjectMaterial,
    TeacherScheduleAccess,
)
from app.services import crm, journal, materials
from app.services.journal_import import JournalBundle, import_bundle
from tests.test_crm import modules as modules
from tests.test_crm_dashboard import links, payload
from tests.test_crm_forms import Driver
from tests.test_crm_teachers import teacher_family


def last_text(driver: Driver) -> str:
    call = cast(AsyncMock, driver.message.answer).await_args
    assert call
    return str(call.args[0])


@pytest.mark.asyncio
async def test_direct_acceptance_without_upload_is_audited_and_role_protected(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher, parent, other = Driver(f, "771"), Driver(f, "500"), Driver(f, "772")
    ident = f["own_hw"].id
    for unauthorized in (parent, other):
        await unauthorized.click(f"j:accept:{ident}:0")
    async with db_sessions() as session:
        assert (await session.get(Homework, ident)).status == "assigned"
    await teacher.click(f"j:accept:{ident}:0")
    async with db_sessions() as session:
        h = await session.get(Homework, ident)
        assert h and h.status == "checked" and h.accepted_by_id == teacher.user.id and h.accepted_at
        assert (
            await session.scalar(
                select(func.count())
                .select_from(HomeworkSubmission)
                .where(HomeworkSubmission.homework_id == ident)
            )
            == 0
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(HomeworkReview)
                .where(HomeworkReview.homework_id == ident)
            )
            == 1
        )
    await parent.click(f"c:homework:{ident}")
    assert "Принятие: Принято · " in last_text(parent)
    await teacher.click(f"j:reopen:{ident}:1")
    await teacher.click(f"j:accept:{ident}:0")
    assert "устарела" in last_text(teacher)
    async with db_sessions() as session:
        h = await session.get(Homework, ident)
        assert h and h.status == "assigned" and h.accepted_at is None
        assert (
            await session.scalars(
                select(HomeworkReview.decision)
                .where(HomeworkReview.homework_id == ident)
                .order_by(HomeworkReview.version)
            )
        ).all() == ["accepted", "reopened"]


@pytest.mark.asyncio
async def test_new_student_upload_invalidates_old_acceptance_button(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    async with db_sessions() as session, session.begin():
        await crm.submit_homework(session, f["users"]["100"], f["own_hw"].id, "New answer")
        with pytest.raises(ValueError, match="устарела"):
            await journal.review_assignment(
                session, f["teacher"], f["own_hw"].id, "accepted", expected_version=0
            )


@pytest.mark.asyncio
async def test_outcomes_program_and_summary_never_infer_completion_from_dates(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda *args: date(2026, 11, 30))
    teacher, parent = Driver(f, "771"), Driver(f, "500")
    course_id, lesson_id = f["primary"].id, f["own_lesson"].id
    async with db_sessions() as session, session.begin():
        topic = await journal.save_topic(
            session, f["teacher"], course_id, "ACTUAL_TOPIC", "Expected result", date(2026, 11, 4)
        )
    await parent.click(f"j:program:{course_id}:0")
    assert "Запланировано" in last_text(parent) and "✓ Прошли" not in last_text(parent)
    await teacher.click(f"j:editoutcome:{lesson_id}")
    await teacher.fill(
        {"topics": "ACTUAL_TOPIC", "observation": "С подсказками", "next_step": "NEXT_STEP"}
    )
    await teacher.save()
    await parent.click(f"j:link:{lesson_id}:{topic.id}:covered")
    async with db_sessions() as session:
        assert await session.get(LessonTopic, (lesson_id, topic.id)) is None
    await teacher.click(f"j:link:{lesson_id}:{topic.id}:started")
    await parent.click(f"j:program:{course_id}:0")
    assert "Начали" in last_text(parent) and "04.11.2026" in last_text(parent)
    await teacher.click(f"j:link:{lesson_id}:{topic.id}:covered")
    await parent.click(f"j:summary:{course_id}:0")
    assert (
        "ACTUAL_TOPIC" in last_text(parent)
        and "С подсказками" in last_text(parent)
        and "NEXT_STEP" in last_text(parent)
    )
    async with db_sessions() as session, session.begin():
        lesson = await session.get(Lesson, lesson_id)
        assert lesson
        lesson.scheduled_date = date(2026, 11, 5)
        outcome = await session.get(LessonOutcome, lesson_id)
        assert outcome and outcome.taught_on == date(2026, 11, 4)
        with pytest.raises(ValueError, match="будущей"):
            await journal.save_outcome(
                session, f["teacher"], lesson_id, "Future", "", "", date(2026, 12, 1)
            )


@pytest.mark.asyncio
async def test_assessment_grades_retake_and_classroom_binding_work_without_submissions(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher, parent = Driver(f, "771"), Driver(f, "500")
    await teacher.click(f"j:newassessment:{f['primary'].id}")
    await teacher.fill(
        {
            "title": "CHECK_FILES",
            "topics": "Paths",
            "mode": "lesson",
            "lesson_id": str(f["own_lesson"].id),
            "work": "Write two paths",
        }
    )
    await teacher.save()
    async with db_sessions() as session, session.begin():
        h = await session.scalar(select(Homework).where(Homework.title == "CHECK_FILES"))
        assert h and h.kind == "assessment" and h.due_kind == "none"
        view = await crm.lesson_view(session, f["teacher"], f["own_lesson"].id)
        assert h.id in [
            x.id
            for x in (
                await crm.homework_for_lessons(session, f["teacher"], [view], include_issued=False)
            )[view.lesson.id]
        ]
        await journal.review_assignment(
            session, f["teacher"], h.id, "graded", expected_version=0, grade=3, points="6 из 10"
        )
        assert h.status == "assigned"
        await journal.review_assignment(
            session,
            f["teacher"],
            h.id,
            "revision",
            expected_version=1,
            feedback="Fix the extension",
        )
        await journal.review_assignment(
            session, f["teacher"], h.id, "graded", expected_version=2, grade=4, points="8 из 10"
        )
        await journal.review_assignment(session, f["teacher"], h.id, "accepted", expected_version=3)
        grades = (
            await session.scalars(
                select(HomeworkReview.grade)
                .where(HomeworkReview.homework_id == h.id)
                .order_by(HomeworkReview.version)
            )
        ).all()
        assert grades == [3, 3, 4, 4]
    await parent.click(f"c:homework:{h.id}")
    assert "Оценка: 4" in last_text(parent) and "Принятие: Принято" in last_text(parent)
    await teacher.click(f"j:retake:{h.id}")
    await teacher.fill(
        {
            "title": "RETAKE",
            "topics": "Paths",
            "mode": "home",
            "work": "Two new paths",
            "due_date": None,
        }
    )
    await teacher.save()
    async with db_sessions() as session:
        retake = await session.scalar(select(Homework).where(Homework.title == "RETAKE"))
        assert retake and retake.previous_homework_id == h.id
        assert (await session.get(Homework, h.id)).grade == 4


@pytest.mark.asyncio
async def test_private_materials_never_leak_to_family_or_other_family_reader(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    async with db_sessions() as session, session.begin():
        session.add(
            TeacherScheduleAccess(
                teacher_id=f["other_teacher"].id,
                student_id=f["users"]["100"].id,
                can_read_homework=True,
            )
        )
        private = await materials.create_material(
            session,
            f["teacher"],
            f["primary"].subject_id,
            "ANSWER_KEY",
            "Teacher only",
            [{"kind": "document", "file_id": "PRIVATE_FILE", "filename": "notes.pdf"}],
            f["primary"].id,
            visibility="teacher",
            kind="reference",
        )
        for role in ("100", "500", "772"):
            with pytest.raises(crm.AccessDenied):
                await materials.require_material(session, f["users"][role], private.id)
        await materials.require_material(session, f["teacher"], private.id)
    teacher = Driver(f, "771")
    await teacher.click(f"j:publish:{private.id}")
    parent = Driver(f, "500")
    await parent.click(f"c:materialfiles:{private.id}")
    sent = cast(AsyncMock, parent.message.answer_document)
    sent.assert_awaited_once()
    assert sent.await_args.args == ("PRIVATE_FILE",)
    assert (
        sent.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
        == f"c:material:{private.id}"
    )


@pytest.mark.asyncio
async def test_revision_does_not_infer_completion_and_import_is_idempotent(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    bundle = JournalBundle.model_validate(
        {
            "materials": [
                {
                    "source_key": "test:slide",
                    "course_id": f["primary"].id,
                    "title": "SLIDES",
                    "material_date": "2026-11-04",
                    "attachments": [{"file_id": "TELEGRAM_ID", "filename": "lesson.pdf"}],
                }
            ],
            "topics": [
                {
                    "source_key": "test:topic",
                    "course_id": f["primary"].id,
                    "title": "PLAN_TOPIC",
                    "planned_date": "2026-11-04",
                }
            ],
        }
    )
    async with db_sessions() as session, session.begin():
        with pytest.raises(crm.AccessDenied):
            await import_bundle(session, f["teacher"], bundle)
        result = await import_bundle(session, f["users"]["999"], bundle)
        assert result["materials_added"] == 1 and result["topics_added"] == 1
        material = await session.scalar(
            select(SubjectMaterial).where(SubjectMaterial.source_key == "test:slide")
        )
        assert material
        material.title = "TEACHER_EDIT"
        await session.flush()
        assert (await import_bundle(session, f["users"]["999"], bundle))["already_present"] == 2
        assert material.title == "TEACHER_EDIT"
        assert await session.scalar(select(func.count()).select_from(LessonOutcome)) == 0
        assert await session.scalar(select(func.count()).select_from(LessonTopic)) == 0
    teacher = Driver(f, "771")
    await teacher.click(f"j:revision:{f['users']['100'].id}:0:0")
    assert "OWN_HOMEWORK" in last_text(teacher) and "FOREIGN_HOMEWORK" not in last_text(teacher)
    await teacher.click(f"j:revise:{f['own_hw'].id}:0")
    await teacher.fill({"feedback": "Repeat V3"})
    await teacher.save()
    async with db_sessions() as session:
        assert (await session.get(Homework, f["own_hw"].id)).status == "revision"
    parent = Driver(f, "500")
    await parent.click(f"c:homework:{f['own_hw'].id}")
    assert "Repeat V3" in last_text(parent) and "Нужна доработка" in last_text(parent)


def test_month_period_crosses_year_boundary() -> None:
    assert screens.month_period(-1, date(2027, 1, 30)) == (date(2026, 12, 1), date(2027, 1, 1))


@pytest.mark.asyncio
async def test_private_replacement_keeps_public_material_available_and_versions_intact(
    db_sessions: Any,
    modules: Any,
) -> None:
    from app.crm.materials import list_page

    f = await teacher_family(db_sessions, modules)
    async with db_sessions() as session, session.begin():
        old = await materials.create_material(
            session,
            f["teacher"],
            f["primary"].subject_id,
            "PUBLIC_VERSION",
            "Old",
            [{"kind": "document", "file_id": "OLD"}],
            f["primary"].id,
            kind="presentation",
        )
        new = await materials.create_material(
            session,
            f["teacher"],
            f["primary"].subject_id,
            "PRIVATE_VERSION",
            "New",
            [{"kind": "document", "file_id": "NEW"}],
            f["primary"].id,
            kind="presentation",
            visibility="teacher",
            previous_material_id=old.id,
        )
    parent = Driver(f, "500")
    async with db_sessions() as session:
        await list_page(parent.message, session, parent.user, f["primary"].subject_id)
        call = cast(AsyncMock, parent.message.answer).await_args
        assert call
        labels = [b.text for row in call.kwargs["reply_markup"].inline_keyboard for b in row]
        assert "PUBLIC_VERSION 📎" in labels
        assert not any("PRIVATE_VERSION" in label for label in labels)
    teacher = Driver(f, "771")
    await teacher.click(f"j:publish:{new.id}")
    async with db_sessions() as session:
        await materials.require_material(session, parent.user, old.id)
        await materials.require_material(session, parent.user, new.id)


@pytest.mark.asyncio
async def test_parent_progress_uses_deadline_month_and_keeps_completed_lessons(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda *args: date(2026, 12, 10))
    parent = Driver(f, "500")
    course, owner = f["primary"], f["users"]["999"]
    async with db_sessions() as session, session.begin():
        lesson = await crm.create_lesson(
            session, owner, course.id, date(2026, 12, 3), None, status="completed"
        )
        internal = await crm.create_lesson(
            session, owner, course.id, date(2026, 12, 4), None, status="completed"
        )
        await materials.create_material(
            session,
            owner,
            course.subject_id,
            "Teacher-only slide title",
            "Private teacher notes",
            [],
            course.id,
            kind="presentation",
            visibility="teacher",
            lesson_id=internal.id,
        )
        h = await crm.create_homework(
            session,
            owner,
            course.subject_id,
            "Cross-month homework",
            "",
            None,
            course_id=course.id,
            due_choice="2026-12-08",
        )
        h.assigned_on = date(2026, 11, 28)
        assert lesson.status == "completed"
    await parent.click(f"j:summary:{course.id}:0")
    text = last_text(parent)
    assert "Состоявшиеся уроки" in text and "03.12" in text and "04.12" in text
    assert "Cross-month homework" in text and "Срок прошёл" in text
    assert "Teacher-only slide title" not in text
    assert "Тема пока не записана" not in text and "Проверочные" not in text
    await parent.click(f"j:summary:{course.id}:-1")
    assert "Cross-month homework" not in last_text(parent)


@pytest.mark.asyncio
async def test_partial_acceptance_without_upload_closes_work_and_updates_family_views(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda *args: date(2026, 11, 30))
    teacher, student, parent = Driver(f, "771"), Driver(f, "100"), Driver(f, "500")
    homework = f["own_hw"]
    async with db_sessions() as session, session.begin():
        await crm.set_homework_deadline(session, teacher.user, homework.id, "2026-11-12")
        await journal.review_assignment(
            session,
            teacher.user,
            homework.id,
            "revision",
            expected_version=0,
            feedback="Переделай второй пункт.",
        )

    await parent.click(f"j:partial:{homework.id}:1")
    async with db_sessions() as session:
        assert (await session.get(Homework, homework.id)).status == "revision"
    await teacher.click(f"c:homework:{homework.id}")
    assert f"j:partial:{homework.id}:1" in links(cast(AsyncMock, teacher.message.answer).await_args)
    await teacher.click(f"j:partial:{homework.id}:1")

    await student.click(f"c:homework:{homework.id}")
    card = cast(AsyncMock, student.message.answer).await_args
    assert "Частично принято" in last_text(student)
    assert "Переделай второй пункт" not in last_text(student)
    assert not any(link.startswith("c:submit:") for link in links(card))
    for section in ("active", "debts", "submitted", "archive"):
        await student.click(f"d:hw:0:{section}:0:0:nearest")
        page = payload(cast(Any, student.message.bot).edit_message_text.await_args)
        assert (homework.title in page) == (section == "archive")
    await parent.click(f"j:summary:{f['primary'].id}:0")
    assert "0 из 1 принято полностью · частично принято: 1" in last_text(parent)
    await parent.click(f"j:revisioncourse:{f['primary'].id}:0")
    assert homework.title not in last_text(parent)

    async with db_sessions() as session, session.begin():
        stored = await session.get(Homework, homework.id)
        assert stored.status == "partial" and stored.accepted_by_id == teacher.user.id
        assert stored.accepted_at
        with pytest.raises(ValueError, match="уже закрыто"):
            await crm.submit_homework(session, student.user, homework.id, "Late upload")
        reviews = (
            await session.scalars(
                select(HomeworkReview)
                .where(HomeworkReview.homework_id == homework.id)
                .order_by(HomeworkReview.version)
            )
        ).all()
        assert [r.decision for r in reviews] == ["revision", "partial"]
        assert reviews[0].feedback == "Переделай второй пункт."

    await teacher.click(f"j:reopen:{homework.id}:2")
    async with db_sessions() as session:
        stored = await session.get(Homework, homework.id)
        assert stored.status == "assigned" and stored.accepted_at is None


@pytest.mark.asyncio
async def test_teacher_can_partially_accept_a_submitted_version_with_feedback(
    db_sessions: Any, modules: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher, student = Driver(f, "771"), Driver(f, "100")
    homework = f["own_hw"]
    async with db_sessions() as session, session.begin():
        submission = await crm.submit_homework(session, student.user, homework.id, "My work")
    await teacher.click(f"c:review:{homework.id}:{submission.id}")
    await teacher.fill({"verdict": "partial", "feedback": "Засчитан первый пункт."})
    await teacher.save()
    async with db_sessions() as session:
        stored = await session.get(Homework, homework.id)
        attempt = await session.get(HomeworkSubmission, submission.id)
        assert stored.status == attempt.status == "partial"
        assert stored.feedback == attempt.feedback == "Засчитан первый пункт."
    await teacher.click(f"j:accept:{homework.id}:2")
    async with db_sessions() as session:
        assert (await session.get(Homework, homework.id)).status == "checked"
        assert (await session.get(HomeworkSubmission, submission.id)).status == "accepted"


@pytest.mark.asyncio
async def test_lesson_material_opens_at_start_and_respects_move_and_cancellation(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher, course = f["teacher"], f["primary"]
    child, parent = f["users"]["100"], f["users"]["500"]
    now = datetime(2026, 12, 28, 7, 59, tzinfo=UTC)
    monkeypatch.setattr(materials, "utcnow", lambda: now)
    async with db_sessions() as session, session.begin():
        lesson = await crm.create_lesson(session, teacher, course.id, date(2026, 12, 28), time(9))
        slides = await materials.create_material(
            session,
            teacher,
            course.subject_id,
            "Слайды урока",
            "Текст",
            [],
            course.id,
            kind="presentation",
            visibility="lesson_start",
            lesson_id=lesson.id,
        )
        private = await materials.create_material(
            session,
            teacher,
            course.subject_id,
            "Ключи",
            "Ответы",
            [],
            course.id,
            kind="presentation",
            visibility="teacher",
            lesson_id=lesson.id,
        )
        await materials.require_material(session, teacher, slides.id)
        for reader in (child, parent):
            with pytest.raises(crm.AccessDenied):
                await materials.require_material(session, reader, slides.id)
        now += timedelta(minutes=1)
        for reader in (child, parent):
            await materials.require_material(session, reader, slides.id)
            with pytest.raises(crm.AccessDenied):
                await materials.require_material(session, reader, private.id)
        await crm.move_lesson(session, teacher, lesson.id, date(2026, 12, 29), time(10))
        with pytest.raises(crm.AccessDenied):
            await materials.require_material(session, parent, slides.id)
        now = datetime(2026, 12, 29, 9, tzinfo=UTC)
        query = await materials.current_query(
            session, child, course.subject_id, lesson_id=lesson.id
        )
        assert [item.id for item in (await session.scalars(query)).all()] == [slides.id]
        lesson.status = "cancelled"
        with pytest.raises(crm.AccessDenied):
            await materials.require_material(session, child, slides.id)


@pytest.mark.asyncio
async def test_advance_upload_selects_lesson_start_by_default(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await teacher_family(db_sessions, modules)
    teacher, course = Driver(f, "771"), f["primary"]
    monkeypatch.setattr(crm, "lesson_has_started", lambda _: False)
    async with db_sessions() as session, session.begin():
        lesson = await crm.create_lesson(
            session, teacher.user, course.id, date(2026, 12, 28), time(9)
        )
    await teacher.click(f"j:lessonmaterial:{lesson.id}")
    await teacher.text("Презентация к уроку")
    await teacher.click("c:pick:0")
    data = await teacher.state.get_data()
    assert data["fields"][data["index"]]["default"] == "lesson_start"
    await teacher.click("c:default")
    await teacher.fill({"day": "__default__", "work": "Картинка на слайде"}, document=True)
    await teacher.save()
    async with db_sessions() as session:
        item = await session.scalar(
            select(SubjectMaterial).where(SubjectMaterial.lesson_id == lesson.id)
        )
        assert item and item.visibility == "lesson_start"
