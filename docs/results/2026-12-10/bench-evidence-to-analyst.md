## Benchmark: evidence-to-analyst

| Configuration | Bugs found | False reports | Triage accuracy | Coverage | $ per run | Minutes |
| --- | --- | --- | --- | --- | --- | --- |
| evidence-to-analyst | 14 / 20 | 19 | 52% | 33 / 37 | $0.26 | 15 |

- By type: api_logic 5/6, auth 3/4, ui 2/4, data 1/3, error_handling 3/3
- Tests: 45; valid on the clean app at first run 40, after repair 44; repairs 4/4
- Clean run `20261210-083848-7a2b4a`: 1 false reports, 4/5 verdicts right
- Options: `{'max_usd': 5.0, 'plan_review': False, 'publish_tests': False, 'max_repairs': 3, 'explore': True, 'fresh': False, 'spec_context': 'rag'}`

| Bug | Type | Detected | Reports | False | Verdicts right | $ |
| --- | --- | --- | --- | --- | --- | --- |
| B01 | api_logic | ❌ | 2 | 2 | 2/3 | 0.012 |
| B02 | api_logic | ✅ | 2 | 1 | 2/3 | 0.009 |
| B03 | api_logic | ✅ | 2 | 1 | 1/2 | 0.005 |
| B04 | api_logic | ✅ | 2 | 1 | 2/3 | 0.011 |
| B05 | auth | ✅ | 2 | 1 | 1/2 | 0.006 |
| B06 | auth | ✅ | 2 | 1 | 1/2 | 0.005 |
| B07 | data | ✅ | 1 | 0 | 2/2 | 0.006 |
| B08 | error_handling | ✅ | 2 | 1 | 3/4 | 0.008 |
| B09 | ui | ❌ | 1 | 1 | 0/2 | 0.004 |
| B10 | ui | ✅ | 2 | 1 | 1/2 | 0.004 |
| B11 | ui | ✅ | 1 | 0 | 0/1 | 0.002 |
| B12 | ui | ❌ | 1 | 1 | 0/1 | 0.002 |
| B13 | auth | ❌ | 1 | 1 | 0/1 | 0.002 |
| B14 | auth | ✅ | 2 | 1 | 1/2 | 0.005 |
| B15 | data | ❌ | 1 | 1 | 0/1 | 0.002 |
| B16 | data | ❌ | 1 | 1 | 0/1 | 0.002 |
| B17 | error_handling | ✅ | 2 | 1 | 1/2 | 0.005 |
| B18 | error_handling | ✅ | 2 | 1 | 1/2 | 0.004 |
| B19 | api_logic | ✅ | 1 | 0 | 0/1 | 0.002 |
| B20 | api_logic | ✅ | 2 | 1 | 1/2 | 0.006 |
