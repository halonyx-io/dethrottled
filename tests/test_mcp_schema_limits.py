"""Every limit the API enforces on a number is stated in the MCP tool schema.

1.13.0 let MCP accept recency=7 (the API takes 0-1), max_age and page/row
numbers past the API's limits: the agent learned them only from a failed call
(found while recording the demo, 2026-12-20).
"""
from __future__ import annotations

import asyncio

from dethrottled import api_models as api

# Which request bodies each MCP tool sends.
BODIES = {
    "search": [api.SearchBody],
    "fetch": [api.FetchBody],
    "search_and_fetch": [api.SearchFetchBody],
    "research": [api.ResearchBody],
    "crawl_site": [api.SiteBody],
    "drive": [api.DriveBody],
    "document": [api.DocumentReadBody, api.DocumentImageBody, api.StructureBody,
                 api.DocumentStatusBody],
    "fetch_job": [api.FetchJobBody, api.JobReadBody],
}
KEYS = {"ge": "minimum", "le": "maximum", "gt": "exclusiveMinimum", "lt": "exclusiveMaximum"}


def _api_bounds(model, field):
    info = model.model_fields.get(field)
    if info is None:
        return None
    out = {}
    for meta in info.metadata:
        for key in KEYS:
            value = getattr(meta, key, None)
            if value is not None:
                out[key] = value
    return out


def _mcp_bounds(schema):
    out = {}
    for variant in schema.get("anyOf", [schema]):
        for key, name in KEYS.items():
            if variant.get(name) is not None:
                out[key] = variant[name]
    return out


def _tools():
    from dethrottled import mcp_adapter
    return {t.name: t.inputSchema for t in asyncio.run(mcp_adapter.mcp.list_tools())}


def test_mcp_numbers_state_the_api_limits():
    tools, problems = _tools(), []
    for name, models in BODIES.items():
        for field, schema in tools[name].get("properties", {}).items():
            types = {v.get("type") for v in schema.get("anyOf", [schema])}
            if not types & {"integer", "number"}:
                continue
            mcp = _mcp_bounds(schema)
            for model in models:
                bounds = _api_bounds(model, field)
                if not bounds:
                    continue
                for key in ("le", "lt"):
                    if key in bounds and not (key in mcp and mcp[key] <= bounds[key]):
                        problems.append(f"{name}.{field}: API {key} {bounds[key]}, MCP {mcp}")
                for key in ("ge", "gt"):
                    if key in bounds and not (key in mcp and mcp[key] >= bounds[key]):
                        problems.append(f"{name}.{field}: API {key} {bounds[key]}, MCP {mcp}")
    assert not problems, "\n".join(problems)


def test_every_tool_with_a_body_is_mapped():
    unmapped = set(_tools()) - set(BODIES) - {"corpus_search", "server_info"}
    assert not unmapped, unmapped


def test_recency_says_it_is_a_weight_not_days():
    schema = _tools()["search"]["properties"]["recency"]
    assert schema["maximum"] == 1 and "not days" in schema["description"]
