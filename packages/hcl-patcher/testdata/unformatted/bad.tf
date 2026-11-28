resource "aws_instance" "x" {
  ami = "ami-1"
  instance_type   = "t3.micro"
      subnet_id = "subnet-1"
}
