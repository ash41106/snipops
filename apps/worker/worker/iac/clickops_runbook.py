"""Verified Ops Runbooks for changes that cannot (or must not) be made through a Terraform PR (SPEC §6.1).

Used for resources that are not managed by Terraform (ClickOps / Kubernetes CSI / AWS Backup), for
idle RDS instances (snapshot + stop, never a destroy PR) and for stale EBS snapshots.

Every runbook is a self-contained bash script with three sub-commands::

    ./runbook.sh preflight   # read-only verification (default)
    ./runbook.sh apply       # backup first, then the change; DRY_RUN=1 (default) only prints mutations
    ./runbook.sh rollback    # restore from the backup / previous configuration

Scripts are idempotent: every mutating step first checks the live state and skips work that is
already done (an existing SnipOps backup snapshot is reused, a deleted resource is a no-op).
All interpolated values are shell-quoted.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from datetime import datetime

from worker.domain import CandidateFinding, DiscoveredResource, FindingType, utcnow

_HEADER = """#!/usr/bin/env bash
# =============================================================================
# SnipOps Verified Ops Runbook
# {title}
# Resource : {rid} ({rtype}) in {region}
# Finding  : {finding} (detector {detector})
# Savings  : ${savings:,.2f}/month (projected)
# Generated: {generated}
#
# Usage: ./runbook.sh [preflight|apply|rollback]
#   preflight  read-only checks (default)
#   apply      backup, then change. Mutations are only PRINTED unless DRY_RUN=0.
#   rollback   restore the previous state from the backup taken by `apply`.
# Requires: aws cli v2 with credentials for account {account}.
# =============================================================================
set -euo pipefail

REGION={region_q}
RESOURCE_ID={rid_q}
DRY_RUN="${{DRY_RUN:-1}}"
STATE_DIR="${{SNIPOPS_RUNBOOK_DIR:-./snipops-runbook-{slug}}}"
ACTION="${{1:-preflight}}"

log()  {{ printf '[snipops] %s\\n' "$*" >&2; }}
die()  {{ printf '[snipops] ABORT: %s\\n' "$*" >&2; exit 1; }}
awsq() {{ aws --region "$REGION" --output text "$@"; }}
run()  {{
  if [[ "$DRY_RUN" != "0" ]]; then
    printf '[dry-run] aws --region %q' "$REGION" >&2; printf ' %q' "$@" >&2; printf '\\n' >&2
  else
    aws --region "$REGION" "$@"
  fi
}}
command -v aws >/dev/null 2>&1 || die "aws cli not found on PATH"
mkdir -p "$STATE_DIR"
"""

_FOOTER = """
case "$ACTION" in
  preflight) preflight ;;
  apply)
    preflight
    backup
    change
    if [[ "$DRY_RUN" != "0" ]]; then log "dry run complete - re-run with DRY_RUN=0 to execute"; fi
    ;;
  rollback) rollback ;;
  *) die "unknown action '$ACTION' (expected preflight|apply|rollback)" ;;
esac
"""


def _q(value: object) -> str:
    return shlex.quote("" if value is None else str(value))


def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-")[:60] or "resource"


def _header(resource: DiscoveredResource, finding: CandidateFinding, title: str, now: datetime) -> str:
    return _HEADER.format(
        title=title.replace("\n", " "),
        rid=resource.resource_id,
        rtype=resource.resource_type.value,
        region=resource.region,
        finding=finding.finding_type.value,
        detector=finding.detector,
        savings=finding.monthly_savings_usd,
        generated=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        account=resource.account_id,
        region_q=_q(resource.region),
        rid_q=_q(resource.resource_id),
        slug=_slug(resource.resource_id),
    )


def _tag_spec(resource_type: str, tags: dict[str, str]) -> str:
    """``--tag-specifications`` value (shell-quoted) for EC2 create calls."""
    items = ",".join(
        "{{Key={},Value={}}}".format(re.sub(r"[,{}=\s]", "_", k), re.sub(r"[,{}=]", "_", v))
        for k, v in sorted(tags.items())
    )
    return _q(f"ResourceType={resource_type},Tags=[{items}]")


def _restorable_tags(resource: DiscoveredResource) -> dict[str, str]:
    return {k: v for k, v in resource.tags.items() if not k.startswith("aws:")}


# --------------------------------------------------------------------------------------------
# Per-finding bodies
# --------------------------------------------------------------------------------------------


def _ebs_delete(resource: DiscoveredResource) -> str:
    s = resource.specs
    vtype = str(s.get("volume_type") or "gp3")
    restore = [f"--volume-type {_q(vtype)}", '--availability-zone "$(cat "$STATE_DIR/az")"']
    if s.get("iops") and vtype in ("io1", "io2", "gp3"):
        restore.append(f"--iops {_q(s['iops'])}")
    if s.get("throughput") and vtype == "gp3":
        restore.append(f"--throughput {_q(s['throughput'])}")
    if s.get("encrypted"):
        restore.append("--encrypted")
    tags = {**_restorable_tags(resource), "snipops:restored-from": resource.resource_id}
    return f"""
