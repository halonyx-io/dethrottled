# What an MCP session costs in context

Every MCP session loads the server's initialize instructions and the tools/list
result (each tool's name, description and input schema) before its first call.
Claude Code, OpenClaw and most other clients put both into the model's context, so
they are paid on every session whether the tools are used or not. Nyx, Bert and
Lumina, the agents that use dethrottled every day, said 21 tools was too many.

`scripts/mcp_tool_cost.py` measures both parts per profile: characters, and an
estimate of tokens as characters / 4 (the common rough rule for English and JSON;
no tokenizer is involved, so read the figures as relative, not exact).

## 2026-12-19: 1.11.4 against 1.12.0

1.11.4 was measured from its PyPI package over stdio (`dethrottled mcp`) on Python
3.13, 1.12.0 from the release branch in-process. Same script, same counting.

Python matters here. 3.13 strips docstring indentation when it compiles; 3.12, which
the Docker images run, does not, and the MCP SDK sends the docstring as the tool
description. So the 1.11.4 adapters image served each description with four spaces
on every line: 10,224 tokens per session for full and 7,102 for core, measured in
that image, a little more than the figures below. 1.12.0 normalises descriptions
when it registers them, so the checkout, the 3.12 images and a 3.13 install serve
the same text (checked: identical totals in the 1.12.0 adapters image). The table
uses the smaller 1.11.4 figures.

| Profile | 1.11.4 tools | 1.11.4 tokens per session | 1.12.0 tools | 1.12.0 tokens per session | Change |
|---|---|---|---|---|---|
| full (default) | 21 | 10,111 | 10 | 5,375 | −47% |
| core | 6 | 7,033 | 6 | 4,098 | −42% |
| legacy (1.11 names) | | | 21 | 6,096 | |

Where it came from, for the default profile:

| Part | 1.11.4 | 1.12.0 |
|---|---|---|
| Instructions | 3,014 | 1,211 |
| Tool definitions | 7,097 | 4,163 |

- **Merging tools** (21 into 10) saved about 700 tokens by itself: most of the
  weight was in the schemas, not the tool count.
- **Schemas** lost pydantic's `title` on every property (it repeats the name) and
  the `anyOf [T, null]` + `default: null` of every optional argument (it says no
  more than leaving the argument out). Calls are still validated against the full
  model, unknown arguments refused, so nothing was loosened.
- **Descriptions and instructions** were rewritten shorter with the same rules.
  The instructions went from 12,056 to 4,847 characters.

The plan's own target for `core` was 2,500 tokens of tool definitions; it reached
2,887. Going further would mean a `core` `fetch` with fewer arguments than the
default one, a second contract for the same tool, so it stopped there.

1.12.0.json was re-recorded on 20 Dec, after `search` began listing its
`categories` values and `document`'s image size took the API's minimum: 8 tokens
more per session in every profile (the table shows the re-recorded figures).

`legacy` keeps the 21 names of 1.11 for one release; it costs less than 1.11.4
did because it shares the shorter instructions and the cleaned schemas.

## 2026-12-20: 1.13.1

`legacy` was removed in 1.13.0. 1.13.1 adds arguments agents asked for or were
refused (`fetch_job` `limit`, `document` `url` and `max_chars`, `response_format`
on more actions) and states every numeric bound the API enforces, so a client sees
the limits before it calls. That costs about 200 tokens per session:

| Profile | Tools | 1.12.0 tokens per session | 1.13.1 tokens per session | Change |
|---|---|---|---|---|
| full (default) | 10 | 5,375 | 5,575 | +4% |
| core | 6 | 4,098 | 4,253 | +4% |

## Check

```sh
python3 evaluations/mcp-tool-cost/verify.py evaluations/mcp-tool-cost/results/2026-12-20 --current 1.13.1
```

It checks the hashes, recomputes every total from the per-tool rows, and with
`--current` measures this checkout and fails if it no longer matches the named
file (re-record it with `python scripts/mcp_tool_cost.py --json`).
`tests/test_mcp_tool_cost.py` runs this against the newest recording.
