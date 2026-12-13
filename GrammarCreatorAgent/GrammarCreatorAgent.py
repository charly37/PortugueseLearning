#!/usr/bin/env python3
"""
Generate the weekly European Portuguese grammar lesson.

One lesson is produced per learner language (`fr`, `en`) and per week, and
stored in the ``grammar_lessons`` collection keyed by ``(weekStart, language)``
(Monday 00:00 UTC), mirroring ``weeklychallenge_templates``.

Phase 1 content is explanation + examples only: no exercises, no audio.

Topic selection follows a syllabus stored in ``grammar_syllabus``. Every run
upserts the seed topics from ``data/grammar-syllabus.json``; the next topic is
the lowest ``order`` that has not been taught yet for that language. When the
syllabus is exhausted the planner proposes a new topic and the writer's save
step registers it in the syllabus.

Usage:
    python GrammarCreatorAgent.py --language fr
    python GrammarCreatorAgent.py --language all --dry-run
    python GrammarCreatorAgent.py --language en --week 2026-12-14 --force

Environment variables:
    MONGODB_URI            - MongoDB connection string (required)
    OPEN_AI_KEY            - OpenAI API key (required)
    GRAMMAR_SYLLABUS_PATH  - override the syllabus JSON path (optional)
"""

import argparse
import asyncio
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone

try:  # pymongo is a runtime dependency; unit tests run without it
    from pymongo.errors import DuplicateKeyError
except ImportError:  # pragma: no cover - only used when pymongo is unavailable
    class DuplicateKeyError(Exception):
        """Fallback so the module can be imported by tests without pymongo."""


LESSONS_COLLECTION = "grammar_lessons"
SYLLABUS_COLLECTION = "grammar_syllabus"
SUPPORTED_LANGUAGES = ("fr", "en")
DEFAULT_LANGUAGE = "fr"
SUPPORTED_LEVELS = ("A1", "A2", "B1")
LANGUAGE_NAMES = {"fr": "French", "en": "English"}
TOPIC_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

log = logging.getLogger("grammar-creator-agent")

# ---------------------------------------------------------------------------
# Shared state (set once per language run, read by the agent tools)
# ---------------------------------------------------------------------------
_state: dict = {}


def _reset_state(
    *,
    db,
    language: str,
    week_start: datetime,
    week_end: datetime,
    seed: list,
    model: str,
    force: bool,
    dry_run: bool,
) -> None:
    _state.clear()
    _state.update(
        {
            "db": db,
            "language": language,
            "week_start": week_start,
            "week_end": week_end,
            "seed": seed,
            "model": model,
            "force": force,
            "dry_run": dry_run,
            "topic": None,
            "summary": "",
            "level": None,
            "outline": [],
            "sections": [],
            "key_points": [],
            "is_new_topic": False,
            "result": None,
        }
    )


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stdout,
        format="%(levelname)s %(message)s",
    )
    # The Agents SDK logs one INFO line per HTTP request through httpx.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def current_week_bounds(now: datetime | None = None) -> tuple[datetime, datetime]:
    """Return (Monday 00:00 UTC of the current week, +7 days)."""
    now = now or datetime.now(timezone.utc)
    week_start = now - timedelta(days=now.weekday())
    week_start = week_start.replace(hour=0, minute=0, second=0, microsecond=0)
    return week_start, week_start + timedelta(days=7)


def parse_week(value: str | None) -> datetime:
    """Parse ``--week YYYY-MM-DD`` and normalise it to that week's Monday."""
    if not value:
        return current_week_bounds()[0]
    try:
        day = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise SystemExit(f"Invalid --week '{value}': expected YYYY-MM-DD ({exc})")
    return day - timedelta(days=day.weekday())


def parse_languages(value: str | None) -> list[str]:
    """Resolve ``--language fr|en|all`` to a list of supported languages."""
    if not value or value == "all":
        return list(SUPPORTED_LANGUAGES)
    languages = [part.strip().lower() for part in value.split(",") if part.strip()]
    unknown = [lang for lang in languages if lang not in SUPPORTED_LANGUAGES]
    if unknown:
        raise SystemExit(
            f"Unsupported language(s): {', '.join(unknown)} "
            f"(choose from {', '.join(SUPPORTED_LANGUAGES)} or 'all')"
        )
    return languages


