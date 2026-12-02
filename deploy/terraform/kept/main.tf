# The kept resources: the cache arms that outlive a session on purpose (PLAN.md section 4).
#
# Rebuilding these every session would cost an image push and a weight upload each time, so
# they stay between sessions and the teardown check lists them as "kept" (ballast/session.py).
# They must all be gone at the end of the project: `terraform destroy` here, then
# `ballast teardown check --final`. EBS snapshots and machine images for the snapshot and
# baked-image arms are made by the cold-start work in week 3 and tagged, not kept in this
# state.
#
# Applied by GitHub Actions (.github/workflows/kept.yml). The state bucket is passed at init:
#   terraform init -backend-config="bucket=$BALLAST_STATE_BUCKET"

terraform {
  required_version = ">= 1.9"
  backend "s3" {
    key          = "kept/terraform.tfstate"
    use_lockfile = true
  }
  required_providers {
    # 6.x, the same major as bootstrap/ and session/.
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.73"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "ballast" }
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

data "aws_caller_identity" "me" {}

locals {
  # One repository per image the sessions run: "cpu" (the mock server and the replay client),
  # "vllm" (vLLM's own image at 06's version, mirrored, deploy/versions.env); Triton and
  # TensorRT-LLM as week 2 builds them (PLAN.md section 6).
  repositories = ["cpu", "vllm"]
}

resource "aws_ecr_repository" "image" {
  for_each             = toset(local.repositories)
  name                 = "ballast/${each.key}"
  image_tag_mutability = "IMMUTABLE"
  # The project-end destroy must not stop at a repository with images in it.
  force_delete = true
}

resource "aws_ecr_lifecycle_policy" "image" {
  for_each   = aws_ecr_repository.image
  repository = each.value.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the last five images; CUDA images are large (PLAN.md section 7)"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 5 }
      action       = { type = "expire" }
    }]
  })
}

# The S3 weight arm (PLAN.md 2.8): weights copied once from the Hugging Face hub, read by the
# server in the same region.
resource "aws_s3_bucket" "weights" {
  bucket        = "ballast-weights-${data.aws_caller_identity.me.account_id}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "weights" {
  bucket                  = aws_s3_bucket.weights.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

output "repositories" {
  value = { for k, r in aws_ecr_repository.image : k => r.repository_url }
}

output "weights_bucket" {
  value = aws_s3_bucket.weights.bucket
}
