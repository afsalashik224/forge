variable "name_prefix" {
  description = "Resource naming prefix."
  type        = string
}

variable "subnet_id" {
  description = "Subnet ID for the EC2 instance."
  type        = string
}

variable "ami_id" {
  description = "AMI ID for new EC2 instance creation (ignored once adopted)."
  type        = string
}

variable "instance_type" {
  description = "EC2 instance size."
  type        = string
}

variable "key_name" {
  description = "EC2 SSH key pair name."
  type        = string
}

variable "security_group_ids" {
  description = "Security group IDs attached to the EC2 network interface."
  type        = list(string)
}

variable "iam_instance_profile" {
  description = "Optional IAM instance profile name."
  type        = string
  default     = null
}

variable "enable_eip" {
  description = "Whether to associate an Elastic IP with the instance."
  type        = bool
  default     = true
}

variable "root_volume_size_gb" {
  description = "Root EBS volume size in GB."
  type        = number
  default     = 20
}

variable "root_volume_type" {
  description = "Root EBS volume type (gp3, gp2)."
  type        = string
  default     = "gp3"
}

variable "root_volume_encrypted" {
  description = "Whether the root EBS volume is encrypted (must match live volume before import)."
  type        = bool
  default     = true
}

resource "aws_instance" "forge" {
  ami                         = var.ami_id
  instance_type               = var.instance_type
  subnet_id                   = var.subnet_id
  key_name                    = var.key_name
  vpc_security_group_ids      = var.security_group_ids
  iam_instance_profile        = var.iam_instance_profile
  associate_public_ip_address = !var.enable_eip

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  root_block_device {
    volume_size           = var.root_volume_size_gb
    volume_type           = var.root_volume_type
    encrypted             = var.root_volume_encrypted
    delete_on_termination = false
  }

  lifecycle {
    prevent_destroy = true
    ignore_changes = [
      ami,
      associate_public_ip_address,
      user_data,
    ]
  }

  tags = {
    Name = "${var.name_prefix}-ec2"
  }
}

resource "aws_eip" "forge" {
  count    = var.enable_eip ? 1 : 0
  domain   = "vpc"
  instance = aws_instance.forge.id

  lifecycle {
    prevent_destroy = true
  }

  tags = {
    Name = "${var.name_prefix}-eip"
  }
}

output "instance_id" {
  description = "EC2 instance ID."
  value       = aws_instance.forge.id
}

output "public_ip" {
  description = "Elastic IP if enabled, otherwise instance public IP."
  value       = var.enable_eip ? aws_eip.forge[0].public_ip : aws_instance.forge.public_ip
}
