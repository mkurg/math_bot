# Teacher and Family Learning Bot

Students start with **Мои ближайшие задания**, a full-width button and a deadline-sorted
to-do list. Deadlines are resolved from linked/moved lessons before sorting and paging;
submitted work has a separate tab. Materials and submission actions are available directly
from each list entry. The owner also has **Все уроки сегодня** for both children's full day,
with contact links. Personal lessons retain their separate buttons. Calendars label A/B
weeks using `CALENDAR_WEEK_A_START` (default 2026-11-09, week A); changing a week changes
the label with it. This label does not alter any recurrence or lesson data.

**Предмет → Материалы** holds reusable books, links, text and attachments independently
of homework or due dates. The owner manages shared subject resources, teachers manage
their own course resources, and children/parents can read resources for their subjects.
Teachers with family homework read access can also read other course resources. Files
remain Telegram file IDs; the application never downloads them. Removing a material
archives its entry. Subjects with remaining materials stay accessible after course archival.

Subject cards and course cards now include **Что прошли**, **Программа**, **Итоги месяца**
and **Проверочные**. A teacher records actual lesson outcomes separately from a planned
topic or presentation. Outcomes retain the date taught, observations and the next step.
Program topics are explicitly linked as started or covered; calendar dates never mark
them complete. Summaries count assignments issued in the selected month, with their
current acceptance state. Different teachers' courses have separate histories and plans.

**Принять** closes homework directly, including work checked orally or in private chat;
uploading to the bot is optional. Acceptance records the teacher and time. Revision,
reopening, cancellation reasons and grades have append-only history. Versioned buttons
reject stale decisions, including after a new student upload. **Ревизия** lists unresolved
work without assuming that a missing acceptance means the child did not do it. Existing
supervision notes hold revision conclusions independently of assignment acceptance.

Assessments reuse assignment files, deadlines, acceptance and correction. They add
covered topics, classroom/home mode, optional Russian 2–5 grades and optional point scores.
Classroom assessments appear in their lesson without acquiring a homework deadline.
Retakes link to the previous work without replacing its results. Grades and acceptance
are independent.

Materials can be categorized, dated and attached to lessons. Upload files directly to
the bot's private chat: no channel is required. Family and teacher-only access applies
to lists, direct cards, search and file delivery. A newer private version does not hide
the last family-visible version. Replacement files retain the previous version.

Approved teaching metadata can be imported transactionally and idempotently with:

```bash
python -m scripts.import_journal /secure/path/journal.json
python -m scripts.import_journal /secure/path/journal.json --apply
```

The first command previews and rolls back its transaction. `JournalBundle` in
`app/services/journal_import.py` defines the format. Files must already have Telegram
file IDs; importing metadata never sends messages or downloads media. Repeat imports
preserve subsequent manual edits. Keep personal bundles and file-ID caches outside Git.
The journal migration is additive. Roll back with the prior application image while
retaining the schema and new records; its downgrade is deliberately blocked.

Live lesson theory and questions reuse the student's rendered HTML, including Python code
and formatted answer options; interactive buttons are represented by bracketed labels.
Persisted snapshots retain their format, and long HTML is split into balanced chunks that
preserve indentation and entities. Reconnecting replays the saved screen without raw tags.

The main menu is a personal school workspace: today's lessons, weekly planning, homework,
subjects, attendance reports, supervision notes, and family billing. Parents see only
their linked children and their own billing account. Students see their own learning data;
answer keys and private teacher notes are restricted to the teacher.

Learning modules are nested inside subjects. A shared Python module can appear under
Programming for one child and Informatics for another. Module IDs, student IDs, mastery,
answers and test results retain their original identities. Switching modules does not
delete history; daily questions are independent per student, module and local date.

Use `/menu`, `/schedule`, `/next`, `/homework`, and `/subjects`. The teacher can add students
and link parents from a student card. Add courses and recurring slots inside a subject;
each slot can be weekly or fortnightly. A single moved lesson keeps its original occurrence
identity. Unknown times and tentative schedules are displayed explicitly. Participant
attendance reports remain separate from the teacher's confirmed lesson status.

Homework accepts text, photos, documents, audio, video, voice/video messages and animations
using Telegram file IDs, without storing media
copies on the application server. Submissions and teacher reviews are versioned. Teacher
answer keys stay private. Ordinary homework is checked by the teacher; the existing
learning modules keep their deterministic automatic answer checks.

