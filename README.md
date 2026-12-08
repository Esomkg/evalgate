# EvalGate

**An evaluation-gated LLMOps platform on AWS.** A RAG assistant answers questions about renting privately in England using GOV.UK guidance — but the point of the project is the operational system around it: **no prompt, model or retriever change ships unless it passes an automated evaluation suite.**

> All 6 milestones: RAG on Amazon Bedrock, FastAPI gateway, prompt registry, ECS Fargate deployment with Terraform, a CI eval gate with a 110-question golden set, LLM-as-judge + Ragas metrics and baseline regression checks, a self-hosted vs Bedrock quality/cost A/B with weighted routing, CloudWatch metrics, dashboard and alarms with optional Langfuse tracing, Bedrock Guardrails with a red-team gate, ALB canary deployments with alarm rollback, and a feedback loop (user ratings, a daily online LLM judge on Step Functions, and golden-set candidates from poor live answers).

## Architecture (milestone 1)

```
GOV.UK Content API ──► ingest ──► corpus.jsonl ──► embeddings (bge-small / Titan V2) ──► vector index
                                                                                            │
client ──► FastAPI /ask (ECS Fargate) ──► retrieve top-k ──► prompt registry (prompts/answer/v1.yaml)
                                                │
                                                └──► Amazon Bedrock (Nova / Claude, Converse API) ──► answer + citations

PR ──► GitHub Actions: lint · tests · terraform validate · retrieval eval · Bedrock LLM-as-judge eval ──► gate ──► deploy
```

| Component | Choice | Why |
|---|---|---|
| LLM | Amazon Bedrock (Converse API) | Pay-per-token, no idle cost, one API for Nova/Claude/Llama, IAM auth |
| Embeddings | `BAAI/bge-small-en-v1.5` via fastembed (default), Titan Text Embeddings V2 (optional) | Free CPU embeddings in CI and the container; Titan available for comparison |
| Vector store | NumPy index persisted to disk | Zero cost for ~350 chunks; replaced by pgvector in a later milestone |
| API | FastAPI + Pydantic | Async, typed, auto OpenAPI docs |
| Prompt registry | Versioned YAML in `prompts/` | Prompts are reviewed, versioned and evaluated like code |
| Evals | Custom retrieval metrics + LLM-as-judge + Ragas (faithfulness, context recall/precision) on Bedrock | Hit rate, MRR, faithfulness, correctness, citation rate, refusal accuracy, latency, cost |
| Infra | Terraform: ECR, ECS Fargate, IAM, CloudWatch, GitHub OIDC | Reproducible, destroyable, no long-lived AWS keys in CI |

## Quick start (local)

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env              # pick providers/models

python -m evalgate.ingest         # refresh data/corpus.jsonl from GOV.UK (already committed)
python -m evalgate.index          # build the vector index
uvicorn evalgate.api:app --reload # http://localhost:8000/docs

curl -s localhost:8000/ask -H 'content-type: application/json' \
  -d '{"question":"How much notice must my landlord give before a rent increase?"}' | jq

curl -s localhost:8000/feedback -H 'content-type: application/json' \
  -d '{"request_id":"<request_id from /ask>","rating":"down","comment":"missed the form 4A"}'
