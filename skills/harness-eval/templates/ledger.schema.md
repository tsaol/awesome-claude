# ledger.jsonl - one JSON object per trial

| field | type | meaning |
|---|---|---|
| task | str | task id |
| harness | str | arm name |
| repeat | int | 0-based repeat index (informational; analysis orders by `started`) |
| started | str | ISO time the trial started |
| outcome | str | completed / ceiling / agent_error / infra |
| verdict | str | pass / fail (pass-fail frameworks); omit or "score" for scored frameworks |
| score | float | 0..1 for scored frameworks (module score after safety gates) |
| served_model | str | model id the provider actually served |
| tok_in, tok_out, tok_cw, tok_cr | int | input (cache-exclusive), output, cache write, cache read |
| model_calls, tool_calls | int | counts |
| agent_wall_s | float | agent wall time |
| refused | bool | provider safety stop (content filtered, 0 tokens, no tool calls) |
| job | str | job / pass name |
