#!/usr/bin/env python3
"""
Unit tests for GrammarCreatorAgent.

Run with:
    python3 GrammarCreatorAgent/test_grammar_creator_agent.py

These tests cover the pure helpers and the MongoDB upsert logic with small
in-memory fakes; they need neither pymongo nor the openai-agents SDK.
"""

import importlib.util
import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

MODULE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "GrammarCreatorAgent.py")
_spec = importlib.util.spec_from_file_location("grammar_creator_agent", MODULE_PATH)
agent = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(agent)


# ---------------------------------------------------------------------------
# In-memory MongoDB fakes
# ---------------------------------------------------------------------------

def _matches(doc: dict, query: dict) -> bool:
    for key, expected in (query or {}).items():
        if doc.get(key) != expected:
            return False
    return True


class FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, key, direction=1):
        self._docs.sort(key=lambda doc: doc.get(key) or 0, reverse=direction < 0)
        return self

    def limit(self, count):
        self._docs = self._docs[:count]
        return self

    def __iter__(self):
        return iter(self._docs)


class FakeCollection:
    def __init__(self, docs=None):
        self.docs = [dict(doc) for doc in (docs or [])]
        self.indexes = []
        self._next_id = 1

    def find(self, query=None, projection=None):
        return FakeCursor([doc for doc in self.docs if _matches(doc, query)])

    def find_one(self, query=None, projection=None, sort=None):
        docs = [doc for doc in self.docs if _matches(doc, query)]
        if sort:
            key, direction = sort[0]
            docs.sort(key=lambda doc: doc.get(key) or 0, reverse=direction < 0)
        return docs[0] if docs else None

    def insert_one(self, doc):
        stored = dict(doc)
        stored.setdefault("_id", f"id-{self._next_id}")
        self._next_id += 1
        self.docs.append(stored)
        return SimpleNamespace(inserted_id=stored["_id"])

    def update_one(self, query, update, upsert=False):
        for doc in self.docs:
            if _matches(doc, query):
                doc.update(update.get("$set", {}))
                return SimpleNamespace(upserted_id=None)
        if not upsert:
            return SimpleNamespace(upserted_id=None)
        stored = dict(update.get("$setOnInsert", {}))
        stored.update(update.get("$set", {}))
        stored.setdefault("_id", f"id-{self._next_id}")
        self._next_id += 1
        self.docs.append(stored)
        return SimpleNamespace(upserted_id=stored["_id"])

    def create_index(self, keys, **options):
        self.indexes.append({"keys": keys, **options})


class FakeDb:
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, FakeCollection())


