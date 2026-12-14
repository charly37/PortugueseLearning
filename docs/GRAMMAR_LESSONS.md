# Weekly Grammar Lessons

Backend pipeline that writes one European Portuguese grammar lesson per week per learner
language (`fr`, `en`) into MongoDB, plus the public UI that displays it at `/grammar-lesson`.

Content scope: **explanations and examples only** — no exercises and no audio. Quizzes and
audio generation are still phase 2.

| | |
|---|---|
| Generator | `GrammarCreatorAgent/GrammarCreatorAgent.py` |
| CronJob | `helm/portuguese-learning/templates/grammar-creator-agent-cronjob.yaml` (one per language, Monday) |
| Collections | `grammar_lessons` (content), `grammar_syllabus` (ordered topic list) |
| API | `GET /api/grammar-lessons/current`, `GET /api/grammar-lessons/:week` (public) |
| UI | `/grammar-lesson` (`src/client/components/GrammarLessonPage.tsx`) + landing page card |
| Provider | OpenAI via `openai-agents` (`docs/PROVIDERS.md`) |
| Secret | `open-ai-key-grammar-creator` in `portuguese-learning-secrets` |

## How It Works

```mermaid
flowchart LR
    A["Mon 06:30 / 07:30<br/>grammar-creator-agent-fr/en"] --> B["ensure syllabus<br/>grammar_syllabus"]
    B --> C["Phase 1 planner<br/>next topic + outline"]
    C --> D["Phase 2 writer<br/>sections + examples"]
    D --> E["grammar_lessons<br/>{weekStart, language}"]
    E --> F["GET /api/grammar-lessons/current"]
```

1. The job seeds `grammar_syllabus` from `data/grammar-syllabus.json` (idempotent, keyed
   on `slug`) and creates the indexes.
2. The planner reads the next untaught topic plus the three most recent lessons and
   records a plan: topic, level, summary, 2–5 section outline.
3. The writer fills the outline using tool calls (`add_section`, `set_key_points`,
   `save_grammar_lesson`). Each tool validates its input; on `INVALID` the model retries.
4. `save_grammar_lesson` validates the whole lesson and upserts it for
   `(weekStart, language)`. Re-running the job for a week that already has a lesson is a
   no-op unless `--force` is passed, so the schedule never pays for a duplicate lesson.

## Data Model

`grammar_lessons` — unique index `grammar_week_language_unique` on `(weekStart, language)`.

```json
{
  "_id": "ObjectId",
  "weekStart": "2026-12-14T00:00:00.000Z",
  "weekEnd": "2026-12-21T00:00:00.000Z",
  "language": "fr",
  "level": "A1",
  "topic": {
    "slug": "ser-vs-estar",
    "title_pt": "Ser e estar",
    "title_native": "Être : ser ou estar"
  },
  "summary": "1-2 sentences in the learner's language",
  "sections": [
    {
      "heading_pt": "Ser: características permanentes",
      "heading_native": "Ser : les caractéristiques durables",
      "body_native": "Explanation in the learner's language (plain text)",
      "examples": [
        { "pt": "Eu sou português.", "native": "Je suis portugais.", "note": "" }
      ]
    }
  ],
  "keyPoints": ["3-5 takeaways in the learner's language"],
  "source": { "generator": "GrammarCreatorAgent", "model": "gpt-6-luna" },
  "status": "published",
  "createdAt": "Date",
  "updatedAt": "Date"
}
```

`status` defaults to `published`. The API ignores `draft`, leaving room for a future
review step without a migration.

`grammar_syllabus` — unique index on `slug`.

```json
{ "slug": "ser-vs-estar", "order": 4, "level": "A1", "title_pt": "Ser e estar", "source": "seed" }
```

Seed topics come from `data/grammar-syllabus.json` (`source: "seed"`). If the syllabus is
exhausted, the planner proposes a new topic and `save_grammar_lesson` appends it with
`source: "agent"` and the next `order`.

## API

Both routes are public (no session required). `language` defaults to the query parameter,
then the signed-in user's `preferredLanguage`, then `fr`. Unsupported values fall back the
same way.

