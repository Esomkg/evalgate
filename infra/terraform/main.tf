data "aws_caller_identity" "current" {}

# Default VPC + public subnets keep milestone 1 free of NAT gateway charges.
data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
}

resource "aws_ecr_repository" "api" {
  name                 = var.project
  image_tag_mutability = "MUTABLE"
  force_delete         = true
  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "api" {
  repository = aws_ecr_repository.api.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the 10 most recent images"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 10 }
      action       = { type = "expire" }
    }]
  })
}

resource "aws_cloudwatch_log_group" "api" {
  name              = "/ecs/${var.project}"
  retention_in_days = 14
}

resource "aws_ecs_cluster" "main" {
  name = var.project
}

resource "aws_security_group" "api" {
  name        = "${var.project}-api"
  description = "EvalGate API"
  vpc_id      = data.aws_vpc.default.id

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# Through the ALB when it exists, otherwise directly from allowed_cidrs to the task's public IP.
# Standalone rules (not inline blocks) so the ALB rule is removed before the ALB security group is destroyed.
resource "aws_vpc_security_group_ingress_rule" "api_direct" {
  for_each          = var.alb_enabled ? toset([]) : toset(var.allowed_cidrs)
  security_group_id = aws_security_group.api.id
  description       = "API"
  ip_protocol       = "tcp"
  from_port         = 8000
  to_port           = 8000
  cidr_ipv4         = each.value
}

resource "aws_vpc_security_group_ingress_rule" "api_alb" {
  count                        = var.alb_enabled ? 1 : 0
  security_group_id            = aws_security_group.api.id
  description                  = "API via ALB"
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
  referenced_security_group_id = aws_security_group.alb[0].id
}

resource "aws_ecs_task_definition" "api" {
  family                   = var.project
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512
  memory                   = 1024
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([{
    name         = "api"
    image        = "${aws_ecr_repository.api.repository_url}:${var.image_tag}"
    essential    = true
    portMappings = [{ containerPort = 8000, protocol = "tcp" }]
    environment = concat([
      { name = "EVALGATE_AWS_REGION", value = var.aws_region },
      { name = "EVALGATE_LLM_PROVIDER", value = "bedrock" },
      { name = "EVALGATE_LLM_MODEL_ID", value = var.llm_model_id },
      { name = "EVALGATE_JUDGE_MODEL_ID", value = var.judge_model_id },
      { name = "EVALGATE_GUARDRAIL_ID", value = aws_bedrock_guardrail.main.guardrail_id },
      { name = "EVALGATE_GUARDRAIL_VERSION", value = aws_bedrock_guardrail_version.main.version },
      { name = "EVALGATE_FEEDBACK_TABLE", value = aws_dynamodb_table.interactions.name },
      { name = "EVALGATE_FEEDBACK_TTL_DAYS", value = tostring(var.feedback_ttl_days) },
      ], local.ab_routes == "" ? [] : [
      { name = "EVALGATE_OLLAMA_URL", value = local.ollama_url },
      { name = "EVALGATE_ROUTES", value = local.ab_routes },
    ], var.langfuse_enabled ? [{ name = "LANGFUSE_HOST", value = var.langfuse_host }] : [])
    secrets = var.langfuse_enabled ? [
      { name = "LANGFUSE_PUBLIC_KEY", valueFrom = local.langfuse_param_arns[0] },
      { name = "LANGFUSE_SECRET_KEY", valueFrom = local.langfuse_param_arns[1] },
    ] : []
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.api.name
        awslogs-region        = var.aws_region
        awslogs-stream-prefix = "api"
      }
    }
  }])
}

resource "aws_ecs_service" "api" {
  name            = "${var.project}-api"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.api.arn
  desired_count   = var.desired_count
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = data.aws_subnets.default.ids
    security_groups  = [aws_security_group.api.id]
    assign_public_ip = true
  }

  health_check_grace_period_seconds = var.alb_enabled ? 30 : null

  dynamic "load_balancer" {
    for_each = var.alb_enabled ? [1] : []
    content {
      target_group_arn = aws_lb_target_group.api["blue"].arn
      container_name   = "api"
      container_port   = 8000
      advanced_configuration {
        alternate_target_group_arn = aws_lb_target_group.api["green"].arn
        production_listener_rule   = aws_lb_listener_rule.production[0].arn
        role_arn                   = aws_iam_role.ecs_infra.arn
      }
    }
  }

  deployment_configuration {
    strategy             = var.alb_enabled ? "CANARY" : "ROLLING"
    bake_time_in_minutes = var.alb_enabled ? var.canary_bake_minutes : null
    dynamic "canary_configuration" {
      for_each = var.alb_enabled ? [1] : []
      content {
        canary_percent              = var.canary_percent
        canary_bake_time_in_minutes = var.canary_bake_minutes
      }
    }
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  # Roll back automatically if any of these fire while a deployment is in progress or baking.
  alarms {
    alarm_names = concat(
      [
        aws_cloudwatch_metric_alarm.error_rate.alarm_name,
        aws_cloudwatch_metric_alarm.guardrail_block_rate.alarm_name,
        aws_cloudwatch_metric_alarm.latency_p95.alarm_name,
      ],
      aws_cloudwatch_metric_alarm.alb_5xx[*].alarm_name,
    )
    enable   = true
    rollback = true
  }

  # CI deploys new task definition revisions; don't fight it on the next apply.
  lifecycle {
    ignore_changes = [task_definition]
  }
}
