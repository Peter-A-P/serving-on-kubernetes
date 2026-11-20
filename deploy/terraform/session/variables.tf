variable "region" {
  description = "us-east-1: where the GPU quota is requested (PLAN.md 2.7, amended 2026-11-19)."
  type        = string
  default     = "us-east-1"
}

variable "session_id" {
  description = "The session lock's id, tagged on everything so the teardown check can name it."
  type        = string
  default     = "none"
}

variable "cluster_name" {
  description = "Must start with `ballast`: the teardown check finds untagged nodes by cluster name."
  type        = string
  default     = "ballast"
  validation {
    condition     = startswith(var.cluster_name, "ballast")
    error_message = "The cluster name must start with ballast (ballast/session.py CLUSTER_PREFIX)."
  }
}

variable "kubernetes_version" {
  description = "1.36: the newest EKS version Karpenter 1.15 supports (its compatibility matrix, read 2026-11-19)."
  type        = string
  default     = "1.36"
}

variable "system_instance_types" {
  description = "The system node: Karpenter, KEDA, Prometheus and the replay client on 8 GiB."
  type        = list(string)
  default     = ["t3.large", "t3a.large"]
}

variable "admin_principal_arns" {
  description = "IAM principals given cluster admin besides the GitHub role (for kubectl from CloudShell)."
  type        = list(string)
  default     = []
}

variable "results_bucket" {
  description = "The bootstrap's results bucket; the replay Job writes its runs under runs/."
  type        = string
  default     = "ballast-results-unset"
}

variable "namespace" {
  description = "The chart's namespace (deploy/eks/up.sh NS)."
  type        = string
  default     = "ballast"
}
