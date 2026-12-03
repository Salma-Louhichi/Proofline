## Benchmark: full

| Configuration | Bugs found | False reports | Triage accuracy | Coverage | $ per run | Minutes |
| --- | --- | --- | --- | --- | --- | --- |
| full | 14 / 20 | 3 | 92% | 31 / 37 | $0.24 | 15 |

- By type: api_logic 4/6, auth 3/4, ui 3/4, data 1/3, error_handling 3/3
- Tests: 41; valid on the clean app at first run 34, after repair 40; repairs 6/6
- Clean run `20261130-223846-6888d8`: 1 false reports, 6/7 verdicts right
- Options: `{'max_usd': 5.0, 'plan_review': False, 'publish_tests': False, 'max_repairs': 3, 'explore': True, 'spec_context': 'rag'}`

| Bug | Type | Detected | Reports | False | Verdicts right | $ |
| --- | --- | --- | --- | --- | --- | --- |
| B01 | api_logic | ❌ | 1 | 1 | 2/2 | 0.008 |
| B02 | api_logic | ✅ | 1 | 0 | 1/2 | 0.005 |
| B03 | api_logic | ✅ | 1 | 0 | 1/1 | 0.003 |
| B04 | api_logic | ✅ | 2 | 1 | 2/2 | 0.007 |
| B05 | auth | ✅ | 1 | 0 | 1/1 | 0.003 |
| B06 | auth | ✅ | 1 | 0 | 1/1 | 0.003 |
| B07 | data | ✅ | 1 | 0 | 1/1 | 0.003 |
| B08 | error_handling | ✅ | 1 | 0 | 2/2 | 0.004 |
| B09 | ui | ✅ | 1 | 0 | 1/1 | 0.002 |
| B10 | ui | ✅ | 1 | 0 | 1/1 | 0.002 |
| B11 | ui | ✅ | 1 | 0 | 1/1 | 0.003 |
| B12 | ui | ❌ | 0 | 0 | 0/0 | 0.000 |
| B13 | auth | ❌ | 0 | 0 | 0/0 | 0.000 |
| B14 | auth | ✅ | 1 | 0 | 1/1 | 0.003 |
| B15 | data | ❌ | 0 | 0 | 0/0 | 0.000 |
| B16 | data | ❌ | 0 | 0 | 0/0 | 0.000 |
| B17 | error_handling | ✅ | 1 | 0 | 1/1 | 0.003 |
| B18 | error_handling | ✅ | 1 | 0 | 1/1 | 0.003 |
| B19 | api_logic | ❌ | 0 | 0 | 0/0 | 0.000 |
| B20 | api_logic | ✅ | 1 | 0 | 1/1 | 0.003 |
