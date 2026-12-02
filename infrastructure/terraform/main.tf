locals {
  name_prefix = "forge-${var.environment}"
}

module "networking" {
  source = "./modules/networking"

  name_prefix         = local.name_prefix
  vpc_id              = var.vpc_id
  security_group_name = var.security_group_name
  allowed_ssh_cidrs   = var.allowed_ssh_cidrs
  allowed_web_cidrs   = var.allowed_web_cidrs
  monitoring_cidrs    = var.monitoring_cidrs
}

module "iam" {
  source = "./modules/iam"
  count  = var.enable_iam_profile ? 1 : 0

  name_prefix = local.name_prefix
}

module "compute" {
  source = "./modules/compute"

  name_prefix           = local.name_prefix
  subnet_id             = var.subnet_id
  ami_id                = var.ami_id
  instance_type         = var.instance_type
  key_name              = var.key_name
  security_group_ids    = [module.networking.security_group_id]
  iam_instance_profile  = var.enable_iam_profile ? module.iam[0].instance_profile_name : null
  enable_eip            = var.enable_eip
  root_volume_size_gb   = var.root_volume_size_gb
  root_volume_type      = var.root_volume_type
  root_volume_encrypted = var.root_volume_encrypted
}