def valid_lesson_kwargs(language="fr", level="A1"):
    return {
        "week_start": datetime(2026, 12, 14, tzinfo=timezone.utc),
        "week_end": datetime(2026, 12, 21, tzinfo=timezone.utc),
        "language": language,
        "level": level,
        "topic": {
            "slug": "artigos-definidos-indefinidos",
            "title_pt": "Artigos definidos e indefinidos",
            "title_native": "Les articles définis et indéfinis",
        },
        "summary": "Apprenez à choisir entre o, a, os, as et um, uma.",
        "sections": [
            {
                "heading_pt": "Artigos definidos",
                "heading_native": "Les articles définis",
                "body_native": "Utilisez o, a, os, as pour parler de quelque chose de connu.",
                "examples": [
                    {"pt": "O gato dorme.", "native": "Le chat dort.", "note": ""},
                    {"pt": "A casa é grande.", "native": "La maison est grande.", "note": ""},
                ],
            },
            {
                "heading_pt": "Artigos indefinidos",
                "heading_native": "Les articles indéfinis",
                "body_native": "Utilisez um, uma pour parler de quelque chose d'inconnu.",
                "examples": [
                    {"pt": "Um gato dorme.", "native": "Un chat dort.", "note": ""},
                ],
            },
        ],
        "key_points": ["O et a sont les articles définis.", "Um et uma sont indéfinis."],
        "model": "gpt-6-luna",
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class WeekAndCliTests(unittest.TestCase):
    def test_current_week_bounds_snaps_to_monday(self):
        wednesday = datetime(2026, 12, 16, 12, 30, tzinfo=timezone.utc)
        start, end = agent.current_week_bounds(wednesday)
        self.assertEqual(start, datetime(2026, 12, 14, tzinfo=timezone.utc))
        self.assertEqual(end - start, timedelta(days=7))

    def test_parse_week_normalises_to_monday(self):
        self.assertEqual(agent.parse_week("2026-12-16"), datetime(2026, 12, 14, tzinfo=timezone.utc))

    def test_parse_week_rejects_bad_format(self):
        with self.assertRaises(SystemExit):
            agent.parse_week("16/12/2026")

    def test_parse_languages_all_and_single(self):
        self.assertEqual(agent.parse_languages("all"), ["fr", "en"])
        self.assertEqual(agent.parse_languages("en"), ["en"])

    def test_parse_languages_rejects_unknown(self):
        with self.assertRaises(SystemExit):
            agent.parse_languages("es")


class SyllabusTests(unittest.TestCase):
    def test_seed_file_is_valid_ordered_and_unique(self):
        topics = agent.load_syllabus_seed()
        self.assertGreater(len(topics), 10)
        slugs = [topic["slug"] for topic in topics]
        self.assertEqual(len(slugs), len(set(slugs)))
        self.assertEqual([topic["order"] for topic in topics], sorted(topic["order"] for topic in topics))
        for topic in topics:
            self.assertIn(topic["level"], agent.SUPPORTED_LEVELS)

    def test_select_next_topic_skips_covered(self):
        topics = [
            {"slug": "a", "order": 1, "level": "A1", "title_pt": "A"},
            {"slug": "b", "order": 2, "level": "A1", "title_pt": "B"},
        ]
        self.assertEqual(agent.select_next_topic(topics, {"a"})["slug"], "b")

    def test_select_next_topic_returns_none_when_exhausted(self):
        topics = [{"slug": "a", "order": 1, "level": "A1", "title_pt": "A"}]
        self.assertIsNone(agent.select_next_topic(topics, {"a"}))

    def test_ensure_syllabus_is_idempotent(self):
        db = FakeDb()
        seed = [
            {"slug": "a", "order": 1, "level": "A1", "title_pt": "A"},
            {"slug": "b", "order": 2, "level": "A2", "title_pt": "B"},
        ]
        self.assertEqual(agent.ensure_syllabus(db, seed), 2)
        self.assertEqual(agent.ensure_syllabus(db, seed), 0)
        self.assertEqual(len(db[agent.SYLLABUS_COLLECTION].docs), 2)

    def test_register_new_topic_appends_in_order(self):
        db = FakeDb()
        db[agent.SYLLABUS_COLLECTION].docs = [
            {"slug": "a", "order": 1, "level": "A1", "title_pt": "A"}
        ]
        agent.register_new_topic(
            db, {"slug": "new-topic", "title_pt": "Novo"}, "A2"
        )
        docs = {doc["slug"]: doc for doc in db[agent.SYLLABUS_COLLECTION].docs}
        self.assertEqual(docs["new-topic"]["order"], 2)
        self.assertEqual(docs["new-topic"]["source"], "agent")


class BuildLessonDocTests(unittest.TestCase):
    def test_accepts_a_valid_lesson(self):
        doc = agent.build_lesson_doc(**valid_lesson_kwargs())
        self.assertEqual(doc["language"], "fr")
        self.assertEqual(len(doc["sections"]), 2)
        self.assertEqual(doc["status"], "published")
        self.assertEqual(doc["source"]["generator"], "GrammarCreatorAgent")

    def test_rejects_unsupported_language(self):
        with self.assertRaises(ValueError) as ctx:
            agent.build_lesson_doc(**valid_lesson_kwargs(language="es"))
        self.assertIn("unsupported language", str(ctx.exception))

    def test_rejects_unsupported_level(self):
        with self.assertRaises(ValueError) as ctx:
            agent.build_lesson_doc(**valid_lesson_kwargs(level="C1"))
        self.assertIn("unsupported level", str(ctx.exception))

    def test_rejects_lesson_without_examples(self):
        kwargs = valid_lesson_kwargs()
        for section in kwargs["sections"]:
            section["examples"] = []
        with self.assertRaises(ValueError) as ctx:
            agent.build_lesson_doc(**kwargs)
        self.assertIn("example", str(ctx.exception))

    def test_rejects_too_few_key_points(self):
        kwargs = valid_lesson_kwargs()
        kwargs["key_points"] = ["Only one"]
        with self.assertRaises(ValueError) as ctx:
            agent.build_lesson_doc(**kwargs)
        self.assertIn("keyPoints", str(ctx.exception))


class UpsertLessonTests(unittest.TestCase):
    def test_inserts_new_lesson_with_created_at(self):
        db = FakeDb()
        result = agent.upsert_lesson(db, agent.build_lesson_doc(**valid_lesson_kwargs()))
        self.assertEqual(result["status"], "inserted")
        stored = db[agent.LESSONS_COLLECTION].docs[0]
        self.assertIn("createdAt", stored)
        self.assertIn("updatedAt", stored)

    def test_skips_existing_week_without_force(self):
        db = FakeDb()
        doc = agent.build_lesson_doc(**valid_lesson_kwargs())
        first = agent.upsert_lesson(db, doc)
        second = agent.upsert_lesson(db, doc)
        self.assertEqual(second["status"], "skipped")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(db[agent.LESSONS_COLLECTION].docs), 1)

    def test_force_updates_in_place_and_keeps_id(self):
        db = FakeDb()
        doc = agent.build_lesson_doc(**valid_lesson_kwargs())
        first = agent.upsert_lesson(db, doc)
        original = db[agent.LESSONS_COLLECTION].docs[0]
        created_at = original["createdAt"]

        doc["summary"] = "Une nouvelle introduction suffisamment longue pour passer."
        second = agent.upsert_lesson(db, doc, force=True)

        self.assertEqual(second["status"], "updated")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(db[agent.LESSONS_COLLECTION].docs), 1)
        stored = db[agent.LESSONS_COLLECTION].docs[0]
        self.assertEqual(stored["summary"], doc["summary"])
        self.assertEqual(stored["createdAt"], created_at)


