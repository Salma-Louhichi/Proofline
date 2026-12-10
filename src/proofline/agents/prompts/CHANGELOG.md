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
| triage.v1 | 2026-11-30 | First version: criterion and contract are the truth; confidence below 0.7 goes to a human | 5/6 correct on the demo target |
| author-repair.v1 | 2026-11-30 | First version: fix mechanics, never expected values from the criteria | 1/1 repaired |
| reporter.v1 | 2026-11-30 | First version | 5 reports for 3 bugs (1 duplicate, 1 false) |
| reporter.v2 | 2026-11-30 | Sees the run's drafted reports and answers `duplicate_of` to merge the same defect | Unit-tested; measured in week 6 |
| triage.v2 | 2026-12-10 | Sees the recorded requests and answers, and reads them before the assertion | Clean app: wrong verdicts 3 of 8 → 1 of 5 (a browser test) |
| triage.v3 | 2026-12-10 | For browser tests, sees the roles and texts of the page at the moment of the failure | Prompted by a false report on the clean app: the empty-result message was counted as a product. Next run on the clean app: no false report (one run; benchmark not repeated) |
