# The one-time bootstrap, run once by hand with the account owner's credentials (docs/deploy.md).
#
# It makes the four things every later step needs and that GitHub Actions cannot make for
# itself: the bucket that holds Terraform state and the session lock, the results bucket, the
# role GitHub Actions assumes through OIDC (no stored AWS keys, CLAUDE.md), and the AWS budget
# on the project tag. Everything else is built and destroyed by that role.
#
# State: local on the first apply (there is no bucket yet), then moved into the state bucket
# with `terraform init -migrate-state` (docs/deploy.md). Never committed (.gitignore).

terraform {
  required_version = ">= 1.9"
  required_providers {
    # 6.x: the major the session stack is written against; read from the registry 2026-11-19.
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

data "aws_caller_identity" "me" {}

locals {
  account = data.aws_caller_identity.me.account_id
  # Account-suffixed so the names are unique without being guessable from the repository.
  state_bucket   = "ballast-state-${local.account}"
  results_bucket = "ballast-results-${local.account}"
}

# --- The state bucket: Terraform state for kept/ and session/, and the session lock ---------

resource "aws_s3_bucket" "state" {
  bucket = local.state_bucket
}

resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_public_access_block" "state" {
  bucket                  = aws_s3_bucket.state.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    id     = "old-state-versions"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }
}

# --- The results bucket: run records out of the cluster; outlives the project ---------------

resource "aws_s3_bucket" "results" {
  bucket = local.results_bucket
}

resource "aws_s3_bucket_public_access_block" "results" {
  bucket                  = aws_s3_bucket.results.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# --- The budget: alerts at 50, 80 and 100 percent of the cap on the project tag -------------
#
# The cap itself is enforced by `ballast session open` (ballast/session.py, CAP_USD); this is
# the second line, an email when spend crosses a threshold. The budget is monthly, so it
# only warns about a month; the refusal in code counts the whole project (PLAN.md section 7). It only sees spend once `project`
# is an active cost allocation tag (activate_cost_tag below, or the Billing console).

resource "aws_budgets_budget" "cap" {
  name         = "ballast-cap"
  budget_type  = "COST"
  limit_amount = tostring(var.cap_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_filter {
    name   = "TagKeyValue"
    values = ["user:project$ballast"]
  }

  dynamic "notification" {
    for_each = [50, 80, 100]
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value
      threshold_type             = "PERCENTAGE"
      notification_type          = "ACTUAL"
      subscriber_email_addresses = [var.alert_email]
    }
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.alert_email]
  }
}

# Billing only offers a tag key for activation after it has appeared on a billed resource, so
# this is off until the first session has run (docs/deploy.md, step 4).
resource "aws_ce_cost_allocation_tag" "project" {
  count   = var.activate_cost_tag ? 1 : 0
  tag_key = "project"
  status  = "Active"
}
