variable "project" {
  type    = string
  default = "evalgate"
}

variable "aws_region" {
  type    = string
  default = "eu-north-1"
}

variable "github_repo" {
  description = "GitHub repo allowed to assume the CI role, e.g. Esomkg/evalgate"
  type        = string
}

variable "create_github_oidc_provider" {
  description = "Set false if the account already has the token.actions.githubusercontent.com OIDC provider"
  type        = bool
  default     = true
}

variable "image_tag" {
  type    = string
  default = "latest"
}

variable "desired_count" {
  description = "Number of API tasks. Set 0 to stop paying for compute while keeping the infrastructure."
  type        = number
  default     = 1
}

variable "github_repo_with_ids" {
  description = "Repo path with immutable IDs as it appears in the OIDC sub claim, e.g. Esomkg@186679751/evalgate@1475578396. Leave empty if your tokens use plain owner/repo."
  type        = string
  default     = ""
}

variable "allowed_cidrs" {
  description = "CIDRs allowed to reach the API on port 8000 (your IP /32). An ALB replaces this in a later milestone."
  type        = list(string)
}

variable "llm_model_id" {
  type    = string
  default = "eu.amazon.nova-micro-v1:0"
}

variable "judge_model_id" {
  type    = string
  default = "eu.amazon.nova-lite-v1:0"
}

variable "self_hosted_enabled" {
  description = "Run an Ollama instance for the self-hosted vs Bedrock A/B (~$0.10/h for m7i-flex.large while on)"
  type        = bool
  default     = false
}

variable "self_hosted_instance_type" {
  type    = string
  default = "m7i-flex.large"
}

variable "self_hosted_models" {
  description = "Ollama models to pull; the first one serves the self-hosted API route"
  type        = list(string)
  default     = ["qwen2.5:3b"]
}

variable "self_hosted_weight" {
  description = "Share of /ask traffic routed to the self-hosted model (0 = comparison only). Takes effect on the next deploy or update-service --force-new-deployment"
  type        = number
  default     = 0

  validation {
    condition     = var.self_hosted_weight >= 0 && var.self_hosted_weight <= 1
    error_message = "self_hosted_weight must be between 0 and 1."
  }
}

variable "alarm_email" {
  description = "Email subscribed to the alarm SNS topic (confirm the AWS email once); empty = no subscription"
  type        = string
  default     = ""
}

variable "latency_p95_alarm_ms" {
  description = "Alarm when /ask p95 latency stays above this; matches the eval gate threshold"
  type        = number
  default     = 8000
}

variable "hourly_cost_alarm_usd" {
  description = "Alarm when model spend in one hour exceeds this"
  type        = number
  default     = 0.5
}

variable "langfuse_enabled" {
  description = "Inject Langfuse keys from SSM SecureStrings /evalgate/langfuse/{public_key,secret_key} (create them first)"
  type        = bool
  default     = false
}

variable "langfuse_host" {
  type    = string
  default = "https://cloud.langfuse.com"
}
