from __future__ import annotations

import hashlib
import json
from datetime import date, time
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot import Application
from app.content.loader import ContentCatalog
from app.crm import ui
from app.database.crm_models import (
    BillingAccount,
    BillingEntry,
    Course,
    CrmImport,
    GuardianStudent,
    Homework,
    HomeworkAttachment,
    HomeworkSubmission,
    Lesson,
    LessonReport,
    MonthlyPlan,
    ScheduleRule,
    StudentProfile,
    StudentSubject,
    SupervisionNote,
)
from app.database.models import (
    Attempt,
    DailyDelivery,
    PracticeSession,
    Question,
    SkillMastery,
    User,
)
from app.handlers import crm as handlers
from app.services import crm
from app.services.answers import submit_answer
from app.services.crm_import import CrmBundle, import_bundle
from app.services.invitations import InvitationService
from app.services.privacy import delete_student_data
from app.services.sessions import next_question, start_session
from app.services.users import ensure_initial_records, get_user
from tests.test_handlers import fake_callback, fake_message
from tests.test_integration import registry, seed_student, settings

TOPICS = "times_tables,numeral_systems,invariants,algebraic_expressions,python_foundations"


def sample_bundle() -> CrmBundle:
    return CrmBundle.model_validate(
        {
            "source_id": "test-family",
            "people": [
                {"telegram_id": 500, "role": "parent", "name": "Father"},
                {
                    "telegram_id": 100,
                    "role": "student",
                    "name": "Older",
                    "subjects": [
                        {"subject": "math", "modules": TOPICS.split(",")[:-1]},
                        {"subject": "informatics", "modules": ["python_foundations"]},
                    ],
                },
                {
                    "telegram_id": 200,
                    "role": "student",
                    "name": "Younger",
                    "subjects": [
                        {"subject": "math", "modules": ["times_tables"]},
                        {"subject": "programming", "modules": ["python_foundations"]},
                    ],
                },
            ],
            "guardians": [{"parent": 500, "student": 100}, {"parent": 500, "student": 200}],
            "courses": [
                {
                    "key": "info",
                    "student": 100,
                    "subject": "informatics",
                    "teacher": "Teacher",
                    "own": True,
                    "rules": [
                        {
                            "key": "mon",
                            "weekday": 0,
                            "local_start": "09:00",
                            "valid_from": "2026-11-09",
                            "certainty": "tentative",
                        }
                    ],
                    "lessons": [
                        {
                            "key": "first",
                            "date": "2026-11-07",
                            "notes": "First lesson, morning, no exact time",
                        }
                    ],
                },
                {
                    "key": "eng",
                    "student": 100,
                    "subject": "english",
                    "teacher": "Teacher",
                    "own": True,
                    "rules": [
                        {
                            "key": "tue",
                            "weekday": 1,
                            "local_start": "09:00",
                            "valid_from": "2026-11-01",
                        }
                    ],
                    "lessons": [
                        {
                            "key": "held",
                            "rule_key": "tue",
                            "date": "2026-11-03",
                            "local_start": "09:00",
                            "status": "completed",
                        }
                    ],
                },
                {
                    "key": "programming",
                    "student": 200,
                    "subject": "programming",
                    "teacher": "Teacher",
                    "own": True,
                    "rules": [
                        {
                            "key": "tue2",
                            "weekday": 1,
                            "local_start": "19:00",
                            "valid_from": "2026-11-01",
                        }
                    ],
                },
                {
                    "key": "external",
                    "student": 100,
                    "subject": "math",
                    "teacher": "External",
                    "notes": "16:00 or 17:00; not decided",
                    "rules": [
                        {
                            "key": "unknown-time",
                            "weekday": 0,
                            "valid_from": "2026-11-01",
                            "certainty": "tentative",
                        }
                    ],
                },
                {
                    "key": "music",
                    "student": 100,
                    "subject": "music",
                    "teacher": "Music school",
                    "notes": "Need A/B weeks",
                },
            ],
            "homework": [
                {
                    "key": "hw",
                    "student": 100,
                    "subject": "english",
                    "title": "Translate",
                    "description": "Four sentences",
                    "teacher_notes": "PRIVATE_ANSWER_KEY",
                    "assigned_on": "2026-11-03",
                    "source": "Confirmed homework; no deadline",
                }
            ],
            "notes": [
                {"key": "revision", "student": 100, "date": "2026-11-06", "task": "Show homework"},
                {
                    "key": "adult",
                    "student": 100,
                    "date": "2026-11-04",
                    "task": "ADULT_ONLY",
                    "kind": "task",
                    "visibility": "adults",
                },
                {
                    "key": "private",
                    "student": 100,
                    "date": "2026-11-04",
                    "task": "TEACHER_ONLY",
                    "visibility": "teacher",
                },
            ],
            "accounts": [
                {
                    "key": "account",
                    "title": "Family account",
                    "parent": 500,
                    "students": [100, 200],
                    "plans": [
                        {
                            "key": "agreed",
                            "amount": "264",
                            "valid_from": "2026-11-01",
                            "status": "agreed",
                            "description": "Old load",
                        },
                        {
                            "key": "proposed",
                            "amount": "312",
                            "valid_from": "2026-11-01",
                            "status": "proposed",
                            "description": "New load, not agreed",
                        },
                    ],
                    "entries": [
                        {
                            "key": "confirmed",
                            "amount": "36",
                            "occurred_on": "2026-10-30",
                            "kind": "charge",
                            "description": "Confirmed lessons",
                        },
                        {
                            "key": "uncertain",
                            "amount": "12",
                            "occurred_on": "2026-10-31",
                            "kind": "charge",
                            "status": "pending",
                            "description": "Check lesson actually happened",
                        },
                    ],
                }
            ],
        }
    )