def syllabus_path() -> str:
    """Locate the syllabus JSON in the repo checkout and in the Docker image."""
    candidates = []
    override = os.environ.get("GRAMMAR_SYLLABUS_PATH")
    if override:
        candidates.append(override)
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.extend(
        [
            os.path.join(here, "data", "grammar-syllabus.json"),          # Docker: /app/data
            os.path.join(here, "..", "data", "grammar-syllabus.json"),    # repo checkout
        ]
    )
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    raise FileNotFoundError(
        "grammar-syllabus.json not found; looked in: " + ", ".join(candidates)
    )


def load_syllabus_seed(path: str | None = None) -> list[dict]:
    """Load and validate the ordered syllabus seed topics."""
    with open(path or syllabus_path(), encoding="utf-8") as handle:
        raw = json.load(handle)
    if not isinstance(raw, list) or not raw:
        raise ValueError("grammar-syllabus.json must be a non-empty JSON array")

    topics: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"syllabus entry #{index} is not an object")
        slug = str(item.get("slug", "")).strip()
        title = str(item.get("title_pt", "")).strip()
        level = str(item.get("level", "")).strip().upper()
        order = item.get("order")
        if not TOPIC_SLUG_PATTERN.match(slug):
            raise ValueError(f"syllabus entry #{index} has an invalid slug: {slug!r}")
        if slug in seen:
            raise ValueError(f"duplicate syllabus slug: {slug!r}")
        if not title:
            raise ValueError(f"syllabus entry #{index} is missing title_pt")
        if level not in SUPPORTED_LEVELS:
            raise ValueError(f"syllabus entry #{index} has an invalid level: {level!r}")
        if not isinstance(order, int) or isinstance(order, bool):
            raise ValueError(f"syllabus entry #{index} is missing an integer order")
        seen.add(slug)
        topics.append({"slug": slug, "order": order, "level": level, "title_pt": title})

    return sorted(topics, key=lambda topic: topic["order"])


def select_next_topic(topics: list[dict], covered_slugs) -> dict | None:
    """Lowest-order syllabus topic that has not been taught yet, or None."""
    covered = set(covered_slugs or ())
    for topic in sorted(topics, key=lambda item: item.get("order", 0)):
        if topic["slug"] not in covered:
            return dict(topic)
    return None


