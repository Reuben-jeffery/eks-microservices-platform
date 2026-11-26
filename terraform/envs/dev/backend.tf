terraform {
  # Remote state in the bucket created by terraform/bootstrap.
  # use_lockfile uses S3-native locking (a .tflock object next to the state),
  # so no DynamoDB table is needed. Requires Terraform >= 1.10.
  #
  # The bucket name contains the AWS account ID, so it is kept out of git:
  #   cp backend.hcl.example backend.hcl   # fill in the account ID (git-ignored)
  #   terraform init -backend-config=backend.hcl
  backend "s3" {
    key          = "dev/terraform.tfstate"
    region       = "us-east-1"
    use_lockfile = true
    encrypt      = true
  }
}