@pytest.fixture(scope="module")
def modules() -> Any:
    return registry(with_numeral=True, with_invariants=True, with_algebra=True, with_python=True)


async def seed_family(maker: async_sessionmaker[AsyncSession], modules: Any) -> dict[str, Any]:
    configured = settings().model_copy(update={"enabled_topic_ids": TOPICS})
    await seed_student(maker, 100)
    await seed_student(maker, 200)
    other = await seed_student(maker, 300)
    async with maker() as session, session.begin():
        await import_bundle(session, configured, sample_bundle())
        admin = await get_user(session, 999)
        assert admin
        await crm.link_parent(session, admin, other.id, 600, "Other father")
        students = await crm.visible_students(session, admin)
        await crm.materialize_lessons(
            session, [s.student_id for s in students], date(2026, 11, 1), date(2026, 11, 30)
        )
    async with maker() as session:
        actors = {str(n): await get_user(session, n) for n in [100, 200, 300, 500, 600, 999]}
        course = await session.scalar(select(Course).where(Course.source_key == "test-family:eng"))
        assert course is not None
        homework = await session.scalar(select(Homework))
        account = await session.scalar(select(BillingAccount))
        lesson = await session.scalar(
            select(Lesson).where(
                Lesson.course_id == course.id, Lesson.scheduled_date == date(2026, 11, 10)
            )
        )
        assert course and homework and account and lesson
        subjects = {
            (ss.student_id, ss.subject_code): ss.id
            for ss in (await session.scalars(select(StudentSubject))).all()
        }
    app = Application(
        configured,
        maker,
        modules,
        ContentCatalog(Path(__file__).parents[1] / "app/content/core/strings.yaml"),
        InvitationService(configured.bot_token, configured.bot_username),
    )
    return dict(
        app=app,
        users=actors,
        course=course,
        homework=homework,
        account=account,
        lesson=lesson,
        subjects=subjects,
    )


async def history_fingerprint(session: AsyncSession) -> str:
    result = []
    for model in (Attempt, SkillMastery, PracticeSession, Question, DailyDelivery):
        rows = (await session.execute(select(model.__table__).order_by(model.id))).mappings().all()
        result.append([model.__tablename__, [dict(row) for row in rows]])
    return hashlib.sha256(json.dumps(result, default=str, sort_keys=True).encode()).hexdigest()