SNAP_TAG_KEY="snipops:source-volume"

volume_state() {{
  awsq ec2 describe-volumes --volume-ids "$RESOURCE_ID" --query 'Volumes[0].State' 2>/dev/null || echo "deleted"
}}

existing_backup() {{
  awsq ec2 describe-snapshots --owner-ids self \\
    --filters "Name=tag:$SNAP_TAG_KEY,Values=$RESOURCE_ID" "Name=status,Values=completed,pending" \\
    --query 'reverse(sort_by(Snapshots,&StartTime))[0].SnapshotId' 2>/dev/null | grep -v '^None$' || true
}}

preflight() {{
  log "pre-flight: verifying $RESOURCE_ID is still unattached"
  local state; state="$(volume_state)"
  if [[ "$state" == "deleted" ]]; then log "volume already deleted - nothing to do"; exit 0; fi
  [[ "$state" == "available" ]] || die "volume state is '$state' (expected 'available'); it is in use"
  local att; att="$(awsq ec2 describe-volumes --volume-ids "$RESOURCE_ID" --query 'length(Volumes[0].Attachments)')"
  [[ "$att" == "0" ]] || die "volume has $att attachment(s)"
  awsq ec2 describe-volumes --volume-ids "$RESOURCE_ID" --query 'Volumes[0].AvailabilityZone' > "$STATE_DIR/az"
  awsq ec2 describe-volumes --volume-ids "$RESOURCE_ID" \\
    --query 'Volumes[0].[VolumeType,Size,Iops,Throughput,Encrypted]' > "$STATE_DIR/volume.txt"
  log "pre-flight ok: $(tr '\\t' ' ' < "$STATE_DIR/volume.txt")"
}}

backup() {{
  local snap; snap="$(existing_backup)"
  if [[ -n "$snap" ]]; then
    log "reusing existing SnipOps backup snapshot $snap"
  elif [[ "$DRY_RUN" != "0" ]]; then
    run ec2 create-snapshot --volume-id "$RESOURCE_ID" --description "SnipOps pre-delete backup of $RESOURCE_ID" \\
      --tag-specifications "ResourceType=snapshot,Tags=[{{Key=$SNAP_TAG_KEY,Value=$RESOURCE_ID}}]"
    snap="snap-DRYRUN"
  else
    snap="$(awsq ec2 create-snapshot --volume-id "$RESOURCE_ID" \\
      --description "SnipOps pre-delete backup of $RESOURCE_ID" \\
      --tag-specifications "ResourceType=snapshot,Tags=[{{Key=$SNAP_TAG_KEY,Value=$RESOURCE_ID}}]" \\
      --query SnapshotId)"
    log "created backup snapshot $snap"
  fi
  if [[ "$DRY_RUN" == "0" ]]; then
    log "waiting for $snap to complete (mandatory before delete)"
    aws --region "$REGION" ec2 wait snapshot-completed --snapshot-ids "$snap"
  fi
  echo "$snap" > "$STATE_DIR/backup_snapshot_id"
}}

change() {{
  [[ "$(volume_state)" == "deleted" ]] && {{ log "volume already deleted"; return 0; }}
  [[ -s "$STATE_DIR/backup_snapshot_id" ]] || die "no backup snapshot recorded; refusing to delete"
  run ec2 delete-volume --volume-id "$RESOURCE_ID"
}}