def build_lesson_doc(
    *,
    week_start: datetime,
    week_end: datetime,
    language: str,
    level: str | None,
    topic: dict | None,
    summary: str,
    sections: list[dict],
    key_points: list[str],
    model: str,
    status: str = "published",
) -> dict:
    """Validate the staged lesson and return the MongoDB document.

    Raises ``ValueError`` with every problem found so the agent can repair the
    content and retry instead of writing an incomplete lesson.
    """
    problems: list[str] = []

    if language not in SUPPORTED_LANGUAGES:
        problems.append(f"unsupported language {language!r}")

    if level not in SUPPORTED_LEVELS:
        problems.append(f"unsupported level {level!r}")

    topic = topic or {}
    slug = str(topic.get("slug", "")).strip()
    title_pt = str(topic.get("title_pt", "")).strip()
    title_native = str(topic.get("title_native", "")).strip()
    if not TOPIC_SLUG_PATTERN.match(slug):
        problems.append(f"invalid topic slug {slug!r}")
    if not title_pt:
        problems.append("topic.title_pt is required")
    if not title_native:
        problems.append("topic.title_native is required")

    summary = (summary or "").strip()
    if len(summary) < 30:
        problems.append("summary must be at least 30 characters")

    if not isinstance(sections, list) or len(sections) < 2:
        problems.append("a lesson needs at least 2 sections")
        sections = sections if isinstance(sections, list) else []

    if len(sections) > 8:
        problems.append("a lesson can have at most 8 sections")

    total_examples = 0
    for index, section in enumerate(sections, 1):
        if not isinstance(section, dict):
            problems.append(f"section {index} is not an object")
            continue
        if not str(section.get("heading_pt", "")).strip():
            problems.append(f"section {index} is missing heading_pt")
        if not str(section.get("heading_native", "")).strip():
            problems.append(f"section {index} is missing heading_native")
        if len(str(section.get("body_native", "")).strip()) < 10:
            problems.append(f"section {index} body_native is too short")
        examples = section.get("examples")
        if not isinstance(examples, list) or not examples:
            problems.append(f"section {index} needs at least one example")
            continue
        for example_index, example in enumerate(examples, 1):
            if not isinstance(example, dict):
                problems.append(f"section {index} example {example_index} is not an object")
                continue
            if not str(example.get("pt", "")).strip():
                problems.append(f"section {index} example {example_index} is missing pt")
            if not str(example.get("native", "")).strip():
                problems.append(f"section {index} example {example_index} is missing native")
            total_examples += 1

    if sections and total_examples < 3:
        problems.append("a lesson needs at least 3 examples in total")

    cleaned_points = [str(point).strip() for point in (key_points or []) if str(point).strip()]
    if not 2 <= len(cleaned_points) <= 8:
        problems.append("keyPoints must contain between 2 and 8 items")

    if problems:
        raise ValueError("; ".join(problems))

    return {
        "weekStart": week_start,
        "weekEnd": week_end,
        "language": language,
        "level": level,
        "topic": {"slug": slug, "title_pt": title_pt, "title_native": title_native},
        "summary": summary,
        "sections": [
            {
                "heading_pt": str(section["heading_pt"]).strip(),
                "heading_native": str(section["heading_native"]).strip(),
                "body_native": str(section["body_native"]).strip(),
                "examples": [
                    {
                        "pt": str(example["pt"]).strip(),
                        "native": str(example["native"]).strip(),
                        "note": str(example.get("note", "")).strip(),
                    }
                    for example in section["examples"]
                ],
            }
            for section in sections
        ],
        "keyPoints": cleaned_points,
        "source": {"generator": "GrammarCreatorAgent", "model": model},
        "status": status,
    }


# ---------------------------------------------------------------------------
# MongoDB helpers
# ---------------------------------------------------------------------------

def ensure_indexes(db) -> None:
    """Create the indexes the reader and the weekly upsert rely on."""
    db[LESSONS_COLLECTION].create_index(
        [("weekStart", 1), ("language", 1)],
        unique=True,
        name="grammar_week_language_unique",
    )
    db[LESSONS_COLLECTION].create_index(
        [("language", 1), ("weekStart", -1)],
        name="grammar_language_week_desc",
    )
    db[SYLLABUS_COLLECTION].create_index(
        [("slug", 1)],
        unique=True,
        name="grammar_syllabus_slug_unique",
    )


def ensure_syllabus(db, seed: list[dict]) -> int:
    """Idempotently seed the syllabus collection; return inserted count."""
    now = datetime.now(timezone.utc)
    inserted = 0
    for topic in seed:
        result = db[SYLLABUS_COLLECTION].update_one(
            {"slug": topic["slug"]},
            {
                "$setOnInsert": {
                    "slug": topic["slug"],
                    "order": topic["order"],
                    "level": topic["level"],
                    "title_pt": topic["title_pt"],
                    "source": "seed",
                    "createdAt": now,
                }
            },
            upsert=True,
        )
        if getattr(result, "upserted_id", None) is not None:
            inserted += 1
    return inserted


def _load_syllabus_topics(db, seed: list[dict] | None = None) -> list[dict]:
    """Read the syllabus from Mongo, falling back to the seed (dry runs)."""
    docs = list(
        db[SYLLABUS_COLLECTION]
        .find({}, {"_id": 0, "slug": 1, "order": 1, "level": 1, "title_pt": 1})
        .sort("order", 1)
    )
    if docs:
        return docs
    return [dict(topic) for topic in (seed or [])]


def covered_topic_slugs(db, language: str) -> set[str]:
    """Slugs of every topic already taught in this language."""
    slugs: set[str] = set()
    for doc in db[LESSONS_COLLECTION].find({"language": language}, {"topic.slug": 1}):
        topic = doc.get("topic") or {}
        slug = topic.get("slug")
        if slug:
            slugs.add(str(slug))
    return slugs


