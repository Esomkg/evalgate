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
