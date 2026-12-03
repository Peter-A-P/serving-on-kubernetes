# The cold-start arms' AWS access (PLAN.md 2.8). The weight bucket itself is kept between
# sessions (deploy/terraform/kept); these identities live and die with the session.

data "aws_caller_identity" "weights" {}

locals {
  weights_bucket = "ballast-weights-${data.aws_caller_identity.weights.account_id}"
}

# The s3 arm's init container reads the weights, through EKS Pod Identity on the `weights`
# service account (the chart's server.serviceAccount).
resource "aws_iam_role" "weights" {
  name               = "ballast-weights"
  assume_role_policy = data.aws_iam_policy_document.replay_trust.json
}

data "aws_iam_policy_document" "weights" {
  statement {
    actions   = ["s3:GetObject"]
    resources = ["arn:aws:s3:::${local.weights_bucket}/*"]
  }
  statement {
    actions   = ["s3:ListBucket"]
    resources = ["arn:aws:s3:::${local.weights_bucket}"]
  }
}

resource "aws_iam_role_policy" "weights" {
  name   = "ballast-weights"
  role   = aws_iam_role.weights.id
  policy = data.aws_iam_policy_document.weights.json
}

resource "aws_eks_pod_identity_association" "weights" {
  cluster_name    = module.eks.cluster_name
  namespace       = var.namespace
  service_account = "weights"
  role_arn        = aws_iam_role.weights.arn
}

# The bake (deploy/eks/bake.sh): a plain instance, never a node, that copies the pinned
# weights from the hub into the bucket and onto a volume, and pulls the images into its
# containerd, before it is imaged and snapshotted.
data "aws_iam_policy_document" "bake_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "bake" {
  name               = "ballast-bake"
  assume_role_policy = data.aws_iam_policy_document.bake_trust.json
}

data "aws_iam_policy_document" "bake" {
  statement {
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["arn:aws:s3:::${local.weights_bucket}/*"]
  }
  statement {
    actions   = ["s3:ListBucket"]
    resources = ["arn:aws:s3:::${local.weights_bucket}"]
  }
}

resource "aws_iam_role_policy" "bake" {
  name   = "ballast-bake"
  role   = aws_iam_role.bake.id
  policy = data.aws_iam_policy_document.bake.json
}

resource "aws_iam_role_policy_attachment" "bake_ecr" {
  role       = aws_iam_role.bake.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryReadOnly"
}

resource "aws_iam_instance_profile" "bake" {
  name = "ballast-bake"
  role = aws_iam_role.bake.name
}

output "weights_bucket" {
  value = local.weights_bucket
}

output "bake_instance_profile" {
  value = aws_iam_instance_profile.bake.name
}