@pytest.mark.asyncio
async def test_import_and_navigation_preserve_every_module_history(
    db_sessions: Any, modules: Any
) -> None:
    student = await seed_student(db_sessions)
    async with db_sessions() as session, session.begin():
        stored = await session.get(User, student.id)
        assert stored
        for topic_id in TOPICS.split(","):
            stored.selected_topic_id = topic_id
            mode = modules.get(topic_id).practice_modes()[0].mode_id
            practice = await start_session(session, modules, stored, mode, "practice")
            question = await next_question(session, modules, practice)
            assert question
            option = next(
                i for i, o in enumerate(question.options) if o["value"] == question.correct_answer
            )
            await submit_answer(session, modules, stored, question.public_id, option)
        stored.selected_topic_id = "python_foundations"
        practice = await start_session(session, modules, stored, "quick", "practice")
        await next_question(session, modules, practice)
        before = await history_fingerprint(session)
    configured = settings().model_copy(update={"enabled_topic_ids": TOPICS})
    async with db_sessions() as session, session.begin():
        await ensure_initial_records(session, configured)
        assert await import_bundle(session, configured, sample_bundle())
        assert await history_fingerprint(session) == before
        user = await session.get(User, student.id)
        assert user and user.selected_topic_id == "python_foundations"
        subjects = (
            await session.scalars(
                select(StudentSubject).where(StudentSubject.student_id == student.id)
            )
        ).all()
        assert "programming" not in {s.subject_code for s in subjects}
        math = next(s for s in subjects if s.subject_code == "math")
        info = next(s for s in subjects if s.subject_code == "informatics")
        await crm.set_module(session, user, math.id, "times_tables")
        await crm.set_module(session, user, info.id, "python_foundations")
        assert await history_fingerprint(session) == before
        await crm.bootstrap_workspaces(session, configured.default_timezone)
        assert (
            await session.scalar(
                select(func.count(StudentSubject.id)).where(
                    StudentSubject.student_id == student.id,
                    StudentSubject.subject_code == "programming",
                )
            )
            == 0
        )
        profile = await session.get(StudentProfile, student.id)
        assert profile
        profile.name = "Manually corrected name"
        assert not await import_bundle(session, configured, sample_bundle())
        assert profile.name == "Manually corrected name"
        assert await session.scalar(select(func.count(CrmImport.source_id))) == 1


