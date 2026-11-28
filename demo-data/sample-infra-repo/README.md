# acme-corp/infrastructure

Terraform for Acme Cloud Corp's AWS estate (account `491325678104`).

| Path | What it manages | State |
|---|---|---|
| `envs/prod` | us-east-1 storefront + ap-south-1 payroll/DR | `s3://acme-terraform-state/envs/prod/terraform.tfstate` |
| `envs/staging` | ETL workers, loadtest DB, legacy batch VPC | `s3://acme-terraform-state/envs/staging/terraform.tfstate` |
| `envs/dev` | ml-poc VPC in Mumbai | local (not committed) |
| `modules/ebs_storage` | one encrypted EBS data volume | - |

## Workflow

1. Branch from `main`, change the code, run `terraform fmt -recursive`.
2. Open a PR; `terraform-ci` runs `fmt`, `validate`, `tflint` and a plan.
3. Merging to `main` applies. Never apply prod from a laptop.

## Conventions

* Every resource carries `Name`, `Environment`, `Service` and `ManagedBy = "terraform"` tags.
* Mumbai resources in `envs/prod` set `provider = aws.mumbai`.
* New EBS volumes are `gp3`. Older `gp2` volumes are being migrated.
* Comments marked as reviewer notes (for example in `envs/prod/dr.tf`) record intent
  that is not visible in metrics - read them before proposing cost changes.