rollback() {{
  [[ -s "$STATE_DIR/backup_snapshot_id" ]] || die "no backup snapshot recorded in $STATE_DIR"
  [[ -s "$STATE_DIR/az" ]] || die "availability zone not recorded in $STATE_DIR"
  local snap; snap="$(cat "$STATE_DIR/backup_snapshot_id")"
  if [[ "$(volume_state)" != "deleted" ]]; then log "original volume still exists - nothing to restore"; return 0; fi
  run ec2 create-volume --snapshot-id "$snap" {" ".join(restore)} \\
    --tag-specifications {_tag_spec("volume", tags)}
  log "restored volume from $snap; re-attach it with: aws ec2 attach-volume --volume-id <new> --instance-id <id> --device <dev>"
}}
"""


def _eip_release(resource: DiscoveredResource) -> str:
    ip = resource.specs.get("public_ip") or ""
    tags = _restorable_tags(resource)
    tag_cmd = (
        f'\n  run ec2 create-tags --resources "$new_alloc" --tags {" ".join(_q(f"Key={k},Value={v}") for k, v in sorted(tags.items()))}'
        if tags
        else ""
    )
    return f"""
PUBLIC_IP={_q(ip)}

association() {{
  awsq ec2 describe-addresses --allocation-ids "$RESOURCE_ID" --query 'Addresses[0].AssociationId' 2>/dev/null || echo "released"
}}

preflight() {{
  log "pre-flight: verifying $RESOURCE_ID ($PUBLIC_IP) is unassociated"
  local assoc; assoc="$(association)"
  if [[ "$assoc" == "released" ]]; then log "address already released - nothing to do"; exit 0; fi
  [[ "$assoc" == "None" || -z "$assoc" ]] || die "address is associated ($assoc)"
  local dns; dns="$(awsq route53 list-hosted-zones --query 'HostedZones[].Id' 2>/dev/null || true)"
  for zone in $dns; do
    if awsq route53 list-resource-record-sets --hosted-zone-id "$zone" \\
         --query "ResourceRecordSets[?ResourceRecords[?Value=='$PUBLIC_IP']].Name" | grep -q .; then
      die "public IP $PUBLIC_IP is still referenced by a Route53 record in $zone"
    fi
  done
  log "pre-flight ok"
}}

backup() {{
  awsq ec2 describe-addresses --allocation-ids "$RESOURCE_ID" --output json > "$STATE_DIR/address.json"
  echo "$PUBLIC_IP" > "$STATE_DIR/public_ip"
  log "recorded address metadata in $STATE_DIR/address.json"
}}

change() {{
  [[ "$(association)" == "released" ]] && {{ log "address already released"; return 0; }}
  run ec2 release-address --allocation-id "$RESOURCE_ID"
}}

rollback() {{
  local ip; ip="$(cat "$STATE_DIR/public_ip" 2>/dev/null || echo "$PUBLIC_IP")"
  log "recovering $ip (only possible while AWS has not re-assigned it to another account)"
  if [[ "$DRY_RUN" != "0" ]]; then
    run ec2 allocate-address --domain vpc --address "$ip"
    return 0
  fi
  local new_alloc; new_alloc="$(awsq ec2 allocate-address --domain vpc --address "$ip" --query AllocationId)"{tag_cmd}
  log "recovered $ip as $new_alloc"
}}
"""


def _rds_snapshot_stop(resource: DiscoveredResource, now: datetime) -> str:
    snap_id = f"snipops-{_slug(resource.resource_id)}-{now.strftime('%Y%m%d')}"
    return f"""
DB_SNAPSHOT_ID={_q(snap_id[:255])}

db_status() {{
  awsq rds describe-db-instances --db-instance-identifier "$RESOURCE_ID" \\
    --query 'DBInstances[0].DBInstanceStatus' 2>/dev/null || echo "missing"
}}

