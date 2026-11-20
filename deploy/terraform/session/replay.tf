# The replay Job's identity: write its run files to the results bucket, nothing else. Bound to
# the `replay` service account in the chart's namespace through EKS Pod Identity.

data "aws_iam_policy_document" "replay_trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "replay" {
  name               = "ballast-replay"
  assume_role_policy = data.aws_iam_policy_document.replay_trust.json
}

data "aws_iam_policy_document" "replay" {
  statement {
    actions   = ["s3:PutObject"]
    resources = ["arn:aws:s3:::${var.results_bucket}/runs/*"]
  }
}

resource "aws_iam_role_policy" "replay" {
  name   = "ballast-replay"
  role   = aws_iam_role.replay.id
  policy = data.aws_iam_policy_document.replay.json
}

resource "aws_eks_pod_identity_association" "replay" {
  cluster_name    = module.eks.cluster_name
  namespace       = var.namespace
  service_account = "replay"
  role_arn        = aws_iam_role.replay.arn
}
