# Feedback loop: /ask stores each answer, POST /feedback rates it, and a daily Step Functions job judges
# every thumbs-down plus a sample of the rest (evalgate/online.py), publishes online-quality metrics, and
# writes poor answers to S3 as golden-set candidates for review (python -m evalgate.feedback pull/promote).
# All pay-per-use: with no traffic a run is one Lambda call and a handful of state transitions.

resource "aws_dynamodb_table" "interactions" {
  name         = "${var.project}-interactions"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "request_id"

  attribute {
    name = "request_id"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
}

resource "aws_s3_bucket" "feedback" {
  bucket        = "${var.project}-feedback-${data.aws_caller_identity.current.account_id}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "feedback" {
  bucket                  = aws_s3_bucket.feedback.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "feedback" {
  bucket = aws_s3_bucket.feedback.id
  rule {
    id     = "expire-candidates"
    status = "Enabled"
    filter {
      prefix = "candidates/"
    }
    expiration {
      days = var.feedback_ttl_days
    }
  }
}

# The API task writes interactions and feedback.
data "aws_iam_policy_document" "task_feedback" {
  statement {
    actions   = ["dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.interactions.arn]
  }
}

resource "aws_iam_role_policy" "task_feedback" {
  name   = "feedback"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task_feedback.json
}

# The Lambda needs only the standard library and boto3, so it ships as two files from the package.
data "archive_file" "online_eval" {
  type        = "zip"
  output_path = "${path.module}/.build/online_eval.zip"
  source {
    content  = file("${path.module}/../../evalgate/__init__.py")
    filename = "evalgate/__init__.py"
  }
  source {
    content  = file("${path.module}/../../evalgate/online.py")
    filename = "evalgate/online.py"
  }
}

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "online_eval" {
  name               = "${var.project}-online-eval"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy_attachment" "online_eval_logs" {
  role       = aws_iam_role.online_eval.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "online_eval" {
  statement {
    actions   = ["dynamodb:Scan", "dynamodb:GetItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.interactions.arn]
  }
  statement {
    actions   = ["bedrock:InvokeModel", "bedrock:Converse"]
    resources = local.bedrock_resources
  }
  statement {
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = [local.metric_ns]
    }
  }
  statement {
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.feedback.arn}/candidates/*"]
  }
}

resource "aws_iam_role_policy" "online_eval" {
  name   = "online-eval"
  role   = aws_iam_role.online_eval.id
  policy = data.aws_iam_policy_document.online_eval.json
}

resource "aws_cloudwatch_log_group" "online_eval" {
  name              = "/aws/lambda/${var.project}-online-eval"
  retention_in_days = 14
}

resource "aws_lambda_function" "online_eval" {
  function_name    = "${var.project}-online-eval"
  role             = aws_iam_role.online_eval.arn
  runtime          = "python3.13"
  handler          = "evalgate.online.handler"
  filename         = data.archive_file.online_eval.output_path
  source_code_hash = data.archive_file.online_eval.output_base64sha256
  timeout          = 120
  memory_size      = 256

  environment {
    variables = {
      FEEDBACK_TABLE  = aws_dynamodb_table.interactions.name
      FEEDBACK_BUCKET = aws_s3_bucket.feedback.id
      JUDGE_MODEL_ID  = var.judge_model_id
      LOOKBACK_HOURS  = "24"
      SAMPLE_RATE     = tostring(var.online_eval_sample_rate)
      MAX_ITEMS       = tostring(var.online_eval_max_items)
      POOR_THRESHOLD  = tostring(var.online_eval_poor_threshold)
    }
  }

  depends_on = [aws_cloudwatch_log_group.online_eval, aws_iam_role_policy_attachment.online_eval_logs]
}

locals {
  lambda_retry = [{
    ErrorEquals     = ["Lambda.ServiceException", "Lambda.AWSLambdaException", "Lambda.SdkClientException", "Lambda.TooManyRequestsException"]
    IntervalSeconds = 2
    MaxAttempts     = 3
    BackoffRate     = 2
  }]
}

data "aws_iam_policy_document" "states_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "online_eval_sfn" {
  name               = "${var.project}-online-eval-sfn"
  assume_role_policy = data.aws_iam_policy_document.states_assume.json
}

data "aws_iam_policy_document" "online_eval_sfn" {
  statement {
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.online_eval.arn, "${aws_lambda_function.online_eval.arn}:*"]
  }
}

resource "aws_iam_role_policy" "online_eval_sfn" {
  name   = "invoke-online-eval"
  role   = aws_iam_role.online_eval_sfn.id
  policy = data.aws_iam_policy_document.online_eval_sfn.json
}

# Input (all optional): {"until": "<ISO time, default now>", "lookback_hours": 24, "sample_rate": 0.2, "max_items": 50, "poor_threshold": 0.7}
resource "aws_sfn_state_machine" "online_eval" {
  name     = "${var.project}-online-eval"
  role_arn = aws_iam_role.online_eval_sfn.arn
  definition = jsonencode({
    Comment = "Judge recent live answers and turn poor ones into golden-set candidates"
    StartAt = "Collect"
    States = {
      Collect = {
        Type       = "Task"
        Resource   = "arn:aws:states:::lambda:invoke"
        Parameters = { FunctionName = aws_lambda_function.online_eval.arn, Payload = { step = "collect", "input.$" = "$" } }
        OutputPath = "$.Payload"
        Retry      = local.lambda_retry
        Next       = "Judge"
      }
      Judge = {
        Type      = "Map"
        ItemsPath = "$.items"
        # Low concurrency keeps the judge under the account's Bedrock requests-per-minute quota.
        MaxConcurrency = 2
        ItemSelector   = { step = "judge", "request_id.$" = "$$.Map.Item.Value" }
        ItemProcessor = {
          ProcessorConfig = { Mode = "INLINE" }
          StartAt         = "JudgeOne"
          States = {
            JudgeOne = {
              Type       = "Task"
              Resource   = "arn:aws:states:::lambda:invoke"
              Parameters = { FunctionName = aws_lambda_function.online_eval.arn, "Payload.$" = "$" }
              OutputPath = "$.Payload"
              Retry      = local.lambda_retry
              End        = true
            }
          }
        }
        ResultPath = "$.results"
        Next       = "Summarize"
      }
      Summarize = {
        Type     = "Task"
        Resource = "arn:aws:states:::lambda:invoke"
        Parameters = {
          FunctionName = aws_lambda_function.online_eval.arn
          Payload      = { step = "summarize", "results.$" = "$.results", "input.$" = "$.input", "execution.$" = "$$.Execution.Name" }
        }
        OutputPath = "$.Payload"
        Retry      = local.lambda_retry
        End        = true
      }
    }
  })
}

data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "online_eval_scheduler" {
  name               = "${var.project}-online-eval-scheduler"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
}

data "aws_iam_policy_document" "online_eval_scheduler" {
  statement {
    actions   = ["states:StartExecution"]
    resources = [aws_sfn_state_machine.online_eval.arn]
  }
}

resource "aws_iam_role_policy" "online_eval_scheduler" {
  name   = "start-online-eval"
  role   = aws_iam_role.online_eval_scheduler.id
  policy = data.aws_iam_policy_document.online_eval_scheduler.json
}

resource "aws_scheduler_schedule" "online_eval" {
  name                         = "${var.project}-online-eval"
  schedule_expression          = var.online_eval_schedule
  schedule_expression_timezone = "UTC" # no DST: runs stay exactly lookback_hours apart
  state                        = var.online_eval_enabled ? "ENABLED" : "DISABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_sfn_state_machine.online_eval.arn
    role_arn = aws_iam_role.online_eval_scheduler.arn
    # A literal string: jsonencode would escape <> and the scheduler would not substitute the placeholder.
    input = "{\"until\": \"<aws.scheduler.scheduled-time>\"}"
  }
}

resource "aws_cloudwatch_metric_alarm" "online_faithfulness" {
  alarm_name          = "${var.project}-online-faithfulness"
  alarm_description   = "Average judge faithfulness of sampled live answers fell below the threshold in the daily online eval"
  namespace           = local.metric_ns
  metric_name         = "OnlineFaithfulness"
  statistic           = "Minimum"
  period              = 86400
  evaluation_periods  = 1
  comparison_operator = "LessThanThreshold"
  threshold           = var.online_faithfulness_alarm
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
}