preflight() {{
  log "pre-flight: verifying $RESOURCE_ID is idle and stoppable"
  local status; status="$(db_status)"
  [[ "$status" != "missing" ]] || die "DB instance not found"
  if [[ "$status" == "stopped" ]]; then log "instance already stopped - nothing to do"; exit 0; fi
  [[ "$status" == "available" ]] || die "DB instance status is '$status' (expected 'available')"
  local replica; replica="$(awsq rds describe-db-instances --db-instance-identifier "$RESOURCE_ID" \\
    --query 'DBInstances[0].ReadReplicaSourceDBInstanceIdentifier')"
  [[ "$replica" == "None" ]] || die "read replicas cannot be stopped"
  local replicas; replicas="$(awsq rds describe-db-instances --db-instance-identifier "$RESOURCE_ID" \\
    --query 'length(DBInstances[0].ReadReplicaDBInstanceIdentifiers)')"
  [[ "$replicas" == "0" ]] || die "instance has $replicas read replica(s); stopping is not supported"
  local start end conns
  end="$(date -u +%Y-%m-%dT%H:%M:%SZ)"; start="$(date -u -d '-7 days' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v-7d +%Y-%m-%dT%H:%M:%SZ)"
  conns="$(awsq cloudwatch get-metric-statistics --namespace AWS/RDS --metric-name DatabaseConnections \\
    --dimensions Name=DBInstanceIdentifier,Value="$RESOURCE_ID" --start-time "$start" --end-time "$end" \\
    --period 86400 --statistics Maximum --query 'max(Datapoints[].Maximum)' 2>/dev/null || echo None)"
  if [[ "$conns" != "None" && "$conns" != "0.0" && "$conns" != "0" ]]; then
    die "DatabaseConnections max over 7 days is $conns - the database is in use"
  fi
  log "pre-flight ok: 0 connections in the last 7 days"
}}

backup() {{
  local existing; existing="$(awsq rds describe-db-snapshots --db-snapshot-identifier "$DB_SNAPSHOT_ID" \\
    --query 'DBSnapshots[0].Status' 2>/dev/null || echo none)"
  if [[ "$existing" == "available" || "$existing" == "creating" ]]; then
    log "reusing DB snapshot $DB_SNAPSHOT_ID ($existing)"
  else
    run rds create-db-snapshot --db-instance-identifier "$RESOURCE_ID" --db-snapshot-identifier "$DB_SNAPSHOT_ID" \\
      --tags Key=snipops:source-db,Value="$RESOURCE_ID"
  fi
  if [[ "$DRY_RUN" == "0" ]]; then
    log "waiting for $DB_SNAPSHOT_ID (mandatory before stop)"
    aws --region "$REGION" rds wait db-snapshot-available --db-snapshot-identifier "$DB_SNAPSHOT_ID"
  fi
  echo "$DB_SNAPSHOT_ID" > "$STATE_DIR/db_snapshot_id"
}}

change() {{
  [[ "$(db_status)" == "stopped" ]] && {{ log "already stopped"; return 0; }}
  run rds stop-db-instance --db-instance-identifier "$RESOURCE_ID"
  log "NOTE: AWS restarts a stopped RDS instance automatically after 7 days; re-run this runbook or"
  log "      delete it (final snapshot: $DB_SNAPSHOT_ID) once the owning team confirms it is unused."
}}

rollback() {{
  local status; status="$(db_status)"
  if [[ "$status" == "available" || "$status" == "starting" ]]; then log "instance is already $status"; return 0; fi
  if [[ "$status" == "missing" ]]; then
    local snap; snap="$(cat "$STATE_DIR/db_snapshot_id" 2>/dev/null || echo "$DB_SNAPSHOT_ID")"
    run rds restore-db-instance-from-db-snapshot --db-instance-identifier "$RESOURCE_ID" --db-snapshot-identifier "$snap"
    return 0
  fi
  run rds start-db-instance --db-instance-identifier "$RESOURCE_ID"
}}
"""


def _snapshot_loop_body(snapshot_ids: Sequence[str]) -> str:
    ids = " ".join(_q(s) for s in snapshot_ids)
    return f"""
SNAPSHOTS=({ids})

snap_exists() {{
  awsq ec2 describe-snapshots --snapshot-ids "$1" --query 'Snapshots[0].SnapshotId' >/dev/null 2>&1
}}

preflight() {{
  local rules; rules="$(awsq rbin list-rules --resource-type EBS_SNAPSHOT --query 'length(Rules)' 2>/dev/null || echo 0)"
  if [[ "$rules" == "0" ]]; then
    log "WARNING: no Recycle Bin retention rule for EBS snapshots - deletions will NOT be recoverable."
    log "         create one first: aws rbin create-rule --resource-type EBS_SNAPSHOT --retention-period RetentionPeriodValue=30,RetentionPeriodUnit=DAYS"
  fi
  for snap in "${{SNAPSHOTS[@]}}"; do
    if ! snap_exists "$snap"; then log "$snap already deleted"; continue; fi
    local amis; amis="$(awsq ec2 describe-images --owners self \\
      --filters "Name=block-device-mapping.snapshot-id,Values=$snap" --query 'Images[].ImageId')"
    [[ -z "$amis" ]] || die "$snap backs AMI(s) $amis - deregister them first or exclude this snapshot"
    awsq ec2 describe-snapshots --snapshot-ids "$snap" \\
      --query 'Snapshots[0].[SnapshotId,VolumeSize,StartTime,Description]' >&2
  done
  log "pre-flight ok"
}}