@pytest.mark.asyncio
async def test_family_authorization_and_no_finances_for_children(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    child, sibling, foreign, parent, other, admin = (
        f["users"][str(n)] for n in [100, 200, 300, 500, 600, 999]
    )
    async with db_sessions() as session:
        assert {s.student_id for s in await crm.visible_students(session, parent)} == {
            child.id,
            sibling.id,
        }
        assert {s.student_id for s in await crm.visible_students(session, child)} == {child.id}
        for actor in [child, sibling, other]:
            with pytest.raises(crm.AccessDenied):
                await crm.require_homework(
                    session, actor, f["homework"].id
                ) if actor != child else await crm.require_student(session, actor, sibling.id)
        for actor in [child, sibling, other]:
            with pytest.raises(crm.AccessDenied):
                await crm.require_account(session, actor, f["account"].id)
        with pytest.raises(crm.AccessDenied):
            await crm.require_student(session, parent, foreign.id)
        assert await crm.require_account(session, parent, f["account"].id)
        for actor in [parent, child]:
            with pytest.raises(crm.AccessDenied):
                await crm.move_lesson(session, actor, f["lesson"].id, date(2026, 11, 11), time(10))
        assert len(await crm.visible_students(session, admin)) == 3


@pytest.mark.asyncio
async def test_recurring_schedule_exceptions_and_unconfirmed_slots(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    admin = f["users"]["999"]
    async with db_sessions() as session, session.begin():
        lessons = await crm.list_lessons(session, admin, date(2026, 11, 1), date(2026, 11, 30))
        info = [v.lesson for v in lessons if v.course.source_key == "test-family:info"]
        assert [item.scheduled_date for item in info] == [
            date(2026, 11, d) for d in [7, 9, 16, 23, 30]
        ]
        assert info[0].local_start is None
        assert all(item.certainty == "tentative" for item in info[1:])
        assert all(
            v.lesson.local_start is None for v in lessons if v.course.teacher_name == "External"
        )
        count = await session.scalar(select(func.count(Lesson.id)))
        await crm.materialize_lessons(
            session,
            [f["users"]["100"].id, f["users"]["200"].id],
            date(2026, 11, 1),
            date(2026, 11, 30),
        )
        assert await session.scalar(select(func.count(Lesson.id))) == count
        target = f["lesson"]
        await crm.move_lesson(session, admin, target.id, date(2026, 11, 11), time(10))
        await crm.materialize_lessons(
            session, [f["users"]["100"].id], date(2026, 11, 1), date(2026, 11, 30)
        )
        await session.flush()
        moved = await session.get(Lesson, target.id)
        assert (
            moved
            and moved.scheduled_date == date(2026, 11, 11)
            and moved.original_date == date(2026, 11, 10)
        )
        assert (
            await session.scalar(
                select(func.count(Lesson.id)).where(
                    Lesson.course_id == target.course_id,
                    Lesson.scheduled_date == date(2026, 11, 10),
                )
            )
            == 0
        )
        await crm.replace_rule(
            session,
            admin,
            f["course"].id,
            weekday=4,
            local_start=time(12),
            valid_from=date(2026, 11, 16),
            interval_weeks=2,
        )
        fresh = await crm.list_lessons(session, admin, date(2026, 11, 16), date(2026, 12, 6))
        assert [
            v.lesson.scheduled_date
            for v in fresh
            if v.course.id == f["course"].id and v.lesson.status == "planned"
        ] == [date(2026, 11, 20), date(2026, 12, 4)]
        held = await session.scalar(select(Lesson).where(Lesson.source_key == "test-family:held"))
        assert held and held.status == "completed"


def test_alternating_weeks_and_dst() -> None:
    rule = ScheduleRule(
        weekday=0, valid_from=date(2026, 11, 4), interval_weeks=2, certainty="confirmed"
    )
    assert crm.rule_dates(rule, date(2026, 11, 1), date(2026, 11, 30)) == [
        date(2026, 11, 16),
        date(2026, 11, 30),
    ]
    rule.valid_until = date(2026, 11, 20)
    assert crm.rule_dates(rule, date(2026, 11, 1), date(2026, 11, 30)) == [date(2026, 11, 16)]
    rule.certainty = "unscheduled"
    assert crm.rule_dates(rule, date(2026, 11, 1), date(2026, 11, 30)) == []
    with pytest.raises(ValueError, match="перевода часов"):
        crm.validate_local_time(date(2026, 3, 29), time(2, 30), "Europe/Podgorica")
    crm.validate_local_time(date(2026, 3, 29), None, "Europe/Podgorica")


@pytest.mark.asyncio
async def test_participant_reports_do_not_confirm_attendance_or_create_charges(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    async with db_sessions() as session, session.begin():
        count = await session.scalar(select(func.count(BillingEntry.id)))
        await crm.report_lesson(session, f["users"]["100"], f["lesson"].id, "completed")
        await crm.report_lesson(session, f["users"]["500"], f["lesson"].id, "cancelled")
        lesson = await session.get(Lesson, f["lesson"].id)
        assert lesson and lesson.status == "planned"
        await crm.report_lesson(session, f["users"]["999"], lesson.id, "completed")
        assert lesson.status == "completed"
        assert await session.scalar(select(func.count(LessonReport.id))) == 3
        assert await session.scalar(select(func.count(BillingEntry.id))) == count
        with pytest.raises(ValueError):
            await crm.move_lesson(
                session, f["users"]["999"], lesson.id, date(2026, 11, 12), time(9)
            )


@pytest.mark.asyncio
async def test_homework_files_resubmission_review_and_missing_deadline(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    child, parent, admin = (f["users"][str(n)] for n in [100, 500, 999])
    h = f["homework"]
    async with db_sessions() as session, session.begin():
        assert h.due_date is None
        with pytest.raises(crm.AccessDenied):
            await crm.submit_homework(session, parent, h.id, "Pretend child did it")
        with pytest.raises(ValueError):
            await crm.submit_homework(session, child, h.id, "")
        first = await crm.submit_homework(
            session, child, h.id, "Attempt one", [dict(file_id="photo1", kind="photo", filename="")]
        )
        await crm.review_homework(session, admin, h.id, first.id, False, "Fix tense")
        second = await crm.submit_homework(
            session,
            child,
            h.id,
            "Corrected",
            [dict(file_id="doc1", kind="document", filename="answer.py")],
        )
        with pytest.raises(ValueError, match="старая"):
            await crm.review_homework(session, admin, h.id, first.id, True, "stale review")
        await crm.review_homework(session, admin, h.id, second.id, True, "Accepted")
        stored = await session.get(Homework, h.id)
        assert stored and stored.status == "checked" and stored.due_date is None
        assert await session.scalar(select(func.count(HomeworkAttachment.id))) == 2
        assert first.feedback == "Fix tense" and second.reviewed_by_id == admin.id
        with pytest.raises(ValueError, match="закрыто"):
            await crm.submit_homework(session, child, h.id, "another")


@pytest.mark.asyncio
async def test_fixed_billing_pending_items_and_idempotent_months(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    parent, admin = (f["users"][str(n)] for n in [500, 999])
    async with db_sessions() as session, session.begin():
        totals = await crm.account_totals(session, parent, f["account"].id)
        assert totals == {
            "balance": Decimal(36),
            "pending_charge": Decimal(12),
            "pending_payment": Decimal(0),
        }
        proposed = await session.scalar(select(MonthlyPlan).where(MonthlyPlan.status == "proposed"))
        assert proposed
        with pytest.raises(ValueError):
            await crm.charge_month(session, admin, proposed.id, date(2026, 11, 1))
        payment = await crm.add_billing_entry(
            session, parent, f["account"].id, "payment", Decimal(48), date(2026, 11, 4), "Transfer"
        )
        assert payment.status == "pending"
        assert (await crm.account_totals(session, parent, f["account"].id))["balance"] == 36
        with pytest.raises(crm.AccessDenied):
            await crm.set_entry_status(session, parent, payment.id, "confirmed")
        await crm.set_entry_status(session, admin, payment.id, "confirmed")
        assert (await crm.account_totals(session, parent, f["account"].id))["balance"] == -12
        await crm.agree_plan(session, parent, proposed.id)
        first = await crm.charge_month(session, admin, proposed.id, date(2026, 11, 1))
        again = await crm.charge_month(session, admin, proposed.id, date(2026, 11, 1))
        assert first.id == again.id and first.amount == Decimal(312)
        await crm.set_entry_status(session, admin, first.id, "void")
        replacement = await crm.charge_month(session, admin, proposed.id, date(2026, 11, 1))
        assert replacement.id != first.id
        assert (await crm.account_totals(session, parent, f["account"].id))["balance"] == 300


@pytest.mark.parametrize("value", ["nan", "Infinity", "-1", "0", "1.001", "1000000000", "abc"])
def test_money_rejects_ambiguous_or_invalid_amounts(value: str) -> None:
    with pytest.raises(ValueError):
        crm.money_amount(value)


@pytest.mark.asyncio
async def test_views_hide_answer_keys_and_private_notes_and_escape_input(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda timezone, now=None: date(2026, 11, 4))
    async with db_sessions() as session:
        for role in ["100", "500", "999"]:
            user = f["users"][role]
            message = fake_message(user.telegram_user_id)
            await ui.homework_page(message, session, user, f["homework"].id)
            text = "\n".join(
                str(c.args[0]) for c in cast(AsyncMock, message.answer).await_args_list
            )
            assert ("PRIVATE_ANSWER_KEY" in text) == (role == "999")
            cast(AsyncMock, message.answer).reset_mock()
            await ui.notes_page(message, session, user, f["users"]["100"].id)
            rendered = " ".join(
                c.kwargs["rich_message"].html
                for c in cast(Any, message.bot).send_rich_message.await_args_list
            )
            assert ("ADULT_ONLY" in rendered) == (role != "100")
            assert ("TEACHER_ONLY" in rendered) == (role == "999")
        note = await session.scalar(
            select(SupervisionNote).where(SupervisionNote.visibility == "teacher")
        )
        assert note
        with pytest.raises(crm.AccessDenied):
            await ui.note_page(fake_message(500), session, f["users"]["500"], note.id)
    message = fake_message(100)
    await ui.send_page(message, ui.escaped_text("<&" * 6000))
    for call in cast(AsyncMock, message.answer).await_args_list:
        assert len(call.args[0]) <= 3500 and "<" not in call.args[0]


@pytest.mark.asyncio
async def test_navigation_views_and_denied_forged_callbacks(
    db_sessions: Any, modules: Any, monkeypatch: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    monkeypatch.setattr(crm, "local_today", lambda timezone, now=None: date(2026, 11, 4))
    for role in ["100", "500", "999"]:
        user = f["users"][role]
        message = fake_message(user.telegram_user_id)
        state = FSMContext(
            MemoryStorage(),
            StorageKey(bot_id=1, chat_id=user.telegram_user_id, user_id=user.telegram_user_id),
        )
        student_id = f["users"]["100"].id
        subject_id = f["subjects"][(student_id, "math")]
        paths = [
            "c:home",
            "c:students:0",
            f"c:student:{student_id}",
            f"c:subjects:{student_id}",
            f"c:subject:{subject_id}",
            "c:week:0:0:0",
            f"c:lesson:{f['lesson'].id}",
            f"c:course:{f['course'].id}",
            "c:hwlist:0:0:0",
            f"c:homework:{f['homework'].id}",
            f"c:files:{f['homework'].id}:0",
            f"c:notes:{student_id}:0",
        ]
        if role != "100":
            paths += [
                "c:accounts",
                f"c:account:{f['account'].id}:0",
                f"c:moduleprogress:{subject_id}:0",
            ]
        if role == "100":
            paths += [f"c:module:{subject_id}:0"]
        if role == "999":
            paths += ["c:ownweek:0:0:0", f"c:modules:{subject_id}"]
        for path in paths:
            await handlers.navigate(
                fake_callback(message, path, user.telegram_user_id), f["app"], state
            )
        for call in cast(AsyncMock, message.answer).await_args_list:
            assert len(str(call.args[0])) <= 4096
            markup = call.kwargs.get("reply_markup")
            if markup and hasattr(markup, "inline_keyboard"):
                assert all(
                    len(b.callback_data.encode()) <= 64
                    for row in markup.inline_keyboard
                    for b in row
                    if b.callback_data
                )
    parent = f["users"]["500"]
    msg = fake_message(500)
    state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=500, user_id=500))
    for path in [
        f"c:student:{f['users']['300'].id}",
        f"c:rule:{f['course'].id}",
        f"c:review:{f['homework'].id}:999",
        f"c:module:{subject_id}:0",
    ]:
        await handlers.navigate(fake_callback(msg, path, parent.telegram_user_id), f["app"], state)
    assert await state.get_state() is None


@pytest.mark.asyncio
async def test_deleting_student_cascades_crm_work_but_preserves_sibling_progress(
    db_sessions: Any, modules: Any
) -> None:
    f = await seed_family(db_sessions, modules)
    async with db_sessions() as session, session.begin():
        child = await session.get(User, f["users"]["100"].id)
        assert child
        await crm.submit_homework(session, child, f["homework"].id, "work")
        await delete_student_data(session, child)
        assert await session.get(StudentProfile, child.id) is None
        assert await session.get(Homework, f["homework"].id) is None
        assert await session.scalar(select(func.count(HomeworkSubmission.id))) == 0
        assert await session.get(StudentProfile, f["users"]["200"].id)
        assert await session.get(GuardianStudent, (f["users"]["500"].id, f["users"]["200"].id))
