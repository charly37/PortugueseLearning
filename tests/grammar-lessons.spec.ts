import { test, expect } from '@playwright/test';
import { setLanguageToEnglish, setLanguageToFrench } from './helpers/language-helper';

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

test.describe('Grammar lesson page', () => {
  test('landing page shows the weekly grammar card after the weekly challenge', async ({ page }) => {
    await setLanguageToEnglish(page);
    await page.goto('/');

    const weeklyHeading = page.getByRole('heading', { name: 'Weekly Challenge' });
    const grammarHeading = page.getByRole('heading', { name: 'Grammar Lesson of the Week' });

    await expect(weeklyHeading).toBeVisible();
    await expect(grammarHeading).toBeVisible();
    // Preview of this week's topic from the seeded lesson
    await expect(page.getByText('Ser e estar')).toBeVisible();

    const weeklyBox = await weeklyHeading.boundingBox();
    const grammarBox = await grammarHeading.boundingBox();
    expect(weeklyBox).not.toBeNull();
    expect(grammarBox).not.toBeNull();
    expect(weeklyBox!.y).toBeLessThan(grammarBox!.y);
  });

  test('reads the grammar lesson without logging in @smoke', async ({ page }) => {
    await setLanguageToEnglish(page);
    await page.goto('/');

    await page.getByRole('button', { name: 'Read Lesson' }).click();
    await expect(page).toHaveURL(/\/grammar-lesson$/);

    await expect(page.getByRole('heading', { level: 4, name: 'Ser e estar' })).toBeVisible();
    await expect(page.getByText('To be: ser or estar')).toBeVisible();
    await expect(
      page.getByText('Learn when to use ser and estar with simple everyday examples.')
    ).toBeVisible();
    await expect(page.getByText('Ser: lasting characteristics')).toBeVisible();
    await expect(page.getByText('Eu sou português.')).toBeVisible();
    await expect(page.getByText('I am Portuguese.')).toBeVisible();
    await expect(page.getByText('Key takeaways')).toBeVisible();
    await expect(
      page.getByText('Ser describes what is lasting: identity, origin, profession.')
    ).toBeVisible();
  });

  test('shows the French lesson for French speakers', async ({ page }) => {
    await setLanguageToFrench(page);
    await page.goto('/grammar-lesson');

    await expect(page.getByRole('heading', { level: 4, name: 'Ser e estar' })).toBeVisible();
    await expect(page.getByText('Être : ser ou estar')).toBeVisible();
    await expect(
      page.getByText("Apprenez à choisir entre ser et estar grâce à des exemples de tous les jours.")
    ).toBeVisible();
    await expect(page.getByText('Ser : les caractéristiques durables')).toBeVisible();
    await expect(page.getByText('À retenir')).toBeVisible();
  });
});