backup() {{
  : > "$STATE_DIR/deleted_snapshots"
  for snap in "${{SNAPSHOTS[@]}}"; do
    snap_exists "$snap" || continue
    awsq ec2 describe-snapshots --snapshot-ids "$snap" --output json > "$STATE_DIR/$snap.json"
  done
  log "recorded snapshot metadata in $STATE_DIR"
}}

change() {{
  for snap in "${{SNAPSHOTS[@]}}"; do
    if ! snap_exists "$snap"; then log "$snap already deleted"; continue; fi
    run ec2 delete-snapshot --snapshot-id "$snap"
    echo "$snap" >> "$STATE_DIR/deleted_snapshots"
  done
}}

rollback() {{
  local list="$STATE_DIR/deleted_snapshots"
  [[ -s "$list" ]] || die "no deleted snapshots recorded in $list"
  while read -r snap; do
    [[ -n "$snap" ]] || continue
    if snap_exists "$snap"; then log "$snap still exists"; continue; fi
    run ec2 restore-snapshot-from-recycle-bin --snapshot-id "$snap"
  done < "$list"
  log "restored from Recycle Bin (only possible while a retention rule kept them)"
}}
"""


def _ec2_terminate(resource: DiscoveredResource) -> str:
    s = resource.specs
    itype = s.get("instance_type") or ""
    subnet = s.get("subnet_id") or ""
    sgs = " ".join(_q(g) for g in (s.get("security_group_ids") or []))
    tags = {**_restorable_tags(resource), "snipops:restored-from": resource.resource_id}
    sg_arg = f" --security-group-ids {sgs}" if sgs else ""
    subnet_arg = f" --subnet-id {_q(subnet)}" if subnet else ""
    return f"""
IMAGE_NAME="snipops-backup-$RESOURCE_ID"

instance_state() {{
  awsq ec2 describe-instances --instance-ids "$RESOURCE_ID" --query 'Reservations[0].Instances[0].State.Name' 2>/dev/null || echo "missing"
}}

preflight() {{
  local state; state="$(instance_state)"
  if [[ "$state" == "terminated" || "$state" == "missing" ]]; then log "instance already gone"; exit 0; fi
  local prot; prot="$(awsq ec2 describe-instance-attribute --instance-id "$RESOURCE_ID" --attribute disableApiTermination --query 'DisableApiTermination.Value')"
  [[ "$prot" != "True" ]] || die "termination protection is enabled - someone wants this instance kept"
  local tgs; tgs="$(awsq elbv2 describe-target-groups --query 'TargetGroups[].TargetGroupArn' 2>/dev/null || true)"
  for tg in $tgs; do
    if awsq elbv2 describe-target-health --target-group-arn "$tg" --query "TargetHealthDescriptions[?Target.Id=='$RESOURCE_ID'].Target.Id" | grep -q .; then
      die "instance is registered in target group $tg"
    fi
  done
  log "pre-flight ok (state: $state)"
}}

backup() {{
  local ami; ami="$(awsq ec2 describe-images --owners self --filters "Name=name,Values=$IMAGE_NAME" --query 'Images[0].ImageId' | grep -v '^None$' || true)"
  if [[ -z "$ami" ]]; then
    if [[ "$DRY_RUN" != "0" ]]; then
      run ec2 create-image --instance-id "$RESOURCE_ID" --name "$IMAGE_NAME" --no-reboot
      ami="ami-DRYRUN"
    else
      ami="$(awsq ec2 create-image --instance-id "$RESOURCE_ID" --name "$IMAGE_NAME" --no-reboot --query ImageId)"
      aws --region "$REGION" ec2 wait image-available --image-ids "$ami"
    fi
  fi
  echo "$ami" > "$STATE_DIR/backup_ami_id"
  log "backup AMI: $ami"
}}

change() {{
  local state; state="$(instance_state)"
  [[ "$state" == "terminated" || "$state" == "missing" ]] && {{ log "already terminated"; return 0; }}
  [[ -s "$STATE_DIR/backup_ami_id" ]] || die "no backup AMI recorded; refusing to terminate"
  run ec2 terminate-instances --instance-ids "$RESOURCE_ID"
}}

