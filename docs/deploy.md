# Deploying: the bootstrap, the kept resources and a session

Everything that bills by the hour is built and destroyed by GitHub Actions, through a role it
assumes with OIDC. Nothing here is run against AWS from the laptop: its network inspects TLS
(PLAN.md section 9), and no AWS keys are stored anywhere (CLAUDE.md).

Three Terraform roots under `deploy/terraform/`, each with its own state:

| Root | Built by | Lives | Holds |
|---|---|---|---|
| `bootstrap/` | the account owner, once, from CloudShell | the whole project and after | the state bucket (Terraform state and the session lock), the results bucket, GitHub's OIDC provider and the `ballast-github` role, the budget on the project tag |
| `kept/` | GitHub Actions | until the end of the project (`teardown check --final`) | the cache arms: the weight bucket, the ECR repositories |
| `session/` | GitHub Actions | one session, six hours at most | the VPC, EKS, the system node group, Karpenter and its node pools |

## 1. The bootstrap (once, by hand)

From AWS CloudShell in us-east-1, signed in as the account owner. CloudShell has the AWS CLI
and credentials already; it does not have Terraform, so install it into the home directory,
which persists between CloudShell sessions:

```
mkdir -p ~/bin && cd ~/bin
curl -sLO https://releases.hashicorp.com/terraform/1.16.3/terraform_1.16.3_linux_amd64.zip
unzip -o terraform_1.16.3_linux_amd64.zip terraform && rm terraform_1.16.3_linux_amd64.zip
export PATH=~/bin:$PATH && terraform version
```

Upload the four `.tf` files and `.terraform.lock.hcl` from `deploy/terraform/bootstrap/`
(CloudShell: Actions, Upload file) into `~/ballast-bootstrap/`, then:

```
cd ~/ballast-bootstrap
terraform init
terraform apply -var alert_email=YOU@EXAMPLE.COM
```

If the apply fails with `EntityAlreadyExists` on the OIDC provider, another project already
made GitHub's provider in this account; add `-var create_github_oidc_provider=false` and
apply again.

The apply prints `role_arn`, `state_bucket` and `results_bucket`. Then move the bootstrap's
own state into the state bucket it just made, so it is not only in CloudShell's home
directory:

```
cat > backend.tf <<EOF
terraform {
  backend "s3" {
    bucket       = "$(terraform output -raw state_bucket)"
    key          = "bootstrap/terraform.tfstate"
    region       = "us-east-1"
    use_lockfile = true
  }
}
EOF
terraform init -migrate-state -force-copy
```

## 2. GitHub repository variables

In the repository's Settings, Secrets and variables, Actions, **Variables** (not secrets; none
of these grants anything outside this repository's workflows):

| Variable | Value |
|---|---|
| `AWS_ROLE_ARN` | `role_arn` from the bootstrap |
| `BALLAST_STATE_BUCKET` | `state_bucket` |
| `BALLAST_RESULTS_BUCKET` | `results_bucket` |
| `AWS_REGION` | `us-east-1` |

And an **environment** named `aws` (Settings, Environments). The role trusts workflows on
`main` and jobs in that environment, nothing else.

## 3. The cost allocation tag

The budget and `ballast session open` both read spend by the tag `project=ballast`. AWS only
counts a tag once it is activated as a cost allocation tag, and only offers a tag for
activation after it has appeared on a billed resource. So after the first session:
Billing, Cost allocation tags, select `project`, Activate (or re-apply the bootstrap with
`-var activate_cost_tag=true`). Until then the budget refusal sees zero spend; the first
sessions are CPU-only and cost under a dollar each, which is why that order is acceptable.
