#!/usr/bin/env bash
# Rollback for Resize m5.2xlarge to m6i.large
# Resource: vol-0f00 (ebs_volume) in us-east-1
# Finding: vol-0f00:rightsize_ec2
set -euo pipefail

REGION=us-east-1
RESOURCE_ID=vol-0f00
COMMIT_SHA=abc1234

if [[ "${1:-}" != "--yes" ]]; then
  echo "This script reverts SnipOps change for $RESOURCE_ID in $REGION."
  echo "Review it, then re-run with --yes to execute."
  exit 1
fi

# 1. Return the live volume to its original type.
ORIGINAL_TYPE=gp2
aws ec2 modify-volume --region "$REGION" --volume-id "$RESOURCE_ID" --volume-type "$ORIGINAL_TYPE"

# 2. Revert the Terraform change so state and code agree again.
if [[ -n "$COMMIT_SHA" ]]; then
  git revert --no-edit "$COMMIT_SHA"
else
  echo "No commit sha recorded; revert the merged PR from the GitHub UI." >&2
fi


echo "Rollback complete for $RESOURCE_ID."