rollback() {{
  [[ -s "$STATE_DIR/backup_ami_id" ]] || die "no backup AMI recorded in $STATE_DIR"
  local state; state="$(instance_state)"
  if [[ "$state" != "terminated" && "$state" != "missing" ]]; then log "instance still exists ($state)"; return 0; fi
  run ec2 run-instances --image-id "$(cat "$STATE_DIR/backup_ami_id")" --instance-type {_q(itype)}{subnet_arg}{sg_arg} \\
    --tag-specifications {_tag_spec("instance", tags)}
}}
"""


def _ec2_resize(current: str, target: str) -> str:
    return f"""
CURRENT_TYPE={_q(current)}
TARGET_TYPE={_q(target)}

instance_type() {{ awsq ec2 describe-instances --instance-ids "$RESOURCE_ID" --query 'Reservations[0].Instances[0].InstanceType'; }}
instance_state() {{ awsq ec2 describe-instances --instance-ids "$RESOURCE_ID" --query 'Reservations[0].Instances[0].State.Name'; }}

preflight() {{
  local t; t="$(instance_type)"
  if [[ "$t" == "$TARGET_TYPE" ]]; then log "already $TARGET_TYPE - nothing to do"; exit 0; fi
  [[ "$t" == "$CURRENT_TYPE" ]] || die "instance type is $t, expected $CURRENT_TYPE (drift)"
  local asg; asg="$(awsq autoscaling describe-auto-scaling-instances --instance-ids "$RESOURCE_ID" --query 'AutoScalingInstances[0].AutoScalingGroupName' 2>/dev/null || echo None)"
  [[ "$asg" == "None" || -z "$asg" ]] || die "instance belongs to ASG $asg - change the launch template instead"
  log "pre-flight ok: $t -> $TARGET_TYPE (requires a stop/start)"
}}

backup() {{ echo "$CURRENT_TYPE" > "$STATE_DIR/previous_instance_type"; log "recorded previous type $CURRENT_TYPE"; }}

set_type() {{
  local want="$1"
  [[ "$(instance_type)" == "$want" ]] && {{ log "already $want"; return 0; }}
  run ec2 stop-instances --instance-ids "$RESOURCE_ID"
  [[ "$DRY_RUN" == "0" ]] && aws --region "$REGION" ec2 wait instance-stopped --instance-ids "$RESOURCE_ID"
  run ec2 modify-instance-attribute --instance-id "$RESOURCE_ID" --instance-type "Value=$want"
  run ec2 start-instances --instance-ids "$RESOURCE_ID"
  [[ "$DRY_RUN" == "0" ]] && aws --region "$REGION" ec2 wait instance-running --instance-ids "$RESOURCE_ID"
  return 0
}}

change() {{ set_type "$TARGET_TYPE"; }}
rollback() {{ set_type "$(cat "$STATE_DIR/previous_instance_type" 2>/dev/null || echo "$CURRENT_TYPE")"; }}
"""


def _rds_resize(current: str, target: str) -> str:
    return f"""
CURRENT_CLASS={_q(current)}
TARGET_CLASS={_q(target)}

db_class() {{ awsq rds describe-db-instances --db-instance-identifier "$RESOURCE_ID" --query 'DBInstances[0].DBInstanceClass'; }}

preflight() {{
  local c; c="$(db_class)"
  if [[ "$c" == "$TARGET_CLASS" ]]; then log "already $TARGET_CLASS - nothing to do"; exit 0; fi
  [[ "$c" == "$CURRENT_CLASS" ]] || die "instance class is $c, expected $CURRENT_CLASS (drift)"
  log "pre-flight ok: $c -> $TARGET_CLASS"
}}

backup() {{ echo "$CURRENT_CLASS" > "$STATE_DIR/previous_instance_class"; }}

set_class() {{
  [[ "$(db_class)" == "$1" ]] && {{ log "already $1"; return 0; }}
  run rds modify-db-instance --db-instance-identifier "$RESOURCE_ID" --db-instance-class "$1" --apply-immediately
}}

