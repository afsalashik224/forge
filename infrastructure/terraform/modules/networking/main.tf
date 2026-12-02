variable "name_prefix" {
  description = "Resource naming prefix."
  type        = string
}

variable "vpc_id" {
  description = "Target VPC ID for the Forge security group."
  type        = string
  default     = null
}

variable "security_group_name" {
  description = "Explicit security group name override (match live SG name before terraform import)."
  type        = string
  default     = null
}

variable "allowed_ssh_cidrs" {
  description = "CIDR blocks permitted for SSH port 22."
  type        = list(string)
}

variable "allowed_web_cidrs" {
  description = "CIDR blocks permitted for Nginx HTTP/HTTPS (80, 443)."
  type        = list(string)
}

variable "monitoring_cidrs" {
  description = "CIDR blocks permitted for Grafana UI access (port 3000) if exposed."
  type        = list(string)
  default     = ["127.0.0.1/32"]
}

data "aws_vpc" "selected" {
  id      = var.vpc_id
  default = var.vpc_id == null ? true : null
}

locals {
  resolved_sg_name = coalesce(var.security_group_name, "${var.name_prefix}-ec2-sg")
}

resource "aws_security_group" "forge_ec2" {
  name        = local.resolved_sg_name
  description = "Security group for Forge EC2 instance (Nginx public ingress, private backend/metrics)."
  vpc_id      = data.aws_vpc.selected.id

  # Nginx public web entry points (proxies /api and /health; blocks /metrics)
  ingress {
    description = "HTTP via Nginx"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = var.allowed_web_cidrs
  }

  ingress {
    description = "HTTPS via Nginx"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = var.allowed_web_cidrs
  }

  # Operator / CI SSH access
  ingress {
    description = "SSH access"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = var.allowed_ssh_cidrs
  }

  # Optional internal-only Grafana access; Flask 5000 and Prometheus 9090 stay loopback/Docker-only
  ingress {
    description = "Restricted Grafana UI access (SSH tunnel or admin CIDR)"
    from_port   = 3000
    to_port     = 3000
    protocol    = "tcp"
    cidr_blocks = var.monitoring_cidrs
  }

  egress {
    description = "Allow outbound HTTPS, package updates, and GHCR image pulls"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  lifecycle {
    prevent_destroy = true
    ignore_changes  = [description]
  }

  tags = {
    Name = local.resolved_sg_name
  }
}

output "security_group_id" {
  description = "ID of the Forge EC2 security group."
  value       = aws_security_group.forge_ec2.id
}