class LessonExistsTests(unittest.TestCase):
    def test_detects_existing_week(self):
        db = FakeDb()
        week_start = datetime(2026, 12, 14, tzinfo=timezone.utc)
        self.assertFalse(agent.lesson_exists(db, week_start, "fr"))
        agent.upsert_lesson(db, agent.build_lesson_doc(**valid_lesson_kwargs()))
        self.assertTrue(agent.lesson_exists(db, week_start, "fr"))
        self.assertFalse(agent.lesson_exists(db, week_start, "en"))


class ToolValidationTests(unittest.TestCase):
    def setUp(self):
        db = FakeDb()
        agent._reset_state(
            db=db,
            language="fr",
            week_start=datetime(2026, 12, 14, tzinfo=timezone.utc),
            week_end=datetime(2026, 12, 21, tzinfo=timezone.utc),
            seed=agent.load_syllabus_seed(),
            model="gpt-6-luna",
            force=False,
            dry_run=False,
        )

    def test_set_lesson_plan_rejects_bad_slug(self):
        message = agent.set_lesson_plan(
            "Not A Slug", "Título", "Titre", "A1",
            "Une phrase de résumé tout à fait suffisamment longue.",
            '[{"heading_pt": "A", "heading_native": "A"}, {"heading_pt": "B", "heading_native": "B"}]',
        )
        self.assertTrue(message.startswith("INVALID topic_slug"))

    def test_set_lesson_plan_records_plan(self):
        message = agent.set_lesson_plan(
            "artigos-definidos-indefinidos",
            "Artigos definidos e indefinidos",
            "Les articles",
            "A1",
            "Une phrase de résumé tout à fait suffisamment longue.",
            '[{"heading_pt": "A", "heading_native": "A"}, {"heading_pt": "B", "heading_native": "B"}]',
        )
        self.assertTrue(message.startswith("Plan recorded"))
        self.assertEqual(agent._state["topic"]["slug"], "artigos-definidos-indefinidos")
        self.assertFalse(agent._state["is_new_topic"])

    def test_add_section_before_plan_is_rejected(self):
        message = agent.add_section("A", "A", "Un texte assez long pour passer.", "[]")
        self.assertTrue(message.startswith("INVALID"))

    def test_dry_run_save_writes_nothing(self):
        agent._state["dry_run"] = True
        agent.set_lesson_plan(
            "artigos-definidos-indefinidos",
            "Artigos definidos e indefinidos",
            "Les articles",
            "A1",
            "Une phrase de résumé tout à fait suffisamment longue.",
            '[{"heading_pt": "A", "heading_native": "A"}, {"heading_pt": "B", "heading_native": "B"}]',
        )
        agent.add_section(
            "Definidos", "Définis",
            "Utilisez o et a pour un élément connu.",
            '[{"pt": "O gato dorme.", "native": "Le chat dort."}, {"pt": "A casa é grande.", "native": "La maison est grande."}]',
        )
        agent.add_section(
            "Indefinidos", "Indéfinis",
            "Utilisez um et uma pour un élément inconnu.",
            '[{"pt": "Um gato dorme.", "native": "Un chat dort."}]',
        )
        agent.set_key_points('["Premier point.", "Deuxième point."]')

        message = agent.save_grammar_lesson()

        self.assertTrue(message.startswith("Dry run"))
        self.assertEqual(agent._state["db"][agent.LESSONS_COLLECTION].docs, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