change() {{ set_class "$TARGET_CLASS"; }}
rollback() {{ set_class "$(cat "$STATE_DIR/previous_instance_class" 2>/dev/null || echo "$CURRENT_CLASS")"; }}
"""


def _gp3(resource: DiscoveredResource, finding: CandidateFinding) -> str:
    target = finding.recommended_action.target
    extra = ""
    if target.get("iops") is not None:
        extra += f" --iops {_q(target['iops'])}"
    if target.get("throughput") is not None:
        extra += f" --throughput {_q(target['throughput'])}"
    current = str(resource.specs.get("volume_type") or "gp2")
    return f"""
CURRENT_TYPE={_q(current)}

vol_type() {{ awsq ec2 describe-volumes --volume-ids "$RESOURCE_ID" --query 'Volumes[0].VolumeType'; }}

preflight() {{
  local t; t="$(vol_type)"
  if [[ "$t" == "gp3" ]]; then log "already gp3 - nothing to do"; exit 0; fi
  local mod; mod="$(awsq ec2 describe-volumes-modifications --volume-ids "$RESOURCE_ID" --query 'VolumesModifications[0].ModificationState' 2>/dev/null || echo None)"
  [[ "$mod" == "None" || "$mod" == "completed" ]] || die "a volume modification is already in progress ($mod)"
  log "pre-flight ok: $t -> gp3 (online, no downtime)"
}}

backup() {{ awsq ec2 describe-volumes --volume-ids "$RESOURCE_ID" --output json > "$STATE_DIR/volume.json"; }}

change() {{
  [[ "$(vol_type)" == "gp3" ]] && {{ log "already gp3"; return 0; }}
  run ec2 modify-volume --volume-id "$RESOURCE_ID" --volume-type gp3{extra}
}}

rollback() {{
  [[ "$(vol_type)" == "$CURRENT_TYPE" ]] && {{ log "already $CURRENT_TYPE"; return 0; }}
  log "NOTE: EBS allows one modification per volume every 6 hours"
  run ec2 modify-volume --volume-id "$RESOURCE_ID" --volume-type "$CURRENT_TYPE"
}}
"""


def _nat_delete(resource: DiscoveredResource) -> str:
    s = resource.specs
    return f"""
SUBNET_ID={_q(s.get("subnet_id") or "")}
ALLOCATION_ID={_q(s.get("allocation_id") or "")}

nat_state() {{ awsq ec2 describe-nat-gateways --nat-gateway-ids "$RESOURCE_ID" --query 'NatGateways[0].State' 2>/dev/null || echo deleted; }}

preflight() {{
  local st; st="$(nat_state)"
  if [[ "$st" == "deleted" || "$st" == "deleting" ]]; then log "NAT gateway already $st"; exit 0; fi
  [[ "$st" == "available" ]] || die "NAT gateway state is $st"
  awsq ec2 describe-route-tables --filters "Name=route.nat-gateway-id,Values=$RESOURCE_ID" \\
    --query 'RouteTables[].Routes[?NatGatewayId==`'"$RESOURCE_ID"'`].[DestinationCidrBlock]' > /dev/null
  log "pre-flight ok; routes through this NAT will be removed and recorded for rollback"
}}

backup() {{
  awsq ec2 describe-route-tables --filters "Name=route.nat-gateway-id,Values=$RESOURCE_ID" --output text \\
    --query 'RouteTables[].[RouteTableId, Routes[?NatGatewayId==`'"$RESOURCE_ID"'`].DestinationCidrBlock | [0]]' \\
    > "$STATE_DIR/routes.tsv"
  log "recorded $(wc -l < "$STATE_DIR/routes.tsv") route(s); the Elastic IP $ALLOCATION_ID is KEPT for rollback"
}}

change() {{
  while read -r rtb cidr; do
    [[ -n "$rtb" && -n "$cidr" ]] || continue
    run ec2 delete-route --route-table-id "$rtb" --destination-cidr-block "$cidr"
  done < "$STATE_DIR/routes.tsv"
  local st; st="$(nat_state)"
  [[ "$st" == "deleted" || "$st" == "deleting" ]] && {{ log "already $st"; return 0; }}
  run ec2 delete-nat-gateway --nat-gateway-id "$RESOURCE_ID"
}}

