# Optional Application Load Balancer with ECS-native canary deployments (alb_enabled = true).
# A stable DNS name replaces the per-task public IP. On each deploy ECS starts the new revision in the
# idle target group, shifts canary_percent of traffic to it, bakes, then shifts the rest; if a deployment
# alarm fires during the bake (5xx, error rate, guardrail block rate, latency) it shifts traffic back and
# rolls the service back to the previous revision. The ALB costs ~$0.02/hour plus LCUs while it exists.

locals {
  alb_count = var.alb_enabled ? 1 : 0
}

resource "aws_security_group" "alb" {
  count       = local.alb_count
  name        = "${var.project}-alb"
  description = "EvalGate ALB"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description = "HTTP"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = var.allowed_cidrs
  }

  egress {
    description = "To API tasks"
    from_port   = 8000
    to_port     = 8000
    protocol    = "tcp"
    cidr_blocks = [data.aws_vpc.default.cidr_block]
  }
}

resource "aws_lb" "api" {
  count              = local.alb_count
  name               = "${var.project}-api"
  load_balancer_type = "application"
  security_groups    = [aws_security_group.alb[0].id]
  subnets            = data.aws_subnets.default.ids
  idle_timeout       = 60
}

# Two target groups: ECS alternates which one is production on every deployment.
resource "aws_lb_target_group" "api" {
  for_each             = var.alb_enabled ? toset(["blue", "green"]) : toset([])
  name                 = "${var.project}-${each.key}"
  port                 = 8000
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = data.aws_vpc.default.id
  deregistration_delay = 30

  health_check {
    path                = "/health"
    matcher             = "200"
    interval            = 15
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener" "http" {
  count             = local.alb_count
  load_balancer_arn = aws_lb.api[0].arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type = "fixed-response"
    fixed_response {
      content_type = "text/plain"
      message_body = "not found"
      status_code  = "404"
    }
  }
}

resource "aws_lb_listener_rule" "production" {
  count        = local.alb_count
  listener_arn = aws_lb_listener.http[0].arn
  priority     = 10

  action {
    type = "forward"
    forward {
      target_group {
        arn    = aws_lb_target_group.api["blue"].arn
        weight = 100
      }
      target_group {
        arn    = aws_lb_target_group.api["green"].arn
        weight = 0
      }
    }
  }

  condition {
    path_pattern {
      values = ["/*"]
    }
  }

  # ECS shifts the weights during deployments.
  lifecycle {
    ignore_changes = [action]
  }
}

# Role ECS assumes to modify the listener rule during canary traffic shifts. Kept when alb_enabled = false:
# deployments started under the canary strategy still need it to finish, and IAM roles are free.
data "aws_iam_policy_document" "ecs_infra_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "ecs_infra" {
  name               = "${var.project}-ecs-infra"
  assume_role_policy = data.aws_iam_policy_document.ecs_infra_assume.json
}

resource "aws_iam_role_policy_attachment" "ecs_infra" {
  role       = aws_iam_role.ecs_infra.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonECSInfrastructureRolePolicyForLoadBalancers"
}

moved {
  from = aws_iam_role.ecs_infra[0]
  to   = aws_iam_role.ecs_infra
}

moved {
  from = aws_iam_role_policy_attachment.ecs_infra[0]
  to   = aws_iam_role_policy_attachment.ecs_infra
}

resource "aws_cloudwatch_metric_alarm" "alb_5xx" {
  count               = local.alb_count
  alarm_name          = "${var.project}-alb-5xx"
  alarm_description   = "API returned 5xx through the ALB (deployment rollback trigger)"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  dimensions          = { LoadBalancer = aws_lb.api[0].arn_suffix }
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = var.alb_5xx_alarm_count
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
}

output "api_url" {
  description = "Stable API endpoint (alb_enabled = true)"
  value       = var.alb_enabled ? "http://${aws_lb.api[0].dns_name}" : null
}
