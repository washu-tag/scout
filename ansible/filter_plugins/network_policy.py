#!/usr/bin/env python3
"""IPv4 helpers for NetworkPolicy ``ipBlock`` rules.

``ipv4_cidrs`` turns addresses or subnets into CIDRs, rejecting anything else
(hostnames, IPv6). ``cidrs_within`` keeps those strictly inside a CIDR, since
Kubernetes rejects an ``ipBlock.except`` entry that isn't. ``cidr_covered`` says
whether a CIDR lies inside any of a list. ``host_ipv4_cidrs`` reads a host's own
addresses from ``ip -4 -o addr show scope global``.
"""

import ipaddress

from ansible.errors import AnsibleFilterError


def ipv4_cidrs(values):
    """Return each IPv4 address or subnet as a CIDR, e.g. '10.0.0.5' -> '10.0.0.5/32'."""
    if isinstance(values, str):
        values = [values]
    cidrs = []
    for value in values:
        try:
            network = ipaddress.IPv4Network(str(value).strip(), strict=False)
        except ValueError:
            raise AnsibleFilterError(f"'{value}' is not an IPv4 address or subnet")
        if str(network) not in cidrs:
            cidrs.append(str(network))
    return cidrs


def cidrs_within(cidrs, cidr):
    """Return the CIDRs in ``cidrs`` strictly inside ``cidr``."""
    outer = ipaddress.IPv4Network(cidr, strict=False)
    return [
        c
        for c in ipv4_cidrs(cidrs)
        if ipaddress.IPv4Network(c).subnet_of(outer)
        and ipaddress.IPv4Network(c) != outer
    ]


def cidr_covered(cidr, cidrs):
    """Return whether ``cidr`` lies inside any of ``cidrs``."""
    inner = ipaddress.IPv4Network(ipv4_cidrs(cidr)[0])
    return any(inner.subnet_of(ipaddress.IPv4Network(c)) for c in ipv4_cidrs(cidrs))


def host_ipv4_cidrs(ip_output, ignore_cidrs=()):
    """Return the addresses in ``ip -4 -o addr`` output as /32 CIDRs, except those
    inside ``ignore_cidrs`` (e.g. Kubernetes pod and service networks)."""
    ignored = [ipaddress.IPv4Network(c, strict=False) for c in ignore_cidrs]
    cidrs = []
    for line in str(ip_output).splitlines():
        fields = line.split()
        if "inet" not in fields:
            continue
        address = ipaddress.IPv4Interface(fields[fields.index("inet") + 1]).ip
        if address.is_loopback or any(address in net for net in ignored):
            continue
        if f"{address}/32" not in cidrs:
            cidrs.append(f"{address}/32")
    return cidrs


class FilterModule(object):
    """Ansible filter plugin class."""

    def filters(self):
        return {
            "ipv4_cidrs": ipv4_cidrs,
            "cidrs_within": cidrs_within,
            "cidr_covered": cidr_covered,
            "host_ipv4_cidrs": host_ipv4_cidrs,
        }
