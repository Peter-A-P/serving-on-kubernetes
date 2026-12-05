# The reclaim runs' spot interruption (PLAN.md 2.9, docs/reclaim.md): AWS Fault Injection
# Service sends a GPU node the same two-minute notice a real reclaim gives, then AWS takes the
# instance. FIS acts through this role; it may only interrupt the project's own spot instances.

data "aws_iam_policy_document" "fis_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["fis.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "fis" {
  name               = "ballast-fis"
  assume_role_policy = data.aws_iam_policy_document.fis_trust.json
}

data "aws_iam_policy_document" "fis" {
  statement {
    actions   = ["ec2:SendSpotInstanceInterruptions"]
    resources = ["arn:aws:ec2:*:*:instance/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/project"
      values   = ["ballast"]
    }
  }
  statement {
    actions   = ["ec2:DescribeInstances"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "fis" {
  name   = "ballast-fis"
  role   = aws_iam_role.fis.id
  policy = data.aws_iam_policy_document.fis.json
}

output "fis_role_arn" {
  value = aws_iam_role.fis.arn
}
