# AI Incident Commander

**A multi-agent system that investigates production incidents the way a good SRE does: it gathers evidence, tests competing explanations against the timeline, separates symptoms from causes, and hands you an evidence-backed root cause analysis (RCA) to approve.**

![Live investigation: three specialists running in parallel](docs/screenshots/live-parallel.png)

> *"Checkout latency increased 4x after our latest deployment."* A log viewer shows `database connection timeout`. This system works out that Redis degraded at 14:04, cache misses pushed load onto Postgres, the pool saturated at 14:06 and checkout timed out at 14:07. It then **rejects the deployment** because that finished 7 minutes *after* users were already affected.

What this project demonstrates:

| | |
|---|---|
| **Explicit orchestration** | A LangGraph state machine with parallel fan-out, a join, a bounded critic loop and a human-approval interrupt. No free-form group chat. |
| **Real tool use** | 17 tools over 5 provider interfaces. Each agent gets a least-privilege toolset, budgets are enforced, transient failures are retried, and missing data is recorded. |
| **Evidence provenance** | Only tools can create evidence. Every claim cites evidence IDs, citations are validated, and uncited "observations" from a model are dropped. |
| **A critic that disagrees** | It tries to *disprove* each hypothesis on timeline, persistence, expected signals and upstream causes. It can reject a hypothesis, re-classify it as a symptom, or request more evidence. |
| **Human in the loop** | State is checkpointed to SQLite and the run pauses before any production action, surviving server restarts. Approval can be partial. |
| **Evaluation** | 17 incidents with hidden ground truth and planted distractors, compared across 3 architectures, with calibration (Brier/ECE) and evidence-citation scoring. |
| **Full stack** | FastAPI + SSE backend; Next.js / TypeScript / Tailwind UI with a live graph, evidence timeline, hypotheses, RCA, approval flow, trace viewer and benchmark dashboard. |

---

