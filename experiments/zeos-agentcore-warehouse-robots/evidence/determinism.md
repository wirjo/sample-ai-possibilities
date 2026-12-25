# Local run vs AgentCore Runtime run

The same scripted mission was run twice against the live Gateway: once from a laptop
(`python -m zeos_warehouse --gateway live`) and once inside AgentCore Runtime
(`python scripts/invoke.py`). The journal is the ordered list of ZEOS kernel events,
timestamped in virtual time, so the two runs can be compared line by line.

| Mission | Local lines | Local sha256 (16) | Runtime lines | Runtime sha256 (16) | Journal identical | Gateway calls identical | Summary identical |
| --- | --- | --- | --- | --- | --- | --- | --- |
| scripted | 114 | `843733ac2b67584d` | 114 | `843733ac2b67584d` | yes | yes | yes |
| misgranted | 109 | `783e12fa01e3c2a5` | 109 | `783e12fa01e3c2a5` | yes | yes | yes |

Apart from the Runtime envelope (`ok`, `session_id`), the only field that differs is the wall-clock
`duration_ms`. A live Claude planner is not deterministic, so this comparison is only made
for the scripted planner. See [live-claude-runs.md](live-claude-runs.md) for the Claude runs.
