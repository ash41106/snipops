"""AwsLiveProvider tests with botocore Stubber (no network, no credentials)."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from botocore.client import BaseClient
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber
from worker.providers.aws_live import AwsLiveProvider, is_retryable, parse_price_list_item
from worker.providers.base import ProviderError

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
ROLE = "arn:aws:iam::491325678104:role/SnipOpsReadOnly"
EXT = "ext-id-123"


def _session() -> boto3.session.Session:
    return boto3.session.Session(
        aws_access_key_id="testing", aws_secret_access_key="testing", aws_session_token="testing"
    )


class Stubs:
    def __init__(self) -> None:
        self.clients: dict[tuple[str, str], BaseClient] = {}
        self.stubbers: dict[tuple[str, str], Stubber] = {}
        self.session = _session()

    def __call__(self, service: str, region: str) -> Stubber:
        key = (service, region)
        if key not in self.stubbers:
            client = self.session.client(service, region_name=region)
            self.clients[key] = client
            stub = Stubber(client)
            stub.activate()
            self.stubbers[key] = stub
        return self.stubbers[key]

    def factory(self, service: str, region: str) -> BaseClient:
        self(service, region)
        return self.clients[(service, region)]

    def assert_done(self) -> None:
        for s in self.stubbers.values():
            s.assert_no_pending_responses()


@pytest.fixture
def stubs() -> Iterator[Stubs]:
    s = Stubs()
    yield s
    s.assert_done()


def _provider(stubs: Stubs, regions: list[str] | None = None) -> AwsLiveProvider:
    return AwsLiveProvider(
        role_arn=ROLE,
        external_id=EXT,
        regions=regions or ["us-east-1"],
        client_factory=stubs.factory,
        retry_wait_base_s=0,
        retry_wait_max_s=0,
        clock=lambda: NOW,
    )


def test_requires_role_and_external_id() -> None:
    with pytest.raises(ProviderError):
        AwsLiveProvider(role_arn="", external_id=EXT)
    with pytest.raises(ProviderError):
        AwsLiveProvider(role_arn=ROLE, external_id="")


def test_assume_role_passes_external_id() -> None:
    sts = _session().client("sts", region_name="us-east-1")
    stub = Stubber(sts)
    stub.add_response(
        "assume_role",
        {
            "Credentials": {
                "AccessKeyId": "ASIAEXAMPLEEXAMPLE01",
                "SecretAccessKey": "s" * 40,
                "SessionToken": "tok",
                "Expiration": NOW + timedelta(hours=1),
            },
            "AssumedRoleUser": {
                "AssumedRoleId": "AROAEXAMPLE:snipops",
                "Arn": "arn:aws:sts::491325678104:assumed-role/SnipOpsReadOnly/snipops-1",
            },
        },
        {"RoleArn": ROLE, "RoleSessionName": ANY, "ExternalId": EXT, "DurationSeconds": 3600},
    )

    class _Base:
        def client(self, service: str, **_: Any) -> BaseClient:
            assert service == "sts"
            return sts

    with stub:
        p = AwsLiveProvider(role_arn=ROLE, external_id=EXT, base_session=_Base())  # type: ignore[arg-type]
        session = p._assume_role()
        stub.assert_no_pending_responses()
    assert p.account_id == "491325678104"
    assert session.get_credentials().access_key == "ASIAEXAMPLEEXAMPLE01"


def test_assume_role_access_denied_maps_to_provider_error() -> None:
    sts = _session().client("sts", region_name="us-east-1")
    stub = Stubber(sts)
    stub.add_client_error("assume_role", service_error_code="AccessDenied", http_status_code=403)

    class _Base:
        def client(self, service: str, **_: Any) -> BaseClient:
            return sts

    with stub:
        p = AwsLiveProvider(role_arn=ROLE, external_id=EXT, base_session=_Base())  # type: ignore[arg-type]
        with pytest.raises(ProviderError) as ei:
            p._assume_role()
    assert ei.value.code == "access_denied"


async def test_ec2_instances_paginated_and_flattened(stubs: Stubs) -> None:
    ec2 = stubs("ec2", "us-east-1")
    ec2.add_response(
        "describe_instances",
        {
            "Reservations": [{"Instances": [{"InstanceId": "i-1", "State": {"Name": "running"}}]}],
            "NextToken": "t1",
        },
        {},
    )
    ec2.add_response(
        "describe_instances",
        {
            "Reservations": [
                {
                    "Instances": [
                        {"InstanceId": "i-2", "State": {"Name": "stopped"}},
                        {"InstanceId": "i-3", "State": {"Name": "terminated"}},
                    ]
                }
            ]
        },
        {"NextToken": "t1"},
    )
    out = await _provider(stubs).list_ec2_instances("us-east-1")
    assert [i["InstanceId"] for i in out] == ["i-1", "i-2"]


async def test_volumes_nat_eip_rds(stubs: Stubs) -> None:
    ec2 = stubs("ec2", "ap-south-1")
    ec2.add_response("describe_volumes", {"Volumes": [{"VolumeId": "vol-1"}], "NextToken": "n"}, {})
    ec2.add_response("describe_volumes", {"Volumes": [{"VolumeId": "vol-2"}]}, {"NextToken": "n"})
    ec2.add_response(
        "describe_nat_gateways",
        {
            "NatGateways": [
                {"NatGatewayId": "nat-1", "State": "available"},
                {"NatGatewayId": "nat-2", "State": "deleted"},
            ]
        },
        {},
    )
    ec2.add_response(
        "describe_addresses", {"Addresses": [{"AllocationId": "eipalloc-1", "PublicIp": "1.2.3.4"}]}, {}
    )
    rds = stubs("rds", "ap-south-1")
    rds.add_response(
        "describe_db_instances", {"DBInstances": [{"DBInstanceIdentifier": "db-a"}], "Marker": "m"}, {}
    )
    rds.add_response(
        "describe_db_instances", {"DBInstances": [{"DBInstanceIdentifier": "db-b"}]}, {"Marker": "m"}
    )
    p = _provider(stubs, ["ap-south-1"])
    assert [v["VolumeId"] for v in await p.list_ebs_volumes("ap-south-1")] == ["vol-1", "vol-2"]
    assert [n["NatGatewayId"] for n in await p.list_nat_gateways("ap-south-1")] == ["nat-1"]
    assert (await p.list_elastic_ips("ap-south-1"))[0]["AllocationId"] == "eipalloc-1"
    assert [d["DBInstanceIdentifier"] for d in await p.list_rds_instances("ap-south-1")] == ["db-a", "db-b"]
    assert p._region_of("db-b") == "ap-south-1"


async def test_snapshots_enriched_with_ami_and_parent(stubs: Stubs) -> None:
    ec2 = stubs("ec2", "us-east-1")
    ec2.add_response(
        "describe_snapshots",
        {
            "Snapshots": [
                {"SnapshotId": "snap-a", "VolumeId": "vol-live"},
                {"SnapshotId": "snap-b", "VolumeId": "vol-gone"},
            ]
        },
        {"OwnerIds": ["self"]},
    )
    ec2.add_response(
        "describe_images",
        {
            "Images": [
                {
                    "ImageId": "ami-1",
                    "BlockDeviceMappings": [{"DeviceName": "/dev/xvda", "Ebs": {"SnapshotId": "snap-a"}}],
                }
            ]
        },
        {"Owners": ["self"]},
    )
    ec2.add_response("describe_volumes", {"Volumes": [{"VolumeId": "vol-live"}]}, {})
    snaps = {s["SnapshotId"]: s for s in await _provider(stubs).list_ebs_snapshots("us-east-1")}
    assert snaps["snap-a"]["SnipOpsReferencedByImages"] == ["ami-1"]
    assert snaps["snap-a"]["SnipOpsParentVolumeExists"] is True
    assert snaps["snap-b"]["SnipOpsReferencedByImages"] == []
    assert snaps["snap-b"]["SnipOpsParentVolumeExists"] is False


async def test_metric_data_paginated_sorted(stubs: Stubs) -> None:
    cw = stubs("cloudwatch", "us-east-1")
    t0 = NOW - timedelta(hours=3)
    cw.add_response(
        "get_metric_data",
        {
            "MetricDataResults": [
                {"Id": "m0", "Timestamps": [t0 + timedelta(hours=2), t0], "Values": [30.0, 10.0]}
            ],
            "NextToken": "x",
        },
        {"MetricDataQueries": ANY, "StartTime": t0, "EndTime": NOW, "ScanBy": "TimestampAscending"},
    )
    cw.add_response(
        "get_metric_data",
        {"MetricDataResults": [{"Id": "m0", "Timestamps": [t0 + timedelta(hours=1)], "Values": [20.0]}]},
        {
            "MetricDataQueries": ANY,
            "StartTime": t0,
            "EndTime": NOW,
            "ScanBy": "TimestampAscending",
            "NextToken": "x",
        },
    )
    pts = await _provider(stubs).get_metric_timeseries(
        "i-1", "AWS/EC2", "CPUUtilization", [{"Name": "InstanceId", "Value": "i-1"}], t0, NOW
    )
    assert [v for _, v in pts] == [10.0, 20.0, 30.0]
    assert all(ts.tzinfo is not None for ts, _ in pts)


async def test_cloudtrail_capped_and_newest_first(stubs: Stubs) -> None:
    ct = stubs("cloudtrail", "us-east-1")
    ct.add_response(
        "lookup_events",
        {
            "Events": [
                {"EventId": "1", "EventName": "StopInstances", "EventTime": NOW - timedelta(days=5)},
                {"EventId": "2", "EventName": "StartInstances", "EventTime": NOW - timedelta(days=1)},
            ]
        },
        {
            "LookupAttributes": [{"AttributeKey": "ResourceName", "AttributeValue": "i-1"}],
            "StartTime": NOW - timedelta(days=90),
            "EndTime": NOW,
        },
    )
    ev = await _provider(stubs).lookup_cloudtrail_events("i-1", lookback_days=400)
    assert [e["EventId"] for e in ev] == ["2", "1"]


async def test_throttling_is_retried(stubs: Stubs) -> None:
    ec2 = stubs("ec2", "us-east-1")
    ec2.add_client_error(
        "describe_addresses", service_error_code="RequestLimitExceeded", http_status_code=503
    )
    ec2.add_response("describe_addresses", {"Addresses": []}, {})
    assert await _provider(stubs).list_elastic_ips("us-east-1") == []


async def test_access_denied_not_retried(stubs: Stubs) -> None:
    ec2 = stubs("ec2", "us-east-1")
    ec2.add_client_error(
        "describe_addresses", service_error_code="UnauthorizedOperation", http_status_code=403
    )
    with pytest.raises(ProviderError) as ei:
        await _provider(stubs).list_elastic_ips("us-east-1")
    assert ei.value.code == "access_denied"


async def test_tfstate_fetch(stubs: Stubs) -> None:
    s3 = stubs("s3", "us-east-1")
    state = {"version": 4, "resources": []}
    body = json.dumps(state).encode()
    s3.add_response(
        "list_objects_v2",
        {
            "Contents": [
                {"Key": "envs/prod/terraform.tfstate", "LastModified": NOW, "Size": len(body)},
                {"Key": "envs/prod/notes.txt", "LastModified": NOW, "Size": 3},
            ],
            "IsTruncated": True,
            "NextContinuationToken": "c",
        },
        {"Bucket": "acme-tf", "Prefix": "envs/"},
    )
    s3.add_response(
        "list_objects_v2",
        {"Contents": [], "IsTruncated": False},
        {"Bucket": "acme-tf", "Prefix": "envs/", "ContinuationToken": "c"},
    )
    s3.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(body), len(body))},
        {"Bucket": "acme-tf", "Key": "envs/prod/terraform.tfstate"},
    )
    files = await _provider(stubs).get_tfstate_files("acme-tf", "envs/")
    assert files == [{"key": "envs/prod/terraform.tfstate", "last_modified": NOW, "content": state}]


def _ce_result(day: str, keys: list[str], amount: str, estimated: bool = False) -> dict[str, Any]:
    end = (datetime.fromisoformat(day) + timedelta(days=1)).date().isoformat()
    return {
        "TimePeriod": {"Start": day, "End": end},
        "Estimated": estimated,
        "Groups": [{"Keys": keys, "Metrics": {"UnblendedCost": {"Amount": amount, "Unit": "USD"}}}],
    }


async def test_cost_account_level_paginated(stubs: Stubs) -> None:
    ce = stubs("ce", "us-east-1")
    ce.add_response(
        "get_cost_and_usage",
        {"ResultsByTime": [_ce_result("2026-11-01", ["Amazon EC2"], "10.5")], "NextPageToken": "p"},
        ANY_CE := {
            "TimePeriod": {"Start": "2026-11-01", "End": "2026-11-03"},
            "Granularity": "DAILY",
            "Metrics": ["UnblendedCost"],
            "GroupBy": [{"Type": "DIMENSION", "Key": "SERVICE"}],
        },
    )
    ce.add_response(
        "get_cost_and_usage",
        {"ResultsByTime": [_ce_result("2026-11-02", ["Amazon EC2"], "11", True)]},
        {**ANY_CE, "NextPageToken": "p"},
    )
    rows = await _provider(stubs).get_cost_and_usage(
        "*", datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 3, tzinfo=UTC)
    )
    assert rows == [
        {
            "date": "2026-11-01",
            "amount_usd": 10.5,
            "service": "Amazon EC2",
            "usage_type": "Total",
            "resource_id": "*",
            "estimated": False,
        },
        {
            "date": "2026-11-02",
            "amount_usd": 11.0,
            "service": "Amazon EC2",
            "usage_type": "Total",
            "resource_id": "*",
            "estimated": True,
        },
    ]


async def test_cost_resource_level_clamped_and_fallback(stubs: Stubs) -> None:
    ce = stubs("ce", "us-east-1")
    ce.add_response(
        "get_cost_and_usage_with_resources",
        {
            "ResultsByTime": [
                _ce_result(
                    "2026-11-10", ["Amazon Elastic Compute Cloud - Compute", "BoxUsage:m5.2xlarge"], "9.216"
                )
            ]
        },
        {
            "TimePeriod": {"Start": "2026-11-07", "End": "2026-11-20"},
            "Granularity": "DAILY",
            "Metrics": ["UnblendedCost"],
            "Filter": ANY,
            "GroupBy": ANY,
        },
    )
    p = _provider(stubs)
    rows = await p.get_cost_and_usage("i-1", NOW - timedelta(days=60), NOW)
    assert rows[0]["usage_type"] == "BoxUsage:m5.2xlarge" and rows[0]["resource_id"] == "i-1"
    ce.add_client_error("get_cost_and_usage_with_resources", service_error_code="DataUnavailableException")
    assert await p.get_cost_and_usage("vol-1", NOW - timedelta(days=3), NOW) == []


def _price_item(sku: str, usd: str) -> str:
    return json.dumps(
        {
            "product": {"sku": sku},
            "terms": {
                "OnDemand": {
                    f"{sku}.T": {
                        "priceDimensions": {
                            f"{sku}.T.D": {"unit": "Hrs", "beginRange": "0", "pricePerUnit": {"USD": usd}}
                        }
                    }
                }
            },
        }
    )


async def test_unit_pricing(stubs: Stubs) -> None:
    pr = stubs("pricing", "us-east-1")
    pr.add_response(
        "get_products",
        {"PriceList": [_price_item("B", "0.0")], "NextToken": "n"},
        {
            "ServiceCode": "AmazonEC2",
            "FormatVersion": "aws_v1",
            "Filters": [
                {"Type": "TERM_MATCH", "Field": "regionCode", "Value": "ap-south-1"},
                {"Type": "TERM_MATCH", "Field": "instanceType", "Value": "m6i.large"},
            ],
        },
    )
    pr.add_response(
        "get_products",
        {"PriceList": [_price_item("A", "0.101")]},
        {"ServiceCode": "AmazonEC2", "FormatVersion": "aws_v1", "Filters": ANY, "NextToken": "n"},
    )
    assert (
        await _provider(stubs).get_unit_pricing("AmazonEC2", "ap-south-1", {"instanceType": "m6i.large"})
        == 0.101
    )
    pr.add_response(
        "get_products",
        {"PriceList": []},
        {"ServiceCode": "AmazonRDS", "FormatVersion": "aws_v1", "Filters": ANY},
    )
    with pytest.raises(ProviderError) as ei:
        await _provider(stubs).get_unit_pricing("AmazonRDS", "us-east-1", {"instanceType": "db.x"})
    assert ei.value.code == "pricing_not_found"


def test_parse_price_tiers() -> None:
    doc = {
        "terms": {
            "OnDemand": {
                "t": {
                    "priceDimensions": {
                        "a": {"beginRange": "10", "pricePerUnit": {"USD": "0.05"}},
                        "b": {"beginRange": "0", "pricePerUnit": {"USD": "0.08"}},
                    }
                }
            }
        }
    }
    assert parse_price_list_item(doc) == 0.08
    assert parse_price_list_item({"terms": {}}) is None


async def test_network_dependencies_instance(stubs: Stubs) -> None:
    ec2 = stubs("ec2", "us-east-1")
    elb = stubs("elbv2", "us-east-1")
    cw = stubs("cloudwatch", "us-east-1")
    r53 = stubs("route53", "us-east-1")
    asg = stubs("autoscaling", "us-east-1")
    ec2.add_response(
        "describe_network_interfaces",
        {
            "NetworkInterfaces": [
                {
                    "NetworkInterfaceId": "eni-1",
                    "PrivateIpAddress": "10.0.0.5",
                    "Status": "in-use",
                    "Attachment": {"InstanceId": "i-1"},
                    "Groups": [{"GroupId": "sg-1", "GroupName": "api"}],
                }
            ]
        },
        {"Filters": [{"Name": "attachment.instance-id", "Values": ["i-1"]}]},
    )
    tg_arn = "arn:aws:elasticloadbalancing:us-east-1:491325678104:targetgroup/api/abc"
    lb_arn = "arn:aws:elasticloadbalancing:us-east-1:491325678104:loadbalancer/app/checkout/def"
    elb.add_response(
        "describe_target_groups",
        {
            "TargetGroups": [
                {
                    "TargetGroupArn": tg_arn,
                    "TargetGroupName": "api",
                    "Protocol": "HTTP",
                    "Port": 80,
                    "HealthCheckEnabled": True,
                    "LoadBalancerArns": [lb_arn],
                },
                {"TargetGroupArn": tg_arn + "x", "TargetGroupName": "other"},
            ]
        },
        {},
    )
    elb.add_response(
        "describe_target_health",
        {
            "TargetHealthDescriptions": [
                {"Target": {"Id": "i-1", "Port": 80}, "TargetHealth": {"State": "healthy"}}
            ]
        },
        {"TargetGroupArn": tg_arn},
    )
    elb.add_response(
        "describe_target_health", {"TargetHealthDescriptions": []}, {"TargetGroupArn": tg_arn + "x"}
    )
    cw.add_response(
        "get_metric_data",
        {"MetricDataResults": [{"Id": "m0", "Timestamps": [NOW - timedelta(days=1)], "Values": [1200.0]}]},
        {"MetricDataQueries": ANY, "StartTime": ANY, "EndTime": ANY, "ScanBy": "TimestampAscending"},
    )
    elb.add_response(
        "describe_load_balancers",
        {
            "LoadBalancers": [
                {"LoadBalancerArn": lb_arn, "DNSName": "checkout-123.us-east-1.elb.amazonaws.com"}
            ]
        },
        {"LoadBalancerArns": [lb_arn]},
    )
    r53.add_response(
        "list_hosted_zones",
        {
            "HostedZones": [{"Id": "/hostedzone/Z1", "Name": "acme.io.", "CallerReference": "r"}],
            "Marker": "",
            "IsTruncated": False,
            "MaxItems": "100",
        },
        {},
    )
    r53.add_response(
        "list_resource_record_sets",
        {
            "ResourceRecordSets": [
                {
                    "Name": "api.acme.io.",
                    "Type": "A",
                    "AliasTarget": {
                        "HostedZoneId": "Z2",
                        "EvaluateTargetHealth": False,
                        "DNSName": "dualstack.checkout-123.us-east-1.elb.amazonaws.com.",
                    },
                },
                {"Name": "int.acme.io.", "Type": "A", "TTL": 60, "ResourceRecords": [{"Value": "10.0.0.5"}]},
                {"Name": "x.acme.io.", "Type": "A", "TTL": 60, "ResourceRecords": [{"Value": "10.9.9.9"}]},
            ],
            "IsTruncated": False,
            "MaxItems": "300",
        },
        {"HostedZoneId": "/hostedzone/Z1"},
    )
    cw.add_response(
        "describe_alarms",
        {
            "MetricAlarms": [
                {
                    "AlarmName": "cpu-high",
                    "MetricName": "CPUUtilization",
                    "StateValue": "OK",
                    "ActionsEnabled": True,
                    "Dimensions": [{"Name": "InstanceId", "Value": "i-1"}],
                },
                {"AlarmName": "other", "Dimensions": [{"Name": "InstanceId", "Value": "i-9"}]},
            ]
        },
        {},
    )
    asg.add_response(
        "describe_auto_scaling_groups",
        {
            "AutoScalingGroups": [
                {
                    "AutoScalingGroupName": "api-asg",
                    "MinSize": 1,
                    "MaxSize": 3,
                    "DesiredCapacity": 2,
                    "DefaultCooldown": 300,
                    "AvailabilityZones": ["us-east-1a"],
                    "HealthCheckType": "EC2",
                    "CreatedTime": NOW,
                    "Instances": [
                        {
                            "InstanceId": "i-1",
                            "AvailabilityZone": "us-east-1a",
                            "LifecycleState": "InService",
                            "HealthStatus": "Healthy",
                            "ProtectedFromScaleIn": False,
                        }
                    ],
                }
            ]
        },
        {},
    )
    ec2.add_response(
        "describe_route_tables",
        {"RouteTables": []},
        {"Filters": [{"Name": "route.instance-id", "Values": ["i-1"]}]},
    )
    ec2.add_response(
        "describe_security_groups",
        {
            "SecurityGroups": [
                {
                    "GroupId": "sg-1",
                    "GroupName": "api",
                    "IpPermissions": [{"IpProtocol": "tcp", "UserIdGroupPairs": [{"GroupId": "sg-lb"}]}],
                }
            ]
        },
        {"GroupIds": ["sg-1"]},
    )
    ec2.add_response(
        "describe_security_groups",
        {"SecurityGroups": [{"GroupId": "sg-db", "GroupName": "db"}]},
        {"Filters": [{"Name": "ip-permission.group-id", "Values": ["sg-1"]}]},
    )

    deps = await _provider(stubs).get_network_dependencies("i-1", "us-east-1")
    assert deps["target_groups"][0]["load_balancer_names"] == ["checkout"]
    assert deps["target_groups"][0]["request_count_30d"] == 1200
    assert {r["name"] for r in deps["route53_records"]} == {"api.acme.io", "int.acme.io"}
    assert [a["alarm_name"] for a in deps["cloudwatch_alarms"]] == ["cpu-high"]
    assert deps["autoscaling_groups"][0]["desired_capacity"] == 2
    assert deps["security_groups"][0] == {
        "group_id": "sg-1",
        "group_name": "api",
        "inbound_from_groups": ["sg-lb"],
        "referenced_by_groups": ["sg-db"],
    }
    assert deps["network_interfaces"][0]["eni_id"] == "eni-1"


def test_is_retryable_classification() -> None:
    from botocore.exceptions import ClientError, EndpointConnectionError

    assert is_retryable(EndpointConnectionError(endpoint_url="https://x"))
    assert is_retryable(ClientError({"Error": {"Code": "Throttling"}}, "Op"))
    assert not is_retryable(
        ClientError({"Error": {"Code": "AccessDenied"}, "ResponseMetadata": {"HTTPStatusCode": 403}}, "Op")
    )
