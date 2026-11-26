terraform {
  # Remote state in the bucket created by terraform/bootstrap.
  # use_lockfile uses S3-native locking (a .tflock object next to the state),
  # so no DynamoDB table is needed. Requires Terraform >= 1.10.
  backend "s3" {
    bucket       = "eks-platform-tfstate-<ACCOUNT_ID>"
    key          = "dev/terraform.tfstate"
    region       = "us-east-1"
    use_lockfile = true
    encrypt      = true
  }
}