def pick_next_topic(db, language: str, seed: list[dict] | None = None) -> dict | None:
    """Next untouched syllabus topic for this language."""
    return select_next_topic(
        _load_syllabus_topics(db, seed),
        covered_topic_slugs(db, language),
    )


def _next_topic_order(db) -> int:
    last = db[SYLLABUS_COLLECTION].find_one(
        {}, {"order": 1}, sort=[("order", -1)]
    )
    return int((last or {}).get("order", 0)) + 1


def register_new_topic(db, topic: dict, level: str | None) -> None:
    """Append a planner-proposed topic to the syllabus (idempotent)."""
    db[SYLLABUS_COLLECTION].update_one(
        {"slug": topic["slug"]},
        {
            "$setOnInsert": {
                "slug": topic["slug"],
                "order": _next_topic_order(db),
                "level": level,
                "title_pt": topic["title_pt"],
                "source": "agent",
                "createdAt": datetime.now(timezone.utc),
            }
        },
        upsert=True,
    )


def lesson_exists(db, week_start: datetime, language: str) -> bool:
    return (
        db[LESSONS_COLLECTION].find_one(
            {"weekStart": week_start, "language": language}, {"_id": 1}
        )
        is not None
    )


def upsert_lesson(db, doc: dict, *, force: bool = False) -> dict:
    """Insert or replace the lesson for ``(weekStart, language)``.

    Without ``force`` an existing week is left untouched, so re-running the
    CronJob never bills a new lesson. With ``force`` the document is updated in
    place and keeps its ``_id``/``createdAt``.
    """
    collection = db[LESSONS_COLLECTION]
    query = {"weekStart": doc["weekStart"], "language": doc["language"]}
    existing = collection.find_one(query, {"_id": 1})
    now = datetime.now(timezone.utc)

    if existing and not force:
        return {"status": "skipped", "id": str(existing["_id"])}

    payload = {
        key: value
        for key, value in doc.items()
        if key not in ("createdAt", "updatedAt")
    }
    payload["updatedAt"] = now

    if existing:
        collection.update_one({"_id": existing["_id"]}, {"$set": payload})
        return {"status": "updated", "id": str(existing["_id"])}

    payload["createdAt"] = now
    try:
        inserted = collection.insert_one(payload)
    except DuplicateKeyError:
        # A concurrent run won the race; behave like a normal repeat run.
        existing = collection.find_one(query, {"_id": 1})
        if not existing:
            raise
        if force:
            collection.update_one({"_id": existing["_id"]}, {"$set": payload})
            return {"status": "updated", "id": str(existing["_id"])}
        return {"status": "skipped", "id": str(existing["_id"])}

    return {"status": "inserted", "id": str(inserted.inserted_id)}


# ---------------------------------------------------------------------------
# Agent tools (plain functions; wrapped with `function_tool` when building agents)
# ---------------------------------------------------------------------------

def get_syllabus_context() -> str:
    """
    Return the teaching context as JSON: the next syllabus topic to teach (or
    null when the syllabus is exhausted), the slugs of topics already taught in
    this language, and the three most recent lessons. Call this first.
    """
    db = _state["db"]
    language = _state["language"]
    topics = _load_syllabus_topics(db, _state.get("seed"))
    covered = covered_topic_slugs(db, language)
    next_topic = select_next_topic(topics, covered)

    recent = []
    cursor = (
        db[LESSONS_COLLECTION]
        .find(
            {"language": language},
            {"weekStart": 1, "topic": 1, "summary": 1, "keyPoints": 1},
        )
        .sort("weekStart", -1)
        .limit(3)
    )
    for doc in cursor:
        week_start = doc.get("weekStart")
        recent.append(
            {
                "weekStart": week_start.isoformat() if isinstance(week_start, datetime) else week_start,
                "topic": doc.get("topic"),
                "summary": doc.get("summary", ""),
                "keyPoints": doc.get("keyPoints", []),
            }
        )

    return json.dumps(
        {
            "language": language,
            "nativeLanguage": LANGUAGE_NAMES[language],
            "nextTopic": next_topic,
            "coveredTopicSlugs": sorted(covered),
            "recentLessons": recent,
            "syllabusExhausted": next_topic is None,
        },
        ensure_ascii=False,
    )


