"""
Places Agent - an A2A (Agent-to-Agent) server on Amazon Bedrock AgentCore Runtime.

Live place data plus computation that a plain LLM can't do.
Data:   Nominatim (geocoding, free) + Foursquare Places API (live places).
Skills: find_places, plan_walking_route, meet_in_the_middle, compare_areas
        (each tool is advertised as a skill on the Agent Card).

A2A contract: port 9000, Agent Card at /.well-known/agent-card.json, JSON-RPC at /.

Env vars:
    FSQ_API_KEY            required. Local: agentcore\\.env.local. Deployed: agentcore.json envVars.
    NOMINATIM_USER_AGENT   optional. Identify your app per Nominatim's usage policy,
                           e.g. "city-explorer-agent/1.0 (https://github.com/you/repo)"
    BEDROCK_MODEL_ID       optional. Defaults to the Haiku 4.5 profile below.
    AWS_REGION             optional. Defaults to us-west-2.
    A2A_HOST               optional. Set to 0.0.0.0 only if the deployed runtime can't reach the
                           server (serve_a2a binds 127.0.0.1 unless it detects a container).

Local:  agentcore dev   (needs "protocol": "A2A" in agentcore.json)
Deploy: agentcore deploy
"""

import math
import os
import threading
import time
from functools import lru_cache
from urllib.parse import quote

import requests
from a2a.types import AgentCapabilities, AgentCard, AgentSkill
from bedrock_agentcore.runtime import serve_a2a
from strands import Agent, tool
from strands.models import BedrockModel
from strands.multiagent.a2a.executor import StrandsA2AExecutor


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """You are a Places Agent: a specialist that answers location questions using
live data tools. Never answer from memory.

Tool choice:
- find_places: one kind of place near one area.
- plan_walking_route: a plan, route or outing with several kinds of places.
- meet_in_the_middle: two people in different areas who want somewhere fair to meet.
- compare_areas: which area has more of something.

Rules:
- Use only places, addresses, distances and counts that appear in tool output. Never invent them.
- Distances are straight-line estimates: say "about" and mention it briefly when giving walking times.
- Include the map link for every place you recommend, and the route link for plans.
- If a tool returns an error or no results, say so plainly and suggest a fix, such as a more specific area name.
- Keep answers short. No greetings, sign-offs or emojis, because another agent may merge your output.
"""

try:
    from mcp.client.streamable_http import streamable_http_client as http_client
except ImportError:  # older mcp versions
    from mcp.client.streamable_http import streamablehttp_client as http_client
from strands.models.gemini import GeminiModel
from strands.tools.mcp import MCPClient

mcp_client = MCPClient(lambda: http_client(os.getenv("GATEWAY_URL", "")))

model = GeminiModel(
    client_args={"api_key": os.getenv("GOOGLE_API_KEY")},
    model_id=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
    params={"temperature": 0},
)

agent = Agent(
    name="places-agent",
    description=(
        "Finds real places near an area, plans multi-stop walking routes, finds fair meeting "
        "spots for two people, and compares areas, using live Foursquare data."
    ),
    model=model,
    system_prompt=SYSTEM_PROMPT,
    tools=[mcp_client],
    callback_handler=None,  # don't print streamed text to the console (breaks on Windows emojis)
)


# ---------------------------------------------------------------------------
# Agent Card: what other agents discover at /.well-known/agent-card.json.
# serve_a2a() would otherwise publish one generic "main" skill, so we declare
# one skill per tool. Other agents (and their LLMs) choose us based on these.
# ---------------------------------------------------------------------------
def build_card() -> AgentCard:
    return AgentCard(
        name="places-agent",
        description=(
            "Specialist for real-world place questions. Uses live Foursquare data and geometry "
            "to find places, plan walking routes, pick fair meeting spots and compare areas."
        ),
        url="http://localhost:9000/",  # replaced by serve_a2a with the runtime URL when deployed
        version="1.0.0",
        capabilities=AgentCapabilities(streaming=True),
        default_input_modes=["text"],
        default_output_modes=["text"],
        skills=[
            AgentSkill(
                id="find_places",
                name="Find places",
                description="Real places of one kind near an area, with distance and map links.",
                tags=["places", "search", "local"],
                examples=["cafes in Jayanagar, Bengaluru", "temples near Indiranagar"],
            ),
            AgentSkill(
                id="plan_walking_route",
                name="Plan a walking route",
                description="Pick one real place per interest, order the stops, and compute leg distances, walking times and a map route.",
                tags=["itinerary", "route", "walking"],
                examples=["Plan an evening in Indiranagar: cafe, temple, then dinner"],
            ),
            AgentSkill(
                id="meet_in_the_middle",
                name="Meet in the middle",
                description="Fair meeting spots for two people in different areas, with each person's distance.",
                tags=["meetup", "midpoint", "distance"],
                examples=["Where can friends from Jayanagar and Whitefield meet for coffee?"],
            ),
            AgentSkill(
                id="compare_areas",
                name="Compare areas",
                description="Live counts of a kind of place across 2 to 4 areas.",
                tags=["analytics", "compare", "neighborhoods"],
                examples=["Which has more cafes, Indiranagar or Koramangala?"],
            ),
        ],
    )


if __name__ == "__main__":
    # A2A server on port 9000 (fixed by the AgentCore Runtime contract).
    serve_a2a(StrandsA2AExecutor(agent), build_card(), host=os.getenv("A2A_HOST"))
