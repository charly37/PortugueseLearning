// Public grammar-lesson endpoints. No auth: the weekly lesson is global content
// (one document per week per learner language), with no per-user data.

import express, { Request, Response } from 'express';
import mongoose from 'mongoose';
import logger from '../logger';
import {
  DEFAULT_LANGUAGE,
  currentWeekStart,
  normalizeLanguage,
  resolveUserLanguage,
  type SupportedLanguage,
} from '../services/weeklyPeriod';

const router = express.Router();
const log = logger.child({ module: 'grammar-lessons' });

const LESSONS_COLLECTION = 'grammar_lessons';
const WEEK_PATTERN = /^\d{4}-\d{2}-\d{2}$/;
const CACHE_HEADER = 'public, max-age=300';

interface GrammarExample {
  pt?: string;
  native?: string;
  note?: string;
}

interface GrammarSection {
  heading_pt?: string;
  heading_native?: string;
  body_native?: string;
  examples?: GrammarExample[];
}

interface GrammarLessonDoc {
  _id: mongoose.Types.ObjectId;
  weekStart?: Date;
  weekEnd?: Date;
  language?: string;
  level?: string;
  topic?: { slug?: string; title_pt?: string; title_native?: string };
  summary?: string;
  sections?: GrammarSection[];
  keyPoints?: string[];
  status?: string;
  createdAt?: Date;
  updatedAt?: Date;
}

/** `YYYY-MM-DD` → UTC midnight, rejecting dates Date would silently roll over. */
function parseWeek(value: string): Date | null {
  if (!WEEK_PATTERN.test(value)) return null;
  const date = new Date(`${value}T00:00:00.000Z`);
  if (Number.isNaN(date.getTime())) return null;
  if (date.toISOString().slice(0, 10) !== value) return null;
  return date;
}

function toIso(value: unknown): string | null {
  if (!value) return null;
  const date = value instanceof Date ? value : new Date(value as string);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

function serializeLesson(doc: GrammarLessonDoc) {
  return {
    id: String(doc._id),
    weekStart: toIso(doc.weekStart),
    weekEnd: toIso(doc.weekEnd),
    language: doc.language ?? null,
    level: doc.level ?? null,
    topic: {
      slug: doc.topic?.slug ?? null,
      title_pt: doc.topic?.title_pt ?? null,
      title_native: doc.topic?.title_native ?? null,
    },
    summary: doc.summary ?? '',
    sections: (doc.sections ?? []).map(section => ({
      heading_pt: section.heading_pt ?? '',
      heading_native: section.heading_native ?? '',
      body_native: section.body_native ?? '',
      examples: (section.examples ?? []).map(example => ({
        pt: example.pt ?? '',
        native: example.native ?? '',
        note: example.note ?? '',
      })),
    })),
    keyPoints: doc.keyPoints ?? [],
    status: doc.status ?? 'published',
    createdAt: toIso(doc.createdAt),
    updatedAt: toIso(doc.updatedAt),
  };
}

/** Query parameter first, then the signed-in user's preference, then French. */
async function resolveRequestLanguage(req: Request): Promise<SupportedLanguage> {
  const fromQuery = normalizeLanguage(req.query.language);
  if (fromQuery) return fromQuery;
  if (req.session.userId) {
    return resolveUserLanguage(req.session.userId);
  }
  return DEFAULT_LANGUAGE;
}

/**
 * Exact week first; otherwise the latest lesson at or before that week, so a
 * Monday-morning request before the CronJob has run still returns content.
 */
async function findLesson(
  db: mongoose.mongo.Db,
  language: SupportedLanguage,
  weekStart: Date,
): Promise<GrammarLessonDoc | null> {
  const lessons = db.collection<GrammarLessonDoc>(LESSONS_COLLECTION);

  const exact = await lessons.findOne({
    weekStart,
    language,
    status: { $ne: 'draft' },
  });
  if (exact) return exact;

  return lessons
    .find({
      language,
      weekStart: { $lte: weekStart },
      status: { $ne: 'draft' },
    })
    .sort({ weekStart: -1 })
    .limit(1)
    .next();
}

function getDb(): mongoose.mongo.Db | null {
  return mongoose.connection.db ?? null;
}

/**
 * GET /api/grammar-lessons/current?language=fr|en
 *
 * The lesson for the current week, falling back to the most recent published
 * lesson when this week's job has not run yet.
 */
router.get('/current', async (req: Request, res: Response) => {
  const db = getDb();
  if (!db) {
    log.error('MongoDB is not connected - cannot serve the current grammar lesson');
    res.status(503).json({ error: 'Service unavailable' });
    return;
  }

  try {
    const language = await resolveRequestLanguage(req);
    const doc = await findLesson(db, language, currentWeekStart());

    if (!doc) {
      res.status(404).json({ error: 'No grammar lesson available yet' });
      return;
    }

    res.setHeader('Cache-Control', CACHE_HEADER);
    res.json({ lesson: serializeLesson(doc) });
  } catch (err) {
    log.error({ err }, 'failed to load the current grammar lesson');
    res.status(500).json({ error: 'Failed to load grammar lesson' });
  }
});

/**
 * GET /api/grammar-lessons/:week?language=fr|en
 *
 * `:week` is any `YYYY-MM-DD`; the lesson for that week is returned, or the
 * most recent lesson before it when that exact week has no lesson.
 */
router.get('/:week', async (req: Request, res: Response) => {
  const weekParam = typeof req.params.week === 'string' ? req.params.week : '';
  const weekStart = parseWeek(weekParam);
  if (!weekStart) {
    res.status(400).json({ error: 'Invalid week: expected YYYY-MM-DD' });
    return;
  }

  const db = getDb();
  if (!db) {
    log.error({ week: weekParam }, 'MongoDB is not connected - cannot serve grammar lessons');
    res.status(503).json({ error: 'Service unavailable' });
    return;
  }

  try {
    const language = await resolveRequestLanguage(req);
    const doc = await findLesson(db, language, weekStart);

    if (!doc) {
      res.status(404).json({ error: 'No grammar lesson available for this week' });
      return;
    }

    res.setHeader('Cache-Control', CACHE_HEADER);
    res.json({ lesson: serializeLesson(doc) });
  } catch (err) {
    log.error({ err, week: weekParam }, 'failed to load a grammar lesson');
    res.status(500).json({ error: 'Failed to load grammar lesson' });
  }
});

export default router;
