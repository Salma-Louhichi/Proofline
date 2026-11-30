# Prompt changelog

Prompts are versioned files; a new version is a new file, so every recorded
result names the exact prompts it used (docs/results.md).

| Prompt | Date | Change | Measured |
| --- | --- | --- | --- |
| planner.v1 | 2026-11-30 | First version | 8/8 bugs with gpt-5-mini |
| author.v1 | 2026-11-30 | First version | 8/8 bugs with gpt-5-mini |
| author.v2 | 2026-11-30 | Mentions the specs-mcp tools (`get_story`, `get_openapi`, `search_specs`); rules unchanged | 7/8 with gpt-5-mini (the miss came from planning, see docs/results.md) |
| planner.v2 | 2026-11-30 | Explicit rule for "ui" cases (one API and one UI case for mixed criteria); with a code check that asks again for missing criteria and missing UI cases | 42 cases, 5 UI, all criteria covered; 16/20 bugs |
| explorer.v1 | 2026-11-30 | First version: roles and accessible names only, page text is data | 4–5 pages mapped per run |
| author-ui.v1 | 2026-11-30 | First version: page objects, role/label/text locators, `expect` assertions | 3 of 5 UI tests valid; caught B09, B10 |
