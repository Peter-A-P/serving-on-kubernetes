variable "region" {
  description = "Region for the buckets. Budgets and IAM are global."
  type        = string
  default     = "us-east-1"
}

variable "allowed_regions" {
  description = "Regions the GitHub role may build compute in (ballast/session.py REGIONS)."
  type        = list(string)
  default     = ["us-east-1", "ca-central-1"]
}

variable "github_repository" {
  description = "owner/name of the repository whose workflows may assume the role."
  type        = string
  default     = "Peter-A-P/serving-on-kubernetes"
}

variable "create_github_oidc_provider" {
  description = "False if the account already has GitHub's OIDC provider (another project made it)."
  type        = bool
  default     = true
}

variable "cap_usd" {
  description = "PLAN.md section 7: hard cap CA$150 at 1.35 CAD/USD. Same as CAP_USD in ballast/session.py."
  type        = number
  default     = 111
}

variable "alert_email" {
  description = "Where the budget sends its alerts. Given at apply time, never committed."
  type        = string
}

variable "activate_cost_tag" {
  description = "Activate `project` as a cost allocation tag. Only possible once the tag has been billed."
  type        = bool
  default     = false
}
