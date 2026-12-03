## Benchmark: no-explorer

| Configuration | Bugs found | False reports | Triage accuracy | Coverage | $ per run | Minutes |
| --- | --- | --- | --- | --- | --- | --- |
| no-explorer | 13 / 20 | 16 | 58% | 27 / 37 | $0.23 | 28 |

- By type: api_logic 3/6, auth 3/4, ui 4/4, data 0/3, error_handling 3/3
- Tests: 30; valid on the clean app at first run 27, after repair 29; repairs 2/3
- Clean run `20261201-000631-5efbbe`: 1 false reports, 2/3 verdicts right
- Options: `{'max_usd': 5.0, 'plan_review': False, 'publish_tests': False, 'max_repairs': 3, 'explore': False, 'spec_context': 'rag'}`

| Bug | Type | Detected | Reports | False | Verdicts right | $ |
| --- | --- | --- | --- | --- | --- | --- |
| B01 | api_logic | ❌ | 2 | 2 | 3/4 | 0.015 |
| B02 | api_logic | ✅ | 2 | 1 | 1/2 | 0.006 |
| B03 | api_logic | ❌ | 1 | 1 | 0/1 | 0.002 |
| B04 | api_logic | ❌ | 1 | 1 | 2/2 | 0.006 |
| B05 | auth | ✅ | 2 | 1 | 1/2 | 0.007 |
| B06 | auth | ✅ | 2 | 1 | 1/2 | 0.006 |
| B07 | data | ❌ | 1 | 1 | 0/1 | 0.002 |
| B08 | error_handling | ✅ | 1 | 0 | 2/2 | 0.003 |
| B09 | ui | ✅ | 2 | 1 | 1/2 | 0.005 |
| B10 | ui | ✅ | 2 | 1 | 1/2 | 0.004 |
| B11 | ui | ✅ | 1 | 0 | 0/1 | 0.002 |
| B12 | ui | ✅ | 2 | 1 | 1/2 | 0.005 |
| B13 | auth | ❌ | 1 | 1 | 0/1 | 0.002 |
| B14 | auth | ✅ | 2 | 1 | 1/2 | 0.007 |
| B15 | data | ❌ | 0 | 0 | 1/1 | 0.001 |
| B16 | data | ❌ | 0 | 0 | 1/1 | 0.001 |
| B17 | error_handling | ✅ | 1 | 0 | 2/2 | 0.005 |
| B18 | error_handling | ✅ | 2 | 1 | 1/2 | 0.005 |
| B19 | api_logic | ✅ | 1 | 0 | 0/1 | 0.002 |
| B20 | api_logic | ✅ | 2 | 1 | 1/2 | 0.006 |