def set_lesson_plan(
    topic_slug: str,
    title_pt: str,
    title_native: str,
    level: str,
    summary: str,
    outline_json: str,
) -> str:
    """
    Record the approved lesson plan. Call exactly once, after reading
    get_syllabus_context.

    - topic_slug: use the next syllabus slug, or a new kebab-case slug when the
      syllabus is exhausted.
    - title_pt: topic title in European Portuguese.
    - title_native: topic title in the learner's native language.
    - level: "A1", "A2" or "B1".
    - summary: 1-2 sentences in the native language describing what the learner
      will be able to do after the lesson.
    - outline_json: a JSON array of 2-5 objects, each
      {"heading_pt": "...", "heading_native": "...", "focus": "..."} where
      focus is a short note in the native language about what to cover.
    """
    slug = (topic_slug or "").strip()
    if not TOPIC_SLUG_PATTERN.match(slug):
        return f"INVALID topic_slug {slug!r}: use kebab-case (e.g. 'ser-vs-estar')."

    normalized_level = (level or "").strip().upper()
    if normalized_level not in SUPPORTED_LEVELS:
        return f"INVALID level {level!r}: choose A1, A2 or B1."

    if not (title_pt or "").strip():
        return "INVALID title_pt: the Portuguese title is required."
    if not (title_native or "").strip():
        return "INVALID title_native: the native-language title is required."

    cleaned_summary = (summary or "").strip()
    if len(cleaned_summary) < 30:
        return "INVALID summary: write 1-2 full sentences in the native language."

    try:
        outline = json.loads(outline_json)
    except (TypeError, json.JSONDecodeError) as exc:
        return f"INVALID outline_json: {exc}"

    if not isinstance(outline, list) or not 2 <= len(outline) <= 5:
        return "INVALID outline_json: provide a JSON array of 2-5 section objects."

    cleaned_outline = []
    for position, item in enumerate(outline, 1):
        if not isinstance(item, dict):
            return f"INVALID outline item {position}: expected an object."
        heading_pt = str(item.get("heading_pt", "")).strip()
        heading_native = str(item.get("heading_native", "")).strip()
        if not heading_pt or not heading_native:
            return (
                f"INVALID outline item {position}: heading_pt and heading_native "
                "are required."
            )
        cleaned_outline.append(
            {
                "heading_pt": heading_pt,
                "heading_native": heading_native,
                "focus": str(item.get("focus", "")).strip(),
            }
        )

    known_slugs = {topic["slug"] for topic in _load_syllabus_topics(_state["db"], _state.get("seed"))}
    _state["topic"] = {
        "slug": slug,
        "title_pt": title_pt.strip(),
        "title_native": title_native.strip(),
    }
    _state["summary"] = cleaned_summary
    _state["level"] = normalized_level
    _state["outline"] = cleaned_outline
    _state["is_new_topic"] = slug not in known_slugs
    return (
        f"Plan recorded for '{title_pt.strip()}' ({normalized_level}) with "
        f"{len(cleaned_outline)} section(s)."
    )


def get_lesson_plan() -> str:
    """Return the approved lesson plan recorded by set_lesson_plan, as JSON."""
    if not _state.get("topic"):
        return "NO PLAN: call get_syllabus_context and set_lesson_plan first."
    return json.dumps(
        {
            "language": _state["language"],
            "level": _state["level"],
            "topic": _state["topic"],
            "summary": _state["summary"],
            "outline": _state["outline"],
            "newTopic": bool(_state.get("is_new_topic")),
        },
        ensure_ascii=False,
    )


