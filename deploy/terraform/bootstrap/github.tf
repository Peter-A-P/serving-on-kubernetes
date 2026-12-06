# The role GitHub Actions assumes: short-lived credentials through OIDC, no stored keys.
#
# Trusted only from this repository's main branch or its `aws` environment, so a workflow on
# a pull request from a fork cannot assume it. Its permissions are what the session stack
# builds and destroys, scoped where AWS allows it: IAM only on `ballast-*` names (so the role
# cannot make itself an administrator), S3 only on `ballast-*` buckets, ECR only on `ballast/*`
# repositories, SQS and EventBridge only on `ballast*` names. EC2 and EKS cannot be scoped by
# name before the resource exists, so they are limited to the project's regions instead.

locals {
  github_sub = [
    "repo:${var.github_repository}:ref:refs/heads/main",
    "repo:${var.github_repository}:environment:aws",
  ]
  regions = var.allowed_regions
}

resource "aws_iam_openid_connect_provider" "github" {
  count          = var.create_github_oidc_provider ? 1 : 0
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_openid_connect_provider" "github" {
  count = var.create_github_oidc_provider ? 0 : 1
  url   = "https://token.actions.githubusercontent.com"
}

locals {
  github_provider_arn = (
    var.create_github_oidc_provider
    ? aws_iam_openid_connect_provider.github[0].arn
    : data.aws_iam_openid_connect_provider.github[0].arn
  )
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [local.github_provider_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = local.github_sub
    }
  }
}

resource "aws_iam_role" "github" {
  name                 = "ballast-github"
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  max_session_duration = 7 * 3600 # one session's six-hour lock plus teardown
}

