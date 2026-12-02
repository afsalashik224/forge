variable "name_prefix" {
  description = "Resource naming prefix."
  type        = string
}

data "aws_iam_policy_document" "ec2_assume_role" {
  statement {
    effect = "Allow"
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
    actions = ["sts:AssumeRole"]
  }
}

resource "aws_iam_role" "forge_ec2" {
  name               = "${var.name_prefix}-ec2-role"
  assume_role_policy = data.aws_iam_policy_document.ec2_assume_role.json
}

resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.forge_ec2.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "forge_ec2" {
  name = "${var.name_prefix}-ec2-profile"
  role = aws_iam_role.forge_ec2.name
}

output "instance_profile_name" {
  description = "IAM instance profile name attached to EC2."
  value       = aws_iam_instance_profile.forge_ec2.name
}