New homework added from a future lesson defaults to that lesson; during or after a
lesson it defaults to the next lesson in its course. Dated buttons save the displayed
lesson directly, including when changing a deadline. The confirmation screen has
**Изменить срок**; both creation and later edits offer upcoming lessons, a manual date
and **Без срока**. A lesson-linked deadline follows that lesson when it moves. For
ad-hoc courses without a next lesson, homework stays marked **К следующему уроку**
and resolves to the first subsequently scheduled lesson. Existing homework deadlines
are preserved during upgrades; a deadline tied to a completed lesson stays overdue.

Billing separates agreed monthly plans, proposed plans, confirmed ledger entries and
pending payment reports. Attendance does not generate charges. Charging a month requires
an explicit action and cannot duplicate a charge for the same family and month.

CRM schedules, recurring slots, homework lists, supervision notes and billing summaries
use native Telegram Rich Message tables (`sendRichMessage`, compact Rich HTML tables).
Owners and teachers have **Сегодня** and **Мои занятия на неделю** at the top of the root
keyboard. The owner's day includes completed/past lessons by default. The personal week
is one chronological table across both children, with no child picker and a strict course
teacher filter. It includes attendance, assignment presence and teacher acceptance (including
partial acceptance). Lesson homework and its counters select tasks by their effective
deadline, independently of the lesson where the task was created. Cancelled assignments
do not count. Teachers can separately inspect issued tasks under the lesson's history.
**Мои курсы** also filters ownership for admins; the general course/lesson creation tools
retain full admin access. Students without an owned active course do not clutter personal
calendars. Teachers otherwise start with current/upcoming lessons; parents see both
children's day in separate blocks. Past lessons remain available through **Прошедшие
сегодня** and **Вчера**. The separate **Расписание** button selects a child
and shows seven daily summary rows. School periods are collapsed behind a button;
opening a day provides named lesson buttons and bounded pages. Day, child, week,
school and homework filters edit the existing message with `editMessageText`, including
the plain-text fallback. Missing/deleted messages get a replacement; unchanged views
do not create duplicates. Lesson cards put attendance, homework and moving first;
other actions and history are under **Подробнее и другие действия**.
Students open **Мои ближайшие домашки** directly from `/start` or the first root button.
Their default view groups today's, tomorrow's and later deadlines; overdue assigned or
revision work lives in **Долги** with a count. Undated work comes last. Pages fit the
actual Telegram message limits instead of a fixed five-row cutoff. Cards and attachment
downloads retain the originating page, tab and sort. Past lesson cards are labelled
**История** and link to the next lesson of the same course and its due homework. These
shortcuts resolve again when clicked, so old messages cannot pin an outdated target.
On Sundays with no remaining lessons, the default family week opens the following week;
explicit previous/current-week navigation remains available. Student cards identify the teacher, deadline
and attachment-only conditions (including photos and images sent as documents).
Uploads show a draft preview and one **Отправить учителю** confirmation; only a successful
database save says the work was sent. Draft-specific buttons reject stale confirmations.
Submitted work and an archive remain separate tabs. New assignments send no notifications.
Payments show confirmed current-month charges, payments received that month, and the
overall balance (including earlier months); pending sums remain separate. The full
ledger and plan controls remain accessible through the account's history/conditions.
Long account and course notes are collapsible. Older calendar message buttons and
commands route into the compact workspace as well.
A regular-message fallback handles API deployments without Rich Message support.
Timezones remain stored and are used for date calculations and submission timestamps,
but are hidden in the family interface and inherited automatically in creation forms.

To stop a course, open its card and select **Убрать курс из расписания**. Confirming
archives the course, stops recurring lesson generation and removes existing occurrences
from calendars. Records, rules, submissions and learning progress remain intact.
Teachers can reopen it through **Предмет → Архив курсов → Вернуть курс в расписание**.
External teachers' courses can be entered by the owner without a Telegram account.
To grant a teacher their own workspace, open **Курс → Доступ преподавателя**, enter
their numeric Telegram ID and name, and confirm. They can then open `/start` and use
**Добавить занятие**, manage single or recurring lessons, enter topics and attendance,
and assign/review homework within assigned courses. Repeat for each course; skipping
the Telegram ID revokes access to that course. Only the owner can grant access, manage
students, modules, family supervision and payments. Assigned courses are directly available
through **Мои курсы**. By default teachers see only their
own homework. A per-child `TeacherScheduleAccess.can_read_homework` grant also permits
reading that child's other assignments, materials, submissions and feedback, including
homework without a course. This never grants editing, answer keys or payments. Schedule
read access remains independent. School periods can store `lesson_number` without a
clock time; calendars retain their order and show **урок N**.

