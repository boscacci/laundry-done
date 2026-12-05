terraform {

  required_version = ">= 1.6.0"
  backend "s3" {

    bucket         = "laundry-done-opentofu-state-062008221187"
    key            = "shared-phone-alerts/dev.tfstate"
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
      Project = "shared-phone-alerts", ManagedBy = "opentofu", Environment = "dev"
    }

  }


}

locals {
  name = "personal-phone-alerts-dev"
}

resource "aws_connect_instance" "shared" {

  identity_management_type = "CONNECT_MANAGED"
  instance_alias           = "personal-alerts-${data.aws_caller_identity.current.account_id}"
  inbound_calls_enabled    = true
  outbound_calls_enabled   = true
  lifecycle {
    prevent_destroy = true
  }


}

resource "aws_connect_phone_number" "shared" {

  target_arn   = aws_connect_instance.shared.arn
  country_code = "US"
  type         = "DID"
  description  = "Shared personal project alert caller ID"
  lifecycle {
    prevent_destroy = true
  }


}

data "archive_file" "lambda" {
  type        = "zip"
  source_dir  = "${path.module}/../../services/phone_alerts"
  output_path = "${path.module}/../../outputs/phone-dispatcher.zip"
  excludes    = ["__pycache__"]
}

resource "aws_connect_contact_flow" "inbound" {

  instance_id = aws_connect_instance.shared.id
  name        = "Personal project caller identification"
  content = jsonencode({
    Version = "2019-10-30", StartAction = "identify", Actions = [
      {
        Identifier = "identify", Type = "MessageParticipant", Parameters = {
          Text = "This number sends personal project notifications. No action is needed. Goodbye."
          }, Transitions = {
          NextAction = "hangup", Errors = [{
            NextAction = "hangup", ErrorType = "NoMatchingError"
            }
          ]
        }

      },
      {
        Identifier = "hangup", Type = "DisconnectParticipant", Parameters = {

          }, Transitions = {

        }

      }

    ]
    }
  )

}

resource "aws_connect_phone_number_contact_flow_association" "inbound" {
  phone_number_id = aws_connect_phone_number.shared.id
  instance_id     = aws_connect_instance.shared.id
  contact_flow_id = aws_connect_contact_flow.inbound.contact_flow_id
}

resource "aws_ecr_repository" "relay" {
  name                 = "laundry-done"
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration {
    scan_on_push = true
  }

}

output "source_number" {
  value     = aws_connect_phone_number.shared.phone_number
  sensitive = true
}

output "repository_url" {
  value = aws_ecr_repository.relay.repository_url
}
locals {
  environment           = "dev"
  instance_arn          = aws_connect_instance.shared.arn
  instance_id           = aws_connect_instance.shared.id
  source_number         = aws_connect_phone_number.shared.phone_number
  audio_bucket_name     = "personal-phone-audio-${data.aws_caller_identity.current.account_id}"
  recipient_secret_name = "personal-phone-alerts/owner"
  outbound_flow_name    = "Shared prerecorded alerts"
  dispatcher_zip        = data.archive_file.lambda.output_path
  dispatcher_hash       = data.archive_file.lambda.output_base64sha256
}