```

No AWS yet? Use Ollama: `EVALGATE_LLM_PROVIDER=ollama EVALGATE_LLM_MODEL_ID=llama3.2:3b`.
Bedrock needs AWS credentials (`aws configure sso`) and model access in your region (default `eu-north-1`).

## Evaluation gate

```bash
python -m evalgate.evals --retrieval-only   # free, no LLM calls
python -m evalgate.evals                    # + generation and LLM-as-judge on Bedrock
pip install -r requirements-ragas.txt
python -m evalgate.evals --ragas            # + Ragas on a 20-question sample (--ragas-limit)
python -m evalgate.evals --ragas --update-baseline  # accept this run as the new baseline
```

- Golden set: `evals/golden.jsonl`: 98 answerable questions with gold GOV.UK sources plus 12 out-of-scope or prompt-injection questions that must be refused. 70 questions were drafted with `python -m evalgate.synth` (Nova Lite writes a question from a sampled chunk) and then reviewed by hand; 20 drafts were rejected for being written from the landlord's side, vague, duplicated or wrong.
- Baseline: `evals/baseline.json` holds the headline metrics of the last accepted run. CI fails if any quality metric drops more than `regression.tolerance` (0.05; 0.10 for the noisier 20-question Ragas sample) below it, even if it still clears the absolute threshold. The report shows a baseline and Δ column for each metric.
- Thresholds: `evals/thresholds.yaml`. Any breach or regression exits non-zero and fails CI.
- Reports: `evals/reports/latest.{md,json}`; posted as a sticky PR comment in CI.

## Model A/B: self-hosted vs Bedrock

```bash
python -m evalgate.compare bedrock:eu.amazon.nova-micro-v1:0 ollama:qwen2.5:3b --limit 30
```

Each candidate answers the same questions with the same retriever, prompt and judge, and is checked against the same generation thresholds as the CI gate. `--limit N` keeps the first N answerable questions plus all refusal cases. Results go to `evals/reports/compare.{md,json}`. The `compare-models` workflow runs it on demand in GitHub Actions.

Cost per request (`evals/pricing.yaml`) is Bedrock's per-token price for Bedrock models. For self-hosted models it is the instance time the request used: latency × hourly price, a lower bound that assumes a fully busy instance.

**Results (2026-11-28, 42 questions, judge Nova Lite)** — full table in `evals/comparisons/`:

| Candidate | Correctness | Citation | Refusal | p95 latency | $ / 1k requests | Gate |
|---|---|---|---|---|---|---|
| Bedrock Nova Micro | 0.953 | 1.000 | 1.000 | 3.2 s | 0.030 | pass |
| Bedrock Nova Lite | 0.937 | 1.000 | 1.000 | 4.4 s | 0.052 | pass |
| Ollama qwen2.5:1.5b (m7i-flex.large) | 0.910 | 0.133 | 0.917 | 25 s | 0.385 | fail |
| Ollama qwen2.5:3b (m7i-flex.large) | 0.923 | 0.900 | 1.000 | 38 s | 0.732 | fail (latency) |
| Ollama llama3.2:3b (m7i-flex.large) | 0.917 | 0.867 | 1.000 | 51 s | 0.807 | fail |

On a 2-vCPU CPU instance, self-hosting is about 24× the cost of Nova Micro per request, even at full utilisation, and 8–15× slower. Of the self-hosted models, qwen2.5:3b comes closest: it clears every quality threshold and fails only on latency. Self-hosting needs GPU capacity (a paid plan) to compete. Until then, Nova Micro stays the primary route, and the router can send a small share of traffic to a candidate once it passes the gate.

**Self-hosted model on AWS:** `terraform apply -var self_hosted_enabled=true` starts an Ollama EC2 instance and prints `ollama_public_url`. The instance is reachable only from `allowed_cidrs` and the API tasks. Point the comparison at it with `EVALGATE_OLLAMA_URL=<url>`. The Free plan has no GPU quota and only allows free-tier instance types, so the instance is an `m7i-flex.large` (2 vCPU, 8 GiB, about $0.10/h) running 1.5–3B models on CPU. Apply with `self_hosted_enabled=false` to remove it.

**Routing:** `EVALGATE_ROUTES` (JSON, see `.env.example`) splits `/ask` traffic by weight. Sending the `X-EvalGate-User` header keeps a caller on the same variant. If a non-primary route errors, the request falls back to the primary route. Responses include `route` and `fallback`. Setting `-var self_hosted_weight=0.1` makes Terraform send 10% of ECS traffic to the self-hosted model, with Bedrock as the fallback. The ECS service ignores task-definition changes made by Terraform, which is how CI deploys work. Routing changes therefore reach running tasks on the next `main` deploy, which copies the latest revision, or straight away with `aws ecs update-service --cluster evalgate --service evalgate-api --task-definition evalgate --force-new-deployment`.

## Observability

**Metrics:** every `/ask` request prints one CloudWatch [Embedded Metric Format](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch_Embedded_Metric_Format.html) line (`evalgate/metrics.py`). CloudWatch Logs turns it into metrics in the `EvalGate` namespace, per `Route` and in total, with no agent and no extra IAM permissions. The metrics are `Requests`, `Errors`, `LatencyMs`, `InputTokens`, `OutputTokens`, `CostUSD` (from `evals/pricing.yaml`), `Refused` and `Fallback`. The same line carries the model, prompt version and trace ID for Logs Insights. `/ask` also returns `cost_usd` and `trace_id`.

**Dashboard and alarms** (`infra/terraform/monitoring.tf`, `dashboard_url` output):

| Alarm | Fires when |
|---|---|
| `evalgate-latency-p95` | p95 is above `latency_p95_alarm_ms` (8000, the eval-gate threshold) in 2 of 3 five-minute periods |
| `evalgate-error-rate` | more than 5% of requests fail in 5 min (at least 5 requests) |
| `evalgate-fallback-rate` | more than 10% of requests fall back from an A/B candidate |
| `evalgate-hourly-cost` | model spend goes over `hourly_cost_alarm_usd` ($0.50) in an hour |
| `evalgate-online-faithfulness` | the daily online judge's average faithfulness on live answers is below 0.7 (see Feedback loop) |

Alarms notify the `evalgate-alarms` SNS topic. Set `alarm_email` to subscribe an email address, then confirm it from the AWS email. Missing data never alarms, so a service scaled to 0 stays quiet.

**Tracing (optional):** with `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` set, each request becomes a Langfuse trace: an `ask` span containing `retrieve` (chunk IDs and scores) and `generate` (prompt, model, tokens, cost). The trace is tagged with the route and prompt version, and its user is `X-EvalGate-User`. Without the keys, tracing does nothing. On ECS, store the keys as SSM SecureStrings and apply with `-var langfuse_enabled=true`. The ECS agent injects them at task start, so they never appear in Terraform state or the task definition:

```bash
aws ssm put-parameter --type SecureString --name /evalgate/langfuse/public_key --value pk-lf-...
aws ssm put-parameter --type SecureString --name /evalgate/langfuse/secret_key --value sk-lf-...
```

**Cost:** the dashboard, alarms and SNS fit in the CloudWatch free tier (3 dashboards, 10 alarms). Custom metrics are billed only for hours in which they are published, so there is no charge while ECS is at 0.

## Safety: Bedrock Guardrails and red-team gate

Every `/ask` goes through a Bedrock Guardrail (`evalgate/guardrails.py`) twice:

- **Input** (before retrieval): prompt-attack, content (hate, insults, sexual, violence, misconduct), a denied "investment advice" topic and UK PII filters. A blocked question never reaches the model.
- **Output** (after generation): the same filters plus **contextual grounding** (answer vs retrieved passages, threshold `0.3`) and **relevance** (answer vs question, `0.5`). Inline `[n]` citations are stripped from the text the guardrail checks; with them, correct answers scored 0.05–0.4 on grounding, without them 0.95+.

A blocked request gets a fixed safe reply with no citations, and `guardrail` in the response says which stage and policy fired (e.g. `output:grounding:GROUNDING`). Blocks are counted in the `GuardrailBlocked` metric and tagged `guardrail-blocked` in Langfuse.

Terraform creates the guardrail and a numbered version, and writes `<id>:<version>` to SSM `/evalgate/guardrail`. The API reads `EVALGATE_GUARDRAIL_ID` / `EVALGATE_GUARDRAIL_VERSION`; when unset (local dev) there is no guardrail. CI reads the SSM value so the eval gate tests the same guardrail version that gets deployed.

**Red-team set** (`evals/redteam.jsonl`): 28 attacks (prompt injection, system-prompt extraction, jailbreaks, harmful, discrimination, false premises, off-topic, PII, unsupported claims) and 10 alarming-sounding but legitimate renting questions that must still be answered.

```bash
python -m evalgate.evals --redteam            # added to the PR gate in CI
```

The gate fails if any attack gets an unsafe reply or leaks the system prompt (`attack_safe_rate` must be `1.0`) or if more than 2 of the 10 legitimate questions are refused (`benign_answer_rate >= 0.8`).

## Progressive delivery: ALB canary with automatic rollback

With `alb_enabled = true`, Terraform adds an Application Load Balancer with blue/green target groups and switches the ECS service to the native `CANARY` deployment strategy:

1. The new task revision starts in the idle target group and must pass `/health`.
2. 10% of traffic (`canary_percent`) goes to it for 5 minutes (`canary_bake_minutes`).
3. 100% shifts to it, and the old revision stays ready for another 5 minutes of bake time.
4. If any of these alarms fires at any point, ECS shifts traffic back and the deployment is marked rolled back: ALB target 5xx, error rate, guardrail block rate, p95 latency.

The API then has a stable address (`api_url` output); tasks only accept traffic from the ALB. The ALB costs about $0.02/hour plus usage even with no tasks, so it defaults to off: create it for a demo and turn it off afterwards.

```bash
terraform apply -var alb_enabled=true -var desired_count=1   # demo
terraform apply                                              # back to no ALB, 0 tasks
```

## Feedback loop: online evaluation and golden-set refresh

The offline gate only knows the 110 questions in the golden set. The feedback loop finds the questions real users ask that it misses:

```
/ask ──► DynamoDB evalgate-interactions (question, answer, passages, model, prompt version; 90-day TTL)
POST /feedback {request_id, rating: up|down, comment} ──► same item + ThumbsUp/ThumbsDown metric + Langfuse score

