# The three values the GitHub repository needs as Actions variables (docs/deploy.md, step 3).
# None is a secret: the role can only be assumed from this repository's workflows.

output "role_arn" {
  value = aws_iam_role.github.arn
}

output "state_bucket" {
  value = aws_s3_bucket.state.bucket
}

output "results_bucket" {
  value = aws_s3_bucket.results.bucket
}
