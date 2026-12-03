## Benchmark: no-rag

| Configuration | Bugs found | False reports | Triage accuracy | Coverage | $ per run | Minutes |
| --- | --- | --- | --- | --- | --- | --- |
| no-rag | 19 / 20 | 45 | 59% | 4 / 37 | $0.80 | 53 |

- By type: api_logic 6/6, auth 4/4, ui 4/4, data 2/3, error_handling 3/3
- Tests: 40; valid on the clean app at first run 4, after repair 34; repairs 30/36
- Clean run `20261130-231345-fb76c2`: 2 false reports, 34/36 verdicts right
- Options: `{'max_usd': 5.0, 'plan_review': False, 'publish_tests': False, 'max_repairs': 3, 'explore': True, 'spec_context': 'none'}`

| Bug | Type | Detected | Reports | False | Verdicts right | $ |
| --- | --- | --- | --- | --- | --- | --- |
| B01 | api_logic | ✅ | 4 | 2 | 2/5 | 0.019 |
| B02 | api_logic | ✅ | 4 | 2 | 3/6 | 0.019 |
| B03 | api_logic | ✅ | 4 | 2 | 1/5 | 0.021 |
| B04 | api_logic | ✅ | 2 | 1 | 3/5 | 0.015 |
| B05 | auth | ✅ | 4 | 3 | 2/5 | 0.014 |
| B06 | auth | ✅ | 3 | 2 | 3/5 | 0.016 |
| B07 | data | ✅ | 4 | 2 | 2/5 | 0.015 |
| B08 | error_handling | ✅ | 4 | 3 | 3/6 | 0.016 |
| B09 | ui | ✅ | 4 | 2 | 2/5 | 0.018 |
| B10 | ui | ✅ | 3 | 2 | 3/5 | 0.014 |
| B11 | ui | ✅ | 4 | 3 | 2/5 | 0.012 |
| B12 | ui | ✅ | 3 | 2 | 1/4 | 0.010 |
| B13 | auth | ✅ | 3 | 2 | 3/5 | 0.015 |
| B14 | auth | ✅ | 4 | 3 | 2/5 | 0.013 |
| B15 | data | ✅ | 3 | 2 | 1/5 | 0.012 |
| B16 | data | ❌ | 3 | 3 | 1/4 | 0.011 |
| B17 | error_handling | ✅ | 3 | 2 | 1/4 | 0.011 |
| B18 | error_handling | ✅ | 3 | 2 | 3/5 | 0.014 |
| B19 | api_logic | ✅ | 2 | 1 | 4/5 | 0.012 |
| B20 | api_logic | ✅ | 3 | 2 | 3/5 | 0.014 |