## CRM data import and upgrades

Run Alembic migrations before starting the updated application. Existing student workspaces
are backfilled at startup from their selected and historical modules without changing the
learning tables. Reviewed initial records can be imported using:

```bash
python -m scripts.import_crm /secure/path/records.json
```

The validated schema is `CrmBundle` in `app/services/crm_import.py`. The import is transactional
and idempotent by source ID and fingerprint; a repeated import preserves subsequent manual
edits. Proposed fees, uncertain lessons and planned reviews retain those states. The importer
does not send messages. New provisioned students start with training reminders disabled.
Keep personal import files outside Git and the image build context.

Before a production upgrade, make a PostgreSQL backup, restore it into an isolated database,
test the migration and import there, and compare the original learning rows. Stop the old
bot briefly for the final consistent backup and baseline:

```bash
python -m scripts.verify_learning_history --write-baseline /secure/path/baseline.json
alembic upgrade head
python -m scripts.import_crm /secure/path/records.json
python -m scripts.verify_learning_history --verify /secure/path/baseline.json
```

Keep the previous image for an application rollback. Keep the additive CRM schema on an
application rollback; downgrading removes the new administrative records and is blocked
while parent accounts exist. The original practice and mastery tables are never dropped
by the CRM migration. Verify polling and container logs after starting the release.

## Existing learning modules

A private, invitation-only Telegram bot with five isolated learning modules:

- **Times Tables** — a fully Russian multiplication and related exact-division experience for factors 1 through 10;
- **Numeral Systems and Data Representation** — binary, octal, decimal, hexadecimal, bits, bytes, RGB, ASCII, and interpretation, with three progressive difficulty tiers;
- **Invariants — What Refuses to Change?** — an eight-part theory sequence and adaptive practice on parity, remainders, checking every allowed move, impossibility proofs, reachability constructions, evidence versus proof, stronger invariants, and the odd part of a number.
- **Скобки, распределительный закон и подобные слагаемые** — полностью русская последовательность теории и адаптивной практики: части выражения, знаки перед скобками, распределение множителя, коэффициенты, подобные слагаемые и многошаговое упрощение.
- **Основы Python и игра Fighting** — русскоязычный маршрут от выполнения первых строк до девяти игровых лабораторных работ и самостоятельной доработки критического удара. Вопросы показывают полный фрагмент кода. Адаптивная практика идёт от простого к сложному; кнопка «Проверить этот шаг» использует задания выбранного урока. В «Практике Python» → «Все задания» можно открыть все 53 темы и три типа задач каждой темы, включая ещё не пройденные.

Each student can access multiple modules through their subjects. The last opened module
provides the context for the existing practice menus. The teacher sees students across
modules and can manage access without mixing historical topic data.
To try assignments on the teacher's own Telegram account, open `/admin` → **🧪 Мои задания**
and choose a module. The teacher keeps the admin role; their attempts and mastery are stored
separately from students. Use the **👩‍🏫 Инструменты учителя** button or `/admin` to return.

Long multiple-choice answers are printed in full below the question and selected with compact A/B/C/D buttons, avoiding Telegram's non-wrapping button-label limit. Numeral-systems Tier 1 teaches foundations without decimal conversion drills, Tier 2 uses small single-group binary↔octal/hexadecimal mappings, and Tier 3 retains the original complete difficulty.

The project targets Python 3.14, aiogram 3, PostgreSQL, async SQLAlchemy, Alembic, Pillow, and Docker Compose. It uses long polling, so no public domain, webhook, or TLS certificate is needed.

## Quick start