rollback() {{
  [[ -n "$SUBNET_ID" && -n "$ALLOCATION_ID" ]] || die "subnet / allocation id unknown"
  if [[ "$DRY_RUN" != "0" ]]; then
    run ec2 create-nat-gateway --subnet-id "$SUBNET_ID" --allocation-id "$ALLOCATION_ID"
    return 0
  fi
  local nat; nat="$(awsq ec2 create-nat-gateway --subnet-id "$SUBNET_ID" --allocation-id "$ALLOCATION_ID" --query NatGateway.NatGatewayId)"
  aws --region "$REGION" ec2 wait nat-gateway-available --nat-gateway-ids "$nat"
  while read -r rtb cidr; do
    [[ -n "$rtb" && -n "$cidr" ]] || continue
    run ec2 create-route --route-table-id "$rtb" --destination-cidr-block "$cidr" --nat-gateway-id "$nat"
  done < "$STATE_DIR/routes.tsv"
}}
"""


# --------------------------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------------------------


def runbook_supported(finding: CandidateFinding) -> bool:
    return finding.finding_type is not FindingType.BURSTY_EC2_ADVISORY


def generate_runbook(
    resource: DiscoveredResource, finding: CandidateFinding, *, now: datetime | None = None
) -> str | None:
    """A Verified Ops Runbook for ``finding`` (``None`` for advisory-only findings)."""
    moment = now or utcnow()
    ft = finding.finding_type
    act = finding.recommended_action
    if ft is FindingType.BURSTY_EC2_ADVISORY:
        return None
    if ft is FindingType.UNATTACHED_EBS:
        title, body = "Snapshot, then delete an unattached EBS volume", _ebs_delete(resource)
    elif ft is FindingType.UNASSOCIATED_EIP:
        title, body = "Release an unassociated Elastic IP", _eip_release(resource)
    elif ft is FindingType.IDLE_RDS:
        title, body = (
            "Snapshot, then stop an idle RDS instance (never destroy)",
            _rds_snapshot_stop(resource, moment),
        )
    elif ft is FindingType.STALE_SNAPSHOT:
        title, body = (
            "Delete a stale EBS snapshot (AMI-reference guarded)",
            _snapshot_loop_body([resource.resource_id]),
        )
    elif ft is FindingType.ZOMBIE_EC2:
        title, body = "Back up (AMI), then terminate a dead EC2 instance", _ec2_terminate(resource)
    elif ft is FindingType.RIGHTSIZE_EC2:
        cur = str(act.current.get("instance_type") or resource.specs.get("instance_type") or "")
        tgt = str(
            act.target.get("instance_type")
            or (finding.rightsizing.target_type if finding.rightsizing else "")
        )
        title, body = f"Resize EC2 {cur} -> {tgt}", _ec2_resize(cur, tgt)
    elif ft is FindingType.RIGHTSIZE_RDS:
        cur = str(act.current.get("instance_class") or resource.specs.get("instance_class") or "")
        tgt = str(
            act.target.get("instance_class")
            or (finding.rightsizing.target_type if finding.rightsizing else "")
        )
        title, body = f"Resize RDS {cur} -> {tgt}", _rds_resize(cur, tgt)
    elif ft is FindingType.GP2_TO_GP3:
        title, body = "Migrate an EBS volume from gp2 to gp3 in place", _gp3(resource, finding)
    elif ft is FindingType.IDLE_NAT:
        title, body = "Delete an idle NAT gateway (routes recorded, EIP kept)", _nat_delete(resource)
    else:  # pragma: no cover - FindingType is exhaustive above
        return None
    return _header(resource, finding, title, moment) + body + _FOOTER


def generate_snapshot_batch_runbook(
    snapshots: Sequence[tuple[DiscoveredResource, CandidateFinding]], *, now: datetime | None = None
) -> str:
    """One batch cleanup runbook for several stale snapshots in the same region."""
    if not snapshots:
        raise ValueError("no snapshots given")
    regions = {r.region for r, _ in snapshots}
    if len(regions) != 1:
        raise ValueError(f"batch runbooks are per region, got {sorted(regions)}")
    first_res, first_finding = snapshots[0]
    total = sum(f.monthly_savings_usd for _, f in snapshots)
    batch_finding = first_finding.model_copy(update={"monthly_savings_usd": total})
    ids = [r.resource_id for r, _ in snapshots]
    title = f"Batch cleanup of {len(ids)} stale EBS snapshots"
    head = _header(first_res, batch_finding, title, now or utcnow())
    head = head.replace(
        f"RESOURCE_ID={_q(first_res.resource_id)}", f"RESOURCE_ID={_q('batch-' + first_res.region)}", 1
    )
    return head + _snapshot_loop_body(ids) + _FOOTER
