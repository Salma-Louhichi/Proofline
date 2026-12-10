## Benchmark: after-audit

| Configuration | Bugs found | False reports | Triage accuracy | Coverage | $ per run | Minutes |
| --- | --- | --- | --- | --- | --- | --- |
| after-audit | 18 / 20 | 28 | 60% | 30 / 37 | $0.50 | 30 |

- By type: api_logic 5/6, auth 4/4, ui 4/4, data 2/3, error_handling 3/3
- Tests: 42; valid on the clean app at first run 34, after repair 39; repairs 5/6
- Clean run `20261210-074652-dfc56f`: 2 false reports, 5/8 verdicts right
- Options: `{'max_usd': 5.0, 'plan_review': False, 'publish_tests': False, 'max_repairs': 3, 'explore': True, 'fresh': False, 'spec_context': 'rag'}`

| Bug | Type | Detected | Reports | False | Verdicts right | $ |
| --- | --- | --- | --- | --- | --- | --- |
| B01 | api_logic | ❌ | 2 | 2 | 4/6 | 0.020 |
| B02 | api_logic | ✅ | 2 | 1 | 3/5 | 0.020 |
| B03 | api_logic | ✅ | 2 | 0 | 3/4 | 0.015 |
| B04 | api_logic | ✅ | 3 | 2 | 4/5 | 0.016 |
| B05 | auth | ✅ | 2 | 1 | 0/3 | 0.014 |
| B06 | auth | ✅ | 3 | 2 | 2/4 | 0.015 |
| B07 | data | ✅ | 3 | 2 | 2/4 | 0.015 |
| B08 | error_handling | ✅ | 2 | 1 | 4/5 | 0.014 |
| B09 | ui | ✅ | 2 | 0 | 3/4 | 0.012 |
| B10 | ui | ✅ | 3 | 2 | 2/4 | 0.014 |
| B11 | ui | ✅ | 2 | 1 | 3/4 | 0.044 |
| B12 | ui | ✅ | 2 | 1 | 2/4 | 0.014 |
| B13 | auth | ✅ | 2 | 1 | 2/4 | 0.011 |
| B14 | auth | ✅ | 2 | 1 | 3/4 | 0.011 |
| B15 | data | ✅ | 2 | 1 | 1/3 | 0.011 |
| B16 | data | ❌ | 2 | 2 | 1/3 | 0.011 |
| B17 | error_handling | ✅ | 2 | 1 | 3/4 | 0.014 |
| B18 | error_handling | ✅ | 3 | 2 | 2/4 | 0.012 |
| B19 | api_logic | ✅ | 3 | 2 | 2/4 | 0.015 |
| B20 | api_logic | ✅ | 2 | 1 | 3/4 | 0.012 |
