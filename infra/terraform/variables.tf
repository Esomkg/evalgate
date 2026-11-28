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
