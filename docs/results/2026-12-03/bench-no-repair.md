## Benchmark: no-repair

| Configuration | Bugs found | False reports | Triage accuracy | Coverage | $ per run | Minutes |
| --- | --- | --- | --- | --- | --- | --- |
| no-repair | 14 / 20 | 5 | 96% | 26 / 37 | $0.36 | 18 |

- By type: api_logic 4/6, auth 2/4, ui 3/4, data 2/3, error_handling 3/3
- Tests: 31; valid on the clean app at first run 26, after repair 26; repairs 0/0
- Clean run `20261201-003453-f82559`: 1 false reports, 4/5 verdicts right
- Options: `{'max_usd': 5.0, 'plan_review': False, 'publish_tests': False, 'max_repairs': 0, 'explore': True, 'spec_context': 'rag'}`

| Bug | Type | Detected | Reports | False | Verdicts right | $ |
| --- | --- | --- | --- | --- | --- | --- |
| B01 | api_logic | ❌ | 1 | 1 | 7/7 | 0.016 |
| B02 | api_logic | ✅ | 1 | 0 | 7/7 | 0.016 |
| B03 | api_logic | ✅ | 2 | 1 | 5/6 | 0.014 |
| B04 | api_logic | ✅ | 1 | 0 | 6/6 | 0.011 |
| B05 | auth | ❌ | 0 | 0 | 5/5 | 0.010 |
| B06 | auth | ✅ | 1 | 0 | 6/6 | 0.011 |
| B07 | data | ✅ | 1 | 0 | 6/6 | 0.013 |
| B08 | error_handling | ✅ | 2 | 1 | 5/6 | 0.012 |
| B09 | ui | ✅ | 1 | 0 | 6/6 | 0.010 |
| B10 | ui | ✅ | 1 | 0 | 4/5 | 0.008 |
| B11 | ui | ✅ | 1 | 0 | 6/6 | 0.012 |
| B12 | ui | ❌ | 0 | 0 | 5/5 | 0.008 |
| B13 | auth | ✅ | 1 | 0 | 6/6 | 0.010 |
| B14 | auth | ❌ | 0 | 0 | 5/5 | 0.009 |
| B15 | data | ✅ | 1 | 0 | 6/6 | 0.010 |
| B16 | data | ❌ | 0 | 0 | 5/5 | 0.007 |
| B17 | error_handling | ✅ | 2 | 1 | 5/6 | 0.013 |
| B18 | error_handling | ✅ | 1 | 0 | 6/6 | 0.010 |
| B19 | api_logic | ✅ | 1 | 0 | 6/6 | 0.010 |
| B20 | api_logic | ❌ | 0 | 0 | 5/5 | 0.007 |
