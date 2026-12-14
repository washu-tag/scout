#!/usr/bin/env python3
"""
Unit tests for the network_policy filter plugin.

Run from ansible/: pytest tests/unit/filter_plugins/test_network_policy.py -v
"""

import sys
from pathlib import Path

filter_plugins_path = Path(__file__).parent.parent.parent.parent / "filter_plugins"
sys.path.insert(0, str(filter_plugins_path))

import pytest
from ansible.errors import AnsibleFilterError
from network_policy import cidr_covered, cidrs_within, host_ipv4_cidrs, ipv4_cidrs


def test_ipv4_cidrs_normalizes_addresses_and_subnets():
    assert ipv4_cidrs(["10.0.0.5", "192.168.1.7/24", " 10.0.0.5/32 "]) == [
        "10.0.0.5/32",
        "192.168.1.0/24",
    ]


def test_ipv4_cidrs_accepts_a_single_string():
    assert ipv4_cidrs("128.252.217.126") == ["128.252.217.126/32"]


@pytest.mark.parametrize("value", ["staging.example.org", "2001:db8::1", ""])
def test_ipv4_cidrs_rejects_non_ipv4(value):
    with pytest.raises(AnsibleFilterError, match="not an IPv4"):
        ipv4_cidrs([value])


def test_cidrs_within_keeps_only_contained_cidrs():
    cidrs = ["10.27.107.145", "128.252.217.126", "172.16.0.0/12"]
    assert cidrs_within(cidrs, "10.0.0.0/8") == ["10.27.107.145/32"]
    assert cidrs_within(cidrs, "0.0.0.0/0") == [
        "10.27.107.145/32",
        "128.252.217.126/32",
        "172.16.0.0/12",
    ]
    assert cidrs_within(cidrs, "192.168.0.0/16") == []


def test_cidrs_within_excludes_the_cidr_itself():
    assert cidrs_within(["10.27.107.145/32", "10.27.107.0/24"], "10.27.107.0/24") == [
        "10.27.107.145/32"
    ]


def test_cidr_covered():
    staging = ["10.27.107.145", "128.252.217.126"]
    assert cidr_covered("10.27.107.145/32", staging)
    assert cidr_covered("128.252.217.126", staging)
    assert not cidr_covered("10.27.107.0/24", staging)


# `ip -4 -o addr show scope global` on a staging node running k3s and Tailscale.
STAGING_IP_ADDR = """\
2: eth0    inet 10.27.107.143/24 brd 10.27.107.255 scope global noprefixroute eth0\\       valid_lft forever preferred_lft forever
3: tailscale0    inet 100.65.8.60/32 scope global tailscale0\\       valid_lft forever preferred_lft forever
4: flannel.1    inet 10.42.0.0/32 scope global flannel.1\\       valid_lft forever preferred_lft forever
5: cni0    inet 10.42.0.1/24 brd 10.42.0.255 scope global cni0\\       valid_lft forever preferred_lft forever
"""


def test_host_ipv4_cidrs_skips_kubernetes_networks():
    assert host_ipv4_cidrs(STAGING_IP_ADDR, ["10.42.0.0/16", "10.43.0.0/16"]) == [
        "10.27.107.143/32",
        "100.65.8.60/32",
    ]


def test_host_ipv4_cidrs_without_ignores_keeps_every_address():
    assert len(host_ipv4_cidrs(STAGING_IP_ADDR)) == 4
    assert host_ipv4_cidrs("") == []
