# Metrics come from the API's EMF log lines (evalgate/metrics.py) in the EvalGate namespace.
# With ECS at 0 tasks nothing is published, and missing data never alarms.

locals {
  metric_ns           = "EvalGate"
  langfuse_param_arns = [for k in ["public_key", "secret_key"] : "arn:aws:ssm:${var.aws_region}:${data.aws_caller_identity.current.account_id}:parameter/${var.project}/langfuse/${k}"]
}

resource "aws_sns_topic" "alarms" {
  name = "${var.project}-alarms"
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alarm_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

resource "aws_cloudwatch_metric_alarm" "latency_p95" {
  alarm_name          = "${var.project}-latency-p95"
  alarm_description   = "/ask p95 latency above the eval-gate threshold"
  namespace           = local.metric_ns
  metric_name         = "LatencyMs"
  extended_statistic  = "p95"
  period              = 300
  evaluation_periods  = 3
  datapoints_to_alarm = 2
  comparison_operator = "GreaterThanThreshold"
  threshold           = var.latency_p95_alarm_ms
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
}

resource "aws_cloudwatch_metric_alarm" "error_rate" {
  alarm_name          = "${var.project}-error-rate"
  alarm_description   = "More than 5% of /ask requests failed (with at least 5 requests in 5 minutes)"
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 5
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]

  metric_query {
    id          = "rate"
    expression  = "IF(requests >= 5, 100 * errors / requests, 0)"
    label       = "Error rate %"
    return_data = true
  }
  metric_query {
    id = "requests"
    metric {
      namespace   = local.metric_ns
      metric_name = "Requests"
      period      = 300
      stat        = "Sum"
    }
  }
  metric_query {
    id = "errors"
    metric {
      namespace   = local.metric_ns
      metric_name = "Errors"
      period      = 300
      stat        = "Sum"
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "fallback_rate" {
  alarm_name          = "${var.project}-fallback-rate"
  alarm_description   = "More than 10% of /ask requests fell back to the primary route (A/B candidate failing)"
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 10
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]

  metric_query {
    id          = "rate"
    expression  = "IF(requests >= 5, 100 * fallbacks / requests, 0)"
    label       = "Fallback rate %"
    return_data = true
  }
  metric_query {
    id = "requests"
    metric {
      namespace   = local.metric_ns
      metric_name = "Requests"
      period      = 300
      stat        = "Sum"
    }
  }
  metric_query {
    id = "fallbacks"
    metric {
      namespace   = local.metric_ns
      metric_name = "Fallback"
      period      = 300
      stat        = "Sum"
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "guardrail_block_rate" {
  alarm_name          = "${var.project}-guardrail-block-rate"
  alarm_description   = "Bedrock guardrail blocked an unusual share of questions or answers (attack, or a regression in answer grounding)"
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = var.guardrail_block_alarm_percent
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]

  metric_query {
    id          = "rate"
    expression  = "IF(requests >= 5, 100 * blocked / requests, 0)"
    label       = "Guardrail block rate %"
    return_data = true
  }
  metric_query {
    id = "requests"
    metric {
      namespace   = local.metric_ns
      metric_name = "Requests"
      period      = 300
      stat        = "Sum"
    }
  }
  metric_query {
    id = "blocked"
    metric {
      namespace   = local.metric_ns
      metric_name = "GuardrailBlocked"
      period      = 300
      stat        = "Sum"
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "hourly_cost" {
  alarm_name          = "${var.project}-hourly-cost"
  alarm_description   = "Model spend in the last hour above budget"
  namespace           = local.metric_ns
  metric_name         = "CostUSD"
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = var.hourly_cost_alarm_usd
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}

resource "aws_cloudwatch_dashboard" "main" {
  dashboard_name = var.project
  dashboard_body = jsonencode({
    widgets = [
      {
        type = "metric", x = 0, y = 0, width = 12, height = 6
        properties = {
          title  = "Requests and errors"
          region = var.aws_region
          stat   = "Sum"
          period = 300
          metrics = [
            [local.metric_ns, "Requests"],
            [local.metric_ns, "Errors"],
            [local.metric_ns, "Fallback"],
            [local.metric_ns, "Refused"],
            [local.metric_ns, "GuardrailBlocked"],
          ]
        }
      },
      {
        type = "metric", x = 12, y = 0, width = 12, height = 6
        properties = {
          title  = "Latency (ms)"
          region = var.aws_region
          period = 300
          metrics = [
            [local.metric_ns, "LatencyMs", { stat = "p50", label = "p50" }],
            [local.metric_ns, "LatencyMs", { stat = "p95", label = "p95" }],
            [local.metric_ns, "LatencyMs", { stat = "p99", label = "p99" }],
          ]
          annotations = { horizontal = [{ label = "alarm", value = var.latency_p95_alarm_ms }] }
        }
      },
      {
        type = "metric", x = 0, y = 6, width = 8, height = 6
        properties = {
          title   = "p95 latency by route (A/B)"
          region  = var.aws_region
          period  = 300
          metrics = [[{ expression = "SEARCH('{${local.metric_ns},Route} MetricName=\"LatencyMs\"', 'p95', 300)", label = "" }]]
        }
      },
      {
        type = "metric", x = 8, y = 6, width = 8, height = 6
        properties = {
          title       = "Model spend (USD per hour)"
          region      = var.aws_region
          period      = 3600
          stat        = "Sum"
          metrics     = [[local.metric_ns, "CostUSD"]]
          annotations = { horizontal = [{ label = "alarm", value = var.hourly_cost_alarm_usd }] }
        }
      },
      {
        type = "metric", x = 16, y = 6, width = 8, height = 6
        properties = {
          title  = "Tokens"
          region = var.aws_region
          stat   = "Sum"
          period = 300
          metrics = [
            [local.metric_ns, "InputTokens"],
            [local.metric_ns, "OutputTokens"],
          ]
        }
      },
      {
        type = "alarm", x = 0, y = 12, width = 24, height = 3
        properties = {
          title = "Alarms"
          alarms = concat([
            aws_cloudwatch_metric_alarm.latency_p95.arn,
            aws_cloudwatch_metric_alarm.error_rate.arn,
            aws_cloudwatch_metric_alarm.fallback_rate.arn,
            aws_cloudwatch_metric_alarm.hourly_cost.arn,
            aws_cloudwatch_metric_alarm.guardrail_block_rate.arn,
            aws_cloudwatch_metric_alarm.online_faithfulness.arn,
          ], aws_cloudwatch_metric_alarm.alb_5xx[*].arn)
        }
      },
      {
        type = "log", x = 0, y = 15, width = 24, height = 6
        properties = {
          title  = "Recent requests"
          region = var.aws_region
          view   = "table"
          query  = "SOURCE '${aws_cloudwatch_log_group.api.name}' | filter ispresent(Requests) | fields @timestamp, Route, ModelId, PromptVersion, LatencyMs, InputTokens, OutputTokens, CostUSD, Refused, Fallback, GuardrailBlocked, Guardrail, Errors, TraceId, RequestId | sort @timestamp desc | limit 50"
        }
      },
      {
        type = "metric", x = 0, y = 21, width = 12, height = 6
        properties = {
          title  = "User feedback (per day)"
          region = var.aws_region
          stat   = "Sum"
          period = 86400
          metrics = [
            [local.metric_ns, "ThumbsUp"],
            [local.metric_ns, "ThumbsDown"],
          ]
        }
      },
      {
        type = "metric", x = 12, y = 21, width = 12, height = 6
        properties = {
          title  = "Online eval (daily job)"
          region = var.aws_region
          stat   = "Average"
          period = 86400
          metrics = [
            [local.metric_ns, "OnlineFaithfulness"],
            [local.metric_ns, "OnlineRelevance"],
            [local.metric_ns, "OnlinePoorAnswers", { stat = "Sum", yAxis = "right" }],
            [local.metric_ns, "OnlineJudged", { stat = "Sum", yAxis = "right" }],
          ]
          annotations = { horizontal = [{ label = "alarm", value = var.online_faithfulness_alarm }] }
        }
      },
    ]
  })
}

# The ECS agent reads the Langfuse keys at task start; they never appear in the task definition or state.
data "aws_iam_policy_document" "execution_langfuse" {
  statement {
    actions   = ["ssm:GetParameters"]
    resources = local.langfuse_param_arns
  }
}

# Always attached (read-only on two parameter ARNs) so tasks still on a Langfuse-enabled revision keep
# starting after langfuse_enabled is turned off; ECS only switches revisions on the next deploy.
resource "aws_iam_role_policy" "execution_langfuse" {
  name   = "langfuse-ssm"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_langfuse.json
}
