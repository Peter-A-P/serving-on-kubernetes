# One session's cluster: built at `session open`, destroyed at `session close` (PLAN.md section 4).
#
# - A VPC with public subnets only: no NAT gateway, no load balancer, both of which bill by the
#   hour whether used or not (CLAUDE.md). Nodes get public addresses; the replay client runs
#   inside the cluster, so nothing needs to come in.
# - EKS with a small managed "system" node group that holds what must not be reclaimed while a
#   replay runs: Karpenter itself, KEDA, Prometheus and the replay client.
# - Karpenter's AWS side (its controller role, the node role, the spot interruption queue and
#   its EventBridge rules). The controller and its node pools are installed by deploy/eks/up.sh
#   once the cluster answers, and removed by deploy/eks/down.sh before `terraform destroy`, so
#   no node Karpenter launched is left behind when its controller goes away.
#
# No control-plane logs and no KMS key: both would outlive or outbill a six-hour session, and
# nothing here holds a secret worth envelope encryption.
#
# Applied by GitHub Actions (.github/workflows/session.yml):
#   terraform init -backend-config="bucket=$BALLAST_STATE_BUCKET"

terraform {
  required_version = ">= 1.9"
  backend "s3" {
    key          = "session/terraform.tfstate"
    use_lockfile = true
  }
  required_providers {
    # 6.x: what the EKS module 21.x requires; read from the registry 2026-11-19.
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.73"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "ballast", session = var.session_id }
  }
}

data "aws_availability_zones" "available" {
  state = "available"
  # The zones EKS refuses for a control plane's subnets, by ID (names differ by account).
  exclude_zone_ids = ["use1-az3", "cac1-az3"]
  filter {
    name   = "opt-in-status"
    values = ["opt-in-not-required"]
  }
}

locals {
  name = var.cluster_name
  azs  = slice(data.aws_availability_zones.available.names, 0, min(5, length(data.aws_availability_zones.available.names)))
  # Karpenter finds the subnets and the node security group by this tag.
  discovery = { "karpenter.sh/discovery" = local.name }
}

module "vpc" {
  # 6.x pinned exactly: the module is the VPC's whole definition; read 2026-11-19.
  source  = "terraform-aws-modules/vpc/aws"
  version = "6.8.0"

  name = local.name
  cidr = "10.42.0.0/16"
  azs  = local.azs
  # One public /20 a zone: room for the pod addresses the VPC CNI hands out, no private subnets.
  # Every zone EKS allows, up to five, because Karpenter can buy a GPU only where there is a
  # subnet: on 2026-12-25 zones a, b and c refused a g6.xlarge for half an hour, and d and f,
  # which also offer it (prices/), were never asked.
  public_subnets          = [for i in range(length(local.azs)) : cidrsubnet("10.42.0.0/16", 4, i)]
  map_public_ip_on_launch = true
  enable_nat_gateway      = false
  enable_vpn_gateway      = false
  public_subnet_tags      = merge(local.discovery, { "kubernetes.io/role/elb" = "1" })
}

module "eks" {
  # 21.x pinned exactly; read 2026-11-19.
  source  = "terraform-aws-modules/eks/aws"
  version = "21.30.2"

  name               = local.name
  kubernetes_version = var.kubernetes_version

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.public_subnets
  # The API answers on a public endpoint so GitHub's runners can reach it; nodes use the
  # private one inside the VPC.
  endpoint_public_access  = true
  endpoint_private_access = true

  enabled_log_types           = []
  create_cloudwatch_log_group = false
  create_kms_key              = false
  encryption_config           = null
  # Pod Identity for Karpenter; no IAM OIDC provider for the cluster is needed.
  enable_irsa = false

  enable_cluster_creator_admin_permissions = true
  access_entries = {
    for i, arn in var.admin_principal_arns : "admin-${i}" => {
      principal_arn = arn
      policy_associations = {
        admin = {
          policy_arn   = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
          access_scope = { type = "cluster" }
        }
      }
    }
  }

  addons = {
    vpc-cni                = { before_compute = true }
    eks-pod-identity-agent = { before_compute = true }
    kube-proxy             = {}
    coredns                = {}
  }

  eks_managed_node_groups = {
    system = {
      # On demand on purpose: a reclaim of this node would stop the replay client and the
      # scaler mid-window, which is not what the reclaim experiment measures (PLAN.md 2.9).
      instance_types = var.system_instance_types
      capacity_type  = "ON_DEMAND"
      ami_type       = "AL2023_x86_64_STANDARD"
      # Two nodes, fixed: nothing scales this group, and one t3.large is full with Karpenter,
      # KEDA, the HTTP add-on, Prometheus and CoreDNS, so the replay client's 500m did not fit
      # (the first session, 2026-11-27: the Job stayed Pending on "Insufficient cpu").
      min_size                 = 2
      max_size                 = 2
      desired_size             = 2
      iam_role_name            = "ballast-system-node"
      iam_role_use_name_prefix = false
      labels                   = { "ballast.dev/pool" = "system" }
    }
  }

  node_security_group_tags = local.discovery
}

module "karpenter" {
  source  = "terraform-aws-modules/eks/aws//modules/karpenter"
  version = "21.30.2"

  cluster_name = module.eks.cluster_name

  iam_role_name                 = "ballast-karpenter"
  iam_role_use_name_prefix      = false
  iam_policy_name               = "ballast-karpenter"
  iam_policy_use_name_prefix    = false
  node_iam_role_name            = "ballast-karpenter-node"
  node_iam_role_use_name_prefix = false
  queue_name                    = "${local.name}-karpenter"
  rule_name_prefix              = local.name

  create_pod_identity_association = true
  namespace                       = "kube-system"
  service_account                 = "karpenter"

  node_iam_role_additional_policies = {
    # The S3 weight arm reads weights from the kept bucket (deploy/terraform/kept).
    s3_read = "arn:aws:iam::aws:policy/AmazonS3ReadOnlyAccess"
  }
}