data "aws_iam_policy_document" "github" {
  # EC2 and EKS: the VPC, the nodes, the cluster. Region-limited.
  statement {
    sid       = "ComputeInProjectRegions"
    actions   = ["ec2:*", "eks:*", "autoscaling:*"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = local.regions
    }
  }

  # The reaper may find a load balancer left by a Service of type LoadBalancer (none is ever
  # made on purpose, PLAN.md 2.7) and must be able to delete it.
  statement {
    sid       = "LoadBalancersReadAndReap"
    actions   = ["elasticloadbalancing:Describe*", "elasticloadbalancing:DeleteLoadBalancer"]
    resources = ["*"]
  }

  # IAM only on the project's names, so the role cannot grant itself more.
  statement {
    sid = "IamOnProjectNames"
    actions = [
      "iam:CreateRole", "iam:DeleteRole", "iam:GetRole", "iam:TagRole", "iam:UntagRole",
      "iam:UpdateRole", "iam:UpdateAssumeRolePolicy", "iam:ListRolePolicies",
      "iam:ListAttachedRolePolicies", "iam:ListInstanceProfilesForRole",
      "iam:AttachRolePolicy", "iam:DetachRolePolicy", "iam:PutRolePolicy",
      "iam:DeleteRolePolicy", "iam:GetRolePolicy", "iam:PassRole",
      "iam:CreatePolicy", "iam:DeletePolicy", "iam:GetPolicy", "iam:GetPolicyVersion",
      "iam:ListPolicyVersions", "iam:CreatePolicyVersion", "iam:DeletePolicyVersion",
      "iam:TagPolicy", "iam:UntagPolicy",
      "iam:CreateInstanceProfile", "iam:DeleteInstanceProfile", "iam:GetInstanceProfile",
      "iam:AddRoleToInstanceProfile", "iam:RemoveRoleFromInstanceProfile",
      "iam:TagInstanceProfile", "iam:UntagInstanceProfile",
    ]
    resources = [
      "arn:aws:iam::${local.account}:role/ballast-*",
      "arn:aws:iam::${local.account}:policy/ballast-*",
      "arn:aws:iam::${local.account}:instance-profile/ballast*",
      # Karpenter's own profiles for the node role, under /karpenter/<region>/<cluster>/: one
      # left behind holds the role and fails `terraform destroy` until `teardown sweep`
      # removes it (2026-12-06).
      "arn:aws:iam::${local.account}:instance-profile/karpenter/*/ballast/*",
    ]
  }

  # Managed policies are attached by ARN; reading them is harmless.
  statement {
    sid       = "IamRead"
    actions   = ["iam:GetPolicy", "iam:GetPolicyVersion", "iam:ListInstanceProfiles"]
    resources = ["*"]
  }

  # EKS, EC2 Spot and Auto Scaling each need their service-linked role once per account.
  statement {
    sid       = "ServiceLinkedRoles"
    actions   = ["iam:CreateServiceLinkedRole"]
    resources = ["*"]
    condition {
      test     = "StringLike"
      variable = "iam:AWSServiceName"
      values = [
        "eks.amazonaws.com", "eks-nodegroup.amazonaws.com", "spot.amazonaws.com",
        "autoscaling.amazonaws.com",
      ]
    }
  }

  # EKS reads the node group's service-linked role before it will create a node group: without
  # this, CreateNodegroup fails with "Failed to validate if SLR ... already exists due to
  # missing permissions for 'iam:GetRole'" (the first session, 2026-11-27). Read only. Both
  # forms of the name: with its path, and without it, which is what IAM evaluates when the
  # role does not exist yet (the second session failed with the path form alone).
  statement {
    sid     = "ServiceLinkedRolesRead"
    actions = ["iam:GetRole"]
    resources = [
      "arn:aws:iam::${local.account}:role/aws-service-role/*",
      "arn:aws:iam::${local.account}:role/AWSServiceRoleFor*",
    ]
  }

  statement {
    sid       = "ProjectBuckets"
    actions   = ["s3:*"]
    resources = ["arn:aws:s3:::ballast-*", "arn:aws:s3:::ballast-*/*"]
  }

  # The teardown check lists every bucket to find tagged ones.
  statement {
    sid       = "ListAndTagBuckets"
    actions   = ["s3:ListAllMyBuckets", "s3:GetBucketTagging"]
    resources = ["*"]
  }

  statement {
    sid       = "ProjectImages"
    actions   = ["ecr:*"]
    resources = ["arn:aws:ecr:*:${local.account}:repository/ballast/*"]
  }

  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken", "ecr:DescribeRepositories"]
    resources = ["*"]
  }

  # Karpenter's interruption queue and the EventBridge rules that feed it.
  statement {
    sid       = "InterruptionQueue"
    actions   = ["sqs:*"]
    resources = ["arn:aws:sqs:*:${local.account}:ballast*"]
  }

  statement {
    sid       = "InterruptionRules"
    actions   = ["events:*"]
    resources = ["arn:aws:events:*:${local.account}:rule/ballast*"]
  }

  # Fault Injection Service: the reclaim runs' spot interruption notice (PLAN.md 2.9). An
  # experiment acts through the session's ballast-fis role (passed under IamOnProjectNames),
  # which may only interrupt instances tagged project=ballast. Region-limited.
  statement {
    # StartExperiment also needs FIS's service-linked role in the account, which the
    # bootstrap creates once (aws_iam_service_linked_role.fis), not this role.
    sid = "FaultInjection"
    actions = [
      "fis:CreateExperimentTemplate", "fis:DeleteExperimentTemplate",
      "fis:GetExperimentTemplate", "fis:ListExperimentTemplates", "fis:StartExperiment",
      "fis:StopExperiment", "fis:GetExperiment", "fis:ListExperiments", "fis:TagResource",
      "fis:UntagResource", "fis:ListTagsForResource",
    ]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = local.regions
    }
  }

  # The budget refusal, the price file, the teardown check and the AMI lookups.
  statement {
    sid = "ReadOnlyLookups"
    actions = [
      "ce:GetCostAndUsage", "budgets:ViewBudget", "pricing:GetProducts",
      "tag:GetResources", "servicequotas:GetServiceQuota", "ssm:GetParameter",
      "ssm:GetParameters", "sts:GetCallerIdentity",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_policy" "github" {
  name   = "ballast-github"
  policy = data.aws_iam_policy_document.github.json
}

resource "aws_iam_role_policy_attachment" "github" {
  role       = aws_iam_role.github.name
  policy_arn = aws_iam_policy.github.arn
}

# Fault Injection Service's own service-linked role, which every experiment runs beside.
# StartExperiment creates it on first use if the caller may, and the GitHub role may not
# (2026-12-05: AccessDenied on iam:CreateServiceLinkedRole), so it is made here, once.
resource "aws_iam_service_linked_role" "fis" {
  aws_service_name = "fis.amazonaws.com"
}