def add_section(
    heading_pt: str,
    heading_native: str,
    body_native: str,
    examples_json: str,
) -> str:
    """
    Add one section to the lesson.

    - heading_pt: section heading in European Portuguese.
    - heading_native: section heading in the learner's native language.
    - body_native: 2-5 short sentences in the native language explaining the
      rule or pattern. Plain text, no markdown headings.
    - examples_json: a JSON array of 1-4 objects
      {"pt": "...", "native": "...", "note": "..."} where pt is a European
      Portuguese example sentence, native is its translation, and note is an
      optional short tip ("" when not useful).
    """
    if not _state.get("topic"):
        return "INVALID: call set_lesson_plan before adding sections."
    if len(_state["sections"]) >= 8:
        return "INVALID: a lesson can have at most 8 sections."

    if not (heading_pt or "").strip():
        return "INVALID heading_pt: the Portuguese heading is required."
    if not (heading_native or "").strip():
        return "INVALID heading_native: the native-language heading is required."

    body = (body_native or "").strip()
    if len(body) < 10:
        return "INVALID body_native: explain the rule in at least one full sentence."

    try:
        examples = json.loads(examples_json)
    except (TypeError, json.JSONDecodeError) as exc:
        return f"INVALID examples_json: {exc}"

    if not isinstance(examples, list) or not examples:
        return "INVALID examples_json: provide a JSON array with at least one example."
    if len(examples) > 4:
        return "INVALID examples_json: use at most 4 examples per section."

    cleaned_examples = []
    for position, example in enumerate(examples, 1):
        if not isinstance(example, dict):
            return f"INVALID example {position}: expected an object."
        pt = str(example.get("pt", "")).strip()
        native = str(example.get("native", "")).strip()
        if not pt or not native:
            return (
                f"INVALID example {position}: both 'pt' and 'native' are required."
            )
        cleaned_examples.append(
            {"pt": pt, "native": native, "note": str(example.get("note", "")).strip()}
        )

    _state["sections"].append(
        {
            "heading_pt": heading_pt.strip(),
            "heading_native": heading_native.strip(),
            "body_native": body,
            "examples": cleaned_examples,
        }
    )
    return (
        f"Section {len(_state['sections'])} added: '{heading_pt.strip()}' "
        f"with {len(cleaned_examples)} example(s)."
    )


def set_key_points(points_json: str) -> str:
    """
    Store the lesson takeaways: a JSON array of 3-5 short sentences in the
    learner's native language. Call this after all sections are added.
    """
    try:
        points = json.loads(points_json)
    except (TypeError, json.JSONDecodeError) as exc:
        return f"INVALID points_json: {exc}"

    if not isinstance(points, list):
        return "INVALID points_json: provide a JSON array of strings."

    cleaned = [str(point).strip() for point in points if str(point).strip()]
    if not 2 <= len(cleaned) <= 8:
        return "INVALID points_json: provide between 2 and 8 takeaways."

    _state["key_points"] = cleaned
    return f"{len(cleaned)} key point(s) recorded."


def save_grammar_lesson() -> str:
    """
    Validate everything staged so far and persist the lesson for this week.
    Call exactly once, after all sections and the key points are set. Returns
    an INVALID message describing what must be fixed if validation fails.
    """
    if not _state.get("topic"):
        return "INVALID: call set_lesson_plan before saving."

    try:
        doc = build_lesson_doc(
            week_start=_state["week_start"],
            week_end=_state["week_end"],
            language=_state["language"],
            level=_state["level"],
            topic=_state["topic"],
            summary=_state["summary"],
            sections=_state["sections"],
            key_points=_state["key_points"],
            model=_state["model"],
        )
    except ValueError as exc:
        return f"INVALID lesson: {exc}"

    summary = (
        f"'{doc['topic']['title_pt']}' ({doc['level']}, {doc['language']}) with "
        f"{len(doc['sections'])} section(s)"
    )

    if _state.get("dry_run"):
        _state["result"] = {"status": "dry-run", "id": None}
        return f"Dry run: {summary} validated; nothing was written."

    if _state.get("is_new_topic"):
        register_new_topic(_state["db"], doc["topic"], doc["level"])
        log.info("Registered new syllabus topic '%s'", doc["topic"]["slug"])

    result = upsert_lesson(_state["db"], doc, force=bool(_state.get("force")))
    _state["result"] = result
    verb = {"inserted": "Saved", "updated": "Updated", "skipped": "Skipped"}.get(
        result["status"], result["status"]
    )
    return f"{verb} {summary} (id: {result['id']})."


# ---------------------------------------------------------------------------
# Agent definitions
# ---------------------------------------------------------------------------

