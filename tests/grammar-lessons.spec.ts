import { test, expect } from '@playwright/test';

// Fixtures seeded by tests/start-mongo.js:
//   tests/fixtures/grammar/lessons.json -> current-week lesson for fr + en
//   one older French lesson for the week of 2026-01-05
test.describe('Grammar lessons API', () => {
  test('serves the current French lesson @smoke', async ({ request }) => {
    const response = await request.get('/api/grammar-lessons/current?language=fr');

    expect(response.status()).toBe(200);
    const { lesson } = await response.json();
    expect(lesson.language).toBe('fr');
    expect(lesson.level).toBe('A1');
    expect(lesson.topic.slug).toBe('ser-vs-estar');
    expect(lesson.sections.length).toBe(2);
    expect(lesson.sections[0].examples.length).toBeGreaterThan(0);
    expect(lesson.sections[0].examples[0].pt).toBeTruthy();
    expect(lesson.keyPoints.length).toBeGreaterThanOrEqual(2);
  });

  test('serves the current English lesson', async ({ request }) => {
    const response = await request.get('/api/grammar-lessons/current?language=en');

    expect(response.status()).toBe(200);
    const { lesson } = await response.json();
    expect(lesson.language).toBe('en');
    expect(lesson.sections[0].heading_native).toBe('Ser: lasting characteristics');
  });

  test('falls back to French for an unsupported language', async ({ request }) => {
    const response = await request.get('/api/grammar-lessons/current?language=es');

    expect(response.status()).toBe(200);
    const { lesson } = await response.json();
    expect(lesson.language).toBe('fr');
  });

  test('returns the lesson for an explicit week', async ({ request }) => {
    const response = await request.get('/api/grammar-lessons/2026-01-05?language=fr');

    expect(response.status()).toBe(200);
    const { lesson } = await response.json();
    expect(lesson.weekStart).toBe('2026-01-05T00:00:00.000Z');
    expect(lesson.weekEnd).toBe('2026-01-12T00:00:00.000Z');
  });

  test('rejects an invalid week parameter', async ({ request }) => {
    const malformed = await request.get('/api/grammar-lessons/not-a-date?language=fr');
    expect(malformed.status()).toBe(400);

    const impossible = await request.get('/api/grammar-lessons/2026-02-31?language=fr');
    expect(impossible.status()).toBe(400);
  });
});