1. Create a bot with [BotFather](https://t.me/BotFather), keep the token private, and note the bot username.
2. Send any message to the bot, then obtain the teacher’s numeric Telegram ID from `https://api.telegram.org/bot<TOKEN>/getUpdates` in the returned message’s `from.id` field. Delete the token from browser history afterward.
3. Configure the application:

```bash
cp .env.example .env
chmod 600 .env
```

Fill every secret or identity field. Generate a strong database password, for example with `openssl rand -hex 24`. `ADMIN_TELEGRAM_ID` must be the one teacher account.

4. Build the database, run the migration, and start the bot:

```bash
docker compose up -d db
docker compose run --rm bot alembic upgrade head
docker compose up -d --build bot
docker compose ps
docker compose logs --tail=100 bot
```

The normal bot container also runs `alembic upgrade head` before polling, making restarts safe. The explicit migration command above makes the schema step visible during first setup.

Open `/admin` as the configured teacher, select **Invite link**, and generate the first invitation. Students join only through that deep link. Open a student’s detail page to change the active learning module, reminder schedule, or paused/active state.

## Environment variables

- `BOT_TOKEN`: required BotFather token; secret.
- `BOT_USERNAME`: bot username without `@`.
- `ADMIN_TELEGRAM_ID`: positive numeric ID of the single teacher.
- `POSTGRES_PASSWORD`: strong database password used by Compose; secret.
- `DATABASE_URL`: async PostgreSQL URL. Compose supplies its internal URL to the bot.
- `DEFAULT_TIMEZONE`: IANA timezone, normally `Europe/Zurich`.
- `DEFAULT_REMINDER_HOUR`: whole hour from 07 through 20.
- `DEFAULT_REMINDER_DAYS`: `DAILY`, `WEEKDAYS`, `MWF`, or `OFF`.
- `ENABLED_TOPIC_IDS`: comma-separated topic IDs; production uses `times_tables,numeral_systems,invariants,algebraic_expressions,python_foundations`.
- `DEFAULT_TOPIC_ID`: must be included in the enabled list.
- `APP_ENV`: `development`, `test`, or `production`.
- `LOG_LEVEL`: standard logging level such as `INFO`.

The application refuses to start with invalid secrets, identity, timezone, topic, content, database, or migration state. `.env` and `metadata.py` are excluded from Git and Docker build contexts.

## Local development and tests

Use Python 3.14 and a PostgreSQL test database:

```bash
python3.14 -m venv .venv
.venv/bin/pip install -e '.[dev]'
docker run --rm -d --name times-bot-test-db \
  -e POSTGRES_PASSWORD=test -e POSTGRES_USER=mathbot -e POSTGRES_DB=mathbot \
  -p 55432:5432 postgres:17.9-alpine
export TEST_DATABASE_URL=postgresql+asyncpg://mathbot:test@127.0.0.1:55432/mathbot
```

Run the complete quality suite:

```bash
ruff check .
ruff format --check .
mypy app tests
pytest
python scripts/validate_topics.py
python scripts/validate_content.py
```

Verify an empty database migration and model alignment:

```bash
alembic upgrade head
alembic check
```

Regenerate deterministic assets with:

```bash
python scripts/generate_times_table_images.py
```

Numeral-systems diagrams and RGB swatches are rendered deterministically from reviewed payloads when they are sent; no runtime AI or downloaded media is used.

## Operations

Follow logs without printing environment variables:

```bash
docker compose logs -f --tail=100 bot
```

Create a PostgreSQL backup:

```bash
docker compose exec -T db pg_dump -U mathbot -Fc mathbot > mathbot.backup
```

Restore into an empty database during maintenance:

```bash
docker compose stop bot
docker compose exec -T db dropdb -U mathbot --if-exists mathbot
docker compose exec -T db createdb -U mathbot mathbot
docker compose exec -T db pg_restore -U mathbot -d mathbot --clean --if-exists < mathbot.backup
docker compose up -d bot
```

Deploy updates from GitHub:

```bash
git pull --ff-only
docker compose build --pull bot
docker compose run --rm bot alembic upgrade head
docker compose up -d bot
```

Never place `.env`, `metadata.py`, a BotFather token, or a database dump in Git. Transfer production secrets directly to the server over SSH and restrict the file to the deployment user.

See [TOPIC_DEVELOPMENT_GUIDE.md](TOPIC_DEVELOPMENT_GUIDE.md) for the extension contract,
[ACCEPTANCE_CHECKLIST.md](ACCEPTANCE_CHECKLIST.md) for the original times-table evidence,
[NUMERAL_SYSTEMS_ACCEPTANCE_CHECKLIST.md](NUMERAL_SYSTEMS_ACCEPTANCE_CHECKLIST.md) for the
second module, and [INVARIANTS_ACCEPTANCE_CHECKLIST.md](INVARIANTS_ACCEPTANCE_CHECKLIST.md)
for the third module. The programming curriculum is documented in
[PYTHON_FOUNDATIONS_ACCEPTANCE_CHECKLIST.md](PYTHON_FOUNDATIONS_ACCEPTANCE_CHECKLIST.md).
