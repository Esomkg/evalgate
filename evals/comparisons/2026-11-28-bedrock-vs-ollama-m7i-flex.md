## EvalGate model comparison (42 questions, judge `eu.amazon.nova-lite-v1:0`)

| Candidate | Faithfulness | Correctness | Citation | Refusal | p95 latency | $ / 1k requests | Gate |
|---|---|---|---|---|---|---|---|
| `bedrock:eu.amazon.nova-micro-v1:0` | 0.947 | 0.953 | 1.000 | 1.000 | 3237 ms | 0.0303 | pass |
| `bedrock:eu.amazon.nova-lite-v1:0` | 0.947 | 0.937 | 1.000 | 1.000 | 4372 ms | 0.0519 | pass |
| `ollama:qwen2.5:1.5b` | 0.917 | 0.910 | 0.133 | 0.917 | 25042 ms | 0.3849 | FAIL |
| `ollama:qwen2.5:3b` | 0.933 | 0.923 | 0.900 | 1.000 | 37668 ms | 0.7316 | FAIL |
| `ollama:llama3.2:3b` | 0.907 | 0.917 | 0.867 | 1.000 | 50728 ms | 0.8073 | FAIL |

### Gate failures
- `ollama:qwen2.5:1.5b`: generation.citation_rate = 0.133 (threshold 0.9); generation.refusal_accuracy = 0.917 (threshold 1.0); generation.p95_latency_ms = 25042.025 (threshold 8000)
- `ollama:qwen2.5:3b`: generation.p95_latency_ms = 37667.680 (threshold 8000)
- `ollama:llama3.2:3b`: generation.citation_rate = 0.867 (threshold 0.9); generation.p95_latency_ms = 50728.435 (threshold 8000)
