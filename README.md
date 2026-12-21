# City Explorer: a multi-agent AI system on AWS

City Explorer answers questions about places in Bengaluru. You ask in plain English, and it replies with real places and live weather:

> **You:** I want to go to Indiranagar in Bengaluru. What can I do there and how is the air quality?
>
> **City Explorer:** a short list of cafes, temples and restaurants with map links, plus the current air quality (with a rating such as "Moderate"), temperature, chance of rain and sunset time.

I built it to learn how multi-agent AI systems work: several small AI agents, each with one job, working together. The data is live (Foursquare and Open-Meteo), not remembered by the model.

## The idea in plain words

- An **agent** is an AI model that can use tools. A **tool** is a normal function, such as "search for cafes" or "get the air quality".
- One agent doing everything gets messy, so the work is split between three:

| Agent | Built with | Job |
|---|---|---|
| Orchestrator | LangGraph | The manager. Reads your question, asks the other two agents, and combines their answers |
| Places agent | Strands | Finds places, plans walking routes, finds a fair meeting spot for two people, compares areas |
| Weather agent | LangGraph | Air quality, temperature, rain chance, sunrise and sunset |

- The tools are **not** inside the agents. They are small cloud functions (AWS Lambda), and the agents reach them through one door called the **AgentCore Gateway**. Changing a tool never means rebuilding an agent.
- Agents talk to each other with **A2A**, and to tools with **MCP**. Both are open standards.

### What happens when you ask a question

1. You send your question to the orchestrator.
2. The orchestrator's AI model decides it needs places and weather, and sends one message to each agent (A2A).
3. Each agent's model picks a tool and asks the gateway to run it (MCP).
4. The gateway runs the right Lambda, which calls the real data source and returns the result.
5. The answers travel back, and the orchestrator writes one combined reply.

### Words used in this README

| Word | Meaning |
|---|---|
| AgentCore | AWS's service for running and managing AI agents |
| Runtime | Where one agent runs on AWS |
| Lambda | A small function that runs on AWS only when it is called |
| Gateway | One endpoint where agents find and use tools |
| A2A | How one agent talks to another agent |
| MCP | How an agent finds and uses tools |
| Gemini | The Google AI model all three agents use |

## How the pieces connect

```mermaid
flowchart LR
    U[User] -->|plain text| O[Orchestrator]
    O -->|A2A| P[Places agent]
    O -->|A2A| W[Weather agent]
    P -->|MCP| G[AgentCore Gateway]
    W -->|MCP| G
    G -->|Lambda invoke| PL[Places Lambda]
    G -->|Lambda invoke| WL[Weather Lambda]
    PL -->|Lambda invoke| GC[Geocode Lambda]
    WL -->|Lambda invoke| GC
    PL --> F[Foursquare]
    WL --> M[Open-Meteo]
    GC --> N[Nominatim]
```

| Connection | Protocol | Who signs or logs in |
|---|---|---|
| User to orchestrator | Plain HTTP, `{"prompt": "..."}` | Your AWS credentials (`agentcore invoke`) |
| Orchestrator to Places and Weather agents | A2A (JSON-RPC `message/send`) | Orchestrator's execution role |
| Agent to gateway | MCP over HTTPS (`initialize`, `tools/list`, `tools/call`) | None while the gateway uses `NONE` (testing only) |
| Gateway to Lambda | Normal Lambda invoke | Gateway's service role |
| Tool Lambda to geocode Lambda | Normal Lambda invoke | Tool Lambda's role |

How the gateway works, in short:

- Each Lambda is added to the gateway as a **target**, together with a `tools.json` file. That file lists each tool's name, description and inputs.
- When an agent asks "what tools do you have?", the gateway answers from `tools.json`. It does not call the Lambda.
- Tool names get the target name in front, for example `placestools___find_places`.
- When a tool is called, the gateway invokes the Lambda. The event is the tool arguments. The tool name is in `context.client_context.custom["bedrockAgentCoreToolName"]`.
- The Lambda has no MCP code. It is a plain function.

## Repository layout

