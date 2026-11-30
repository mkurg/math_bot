"""Idempotent, transactional journal import. Media must already be in Telegram."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.crm_models import CourseTopic, SubjectMaterial
from app.database.models import User
from app.services import crm, journal, materials


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_key: str = Field(min_length=1, max_length=200)
    course_id: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=12000)


class Attachment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: str = Field(min_length=1, max_length=512)
    filename: str = Field(default="", max_length=256)
    kind: str = "document"


class MaterialEntry(Entry):
    kind: str = "presentation"
    visibility: str = "family"
    material_date: date | None = None
    lesson_id: int | None = None
    attachments: list[Attachment] = Field(default_factory=list, max_length=20)


class TopicEntry(Entry):
    planned_date: date | None = None
    position: int = Field(default=0, ge=0, le=5000)


class JournalBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    materials: list[MaterialEntry] = Field(default_factory=list)
    topics: list[TopicEntry] = Field(default_factory=list)


async def import_bundle(
    session: AsyncSession, actor: User, bundle: JournalBundle
) -> dict[str, int]:
    crm.require_admin(actor)
    keys = [m.source_key for m in bundle.materials] + [t.source_key for t in bundle.topics]
    if len(set(keys)) != len(keys):
        raise ValueError("Источники в пакете должны быть уникальны.")
    result = {"materials_added": 0, "topics_added": 0, "already_present": 0}
    for m in bundle.materials:
        course = await crm.require_course(session, actor, m.course_id)
        old = await session.scalar(
            select(SubjectMaterial).where(SubjectMaterial.source_key == m.source_key)
        )
        if old:
            if old.course_id != m.course_id:
                raise ValueError("Источник материала уже связан с другим курсом.")
            result["already_present"] += 1
            continue
        await materials.create_material(
            session,
            actor,
            course.subject_id,
            m.title,
            m.description,
            [a.model_dump() for a in m.attachments],
            course.id,
            kind=m.kind,
            visibility=m.visibility,
            material_date=m.material_date,
            lesson_id=m.lesson_id,
            source_key=m.source_key,
        )
        result["materials_added"] += 1
    for t in bundle.topics:
        await crm.require_course(session, actor, t.course_id)
        old_topic = await session.scalar(
            select(CourseTopic).where(CourseTopic.source_key == t.source_key)
        )
        if old_topic:
            if old_topic.course_id != t.course_id:
                raise ValueError("Источник темы уже связан с другим курсом.")
            result["already_present"] += 1
            continue
        topic = await journal.save_topic(
            session, actor, t.course_id, t.title, t.description, t.planned_date
        )
        topic.source_key, topic.position = t.source_key, t.position
        result["topics_added"] += 1
    await session.flush()
    return result
