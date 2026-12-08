output "ecr_repository_url" {
  value = aws_ecr_repository.api.repository_url
}

output "github_eval_role_arn" {
  description = "Set as the AWS_EVAL_ROLE_ARN repository variable in GitHub (Bedrock only, any branch)"
  value       = aws_iam_role.github_eval.arn
}

output "github_deploy_role_arn" {
  description = "Set as the AWS_DEPLOY_ROLE_ARN repository variable in GitHub (ECR/ECS, main branch only)"
  value       = aws_iam_role.github_deploy.arn
}

output "ecs_cluster" {
  value = aws_ecs_cluster.main.name
}

output "ecs_service" {
  value = aws_ecs_service.api.name
}

output "log_group" {
  value = aws_cloudwatch_log_group.api.name
}

output "ollama_public_url" {
  description = "For `EVALGATE_OLLAMA_URL=... python -m evalgate.compare` from an allowed IP"
  value       = var.self_hosted_enabled ? "http://${aws_instance.ollama[0].public_ip}:11434" : null
}

output "dashboard_url" {
  value = "https://${var.aws_region}.console.aws.amazon.com/cloudwatch/home?region=${var.aws_region}#dashboards/dashboard/${aws_cloudwatch_dashboard.main.dashboard_name}"
}

output "feedback_table" {
  description = "DynamoDB table of stored /ask interactions and feedback (EVALGATE_FEEDBACK_TABLE)"
  value       = aws_dynamodb_table.interactions.name
}

output "feedback_bucket" {
  description = "S3 bucket with golden-set candidates (EVALGATE_FEEDBACK_BUCKET for `python -m evalgate.feedback pull`)"
  value       = aws_s3_bucket.feedback.id
}

output "online_eval_state_machine_arn" {
  value = aws_sfn_state_machine.online_eval.arn
}
