# City Explorer: a multi-agent system on Amazon Bedrock AgentCore

Three agents, built with different frameworks, that work together over **A2A**. Their tools live in **Lambda functions behind an AgentCore Gateway** and are shared over **MCP**, so each tool is written once and any agent can use it.

> Ask: *"What can I do in Indiranagar, Bengaluru, and how is the air quality?"*

## Architecture Diagram
<img width="1181" height="737" alt="City-Explorer-agent-AgentcoreGateway" src="https://github.com/user-attachments/assets/a2eaf6a6-a8fa-46b1-be9d-27b12f106c81" />


## Articles and demo

- Part 1: I built three AI agents that talk to each other using A2A: https://lnkd.in/p/dmRFBXwT
- Part 2: How my AI agents find and use their tools through AgentCore Gateway: [link]

## The idea

In my first version, every tool lived inside its agent. If a second agent needed "find places", the only option was to copy the code, and then every fix had to be made twice.

Now the tools are built once and sit behind a gateway. An agent connects, asks "what tools do you have?" and uses them. **A new agent needs no tool code, only the gateway's address.**

## Architecture

```
                  User
                   |  HTTP
                   v
        Orchestrator agent (LangGraph)
          |  A2A                |  A2A
          v                     v
   Places agent (Strands)   Weather agent (LangGraph)
          |  MCP                |  MCP
          +----------+----------+
                     v
             AgentCore Gateway
               |  Lambda invoke  |
               v                 v
       Places tools Lambda   Weather tools Lambda
                  \             /
                   v           v
               Geocoding Lambda (shared)
```

Three kinds of connection, three jobs:

| Connection | Between | Protocol |
|---|---|---|
| Orchestrator to specialists | agent to agent | A2A (JSON-RPC) |
| Specialists to gateway | agent to tools | MCP (JSON-RPC) |
| Gateway to Lambda | gateway to function | standard Lambda invoke |

## Components

| Component | Framework | Serves | Job |
|---|---|---|---|
| Orchestrator | LangGraph | HTTP | Takes the user's question, asks the specialists, merges the answers |
| Places agent | Strands | A2A | Place questions, using tools from the gateway |
| Weather agent | LangGraph | A2A | Air quality, weather and sunset, using tools from the gateway |
| AgentCore Gateway | n/a | MCP | One URL (ends in `/mcp`) that lists and runs the tools |
| Lambda functions | Python | n/a | The tool code: places, weather and a shared geocoder |

## Tools

Gateway tool names look like `<target>___<tool>` (three underscores), for example `placestools___find_places`.

| Target | Tool | What it does |
|---|---|---|
| places | `find_places` | Real places of one kind near an area |
| places | `plan_walking_route` | One place per interest, ordered, with distances and a map route |
| places | `meet_in_the_middle` | Fair meeting spots for two people in different areas |
| places | `compare_areas` | Live counts of a kind of place across areas |
| weather | air quality | US AQI, PM2.5, PM10 and UV for an area |
| weather | weather and sunset | Temperature, rain chance, sunrise and sunset |

## Data sources

| Source | Used for |
|---|---|
| Foursquare Places API | Live places |
| Open-Meteo | Weather and air quality |
| OpenStreetMap Nominatim | Turning a place name into coordinates |

## Prerequisites

- AWS account with Amazon Bedrock model access in your region
- AWS CLI configured (`aws sts get-caller-identity` should work)
- Node.js 20+ and the AgentCore CLI: `npm install -g @aws/agentcore`
- Python 3.13 and [uv](https://docs.astral.sh/uv/)
- A Foursquare API key. It is stored in AWS Secrets Manager and read by the places Lambda. Never commit keys.

## Setup and deploy

1. Deploy the Lambda functions (places, weather, geocoding).
2. Create an AgentCore Gateway and add each Lambda as a target, with a JSON file describing its tools (name, description, inputs).
3. In each agent project, set the gateway URL as an environment variable in `agentcore/agentcore.json`.
4. From each agent's project folder:

```powershell
agentcore dev        # run locally
agentcore validate
agentcore deploy
agentcore status     # runtime ARN and state
```

Specialist agents use the `A2A` protocol and run on port 9000 locally. The orchestrator uses `HTTP`.

## Test

**1. The gateway alone.** Send `tools/list`, then `tools/call`:

```json
{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
 "params": {"name": "placestools___find_places",
            "arguments": {"area": "Indiranagar, Bengaluru", "interest": "cafe"}}}
```

**2. A specialist agent (A2A).** It only accepts JSON-RPC, so a plain `{"prompt": "..."}` is rejected with "method: Field required". That is expected.

```json
{"jsonrpc": "2.0", "id": "1", "method": "message/send",
 "params": {"message": {"role": "user", "messageId": "m-1",
   "parts": [{"kind": "text", "text": "Air quality in Indiranagar, Bengaluru?"}]}}}
```

Deployed agents need requests signed with AWS credentials, so a plain `curl` won't work.

**3. The orchestrator (HTTP).** Send `{"prompt": "What can I do in Indiranagar and how is the air?"}`.

## Permissions needed on every hop

| Who | Needs |
|---|---|
| Gateway's role | `lambda:InvokeFunction` on each tool Lambda |
| Places and weather Lambdas | Permission to invoke the geocoding Lambda, and to read the secret |
| Orchestrator's runtime role | `bedrock-agentcore:InvokeAgentRuntime` on the two specialist runtimes |
| Agents' runtime roles | `bedrock-agentcore:InvokeGateway` on the gateway, once gateway authentication is on |

## Known limitations and next steps

- **The gateway has no authentication.** It was turned off while building. Do not use it this way beyond testing. Next: AgentCore Identity for login and Policy for which agent can call which tool.
- **Discovery is manual.** The orchestrator has the specialists' addresses hard-coded and never reads their Agent Cards. Next: build its tools from the cards.
- **Tracing across agents** with AgentCore Observability is not set up yet.

## Things that tripped me up

- Pin `a2a-sdk` below 1.0 when using the AgentCore SDK's `[a2a]` extra.
- The protocol setting in `agentcore.json` (`A2A` or `HTTP`) must match how the code starts its server.
- A2A agents all use port 9000 locally, so run one at a time.
- The Lambda test button in the console can't send the tool name that the gateway sends, so the Lambdas also accept it in the test input.
- If a LangGraph agent's MCP client fails to import, check that its `mcp` package version is one the adapter supports (pinning `mcp<2` worked when I tested).

