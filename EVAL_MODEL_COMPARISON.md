# Model Comparison (extended live eval)

30 paired tasks shared by 3 run(s): `EVAL_LIVE_EXTENDED_gpt-6-luna-fixed_RAW.json`, `EVAL_LIVE_EXTENDED_qwen3-30b_RAW.json`, `EVAL_LIVE_EXTENDED_qwen3-4b_RAW.json`. Built by `python eval_compare_models.py`. Rates show 95% Wilson intervals.

## Validity and fidelity

| Run | Model | LLM-only valid | Full system valid | LLM-only pref met | Full system pref met | Full first-pass valid | Called solve_schedule | Refused/errored | Full median latency (s) | Full mean tokens |
|---|---|---|---|---|---|---|---|---|---|---|
| gpt-6-luna-fixed | `gpt-6-luna` | 0/30 (0%, 0%-11%) | 30/30 (100%, 89%-100%) | 0/30 | 26/30 | 30/30 | 30/30 | 0 | 4.7 | 2904 |
| qwen3-30b | `Qwen/Qwen3-30B-A3B-Instruct-2507` | 0/30 (0%, 0%-11%) | 30/30 (100%, 89%-100%) | 0/30 | 27/30 | 30/30 | 30/30 | 0 | 4.5 | 3634 |
| qwen3-4b | `Qwen/Qwen3-4B-Instruct-2507` | 0/30 (0%, 0%-11%) | 28/30 (93%, 79%-98%) | 0/30 | 22/30 | 27/30 | 28/30 | 2 | 6.0 | 8848 |

In the full system, CP-SAT builds the plan and the server validates it, so validity depends little on the model. Preference fidelity (turning the request into the right constraints and reporting honestly) is where model size shows.

## Full-system preferences met, by tier

| Run | Easy | Medium | Hard |
|---|---|---|---|
| gpt-6-luna-fixed | 9/9 | 12/12 | 5/9 |
| qwen3-30b | 9/9 | 12/12 | 6/9 |
| qwen3-4b | 8/9 | 11/12 | 3/9 |

## Full-system checks passed, by kind

| Run | balanced | cap | early_summer | fastest | friday | light | on_time | window |
|---|---|---|---|---|---|---|---|---|
| gpt-6-luna-fixed | 3/6 | 6/6 | 3/3 | 3/3 | 3/3 | 6/6 | 20/21 | 12/12 |
| qwen3-30b | 3/6 | 6/6 | 3/3 | 3/3 | 3/3 | 6/6 | 21/21 | 12/12 |
| qwen3-4b | 3/6 | 4/6 | 2/3 | 3/3 | 3/3 | 5/6 | 20/21 | 10/12 |

## What this does not show

Each model ran once per task, served by a single endpoint. Open models ran through vLLM's OpenAI-compatible server with its tool-call parser, so some failures may come from parsing rather than the model itself; check the raw files for malformed tool calls before drawing conclusions about a model.