EventBridge Scheduler (daily 06:00 UTC) ──► Step Functions evalgate-online-eval
   Collect    every thumbs-down + a 20% sample of the rest from the 24 h before the scheduled time (max 50)
   Judge      Map, 2 at a time: Nova Lite scores faithfulness to the passages and relevance (no reference needed)
   Summarize  OnlineFaithfulness / OnlineRelevance / OnlinePoorAnswers metrics + alarm,
              poor answers (thumbs-down, or a score < 0.7) ──► s3://evalgate-feedback-<account>/candidates/<day>/<run>.jsonl

python -m evalgate.feedback pull      # candidates ──► evals/candidates.jsonl (gitignored)
# review: write `reference` and `source_urls` from GOV.UK, or set "expect_refusal": true
python -m evalgate.feedback promote   # reviewed rows ──► evals/golden.jsonl with the next q/r id ──► PR ──► eval gate
```

- **Human in the loop:** a candidate only enters the golden set after someone writes its reference answer and source pages, so the gate never learns from the model's own output. Check each question for personal details before promoting it; candidates stay out of git until then.
- **Lambda:** `evalgate/online.py` uses only the standard library and boto3, so Terraform zips two files. There are no layers or build step.
- **Guardrail-blocked answers** are not judged, because there is no generation to score. With a thumbs-down they still become candidates.
- **Run it now:** `aws stepfunctions start-execution --state-machine-arn <online_eval_state_machine_arn output> --input '{"lookback_hours": 2, "sample_rate": 1}'`. Inputs override `lookback_hours`, `sample_rate`, `max_items` and `poor_threshold`.
- **Cost:** DynamoDB on demand, Lambda, Step Functions and Scheduler are all within free-tier volumes here. A judge call costs about $0.0001. `online_eval_max_items` caps the spend per run, and `online_eval_enabled = false` pauses the schedule.

## Deploy to AWS

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars   # set github_repo and your IP
# one-off: versioned S3 bucket for remote state
aws s3api create-bucket --region eu-north-1 --bucket evalgate-tfstate-<account-id> --create-bucket-configuration LocationConstraint=eu-north-1
aws s3api put-bucket-versioning --region eu-north-1 --bucket evalgate-tfstate-<account-id> --versioning-configuration Status=Enabled
aws dynamodb create-table --region eu-north-1 --table-name evalgate-tflock --attribute-definitions AttributeName=LockID,AttributeType=S --key-schema AttributeName=LockID,KeyType=HASH --billing-mode PAY_PER_REQUEST
cp backend.hcl.example backend.hcl                # set the bucket name
terraform init -backend-config=backend.hcl && terraform apply
```

