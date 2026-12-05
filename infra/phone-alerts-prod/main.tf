terraform {

  required_version = ">= 1.6.0"
  backend "s3" {

    bucket         = "laundry-done-opentofu-state-062008221187"
    key            = "shared-phone-alerts/prod.tfstate"
    region         = "us-west-2"
    dynamodb_table = "iac-dev-box-tf-locks-062008221187-us-west-2"
    encrypt        = true

  }

  required_providers {

    aws = {
      source = "hashicorp/aws", version = "~> 6.0"
    }

    archive = {
      source = "hashicorp/archive", version = "~> 2.7"
    }


  }


}

provider "aws" {

  region = "us-west-2"
  default_tags {
    tags = {
      Project = "shared-phone-alerts", ManagedBy = "opentofu", Environment = "prod"
    }

  }


}

# Only the registered caller ID and Connect instance are shared.
data "aws_connect_instance" "shared" {
  instance_alias = "personal-alerts-${data.aws_caller_identity.current.account_id}"
}

variable "source_number" {
  type      = string
  sensitive = true
}

variable "dispatcher_zip" {
  type = string
}

locals {
  environment           = "prod"
  name                  = "personal-phone-alerts-prod"
  instance_arn          = data.aws_connect_instance.shared.arn
  instance_id           = data.aws_connect_instance.shared.id
  source_number         = var.source_number
  audio_bucket_name     = "personal-phone-audio-prod-${data.aws_caller_identity.current.account_id}"
  recipient_secret_name = "personal-phone-alerts/prod/owner"
  outbound_flow_name    = "Production prerecorded alerts"
  dispatcher_zip        = var.dispatcher_zip
  dispatcher_hash       = filebase64sha256(var.dispatcher_zip)
}
