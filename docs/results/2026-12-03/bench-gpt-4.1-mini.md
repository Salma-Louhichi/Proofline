## Benchmark: gpt-4.1-mini

| Configuration | Bugs found | False reports | Triage accuracy | Coverage | $ per run | Minutes |
| --- | --- | --- | --- | --- | --- | --- |
| gpt-4.1-mini | 16 / 20 | 37 | 46% | 19 / 37 | $0.40 | 23 |

- By type: api_logic 5/6, auth 3/4, ui 3/4, data 2/3, error_handling 3/3
- Tests: 40; valid on the clean app at first run 21, after repair 37; repairs 16/19
- Clean run `20261203-223908-f402f9`: 3 false reports, 16/19 verdicts right
- Options: `{'max_usd': 5.0, 'model': 'gpt-4.1-mini', 'plan_review': False, 'publish_tests': False, 'max_repairs': 3, 'explore': True, 'spec_context': 'rag'}`

| Bug | Type | Detected | Reports | False | Verdicts right | $ |
| --- | --- | --- | --- | --- | --- | --- |
| B01 | api_logic | ✅ | 3 | 1 | 1/3 | 0.010 |
| B02 | api_logic | ✅ | 4 | 3 | 2/4 | 0.013 |
| B03 | api_logic | ✅ | 3 | 1 | 1/3 | 0.010 |
| B04 | api_logic | ✅ | 2 | 1 | 3/4 | 0.012 |
| B05 | auth | ❌ | 2 | 2 | 0/2 | 0.005 |
| B06 | auth | ✅ | 3 | 2 | 1/3 | 0.010 |
| B07 | data | ✅ | 3 | 1 | 1/3 | 0.008 |
| B08 | error_handling | ✅ | 3 | 2 | 2/4 | 0.009 |
| B09 | ui | ✅ | 3 | 1 | 1/3 | 0.007 |
| B10 | ui | ✅ | 3 | 2 | 1/3 | 0.007 |
| B11 | ui | ✅ | 3 | 2 | 1/3 | 0.008 |
| B12 | ui | ❌ | 2 | 2 | 0/2 | 0.005 |
| B13 | auth | ✅ | 3 | 2 | 1/3 | 0.008 |
| B14 | auth | ✅ | 3 | 2 | 1/3 | 0.008 |
| B15 | data | ✅ | 3 | 1 | 1/3 | 0.007 |
| B16 | data | ❌ | 2 | 2 | 0/2 | 0.005 |
| B17 | error_handling | ✅ | 3 | 1 | 1/3 | 0.008 |
| B18 | error_handling | ✅ | 3 | 2 | 1/3 | 0.008 |
| B19 | api_logic | ❌ | 2 | 2 | 0/2 | 0.005 |
| B20 | api_logic | ✅ | 3 | 2 | 1/3 | 0.007 |