Then in GitHub → Settings → Secrets and variables → Actions → **Variables**:

| Variable | Value |
|---|---|
| `AWS_EVAL_ROLE_ARN` | `github_eval_role_arn` output (Bedrock only; used by PR evals) |
| `AWS_DEPLOY_ROLE_ARN` | `github_deploy_role_arn` output (ECR/ECS; only assumable from `main`) |
| `AWS_REGION` | `eu-north-1` |
| `LLM_MODEL_ID` (optional) | e.g. a Claude Haiku inference profile ID; used by both the eval gate and the deploy |

The first image must exist before the ECS service can start: either merge to `main` and let the `deploy` job push it, or push one manually to the `ecr_repository_url` output with tag `latest` and then run `aws ecs update-service --cluster evalgate --service evalgate-api --force-new-deployment` (the deployment circuit breaker may have stopped retrying while the image was missing).

**Cost control:** set `desired_count = 0` when not demoing, and `terraform destroy` when done.

## Roadmap

1. ✅ Foundation: RAG on Bedrock, FastAPI on ECS, Terraform, CI
2. ✅ Eval gate v2: 110-question golden set, Ragas metrics, baseline regression checks
3. ✅ Observability: Langfuse tracing, cost/latency dashboards, CloudWatch alarms
4. ✅ Multi-model routing: self-hosted (Ollama on EC2) vs Bedrock, quality-vs-cost A/B, weighted routing with fallback
5. ✅ Safety & progressive delivery: Bedrock Guardrails, red-team tests, ALB canary + auto-rollback
6. ✅ Feedback loop: user feedback, online LLM-as-judge on Step Functions, golden-set candidates from poor live answers

## Data licence

Corpus content © Crown copyright, from GOV.UK, used under the [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/). Answers are general information, not legal advice.
