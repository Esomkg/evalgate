# EvalGate

**An evaluation-gated LLMOps platform on AWS.** A RAG assistant answers questions about renting privately in England using GOV.UK guidance — but the point of the project is the operational system around it: **no prompt, model or retriever change ships unless it passes an automated evaluation suite.**

> Milestone 1 of 6: RAG on Amazon Bedrock, FastAPI gateway, prompt registry, retrieval + LLM-as-judge eval gate in CI, ECS Fargate deployment with Terraform.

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
| Evals | Custom retrieval metrics + LLM-as-judge (Ragas/DeepEval in milestone 2) | Hit rate, MRR, faithfulness, correctness, citation rate, refusal accuracy, latency, cost |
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
```

No AWS yet? Use Ollama: `EVALGATE_LLM_PROVIDER=ollama EVALGATE_LLM_MODEL_ID=llama3.2:3b`.
Bedrock needs AWS credentials (`aws configure sso`) and model access in your region (default `eu-north-1`).

## Evaluation gate

```bash
python -m evalgate.evals --retrieval-only   # free, no LLM calls
python -m evalgate.evals                    # + generation and LLM-as-judge on Bedrock
```

- Golden set: `evals/golden.jsonl` (28 answerable questions with gold GOV.UK sources + 2 out-of-scope questions that must be refused).
- Thresholds: `evals/thresholds.yaml`. Any breach exits non-zero and fails CI.
- Reports: `evals/reports/latest.{md,json}`; posted as a sticky PR comment in CI.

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
2. Eval gate v2: Ragas + DeepEval, larger golden set, baseline comparison against `main`
3. Observability: Langfuse tracing, cost/latency dashboards, CloudWatch alarms
4. Multi-model routing: self-hosted vLLM vs Bedrock, quality-vs-cost A/B
5. Safety & progressive delivery: Bedrock Guardrails, red-team tests, ALB canary + auto-rollback
6. Feedback loop: online LLM-as-judge, user feedback, Step Functions dataset refresh

## Data licence

Corpus content © Crown copyright, from GOV.UK, used under the [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/). Answers are general information, not legal advice.