| Route | Behaviour |
|---|---|
| `GET /api/grammar-lessons/current?language=fr` | Lesson for the current Monday (UTC); falls back to the most recent lesson at or before it |
| `GET /api/grammar-lessons/2026-12-14?language=en` | Lesson for that date; same "latest at or before" fallback; `400` if the date is malformed or impossible (`2026-02-31`) |

Response shape:

```json
{ "lesson": { "id": "...", "weekStart": "...", "language": "fr", "level": "A1", "topic": {}, "summary": "...", "sections": [], "keyPoints": [], "status": "published" } }
```

`404 { "error": "..." }` when no lesson exists; both routes send
`Cache-Control: public, max-age=300`.

## UI

- **Landing page card** — sits directly below the weekly vocabulary challenge card. It
  previews this week's topic (`title_pt` / `title_native`) by fetching
  `/api/grammar-lessons/current?language=<selected language>` and links to `/grammar-lesson`.
- **Lesson page** (`/grammar-lesson`) — public, no account or guest needed. Reads the same
  endpoint using the active UI language and renders the level badge, week range, summary,
  numbered sections (Portuguese heading, native heading, explanation, examples with `note`),
  and the key takeaways card.
- Copy lives under `grammarLesson` in `src/locales/{en,fr}.json`; the API already returns
  native-language text, so only the chrome is translated.

## Running It

```bash
# Both languages for the current week
python3 GrammarCreatorAgent/GrammarCreatorAgent.py --language all

# One language, no MongoDB writes (still calls OpenAI)
python3 GrammarCreatorAgent/GrammarCreatorAgent.py --language fr --dry-run

# Regenerate an existing week, or backfill a specific Monday
python3 GrammarCreatorAgent/GrammarCreatorAgent.py --language en --force
python3 GrammarCreatorAgent/GrammarCreatorAgent.py --language fr --week 2026-11-30
```

Environment: `MONGODB_URI`, `OPEN_AI_KEY` (exported to the SDK as `OPENAI_API_KEY`),
optional `GRAMMAR_SYLLABUS_PATH` when the JSON lives elsewhere.

| Flag | Default | Purpose |
|---|---|---|
| `--language` | `all` | `fr`, `en`, or `all` |
| `--week` | current week | Any `YYYY-MM-DD`; normalised to that Monday 00:00 UTC |
| `--force` | off | Regenerate/replace an existing `(weekStart, language)` lesson |
| `--dry-run` | off | Validate and log, write nothing (skips syllabus seeding too) |
| `--planner-model` | `gpt-6-luna` | High-reasoning curriculum planner |
| `--model` | `gpt-6-luna` | Low-reasoning lesson writer |

## Deployment Notes

- The analytics image must be rebuilt: `pythonDockerBaseImage/Dockerfile` installs
  `GrammarCreatorAgent/requirements.txt` and copies the script.
- Before `helm upgrade`, create the secret key:

  ```bash
  kubectl -n portuguese-learning patch secret portuguese-learning-secrets \
    --type merge -p '{"stringData":{"open-ai-key-grammar-creator":"sk-..."}}'
  ```

- Verify the rendered jobs: `helm template ./helm/portuguese-learning` should contain
  `<release>-grammar-creator-agent-fr` and `<release>-grammar-creator-agent-en`.
- Check a run:

  ```bash
  kubectl -n portuguese-learning get jobs | grep grammar
  kubectl -n portuguese-learning logs job/<release>-grammar-creator-agent-fr-<suffix>
  ```

## Tests

```bash
python3 GrammarCreatorAgent/test_grammar_creator_agent.py
./run-tests.sh tests/grammar-lessons.spec.ts
```

The Python tests need neither `pymongo` nor `openai-agents`: the SDK is imported lazily and
MongoDB is replaced by small in-memory fakes. The Playwright spec covers both the API and
the UI (landing card + `/grammar-lesson`, English and French) against the fixtures seeded by
`tests/start-mongo.js` (`tests/fixtures/grammar/lessons.json`).

## Not Included (Phase 2)

- Exercises/quizzes and progress tracking (the lesson schema leaves room for an
  `exercises` array).
- Audio generation for example sentences.
- Publishing grammar lessons to the podcast feed — the feed slug stays `vocabulary`, and
  grammar episodes are planned to join the same show with a distinct episode title
  (see `docs/PODCAST.md`).
