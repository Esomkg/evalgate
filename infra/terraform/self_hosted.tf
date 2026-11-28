# Milestone 4: optional self-hosted model (Ollama on a CPU instance) for the quality-vs-cost A/B.
# Off by default. The Free plan has no GPU quota and only allows free-tier instance types,
# so an m7i-flex.large (2 vCPU, 8 GiB) runs a 1.5-3B model on CPU.

data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

resource "aws_security_group" "ollama" {
  count       = var.self_hosted_enabled ? 1 : 0
  name        = "${var.project}-ollama"
  description = "Self-hosted Ollama model server"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description     = "Ollama from the API tasks"
    from_port       = 11434
    to_port         = 11434
    protocol        = "tcp"
    security_groups = [aws_security_group.api.id]
  }

  ingress {
    description = "Ollama from operators running evalgate.compare"
    from_port   = 11434
    to_port     = 11434
    protocol    = "tcp"
    cidr_blocks = var.allowed_cidrs
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_instance" "ollama" {
  count                       = var.self_hosted_enabled ? 1 : 0
  ami                         = data.aws_ssm_parameter.al2023.value
  instance_type               = var.self_hosted_instance_type
  subnet_id                   = data.aws_subnets.default.ids[0]
  vpc_security_group_ids      = [aws_security_group.ollama[0].id]
  associate_public_ip_address = true
  user_data_replace_on_change = true

  user_data = <<-SH
    #!/bin/bash
    set -euxo pipefail
    export HOME=/root  # the ollama CLI panics without it under cloud-init
    dnf install -y zstd tar
    curl -fsSL https://ollama.com/install.sh | sh
    mkdir -p /etc/systemd/system/ollama.service.d
    # One resident model at a time: three 1.5-3B models together OOM an 8 GiB instance.
    printf '[Service]\nEnvironment="OLLAMA_HOST=0.0.0.0:11434"\nEnvironment="OLLAMA_MAX_LOADED_MODELS=1"\n' \
      > /etc/systemd/system/ollama.service.d/override.conf
    systemctl daemon-reload
    systemctl restart ollama
    until curl -sf localhost:11434/api/version; do sleep 2; done
    %{for m in var.self_hosted_models~}
    ollama pull ${m}
    %{endfor~}
  SH

  metadata_options {
    http_tokens = "required"
  }

  root_block_device {
    volume_size = 30
    volume_type = "gp3"
  }

  tags = {
    Name = "${var.project}-ollama"
  }
}

locals {
  ollama_url = var.self_hosted_enabled ? "http://${aws_instance.ollama[0].private_ip}:11434" : ""
  # Primary Bedrock route first; the API falls back to it if the self-hosted route errors.
  # model_id "" = EVALGATE_LLM_MODEL_ID, which the CI deploy sets to the model the eval gate tested.
  ab_routes = var.self_hosted_enabled && var.self_hosted_weight > 0 ? jsonencode([
    { name = "bedrock", provider = "bedrock", model_id = "", weight = 1 - var.self_hosted_weight },
    { name = "self-hosted", provider = "ollama", model_id = var.self_hosted_models[0], weight = var.self_hosted_weight },
  ]) : ""
}
