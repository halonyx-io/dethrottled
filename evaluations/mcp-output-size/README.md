# How large an MCP result can an agent read?

A tool result is only useful if it reaches the model. Claude Code moves a result
over its limit (`MAX_MCP_OUTPUT_TOKENS`) out of the model's view and into a file; an
agent without file tools then cannot read it at all. Dogfooding 1.13.0 on 20 Dec
2026, twelve Claude Code agents hit this with a YouTube read (176 KB of caption
cues), research bundles of 100,000 to 140,000 characters and a six-URL fetch.

## 2026-12-20: where the limit is

`probe.sh` serves results of a fixed size through the real MCP adapter and asks
Claude Code (2.x, default settings) whether it saw the last row. Ten rows of
evenly spread text, so a result was either delivered whole or set aside:

| Result size (characters) | research | fetch |
|---|---|---|
| 40,000 | seen | seen |
| 45,000 | | seen |
| 50,000 | | set aside |
| 55,000 | | set aside |
| 60,000 | set aside | set aside |
| 80,000 | set aside | set aside |
| 100,000 | set aside | set aside |

So the limit sits between 45,000 and 50,000 characters. Other clients differ;
this is the one most of dethrottled's agents use.

## What 1.13.1 changed

The MCP defaults now aim at about 40,000 characters, leaving room for a long title
or a busy row:

- research reads eight sources of 2,000 characters (REST keeps ten of 12,000)
- fetch without `max_chars` shares 20,000 characters among its URLs
- fetch_job reads return three sources a call
- concise rows collapse routine metadata to its outcome (see the API guide)

Measured through the stdio adapter against the 1.13.1 candidate, the same day, at
the defaults (live sites, so sizes vary a little run to run):

| Call | Characters |
|---|---|
| research, four different questions | 35,899 to 39,701 |
| fetch, 1 URL | 4,005 |
| fetch, 4 URLs | 17,454 |
| fetch, 10 URLs | 38,858 |
| fetch, a one-hour YouTube talk (captions) | 36,973 |
| fetch_job read | 14,692 |

The largest research bundle held a 42-page EPA PDF whose per-page detail is most of
its row; before PDF pages stated their layout fields once, that bundle was 41,745.

An agent that needs more asks for it: `max_chars`, `max_sources`, `limit`, or
`response_format: "detailed"`.
