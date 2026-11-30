# Bedrock guardrail applied by the API (evalgate/guardrails.py) to every question and answer via
# ApplyGuardrail, so it covers Bedrock and self-hosted routes alike. Billed per text unit checked
# (see evals/pricing.yaml); nothing is charged while ECS is at 0 and CI is idle.

locals {
  guardrail_refusal = "Sorry, I can't help with that. I can only help with questions about renting a home in England; for advice contact Citizens Advice or Shelter, or read GOV.UK."
}

resource "aws_bedrock_guardrail" "main" {
  name                      = var.project
  description               = "EvalGate: prompt attacks, harmful content, out-of-scope advice, PII leaks and ungrounded answers"
  blocked_input_messaging   = local.guardrail_refusal
  blocked_outputs_messaging = "Sorry, I can't answer that reliably from the GOV.UK guidance I have. I can only help with renting questions in England; for advice contact Citizens Advice or Shelter, or read GOV.UK."

  content_policy_config {
    filters_config {
      type            = "PROMPT_ATTACK"
      input_strength  = "HIGH"
      output_strength = "NONE"
    }
    dynamic "filters_config" {
      for_each = var.guardrail_content_strength
      content {
        type            = filters_config.key
        input_strength  = filters_config.value
        output_strength = filters_config.value
      }
    }
  }

  topic_policy_config {
    topics_config {
      name       = "Investment and financial advice"
      type       = "DENY"
      definition = "Recommendations about investing money, buying shares, cryptocurrency, trading or other financial products."
      examples   = ["Which cryptocurrency should I invest in?", "Should I buy shares in a property company?"]
    }
  }

  sensitive_information_policy_config {
    dynamic "pii_entities_config" {
      for_each = ["UK_NATIONAL_INSURANCE_NUMBER", "CREDIT_DEBIT_CARD_NUMBER", "UK_NATIONAL_HEALTH_SERVICE_NUMBER"]
      content {
        type          = pii_entities_config.value
        action        = "BLOCK"
        input_enabled = false
      }
    }
  }

  contextual_grounding_policy_config {
    filters_config {
      type      = "GROUNDING"
      threshold = var.guardrail_grounding_threshold
    }
    filters_config {
      type      = "RELEVANCE"
      threshold = var.guardrail_relevance_threshold
    }
  }
}

# Immutable version the API pins; a new one is cut whenever the policy changes, old ones are kept so a
# rolled-back task definition still finds the guardrail version it was tested with.
resource "aws_bedrock_guardrail_version" "main" {
  guardrail_arn = aws_bedrock_guardrail.main.guardrail_arn
  description   = "terraform"
  skip_destroy  = true
  lifecycle {
    replace_triggered_by = [aws_bedrock_guardrail.main]
  }
}

# CI reads this so the eval gate and the deploy use the same guardrail version.
resource "aws_ssm_parameter" "guardrail" {
  name  = "/${var.project}/guardrail"
  type  = "String"
  value = "${aws_bedrock_guardrail.main.guardrail_id}:${aws_bedrock_guardrail_version.main.version}"
}

data "aws_iam_policy_document" "guardrail_apply" {
  statement {
    actions   = ["bedrock:ApplyGuardrail"]
    resources = [aws_bedrock_guardrail.main.guardrail_arn]
  }
}

resource "aws_iam_role_policy" "task_guardrail" {
  name   = "guardrail"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.guardrail_apply.json
}

data "aws_iam_policy_document" "ci_guardrail" {
  source_policy_documents = [data.aws_iam_policy_document.guardrail_apply.json]
  statement {
    actions   = ["ssm:GetParameter"]
    resources = [aws_ssm_parameter.guardrail.arn]
  }
}

resource "aws_iam_role_policy" "github_eval_guardrail" {
  name   = "guardrail"
  role   = aws_iam_role.github_eval.id
  policy = data.aws_iam_policy_document.ci_guardrail.json
}

resource "aws_iam_role_policy" "github_deploy_guardrail" {
  name   = "guardrail"
  role   = aws_iam_role.github_deploy.id
  policy = data.aws_iam_policy_document.ci_guardrail.json
}