def _tool(function):
    """Wrap a plain Python function as an Agents SDK tool."""
    from agents import function_tool

    return function_tool(function)


def _build_planner_agent(model: str, language: str):
    from agents import Agent, ModelSettings
    from openai.types.shared import Reasoning

    native = LANGUAGE_NAMES[language]
    instructions = f"""You are a European Portuguese grammar curriculum designer.
You plan ONE weekly lesson for beginner learners whose native language is {native}.

Workflow:
1. Call get_syllabus_context to see the next syllabus topic, the topics already
   taught in {native}, and the three most recent lessons.
2. If nextTopic is not null, use it. If the syllabus is exhausted, choose a new
   topic that has not been taught and invent a kebab-case slug for it.
3. Call set_lesson_plan exactly once with the topic, level, a 1-2 sentence
   summary in {native}, and a 2-5 item outline.
4. Reply with a one-line confirmation.

Rules:
- Use level A1 or A2 unless the syllabus topic explicitly says B1.
- Titles stay in European Portuguese; headings and explanations use {native}.
- Build on recent lessons: never re-teach a covered topic, and reuse earlier
  vocabulary where it helps.
- Plan explanation plus examples only. No exercises, quizzes or audio scripts.
- European Portuguese (not Brazilian): prefer "tu", "estás", "casa".
"""
    return Agent(
        name="GrammarPlannerAgent",
        instructions=instructions,
        tools=[_tool(get_syllabus_context), _tool(set_lesson_plan)],
        model=model,
        # Curriculum planning is the high tier, like the vocabulary planner.
        model_settings=ModelSettings(reasoning=Reasoning(effort="high")),
    )


