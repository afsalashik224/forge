# Forge Terraform Infrastructure

Modular Infrastructure as Code (`networking`, `compute`, `iam`) for safely adopting and managing the AWS EC2 host runtime that serves Forge.

> **Important Safety Rule**: Do **not** run `terraform apply` against an active production EC2 host until every existing AWS resource has been inspected, matched in `terraform.tfvars`, imported into Terraform state, and verified via `terraform plan` to show **zero** replacements or destroys. `prevent_destroy = true` protects `aws_instance`, `aws_eip`, and `aws_security_group` against accidental deletion.

## Module Layout

- `modules/networking`: Looks up the target VPC and manages `aws_security_group.forge_ec2`:
  - Supports configurable `security_group_name` so adopted SGs keep their existing AWS name (`coalesce(var.security_group_name, "${var.name_prefix}-ec2-sg")`).
  - Ingress `80/tcp`, `443/tcp`: Public web access via Nginx reverse proxy.
  - Ingress `22/tcp`: SSH restricted to `allowed_ssh_cidrs`.
  - Ingress `3000/tcp`: Grafana UI restricted to `monitoring_cidrs` (default `127.0.0.1/32`).
  - Backend port `5000`, Prometheus `9090`, cAdvisor `8080`, and Node Exporter `9100` remain unexposed externally.
- `modules/compute`: Manages `aws_instance.forge` (configurable `root_volume_size_gb`, `root_volume_type`, `root_volume_encrypted`; IMDSv2 required; `prevent_destroy = true`; `ignore_changes = [ami, user_data, associate_public_ip_address]`) and optional `aws_eip.forge`.
- `modules/iam`: Optional least-privilege EC2 instance profile (`enable_iam_profile = true`) attaching `AmazonSSMManagedInstanceCore`.

## Pre-Import AWS Inspection Checklist

Inspect the existing production EC2 instance **before** writing `terraform.tfvars` or importing state:

```bash
# 1. Inspect instance ID, subnet, VPC, AMI, key pair, instance type, IAM profile, and SGs
aws ec2 describe-instances --instance-ids <EXISTING_INSTANCE_ID> \
  --query 'Reservations[0].Instances[0].{VPC:VpcId,Subnet:SubnetId,AMI:ImageId,Type:InstanceType,Key:KeyName,Profile:IamInstanceProfile.Arn,SGs:SecurityGroups,RootVols:BlockDeviceMappings}'

# 2. Inspect exact existing Security Group name and rules (must match security_group_name)
aws ec2 describe-security-groups --group-ids <EXISTING_SG_ID> \
  --query 'SecurityGroups[0].{Name:GroupName,Description:Description,Ingress:IpPermissions,Egress:IpPermissionsEgress}'

# 3. Inspect exact root EBS volume size, volume_type (gp2 vs gp3), and encryption status
aws ec2 describe-volumes --volume-ids <ROOT_VOLUME_ID> \
  --query 'Volumes[0].{Size:Size,VolumeType:VolumeType,Encrypted:Encrypted}'

# 4. Inspect Elastic IP allocation ID (if attached)
aws ec2 describe-addresses --filters "Name=instance-id,Values=<EXISTING_INSTANCE_ID>" \
  --query 'Addresses[0].{AllocationId:AllocationId,PublicIp:PublicIp}'
```

Set `security_group_name`, `vpc_id`, `subnet_id`, `ami_id`, `instance_type`, `key_name`, `root_volume_size_gb`, `root_volume_type`, `root_volume_encrypted`, `enable_eip`, and `enable_iam_profile` in `terraform.tfvars` to match those live AWS attributes cleanly.

> **Root Volume Encryption Warning**: Changing `root_volume_encrypted` on an existing instance forces EC2 instance replacement, which `prevent_destroy = true` will block with an error. Always set `root_volume_encrypted` to match the live root volume before importing.

## Safe Adoption & Import Commands

1. Copy the template and populate inspected values (do not commit `terraform.tfvars`):
   ```bash
   cp terraform.tfvars.example terraform.tfvars
   ```
2. Initialize providers:
   ```bash
   terraform init
   ```
3. Import existing AWS resources cleanly into state:
   ```bash
   terraform import -var-file=terraform.tfvars module.networking.aws_security_group.forge_ec2 <EXISTING_SG_ID>
   terraform import -var-file=terraform.tfvars module.compute.aws_instance.forge <EXISTING_INSTANCE_ID>
   terraform import -var-file=terraform.tfvars 'module.compute.aws_eip.forge[0]' <EXISTING_EIP_ALLOC_ID>
   ```
   *(If `enable_iam_profile = true` and the instance already has an IAM role attached, also import `module.iam[0].aws_iam_role.forge_ec2`, `module.iam[0].aws_iam_instance_profile.forge_ec2`, and `module.iam[0].aws_iam_role_policy_attachment.ssm_core`.)*
4. Verify **zero** replacements or destroys before approving any `apply`:
   ```bash
   terraform plan -var-file=terraform.tfvars
   ```
