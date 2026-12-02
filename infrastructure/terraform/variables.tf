variable "aws_region" {
  description = "AWS region hosting the Forge EC2 deployment."
  type        = string
  default     = "ap-south-1"
}

variable "environment" {
  description = "Deployment environment label (e.g., production, staging)."
  type        = string
  default     = "production"
}

variable "vpc_id" {
  description = "Existing VPC ID where Forge EC2 runs. Leave null only when adopting default VPC via tfvars."
  type        = string
  default     = null
}

variable "security_group_name" {
  description = "Optional explicit security group name. Set to the existing AWS SG name before terraform import to prevent replacement."
  type        = string
  default     = null
}

variable "subnet_id" {
  description = "Existing public subnet ID for the Forge EC2 instance."
  type        = string
}

variable "ami_id" {
  description = "Ubuntu AMI ID used for provisioning new instances (ignored on adopted EC2 instances)."
  type        = string
}

variable "instance_type" {
  description = "EC2 instance type for Forge single-node runtime and monitoring."
  type        = string
  default     = "t3.small"
}

variable "key_name" {
  description = "Existing AWS EC2 SSH key pair name (no private key material is stored in Terraform)."
  type        = string
}

variable "allowed_ssh_cidrs" {
  description = "CIDR blocks allowed to reach SSH port 22 (restrict to operator IP or bastion/GitHub runner)."
  type        = list(string)
}

variable "allowed_web_cidrs" {
  description = "CIDR blocks allowed to access Nginx HTTP/HTTPS (80, 443)."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "monitoring_cidrs" {
  description = "Internal CIDR blocks permitted to reach internal Grafana/Prometheus ports if exposed inside VPC."
  type        = list(string)
  default     = ["127.0.0.1/32"]
}

variable "enable_eip" {
  description = "Associate or adopt an Elastic IP for stable DNS and SSH target resolution."
  type        = bool
  default     = true
}

variable "enable_iam_profile" {
  description = "Attach minimal IAM instance profile (SSM + CloudWatch Logs) to EC2."
  type        = bool
  default     = false
}

variable "root_volume_size_gb" {
  description = "Root EBS volume size in GB holding OS, Docker images, and /home/ubuntu/forge/data."
  type        = number
  default     = 20
}

variable "root_volume_type" {
  description = "Root EBS volume type (e.g., gp3, gp2). Match live EC2 root volume before terraform import."
  type        = string
  default     = "gp3"
}

variable "root_volume_encrypted" {
  description = "Whether the EC2 root EBS volume is encrypted. Must match live EC2 volume before import to avoid replacement."
  type        = bool
  default     = true
}
