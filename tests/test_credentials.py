"""A reply that hands out a credential is never saved in a recording."""

import json
from typing import Any

import httpx2
import pytest

from test_record_lines import Server, Sink, fetch, gated, no_scrimmage_error, sink, web

__all__ = ["no_scrimmage_error", "sink", "web"]  # the fixtures, used by name

VAULT_REPLY = {
    "request_id": "1",
    "lease_id": "",
    "renewable": False,
    "lease_duration": 0,
    "data": {"data": {"password": "x"}},
}


def recorded_requests(web: Sink) -> list[dict[str, Any]]:
    return [line["recorded"] for line in web.calls() if line["kind"] == "http"]


def test_a_credential_request_is_never_saved_inside_a_tool_or_out(web: Sink) -> None:
    def get_token(name: str) -> str:
        return fetch("https://sts.amazonaws.com/")

    gated(get_token)(name="a")
    fetch("https://sts.amazonaws.com/")
    in_tool, outside = [line for line in web.calls() if line["kind"] == "http"]
    assert "parent" in in_tool
    assert "parent" not in outside
    refusal = {"code": "credential", "why": "a request to AWS STS is never recorded"}
    assert in_tool["recorded"] == outside["recorded"] == refusal


@pytest.mark.parametrize(
    ("url", "service"),
    [
        ("https://sts.us-east-1.amazonaws.com/", "AWS STS"),
        ("https://sts.amazonaws.com.cn/", "AWS STS"),
        ("https://secretsmanager.us-east-1.amazonaws.com/", "AWS Secrets Manager"),
        ("https://secretsmanager-fips.us-east-1.amazonaws.com/", "AWS Secrets Manager"),
        ("https://ssm.eu-west-1.amazonaws.com/", "AWS Systems Manager Parameter Store"),
        ("https://kms.cn-north-1.amazonaws.com.cn/", "AWS KMS"),
        ("http://169.254.169.254/latest/api/token", "EC2 instance metadata"),
        ("http://[fd00:ec2::254]/latest/meta-data/", "EC2 instance metadata over IPv6"),
        ("http://169.254.170.2/v2/credentials/1", "ECS task metadata"),
        ("http://169.254.170.23/v1/credentials", "EKS Pod Identity"),
        ("http://[fd00:ec2::23]/v1/credentials", "EKS Pod Identity over IPv6"),
        ("http://metadata.google.internal/computeMetadata/v1/", "Google Cloud metadata"),
        ("http://metadata/computeMetadata/v1/", "Google Cloud metadata"),
        ("https://oauth2.googleapis.com/revoke", "Google OAuth"),
        ("https://sts.googleapis.com/v1/x", "Google STS"),
        ("https://secretmanager.googleapis.com/v1/projects/p/secrets/s", "Google Secret Manager"),
        ("https://login.microsoftonline.com/t/oauth2/v2.0/x", "Microsoft Entra ID"),
        ("https://keys.vault.azure.net/secrets/db", "Azure Key Vault"),
        ("https://keys.vault.azure.cn/secrets/db", "Azure Key Vault"),
        ("https://keys.vault.usgovcloudapi.net/secrets/db", "Azure Key Vault"),
        ("https://token.actions.githubusercontent.com/", "GitHub Actions OIDC tokens"),
        # Any host with one of these paths, most of them HashiCorp Vault's.
        ("https://vault.acme:8200/v1/secret/data/db", "(/v1/secret/*)"),
        ("https://vault.acme:8200/v1/auth/token/lookup-self", "(/v1/auth/*)"),
        ("https://vault.acme:8200/v1/sys/seal-status", "(/v1/sys/*)"),
        ("https://vault.acme:8200/v1/identity/entity", "(/v1/identity/*)"),
        ("https://vault.acme:8200/v1/kv/data/db", "(/v1/*/data/*)"),
        ("https://vault.acme:8200/v1/database/creds/app", "(/v1/*/creds/*)"),
        ("https://login.acme.internal/oauth2/v2.0/token", "(*/token)"),
        ("https://github.com/login/oauth/access_token", "(*/login/oauth/access_token)"),
    ],
)
def test_each_credential_service_is_known(web: Sink, url: str, service: str) -> None:
    fetch(url)
    (recorded,) = recorded_requests(web)
    assert recorded["code"] == "credential"
    assert f"{service} is never recorded" in recorded["why"]


@pytest.mark.parametrize(
    "url",
    [
        "http://METADATA.GOOGLE.INTERNAL/computeMetadata/v1/",
        "http://metadata.google.internal./computeMetadata/v1/",
        "http://169.254.169.254:80/latest/",
        "http://2852039166/latest/",  # 169.254.169.254 as one number
        "http://0xa9fea9fe/latest/",
        "http://[fd00:ec2:0::254]/latest/",
        "http://[FD00:EC2::254]/latest/",
        "https://vault.acme:8200/v1/%73ecret/data",
        "https://vault.acme:8200//v1/secret/db",
        "https://login.acme.com/oauth/token/",
    ],
)
def test_every_spelling_of_a_credential_endpoint_is_found(web: Sink, url: str) -> None:
    fetch(url)
    (recorded,) = recorded_requests(web)
    assert recorded["code"] == "credential"


@pytest.mark.parametrize(
    "url",
    [
        "https://s3.us-east-1.amazonaws.com/b/k",
        "http://169.254.169.25/x",
        "https://metadata.acme.internal/",
        "https://api.acme.internal/v1/orders",
        "https://api.acme.internal/tokens/list",
        "https://api.weather.acme/v1/stations/KSEA/data/latest",
        "https://api.acme.internal/v1/shops/12/creds/list",
    ],
)
def test_an_ordinary_endpoint_is_not_a_credential_one(web: Sink, url: str) -> None:
    fetch(url)
    (recorded,) = recorded_requests(web)
    assert "code" not in recorded


def test_a_vault_secret_at_an_unknown_path_is_found_by_its_token_header(web: Sink) -> None:
    with httpx2.Client(transport=httpx2.MockTransport(Server())) as client:
        client.get("https://vault.acme.internal/v1/team/kv/data/db", headers={"X-Vault-Token": "s"})
    (recorded,) = recorded_requests(web)
    assert recorded["code"] == "credential"
    assert "Vault's API, as its token header says" in recorded["why"]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (json.dumps(VAULT_REPLY), "credential"),
        ('{"lease_id": "x", "other": 1}', None),
        ("not json lease_id", None),
    ],
)
def test_a_reply_in_vaults_format_is_never_saved_whatever_its_path(
    web: Sink, body: str, code: str | None
) -> None:
    fetch("https://proxy.acme.internal/team/kv/db", lambda _: httpx2.Response(200, text=body))
    (recorded,) = recorded_requests(web)
    assert recorded.get("code") == code
