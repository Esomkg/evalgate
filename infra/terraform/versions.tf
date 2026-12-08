terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.4"
    }
  }
  # Bucket name is supplied at init time: terraform init -backend-config=backend.hcl
  backend "s3" {
    key            = "evalgate/terraform.tfstate"
    region         = "eu-north-1"
    dynamodb_table = "evalgate-tflock"
  }
}

provider "aws" {
  region = var.aws_region
  default_tags {
    tags = {
      Project   = var.project
      ManagedBy = "terraform"
    }
  }
}
