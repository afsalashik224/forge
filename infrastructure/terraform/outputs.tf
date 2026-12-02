output "security_group_id" {
  description = "ID of the Forge EC2 security group."
  value       = module.networking.security_group_id
}

output "instance_id" {
  description = "ID of the Forge EC2 instance."
  value       = module.compute.instance_id
}

output "public_ip" {
  description = "Public IPv4 address of the Forge EC2 instance or Elastic IP."
  value       = module.compute.public_ip
}

output "iam_instance_profile" {
  description = "Optional IAM instance profile attached to the Forge EC2 instance."
  value       = var.enable_iam_profile ? module.iam[0].instance_profile_name : null
}
