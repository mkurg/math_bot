from aiogram import Router

from app.handlers import (
    admin,
    crm,
    daily,
    learning,
    menu,
    practice,
    privacy,
    progress,
    questions,
    settings,
    start,
    tests,
)
from app.handlers.study_guard import StudyGuard


def build_router() -> Router:
    router = Router(name="root")
    for study in (daily, practice, tests, learning, questions, progress, settings):
        study.router.message.middleware(StudyGuard())
        study.router.callback_query.middleware(StudyGuard())
    for child in (
        start.router,
        crm.router,
        daily.router,
        practice.router,
        tests.router,
        learning.router,
        questions.router,
        progress.router,
        settings.router,
        privacy.router,
        admin.router,
        menu.router,
    ):
        router.include_router(child)
    return router