def _build_writer_agent(model: str, language: str):
    from agents import Agent, ModelSettings
    from openai.types.shared import Reasoning

    native = LANGUAGE_NAMES[language]
    instructions = f"""You write a complete European Portuguese grammar lesson for
beginner learners whose native language is {native}.

Workflow:
1. Call get_lesson_plan to read the approved plan.
2. For every outline item, call add_section with the Portuguese heading, the
   {native} heading, an explanation in {native}, and 2-4 example sentences.
3. Call set_key_points with 3-5 takeaways in {native}.
4. Call save_grammar_lesson exactly once to validate and store the lesson.
5. Report how many sections were written and the stored lesson id.

If a tool replies INVALID, fix exactly what it describes and call it again.

Content rules:
- European Portuguese only (not Brazilian): use "tu", "estás", "casa".
- Keep sentences short, natural and beginner-friendly.
- Explain in {native}; keep grammar terms in Portuguese where they help.
- Examples must be a Portuguese sentence plus its {native} translation. Use the
  note field only for a genuine nuance (register, common mistake); pass "" else.
- No exercises, quizzes, vocabulary lists or audio instructions.
"""
    return Agent(
        name="GrammarWriterAgent",
        instructions=instructions,
        tools=[
            _tool(get_lesson_plan),
            _tool(add_section),
            _tool(set_key_points),
            _tool(save_grammar_lesson),
        ],
        model=model,
        # Bulk writing is the cheaper tier, like the vocabulary content creator.
        model_settings=ModelSettings(reasoning=Reasoning(effort="low")),
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _connect():
    """Return (client, db) using MONGODB_URI from the environment."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
    from db_utils import get_db

    return get_db()


async def _run_language(
    db,
    language: str,
    week_start: datetime,
    week_end: datetime,
    seed: list[dict],
    args: argparse.Namespace,
) -> None:
    from agents import Runner

    if lesson_exists(db, week_start, language) and not args.force:
        log.info(
            "Lesson already exists for %s (%s); skipping (use --force to regenerate)",
            language,
            week_start.strftime("%Y-%m-%d"),
        )
        return

    next_topic = pick_next_topic(db, language, seed)
    if next_topic:
        log.info(
            "Next syllabus topic for %s: '%s' (%s, order %s)",
            language,
            next_topic["title_pt"],
            next_topic["level"],
            next_topic["order"],
        )
    else:
        log.info("Syllabus exhausted for %s; the planner will propose a new topic", language)

    _reset_state(
        db=db,
        language=language,
        week_start=week_start,
        week_end=week_end,
        seed=seed,
        model=args.model,
        force=args.force,
        dry_run=args.dry_run,
    )

    planner_prompt = (
        f"Plan the grammar lesson for the week of {week_start:%Y-%m-%d} for "
        f"{LANGUAGE_NAMES[language]}-speaking learners."
    )
    if next_topic:
        planner_prompt += (
            f" The next syllabus topic is '{next_topic['title_pt']}' "
            f"(slug: {next_topic['slug']}, level {next_topic['level']})."
        )
    else:
        planner_prompt += " The syllabus is exhausted; propose the next topic yourself."

    log.info("%s", "=" * 60)
    log.info("PHASE 1: Lesson planning (%s, reasoning: high)", args.planner_model)
    log.info("%s", "=" * 60)
    planner = _build_planner_agent(args.planner_model, language)
    planner_result = await Runner.run(planner, planner_prompt, max_turns=8)
    log.info("Planner report: %s", planner_result.final_output)

    if not _state.get("topic"):
        raise RuntimeError(
            f"Planner did not record a lesson plan for {language}; aborting this language"
        )

    log.info("%s", "=" * 60)
    log.info("PHASE 2: Lesson writing (%s, reasoning: low)", args.model)
    log.info("%s", "=" * 60)
    writer = _build_writer_agent(args.model, language)
    writer_result = await Runner.run(
        writer,
        (
            f"Write the lesson now for {LANGUAGE_NAMES[language]}-speaking learners "
            f"(week of {week_start:%Y-%m-%d}). Call get_lesson_plan first."
        ),
        max_turns=40,
    )
    log.info("Writer report: %s", writer_result.final_output)

    if not _state.get("result"):
        raise RuntimeError(
            f"Writer finished without saving a lesson for {language}; "
            "check the tool errors in the log above"
        )


async def _run(
    languages: list[str],
    week_start: datetime,
    week_end: datetime,
    seed: list[dict],
    args: argparse.Namespace,
) -> None:
    client, db = _connect()
    try:
        if not args.dry_run:
            ensure_indexes(db)
            inserted = ensure_syllabus(db, seed)
            if inserted:
                log.info("Seeded %d new syllabus topic(s)", inserted)

        for language in languages:
            await _run_language(db, language, week_start, week_end, seed, args)
    finally:
        client.close()


def main() -> None:
    _configure_logging()

    api_key = os.environ.get("OPEN_AI_KEY")
    if not api_key:
        log.error("OPEN_AI_KEY environment variable not set!")
        sys.exit(1)
    os.environ["OPENAI_API_KEY"] = api_key  # openai-agents reads OPENAI_API_KEY

    parser = argparse.ArgumentParser(
        description="Generate the weekly European Portuguese grammar lesson and store it in MongoDB"
    )
    parser.add_argument(
        "--language",
        default="all",
        help="Learner language(s): fr, en or all (default: all)",
    )
    parser.add_argument(
        "--week",
        default="",
        help="Any day of the target week, YYYY-MM-DD (default: current week)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Regenerate the lesson even if this week already has one",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate and validate the lesson without writing to MongoDB",
    )
    parser.add_argument(
        "--model",
        default="gpt-6-luna",
        help="OpenAI model for the lesson writer (default: gpt-6-luna, low reasoning)",
    )
    parser.add_argument(
        "--planner-model",
        default="gpt-6-luna",
        help="OpenAI model for the lesson planner (default: gpt-6-luna, high reasoning)",
    )
    args = parser.parse_args()

    languages = parse_languages(args.language)
    week_start = parse_week(args.week or None)
    week_end = week_start + timedelta(days=7)
    seed = load_syllabus_seed()

    log.info(
        "Target week: %s -> %s  |  Language(s): %s  |  Dry run: %s  |  Force: %s",
        week_start.strftime("%Y-%m-%d"),
        week_end.strftime("%Y-%m-%d"),
        ", ".join(languages),
        args.dry_run,
        args.force,
    )

    asyncio.run(_run(languages, week_start, week_end, seed, args))


if __name__ == "__main__":
    main()