## Contents
1. [Quick start](#quick-start)
2. [Architecture](#architecture)
3. [Agents and why multi-agent](#agents-and-why-multi-agent)
4. [State design](#langgraph-state-design)
5. [Tools, providers and MCP](#tools-providers-and-mcp)
6. [The synthetic production environment](#the-synthetic-production-environment)
7. [Example investigation](#example-investigation)
8. [Evaluation](#evaluation)
9. [Failure analysis and trade-offs](#failure-analysis-and-trade-offs)
10. [Observability](#observability)
11. [Repository layout and tests](#repository-layout-and-tests)
12. [Roadmap](#roadmap)

---

## Quick start

Requirements: Python 3.11+ and Node 20+.

```bash
make install          # pip install -e backend[...] + npm install
make dev              # API on :8000, UI on :3000
open http://localhost:3000
```

Or run both servers separately with `make backend` / `make frontend`, or use `docker compose up --build`.

**No API key is needed.** By default the agents use a deterministic *heuristic reasoner* (rules over the same tools), so everything works offline and reproducibly. To run with an LLM, edit `backend/.env`:

```bash
IC_LLM_MODEL=openai:<model-name>        # or anthropic:<model-name>; any init_chat_model string
OPENAI_API_KEY=...                      # or ANTHROPIC_API_KEY
IC_LLM_INPUT_USD_PER_MTOK=...           # optional: enables cost reporting
IC_LLM_OUTPUT_USD_PER_MTOK=...
```

> Model identifiers change frequently. Check your provider's current documentation; the code treats them as configuration.

Using the app:
1. **New investigation**: pick one of 17 simulated environments, optionally reword the symptom, choose an architecture and start.
2. Watch the graph: the three specialists light up **at the same time**. Click any step to see its question, its tool calls (live), the evidence it collected and its local hypotheses.
3. The run **pauses for approval**. Approve or reject each proposed action. Actions are simulated, and PR diffs and issue bodies are generated.
4. Read the **Root cause analysis** tab: causal chain, rejected alternatives with reasons, and a comparison with the hidden answer key.
5. **Benchmark**: run all incidents × all architectures and compare accuracy, cost and calibration.

Run the benchmark from the CLI with `make eval`. Results are written to `evals_results/`.

---

## Architecture

```
                         ┌──────────────────────── Next.js UI ─────────────────────────┐
                         │ live graph · agent inspector · evidence timeline · RCA      │
                         │ approval dialog · trace viewer · benchmark dashboard        │
                         └───────────────▲──────────────────────────┬──────────────────┘
                               SSE events │                          │ REST
                         ┌────────────────┴──────────────────────────▼──────────────────┐
                         │ FastAPI  ── InvestigationManager (background runs, resume)    │
                         │            └ SQLite: investigations, event log, eval runs    │
                         ├───────────────────────────────────────────────────────────────┤
                         │ LangGraph StateGraph   (checkpointer: SqliteSaver)            │
                         │                                                               │
                         │  intake → planner ─┬─ code_investigator ──────────┐           │
                         │                    ├─ telemetry_investigator ─────┼→ aggregate│
                         │                    └─ infrastructure_investigator ┘     │     │
                         │                                                         ▼     │
                         │         ┌──────────── followup ◄── needs evidence ─┐ hypotheses│
                         │         └──────────────────────► hypotheses → critic ┤        │
                         │                                         verified ─┘           │
                         │  root_cause → remediation → approval ⏸ (interrupt) → execute  │
                         │                                                    → report   │
                         ├───────────────────────────────────────────────────────────────┤
                         │ Tool runtime: least privilege · budgets · retries · faults ·  │
                         │               provenance (every Evidence ← one ToolCall)      │
                         ├───────────────────────────────────────────────────────────────┤
                         │ Providers (Protocols): Telemetry · Git · Database · Cache ·   │
                         │                        Infrastructure                         │
                         │   Synthetic*Provider (now)  →  Datadog/GitHub/Postgres (later)│
                         └───────────────────────────────────────────────────────────────┘
```

**Reasoners.** Each agent node has two interchangeable "brains":
- **LLM reasoner** (`agents/llm_agents.py`): tool-calling loop plus Pydantic structured output, through a small `ChatClient` protocol backed by LangChain's `init_chat_model` (OpenAI, Anthropic or others).
- **Heuristic reasoner** (`agents/heuristic.py`, `agents/reasoning.py`): deterministic procedures and rules. This is the offline mode and the automatic **fallback** if the LLM fails or returns invalid output twice. Fallbacks are recorded in the trace.

**Deterministic code for deterministic work.** Anomaly detection, symptom-onset detection, timeline/persistence checks, causal-chain assembly, scoring and report rendering are plain code. Models are used where interpretation is needed: planning, investigating, synthesising hypotheses, critiquing and concluding.

---

## Agents and why multi-agent

| Agent | Responsibility | Tools (least privilege) |
|---|---|---|
| **Incident Commander** (planner + conclusion) | Parse the report, pick the entry service, map its dependency path, assign questions, synthesise hypotheses, choose the final root cause | none directly; proposes actions from a fixed playbook |
| **Code Investigator** | Deployments, commits, diffs (with automated risk analysis), and when changes went live | `get_recent_deployments`, `list_commits`, `inspect_commit`, `search_repository` |
| **Telemetry Investigator** | When and where users started hurting; log patterns; trace hotspots | `get_service_topology`, `query_metrics`, `search_logs`, `get_traces`, `get_trace` |
| **Infrastructure Investigator** | Postgres, Redis, containers, queues, third parties, DNS, runtime config | `query_database_health`, `get_slow_queries`, `query_redis_health`, `inspect_container_metrics`, `inspect_environment`, `get_dependency_status`, `get_queue_status`, `get_infra_events` |
| **Critic** | Try to disprove every hypothesis; re-classify symptoms; request evidence | **none**: its evidence requests run with the *owning specialist's* toolset |

**Why multi-agent here, and where it hurts.**
- *Parallelism helps:* the three domains are independent, so they run concurrently (visible as overlapping bars in the trace view). With an LLM this is wall-clock time saved.
- *Specialisation helps:* each agent gets a short role prompt and only 4–8 tools instead of 17, which shrinks the action space and the prompt.
- *Separating proposer and critic helps:* a single agent that both proposes and judges tends to confirm itself. The critic's checks are partly deterministic, so they cannot be talked out of the timeline.
- *It hurts on cost:* multi-agent runs make ~55% more tool calls than the single-agent baseline (24.4 vs 15.8 per incident in the benchmark below), plus more model calls in LLM mode.
- *It hurts on coordination:* evidence has to be merged and deduplicated, IDs must not collide across parallel branches (they are prefixed per agent and allocated by one shared allocator), and the critic loop must be bounded (2 rounds).

Agents that were deliberately **not** created: a "log parser agent" (log clustering is deterministic), a "timeline agent" (sorting timestamps is code), and a "remediation agent" (actions come from a reviewed, fixed playbook with risk levels, not free-form generation).

---

## LangGraph state design

State is a `TypedDict` of JSON-compatible values (validated Pydantic models dumped with `mode="json"`), so checkpoints are portable and resumable after restarts. Non-serialisable services (providers, event sink, LLM client) travel in LangGraph's **runtime context** (`context_schema`), which is passed to nodes but never checkpointed.

```python
class InvestigationState(TypedDict, total=False):
    incident: dict                       # Incident
    plan: dict                           # InvestigationPlan (entry service, focus services, window, questions)
    evidence: Annotated[list, add]       # append-only ledger; every item has tool_call_id + collected_by
    reports: Annotated[dict, merge]      # agent -> SpecialistReport (findings + local hypotheses)
    symptom: dict                        # where/when users started hurting (deterministic)
    hypotheses: list                     # current view; status: candidate/supported/rejected/symptom/inconclusive
    critic_reports: Annotated[list, add] # per round: verdicts, checks, distinguishing questions, evidence requests
    critic_round: int; pending_requests: list
    root_cause: dict; remediation: dict; approval: dict; action_results: list; report_markdown: str
    tool_calls / model_calls / node_runs / errors: Annotated[list, add]   # the trace
```

Changes from the brief's suggested shape, and why:
- **`reports` map instead of `code_findings` / `telemetry_findings` / `infrastructure_findings`.** Parallel branches write disjoint keys through a merge reducer, and adding a specialist changes no schema.
- **A shared `evidence` ledger, separate from claims.** `Evidence` is an *observed fact* produced by a tool. `Finding` has a `kind` of `observation | inference | hypothesis | recommendation` and cites evidence IDs. Observations without valid citations are discarded at validation time.
- **`symptom` as first-class state.** The critic's main question, "did the cause begin before users were affected?", needs one agreed symptom onset.
- **Hypothesis status instead of separate `candidate` / `verified` lists.** `symptom` (with `explained_by`) is a status of its own: real, but downstream of the root cause.
- **The trace lives in state**, so the UI, the report and the evaluator all read the same record.

Hypothesis trigger times are **derived from cited evidence timestamps**, never from model prose.

---

## Tools, providers and MCP

```
agent ──calls──► ToolContext.call(name, args)
                   ├─ deny if not in agent's toolset            (least privilege)
                   ├─ deny if budget exhausted                  (no runaway loops)
                   ├─ validate args (Pydantic)
                   ├─ retry transient errors with backoff       (timeouts only; max 2 attempts)
                   ├─ permanent failure → TOOL_ERROR evidence   ("unknown", never "healthy")
                   └─ register Evidence with id + tool_call_id  (provenance)
tool ──queries──► Provider protocol  (TelemetryProvider, GitProvider, DatabaseProvider, CacheProvider, InfrastructureProvider)
                   └─ SyntheticXProvider today; DatadogTelemetryProvider / GitHubProvider / PostgresProvider tomorrow
```

Tools return a compact summary rather than raw data. For example, `query_metrics` runs change-point detection and reports *"redis.latency_p99_ms rose from 1.9ms to 50.8ms starting 14:04 (gradual)"*, along with a downsampled series for the UI. Healthy signals produce **negative evidence** (`metric_normal`), which the critic uses to falsify hypotheses ("Redis latency was observed normal"). Scenarios can inject faults (`timeout`, `error`, `partial`) to test this path.

**Where MCP fits.** MCP is worth it at the **provider boundary**, once real systems are involved: a GitHub MCP server, a Datadog/Grafana MCP server or a Postgres MCP server can be reused across tools and teams, keep credentials out of this process, and are maintained by others. It is *not* worth it for the synthetic environment or for the tool runtime itself. Budgets, least privilege, retries and provenance must be enforced in-process, and wrapping in-process Python functions in a protocol adds latency and failure modes for no gain. The planned shape is an `McpTelemetryProvider` (and so on) that implements the existing Protocols by calling an MCP server, so agents, tools and the graph stay unchanged.

---

## The synthetic production environment

One realistic topology (gateway, checkout, payments, inventory, catalog, search, two workers, Postgres primary and replica, Redis, a queue, three third-party APIs and CoreDNS) with a healthy, noisy baseline. Each scenario then layers on a **fault**, its **downstream symptoms** and **distractors**:

| Scenario | Hidden root cause | Distractor(s) |
|---|---|---|
| `redis-deploy-distractor` | Redis degradation | Deploy completes 11 min *after* Redis degrades; the prompt blames the deploy |
| `checkout-memory-leak` | Memory leak (gradual growth after a deploy) | OOMKilled events, which are a symptom; log search returns partial results |
| `orders-history-slow-sql` | Slow SQL (plan flip to a sequential scan) | Unrelated search deploy just before onset |
| `payments-third-party` | Stripe degradation | Vendor status page posts 27 min late; checkout deploy after onset; flaky tool |
| `payments-bad-env` | `PAYMENTS_PROVIDER_TIMEOUT_MS` 5000→50 | Inventory deploy 4 min earlier; transient Redis blip |
| `checkout-db-pool` | Pool exhaustion from a batch job | Catalog deploy 6 min before |
| `shipping-rate-limit` | Rate limiting (429s) | Looks like vendor degradation, but latency is normal |
| `catalog-cache-stampede` | Synchronised TTL expiry | Gateway deploy 2 min before onset; Redis itself is healthy |
| `inventory-retry-storm` | Retry policy without backoff | CPU saturation is a symptom; routine node drain |
| `orders-deadlock` | Lock-order deadlock | Payments deploy just after onset |
| `gateway-traffic-spike` | Marketing email traffic | CPU and queue symptoms; Redis health tool down |
| `payments-dns` | CoreDNS config change | Recovered Redis blip at 13:20 |
| `search-replica-lag` | Replica lag (backup on replica) | Search deploy after onset |
| `worker-queue-backlog` | Consumers scaled 6→1 | email-api latency blip |
| `inventory-oomkilled` | OOMKilled (limit below working set) | Looks like a leak, but there is no gradual growth |
| `checkout-bad-deploy` | Bad deployment (removed null check) | Redis eviction bump; Stripe wobble |
| `false-alarm-probe` | **No fault**: a single flaky probe | A recent deploy plus an alert that fired twice |

Scenarios are built by a small DSL (`scenarios/builder.py`) with a fixed RNG seed, so they are byte-for-byte reproducible. Ground truth is never reachable through tools or the public API before a conclusion exists.

---

## Example investigation

`redis-deploy-distractor`, multi-agent + critic (heuristic reasoner). This is real output:

```
Root cause: Redis degradation on redis-cache                     confidence 84%
Causal chain
 1. 14:04 redis-cache       redis.latency_p99_ms rose 1.9ms → 50.8ms (gradual)   [ev-inf-009]
 2. 14:05 redis-cache       cache.hit_rate fell 91.4% → 36.2%                    [ev-inf-010]
 3. 14:06 orders-db         db.pool_utilization rose 37.5% → 100%                [ev-inf-002]
 4. 14:07 checkout-service  http.latency_p95_ms rose 239ms → 1,170ms             [ev-tel-001]
 5. 14:07 checkout-service  http.error_rate rose 0.2% → 10.5%                    [ev-tel-002]
 6. 14:07 checkout-service  258x "database connection timeout: pool exhausted"   [ev-tel-004]
 7. 14:08 orders-db         connections by client: checkout 120 (was 40) …       [ev-inf-007]
Downstream symptom (not root cause): Database connection pool exhaustion on orders-db
Rejected: Bad deployment on checkout-service: began 7 min after the symptom (14:07);
          degradation began 10 min before the deployment completed (redis latency at 14:04)
Rejected: Cache stampede: Redis itself is slow, which explains the misses better than synchronized expiry
```

Note the difference from the brief's sample output: there, *DB pool exhaustion* was the "root cause" with Redis at the head of the chain. Here pool exhaustion is correctly classified as a **symptom** of the Redis degradation.

![Root cause analysis](docs/screenshots/report.png)
![Evidence timeline](docs/screenshots/timeline.png)

---

## Evaluation

**Method.** Each architecture investigates each incident with identical tools and budgets. A diagnosis is scored by **taxonomy category** (21 categories, including `no_fault_found`), so scoring is exact rather than fuzzy text matching. A few scenarios accept a second defensible label; for example, `inventory-oomkilled` also accepts `bad_config`, because the root cause is a lowered memory limit. Accepted labels are visible in the code and the dashboard.

| Metric | Definition |
|---|---|
| Root-cause accuracy | predicted category ∈ accepted labels |
| Top-3 accuracy | an accepted label among the top 3 ranked hypotheses |
| Affected-service accuracy | predicted component ∈ ground-truth components |
| Confident-wrong rate | wrong **and** confidence ≥ 70%, over all runs (the false-positive rate that matters on call) |
| Key evidence cited | share of the scenario's known key signals (e.g. `redis-cache:redis.latency_p99_ms`) present in cited evidence |
| Citation validity | share of cited evidence IDs that exist in the ledger (catches invented evidence in LLM mode) |
| Calibration | Brier score and expected calibration error (ECE) over 5 confidence bins |
| Cost | tool calls, model calls, tokens, latency, and USD *only if prices are configured* |

Architectures compared:
- **Single agent**: one generalist, all 17 tools, budget 20, sequential.
- **Multi-agent**: planner plus 3 parallel specialists (budgets 10/12/16), hypotheses ranked by evidence strength × temporal proximity to the symptom. **No critic.**
- **Multi-agent + critic**: the full graph.

### Results: heuristic reasoner (real run, `make eval`)

| Architecture | Root-cause acc. | Top-3 | Service acc. | Confident-wrong | Key evidence cited | Avg tool calls | Brier | ECE |
|---|---|---|---|---|---|---|---|---|
| Single agent | 88% (15/17) | 94% | 88% | 6% | 81% | 15.8 | 0.100 | 0.095 |
| Multi-agent | 88% (15/17) | 100% | 94% | 12% | 81% | 24.4 | 0.114 | 0.070 |
| Multi-agent + critic | **100% (17/17)** | 100% | 100% | **0%** | **97%** | 24.4 | **0.034** | 0.164 |

> **Read this honestly.** These numbers come from the deterministic heuristic reasoner, whose rules I wrote alongside these scenarios. A perfect score shows that the pipeline works end to end and that the *critic's checks* fix specific, explainable failures. It does **not** show that the reasoning generalises. The scientifically interesting run is the LLM one (`IC_LLM_MODEL=… make eval`, ideally `--repeats 3`). I have not published LLM numbers here because none have been run in this environment, and none are made up. Everything needed to produce them (token counts, model calls, citation validity, run-to-run variance) is already recorded.

What the run does show:
- **The critic fixes "symptom mistaken for cause."** Without it, both baselines pick *DB pool exhaustion* in the Redis scenario at 95% confidence: it is the strongest signal closest in time to the user impact. The multi-agent baseline also picks *CPU saturation* in the retry-storm scenario. The critic re-classifies both as downstream symptoms.
- **Budget matters for a single agent.** The generalist ran out of calls before inspecting `payments-service`'s runtime config and blamed an unrelated inventory deploy (`payments-bad-env`).
- **Multi-agent without a critic is *more* confidently wrong** (12% vs 6%). More evidence makes a naive ranker more certain without making it more correct.
- **The critic makes the system underconfident** (ECE 0.16: 100% accuracy at a mean confidence of 0.84). Its calibration formula discounts any remaining plausible alternatives. This is a tuning target, and it is why calibration is measured rather than assumed.

![Benchmark dashboard](docs/screenshots/benchmark.png)

---

## Failure analysis and trade-offs

**Failure modes, observed or designed for:**

| Failure | Mitigation in this codebase |
|---|---|
| Correlation = causation ("there was a deploy") | Critic: degradation-before-deploy and first-mover checks; mechanism-specific causes absorb a deploy that only *carried* the change |
| Symptom chosen as root cause | `CAN_CAUSE` causal knowledge plus earlier-trigger check → status `symptom` with `explained_by` |
| Transient blips | Persistence check: an anomaly that recovered before the symptom began is rejected |
| Invented observations | Evidence only from tools; citation validation; uncited observations and hypotheses dropped and logged |
| Invented timestamps | Trigger times derived from evidence timestamps |
| Missing or partial data | `TOOL_ERROR` evidence; the critic treats it as `unknown`, not `pass`; partial results are flagged |
| Agent loops / runaway cost | Per-agent tool budgets, max 10 LLM steps per specialist, max 2 critic rounds, LangGraph recursion limit |
| Invalid structured output | Pydantic validation → one corrective retry → heuristic fallback |
| Provider outage | Every LLM node degrades to the heuristic reasoner; the run completes and errors are listed in the trace (tested) |
| Unsafe actions | Fixed action catalogue with risk levels; anything touching production needs approval; forged action IDs are ignored (tested) |
| Conflicting evidence | Contradicting evidence is attached to hypotheses; "what would distinguish A from B?" questions trigger targeted follow-up tool calls |

**Trade-offs taken:**
- *Hard-coded causal knowledge (`CAN_CAUSE`)* is predictable and auditable but incomplete; an LLM critic can propose `explained_by` links, which are accepted only if they are timeline-consistent.
- *Deterministic checks override the LLM critic.* A model cannot "support" a cause that started after the symptom. This costs flexibility (clock skew between systems would need tolerance tuning), but it buys reliability.
- *SQLite for everything* (app store, checkpoints, events). A single file is enough for this scale. Postgres plus `langgraph-checkpoint-postgres` is the swap for multi-instance deployments.
- *SSE polling over the event table* is simple and replayable, and reconnects resume from `Last-Event-ID`. At high scale this would move to Redis pub/sub.
- *Demo pacing* (`IC_DEMO_DELAY_MS`) slows tool calls in the UI so parallelism is visible; evaluations run without it.

---

## Observability

- **In-app trace viewer**: execution order with parallel overlap, every tool call (args, status, retries, duration, evidence produced), model calls (tokens, latency, cost) and recovered errors.
- **Live event stream**: `node_started` / `node_completed` / `tool_call` / `tool_result` / `evidence` / `model_call` / `awaiting_approval` over SSE.
- **LangSmith**: set `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY`. LangGraph and LangChain then trace every node and LLM call without code changes. The health endpoint reports whether it is enabled.

---

## Repository layout and tests

```
backend/incident_commander/
  domain/        models.py (all Pydantic schemas), taxonomy.py (categories, CAN_CAUSE, expected signals)
  providers/     base.py (Protocols), synthetic.py
  scenarios/     builder.py (DSL + topology), catalog.py (17 benchmark incidents)
  analysis/      signals.py (anomaly onset/recovery/shape, log clustering, diff risk)
  tools/         runtime.py (least privilege, budgets, retries, provenance), catalog.py (17 tools + toolsets)
  agents/        heuristic.py, llm_agents.py, reasoning.py (rules, critic, root cause), playbook.py, report.py
  llm/           client.py (ChatClient protocol, LangChain adapter, scripted fake)
  graph/         state.py, build.py (nodes, topology per architecture)
  services/      runner.py (background runs, resume), store.py (SQLite), factory.py
  evals/         benchmark.py (scoring, calibration), cli.py
  api/           app.py (FastAPI + SSE)
backend/tests/   44 tests: tools, signals, scenarios, critic, graph/checkpoint/resume, approval, LLM loop, evals, API
frontend/        Next.js App Router · components/investigation/* · app/{new,investigations/[id],evals,architecture}
```

```bash
make test          # 44 passed: unit, integration and evaluation tests
make build         # tsc --noEmit + next build
```

Test highlights: least-privilege denial, budget exhaustion, transient retry vs permanent `TOOL_ERROR`, partial results, provenance on every evidence item, deterministic scenarios, ground truth hidden from the public API, deploy rejected by timeline, pool exhaustion re-classified as a Redis symptom, transient blip rejected, bounded critic requests, **pause → restart → resume from the SQLite checkpoint**, partial and forged approvals, LLM tool loop with a disallowed tool and invented evidence IDs, LLM outage fallback, calibration maths, and the full API flow including SSE.

---

## Roadmap

**MVP (done):** synthetic environment · LangGraph orchestration · 3 parallel specialists · critic with bounded follow-up · structured evidence/hypotheses with provenance · live trace UI · evidence-backed RCA · benchmark across 3 architectures · checkpointed human approval · polished frontend.

**Version 2:**
- Publish LLM benchmark results with repeats, variance and cost per correct diagnosis.
- LLM-judge scoring of RCA text quality, alongside category accuracy.
- Ablations: critic without deterministic checks; structured vs free-text specialist outputs; budget sweeps.
- Postgres checkpointer and Redis pub/sub for multi-instance deployment.
- Calibration fitting (isotonic regression) on held-out scenarios.

**Stretch:**
- MCP-backed providers (GitHub, Datadog/Grafana, Postgres) behind the existing Protocols.
- Real PR creation via the GitHub API after approval; Kubernetes read-only provider.
- Procedurally generated scenarios to fight overfitting the benchmark; multi-fault incidents.


## Environments: investigate real captured telemetry

The Environments page adds a separate, read-only **captured telemetry** path without modifying
the 17 built-in simulated scenarios or the evaluation answer keys. Captures are registered
in the same SQLite store as investigation metadata. Each run pins an immutable capture ID,
so replacing a capture or removing an environment does not change historical evidence or
break approval/resume. Captures have no ground-truth answer key. The application remains a
local development app: no production authentication, continuous ingestion, retention policy,
or real remediation is implemented. Do not upload secrets or private customer data.

### Isolated PostgreSQL lab (optional)

Keep your Incident Commander backend and frontend running. Install Docker Desktop or Docker
with the Compose plugin if not already available. From the repo root:

```bash
docker compose -f sandbox/compose.yml up -d --build
curl http://127.0.0.1:8081/checkout
python3 sandbox/capture.py
```

The lab API performs a real PostgreSQL `SELECT 1` for each request. The collector records
individual HTTP status observations and DB reachability results. Wait for "Baseline collected"
(20 samples, normally ~40 seconds) and then, **only in this isolated lab**, run in another terminal:

```bash
docker compose -f sandbox/compose.yml stop postgres
```

Keep the checkout service running while the capture finishes. You should see HTTP 503 responses.
Then start PostgreSQL again:

```bash
docker compose -f sandbox/compose.yml start postgres
```

Open **Environments → Add environment → Upload capture** and select `sandbox-capture.json`.
Choose **Investigate**, describe the symptom without revealing the injected cause, and run
the existing architecture. The investigation will analyze actual probe measurements;
the missing code/deployment/trace sources are reported as unavailable, not assumed healthy.
The collector records status observations (one request per sample), not a production traffic
error-rate aggregate. The DB probe only establishes reachability from checkout; it cannot
distinguish an offline server from all possible network or authentication faults.

You can POST the same JSON directly to the environment's displayed collector endpoint.
Schema: timezone-aware `window_start` and `reported_at`, `metrics` (each series has service,
name, unit, points with ts/value), `logs` (ts/service/level/message), optional `traces` and
`infra_events`. At least 18 strictly ordered samples per metric are required. The initial adapter
supports `checkout-service` → `orders-db` and requires `http.error_rate` and `db.available`.
The first 15 samples form the baseline; collect them while healthy. Captures must fit within
24 hours and 4 MB. Other metrics may be included, but unsupported signals may not be interpreted.

All remediation actions remain simulated even for captured data. No remote credentials or
arbitrary URL connections are accepted. When done with the lab:

```bash
docker compose -f sandbox/compose.yml down
```