```
city-explorer-agent/
├── Cityplacesagent/       # Places agent
│   ├── agentcore/         # AgentCore settings and deploy files
│   ├── app/               # agent code (main.py)
│   └── lambda/            # places tools, as a Lambda function
├── Weatheragent/          # Weather agent
│   ├── agentcore/
│   ├── app/               # agent code (main.py)
│   └── lambda/            # weather tools, as a Lambda function
├── OrchestratorAgent/     # Orchestrator agent
│   ├── agentcore/
│   └── app/               # agent code (main.py, city_tools.py)
├── GeoCode-Lambda/        # shared geocoding Lambda (both tool Lambdas call it)
├── .gitignore
└── README.md
```

| Folder | What it is |
|---|---|
| `agentcore/` | Created by the AgentCore CLI. Holds `agentcore.json` (the agent's settings) and the files `agentcore deploy` uses |
| `app/` | The agent's own code |
| `lambda/` | The tools for that agent, as a Lambda function |
| `GeoCode-Lambda/` | Turns a place name into coordinates. Both tool Lambdas call it |

The three agent projects were created with the AgentCore CLI (`agentcore create`). Every Lambda folder has `lambda_function.py` (the code) and a few JSON files for permissions and settings. The weather and places folders also have `tools.json`, which describes the tools to the gateway.

## What you need

- An AWS account with credentials set up, and the AWS CLI
- The AgentCore CLI: `npm install -g @aws/agentcore` (Node.js 20 or newer). I use version 1.7.0.
- [uv](https://docs.astral.sh/uv/) and Python 3.10 or newer (I used 3.13)
- A Google AI Studio API key (Gemini free tier)
- A Foursquare Places API key

All commands are PowerShell, on Windows. Region is `us-east-1`. Replace `<ACCOUNT_ID>` with your 12-digit AWS account number.

## Step 1: Create the three agent projects

Run `agentcore create` in an empty folder for each agent and answer the questions:

| Project | Framework | Protocol | Model provider | Build |
|---|---|---|---|---|
| Cityplacesagent | Strands | A2A | Bedrock (replaced later, see Step 8) | CodeZip |
| Weatheragent | LangChain_LangGraph | A2A | Bedrock (replaced later) | CodeZip |
| OrchestratorAgent | LangChain_LangGraph | HTTP | Bedrock (replaced later) | CodeZip |

Flags differ between CLI versions. Check `agentcore create --help`. The generated `main.py` is only starter code. I replaced it in each project.

## Step 2: The geocode Lambda

Both tool Lambdas need to turn a place name into coordinates, so this runs once, as its own Lambda. It calls Nominatim, caches results, and keeps to Nominatim's one request per second rule.

From `GeoCode-Lambda/`:

```powershell
uv run python test_geocode.py        # local test, needs internet

aws iam create-role --role-name city-geocode-lambda-role --assume-role-policy-document file://lambda-trust.json
aws iam attach-role-policy --role-name city-geocode-lambda-role --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole

Compress-Archive -Path lambda_function.py -DestinationPath function.zip -Force
aws lambda create-function --function-name city-geocode --runtime python3.13 --handler lambda_function.lambda_handler --role arn:aws:iam::<ACCOUNT_ID>:role/city-geocode-lambda-role --zip-file fileb://function.zip --timeout 15 --memory-size 128 --environment file://env.json --region us-east-1
```

Wait about 10 seconds after creating the role. `env.json` holds `NOMINATIM_USER_AGENT` (an app name with a contact URL, as Nominatim asks). Test it in AWS:

```powershell
aws lambda invoke --function-name city-geocode --cli-binary-format raw-in-base64-out --payload file://payload.json --region us-east-1 out.json
Get-Content out.json
```

You should see `lat`, `lon` and `display_name`.

To update the code later: zip again, then `aws lambda update-function-code --function-name city-geocode --zip-file fileb://function.zip`.

## Step 3: The weather Lambda

It holds `get_air_quality` and `get_weather`. It calls the geocode Lambda, then Open-Meteo. It uses only the standard library, so the zip is one file.

From `Weatheragent/lambda/`:

```powershell
uv run python test_lambda.py         # local test, geocoding is stubbed
```

Edit `<ACCOUNT_ID>` in `invoke-geocode-policy.json`, then:

```powershell
aws iam create-role --role-name city-weather-lambda-role --assume-role-policy-document file://lambda-trust.json
aws iam attach-role-policy --role-name city-weather-lambda-role --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
aws iam put-role-policy --role-name city-weather-lambda-role --policy-name InvokeGeocode --policy-document file://invoke-geocode-policy.json

Compress-Archive -Path lambda_function.py -DestinationPath function.zip -Force
aws lambda create-function --function-name city-weather-tools --runtime python3.13 --handler lambda_function.lambda_handler --role arn:aws:iam::<ACCOUNT_ID>:role/city-weather-lambda-role --zip-file fileb://function.zip --timeout 30 --memory-size 256 --environment "Variables={GEOCODE_FUNCTION_NAME=city-geocode}" --region us-east-1
```

**Test in the AWS console.** Open the function, go to the Test tab, and use this event:

```json
{"tool": "get_air_quality", "area": "Indiranagar, Bengaluru"}
```

The console cannot send the tool name the way the gateway does, so the handler also accepts a `tool` field in the event. Try `get_weather` too.

**Test it the way the gateway calls it** (tool name in the context):

```powershell
$ctx = '{"custom":{"bedrockAgentCoreToolName":"weathertools___get_air_quality"}}'
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($ctx))
aws lambda invoke --function-name city-weather-tools --cli-binary-format raw-in-base64-out --payload file://payload.json --client-context $b64 --region us-east-1 out.json
Get-Content out.json
```

## Step 4: The places Lambda

It holds `find_places`, `plan_walking_route`, `meet_in_the_middle` and `compare_areas`, plus the distance and route helpers. It calls the geocode Lambda and Foursquare.

The Foursquare key is stored in **AWS Secrets Manager**, not in the function's settings. Put only the key in a file `secret.txt` (made in a text editor), then:

```powershell
aws secretsmanager create-secret --name city-explorer/foursquare-api-key --secret-string file://secret.txt --region us-east-1
Remove-Item secret.txt
```

From `Cityplacesagent/lambda/`, edit `<ACCOUNT_ID>` in `invoke-geocode-policy.json` and `secret-policy.json`, copy `env.json.example` to `env.json`, then:

```powershell
uv run python test_lambda.py         # local test, geocoding and Foursquare are stubbed

aws iam create-role --role-name city-places-lambda-role --assume-role-policy-document file://lambda-trust.json
aws iam attach-role-policy --role-name city-places-lambda-role --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
aws iam put-role-policy --role-name city-places-lambda-role --policy-name InvokeGeocode --policy-document file://invoke-geocode-policy.json
aws iam put-role-policy --role-name city-places-lambda-role --policy-name ReadFoursquareSecret --policy-document file://secret-policy.json

Compress-Archive -Path lambda_function.py -DestinationPath function.zip -Force
aws lambda create-function --function-name city-places-tools --runtime python3.13 --handler lambda_function.lambda_handler --role arn:aws:iam::<ACCOUNT_ID>:role/city-places-lambda-role --zip-file fileb://function.zip --timeout 60 --memory-size 256 --environment file://env.json --region us-east-1
```

The timeout is 60 seconds because `compare_areas` can geocode four areas. Test in the console with events like:

```json
{"tool": "find_places", "area": "Indiranagar, Bengaluru", "interest": "cafe"}
{"tool": "meet_in_the_middle", "area_a": "Whitefield, Bengaluru", "area_b": "Jayanagar, Bengaluru", "interest": "cafe"}
```

`env.json` only has names (`FSQ_SECRET_NAME`, `GEOCODE_FUNCTION_NAME`), no secrets.

## Step 5: The AgentCore Gateway

In one of the agent projects, from the project root. Copy `tools.json` from each Lambda folder into the project first (for example as `weather-tools.json` and `places-tools.json`), because the CLI wants paths inside the project.

```powershell
agentcore add gateway --name CityTools --authorizer-type NONE

aws lambda get-function --function-name city-weather-tools --query Configuration.FunctionArn --output text --region us-east-1
agentcore add gateway-target --type lambda-function-arn --name weathertools --lambda-arn <WEATHER_FUNCTION_ARN> --tool-schema-file weather-tools.json --gateway CityTools

aws lambda get-function --function-name city-places-tools --query Configuration.FunctionArn --output text --region us-east-1
agentcore add gateway-target --type lambda-function-arn --name placestools --lambda-arn <PLACES_FUNCTION_ARN> --tool-schema-file places-tools.json --gateway CityTools

agentcore deploy
agentcore status
```

`agentcore status` shows the gateway URL. It ends in `/mcp`. Lambda targets use the gateway's IAM role, so there is no outbound login to set up.

`NONE` means the gateway has no login, so anyone with the URL can call the tools. Use it for testing only. If a tool call is denied later, give the gateway's service role `lambda:InvokeFunction` on the Lambda.

**Test the gateway alone, with no agent:**

```powershell
uv run --with mcp python test_gateway.py <GATEWAY_MCP_URL>          # weather tools
uv run --with mcp python test_places_gateway.py <GATEWAY_MCP_URL>   # places tools
```

You should see the tool names (for example `weathertools___get_air_quality`) and real answers.

## Step 6: Update the Weather agent

The agent no longer has tool code. It loads its tools from the gateway.

In `Weatheragent`:

```powershell
uv add langchain-mcp-adapters langchain-google-genai
```

In `app/Weather/main.py`:

- Remove `from tools import ...` and delete `tools.py`.
- Add the MCP client and load the tools on the first request:

```python
from langchain_mcp_adapters.client import MultiServerMCPClient

GATEWAY_URL = os.getenv("GATEWAY_URL", "")
_graph = None

async def get_graph():
    global _graph
    if _graph is None:
        client = MultiServerMCPClient({"gateway": {"transport": "streamable_http", "url": GATEWAY_URL}})
        tools = await client.get_tools()
        _graph = create_react_agent(llm, tools, prompt=SYSTEM_PROMPT)
    return _graph
```

- In `execute`, add `graph = await get_graph()` before `graph.ainvoke(...)`.
- In `build_card()`, set `capabilities=AgentCapabilities(streaming=True)`. The Web UI chat sends streaming requests and fails with "Streaming is not supported" otherwise.

## Step 7: Update the Places agent

In `Cityplacesagent`:

```powershell
uv add "strands-agents[a2a,gemini]"
```

In `app/Myagent/main.py`, delete the four `@tool` functions, the helper functions, the geocoding code and the imports they used (`requests` and so on). Keep `SYSTEM_PROMPT`, `build_card()` and `serve_a2a(...)`. Add:

```python
try:
    from mcp.client.streamable_http import streamable_http_client as http_client
except ImportError:  # older mcp versions
    from mcp.client.streamable_http import streamablehttp_client as http_client
from strands.tools.mcp import MCPClient

mcp_client = MCPClient(lambda: http_client(os.getenv("GATEWAY_URL", "")))
```

and set `tools=[mcp_client]` in the `Agent(...)` call. Remove `requests` from `pyproject.toml`. The agent no longer needs the Foursquare key. It lives in Secrets Manager, read by the Lambda.

## Step 8: Use Gemini instead of Bedrock

My Bedrock account had a daily quota problem, so all three agents use the Gemini free tier. Free-tier limits change, so check your AI Studio usage page.

| Agent | Model | Code |
|---|---|---|
| Places (Strands) | `gemini-2.5-flash-lite` | `GeminiModel(client_args={"api_key": os.getenv("GOOGLE_API_KEY")}, model_id=..., params={"temperature": 0})` |
| Weather (LangGraph) | `gemini-2.5-flash-lite` | `ChatGoogleGenerativeAI(model=..., temperature=0, max_retries=2)` |
| Orchestrator (LangGraph) | `gemini-2.5-flash` | `ChatGoogleGenerativeAI(model=..., temperature=0, max_retries=2)` |

`ChatGoogleGenerativeAI` reads `GOOGLE_API_KEY` from the environment by itself. Add `langchain-google-genai` to the LangGraph agents and the `gemini` extra to Strands.

## Step 9: Settings for each agent

| Variable | Used by | Meaning |
|---|---|---|
| `GOOGLE_API_KEY` | All three agents | Gemini key |
| `GEMINI_MODEL` | All three agents (optional) | Overrides the default model |
| `GATEWAY_URL` | Places and Weather agents | Gateway URL from `agentcore status`, ending in `/mcp` |
| `PLACES_AGENT_ARN` | Orchestrator | Places runtime ARN, without the `/runtime-endpoint/DEFAULT` part |
| `CONDITIONS_AGENT_ARN` | Orchestrator | Weather runtime ARN, same format |
| `AGENTS_REGION` | Orchestrator | Region of those two runtimes |

Locally, put them in each project's `agentcore/.env.local` (git ignores it). When deployed, put them in `envVars` in `agentcore/agentcore.json`. **Do not commit a real key in `agentcore.json`.** Use `PLACEHOLDER` in the committed file and type the real key before deploying.

## Step 10: Dependencies

**Weather**

```toml
dependencies = [
    "bedrock-agentcore[a2a]",
    "a2a-sdk[http-server]>=0.3.26,<1.0",
    "langchain-mcp-adapters",
    "langchain-google-genai",
    "langgraph",
    "aws-opentelemetry-distro",
]
```

**Places**

```toml
dependencies = [
    "bedrock-agentcore[a2a]",
    "strands-agents[a2a,gemini]",
    "aws-opentelemetry-distro",
]
```

**Orchestrator**

```toml
dependencies = [
    "bedrock-agentcore",
    "langchain-google-genai",
    "langgraph",
    "boto3",
    "aws-opentelemetry-distro",
]
```

The `a2a-sdk` limit matters: version 1.x broke the AgentCore library. `aws-opentelemetry-distro` is needed because the runtime starts agents through OpenTelemetry, and it also gives you traces.

## Step 11: Let the orchestrator call the other two agents

`agentcore deploy` creates each agent's execution role with only the standard permissions. The orchestrator also needs `bedrock-agentcore:InvokeAgentRuntime` on the Places and Weather runtimes. Without it, the orchestrator reports an access-denied error for both agents.

Add it in `OrchestratorAgent/agentcore/cdk/lib/cdk-stack.ts`, below the `this.application = ...` line, with `import * as iam from 'aws-cdk-lib/aws-iam';` at the top:

```typescript
iam.Grant.addToPrincipal({
  grantee: this.application.runtime('orchestrator'),
  actions: ['bedrock-agentcore:InvokeAgentRuntime'],
  resourceArns: [
    `arn:aws:bedrock-agentcore:${this.region}:${this.account}:runtime/Cityplacesagent_Placesagent-*`,
    `arn:aws:bedrock-agentcore:${this.region}:${this.account}:runtime/Weatheragent_Weather-*`,
  ],
});
```

Use your runtime name from `agentcore.json` (`orchestrator` here) and your agents' runtime names in the ARNs. The `-*` covers the random suffix and the endpoint. Older CLI versions (0.x) have no `runtime()` accessor. The CLI's `agentcore migrate` moves a project to the newer layout, but it needs a clean git tree and an unmodified `cdk-stack.ts`.

## Step 12: Deploy the agents

Order: Lambdas and gateway first (Steps 2 to 5), then the two specialist agents, then the orchestrator, because the orchestrator needs their ARNs.

```powershell
# in Weatheragent, then in Cityplacesagent, then in OrchestratorAgent
agentcore build      # not present in older 0.x CLIs
agentcore deploy
agentcore status     # shows the runtime ARN
```

For local runs use `agentcore dev`. Every A2A agent uses port 9000 locally, so run only one at a time.

## Step 13: Test the deployed agents

Each specialist, alone (works for any A2A runtime):

```powershell
uv run --with boto3 python test_remote.py <RUNTIME_ARN> "Find cafes in Indiranagar, Bengaluru"
uv run --with boto3 python test_remote.py <WEATHER_RUNTIME_ARN> "How is the air quality in Indiranagar, Bengaluru?"
```

The whole system, through the orchestrator:

```powershell
agentcore invoke "I want to go to Indiranagar in Bengaluru. What can I do there and how is the air quality?"
```

For a deployed run, the answer should have places with map links, the air quality with a rating, and the Open-Meteo credit. The orchestrator also has `test_local.py`, which calls the graph directly and prints which tools the model called.

## Observability

- `agentcore deploy` turns on CloudWatch Transaction Search. Check that "Ingest OpenTelemetry spans" is Enabled. Spans can take about ten minutes to appear.
- Add `aws-opentelemetry-distro` to every agent, as in Step 10.
- Agent traces: CloudWatch, GenAI Observability, Bedrock AgentCore tab, Agents.
- Gateway metrics are not on that page. They are in regular CloudWatch metrics, and update about once a minute. Gateway logs need a log destination turned on.
- Lambda logs are in `/aws/lambda/<function-name>`.

## Troubleshooting

| Problem | Cause | Fix |
|---|---|---|
| `ImportError: cannot import name 'new_agent_text_message' from 'a2a.utils'` | `a2a-sdk` 1.x was installed | Pin `a2a-sdk[http-server]>=0.3.26,<1.0` |
| `Port 9000 is in use` | Another A2A dev server or a leftover Python process | `netstat -ano \| findstr :9000`, then `Stop-Process -Id <PID> -Force` |
| `Attribute "app" not found in module "main"` | Runtime protocol is HTTP but `main.py` starts an A2A server | Set `"protocol": "A2A"` for A2A agents. The orchestrator is the HTTP one |
| `CREATE_FAILED: OpenTelemetry instrumentation executable not found` | The ZIP has no OpenTelemetry package | Add `aws-opentelemetry-distro` |
| `Runtime initialization time exceeded` | The runtime must start in 30 seconds. In my case the logs also showed a Python version mismatch | Read the runtime logs. Match the Python version in `agentcore.json` to `.python-version`. Keep heavy imports out of module load |
| Orchestrator says an agent failed with access denied | The orchestrator's role cannot invoke the other runtimes | Step 11 |
| `Streaming is not supported by the agent` | Card says `streaming=False`, Web UI sends streaming requests | `streaming=True` in `build_card()` |
| Bedrock errors about too many requests per day, with no requests made | New-account model quota | Use Gemini (Step 8), or request a quota increase |
| `429 RESOURCE_EXHAUSTED` from Gemini | Free-tier rate limit | Wait a minute and retry. Test one question at a time |
| Lambda console test says `unknown tool ''` | The console cannot send the gateway's context | Add `"tool": "<name>"` to the test event |
| `could not reach the geocoding service` | The tool Lambda's role cannot invoke `city-geocode` | Attach `invoke-geocode-policy.json` |
| `could not read the Foursquare API key` | Secret name wrong or role cannot read it | Check `FSQ_SECRET_NAME` and `secret-policy.json` |
| Gateway tool call denied | Gateway role cannot invoke the Lambda | Give it `lambda:InvokeFunction` on the Lambda |
| Code changes do not show after a redeploy | Existing sessions keep the code they started with | Test with a new session |
| `agentcore migrate` refuses to run | Uncommitted changes, or `cdk-stack.ts` was edited | Commit first, and restore the generated `cdk-stack.ts` |

## Security notes

- The gateway uses `NONE` while I build. Do not leave it like that.
- Do not commit build output such as `function.zip`, or `.venv` and `__pycache__`. Add them to `.gitignore`.
- Never commit API keys. Check with `git grep -n "AIza"` before pushing. If a key was ever committed, remove it from history before pushing, and create a new one.
- The Gemini key is currently in `envVars`. A cleaner option is to keep it in Secrets Manager, as with the Foursquare key.
- The orchestrator's permission is limited to the two specialist runtimes. Account IDs appear in ARNs, so review `aws-targets.json` and any ARNs before making the repo public.

## Clean up

Per agent project: `agentcore remove all`, then `agentcore deploy`. Then delete the Lambdas, their roles and the secret:

```powershell
aws lambda delete-function --function-name city-places-tools
aws lambda delete-function --function-name city-weather-tools
aws lambda delete-function --function-name city-geocode
aws secretsmanager delete-secret --secret-id city-explorer/foursquare-api-key --recovery-window-in-days 7
```

## What I plan to add next

Login for the gateway and agents (AgentCore Identity), rules about which agent may call which tool (Policy), memory, evaluations, and an orchestrator that reads each agent's card instead of having the addresses in its settings.

## Data sources

- Weather and air quality by [Open-Meteo.com](https://open-meteo.com/)
- Places from [Foursquare](https://foursquare.com/developers/)
- Geocoding by [OpenStreetMap Nominatim](https://nominatim.org/), which allows one request per second