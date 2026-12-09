#!/usr/bin/env python3
"""IPv4 helpers for NetworkPolicy ``ipBlock`` rules.

``ipv4_cidrs`` turns addresses or subnets into CIDRs, rejecting anything else
(hostnames, IPv6). ``cidrs_within`` keeps those strictly inside a CIDR, since
Kubernetes rejects an ``ipBlock.except`` entry that isn't. ``cidr_covered`` says
whether a CIDR lies inside any of a list.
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


class FilterModule(object):
    """Ansible filter plugin class."""

    def filters(self):
        return {
            "ipv4_cidrs": ipv4_cidrs,
            "cidrs_within": cidrs_within,
            "cidr_covered": cidr_covered,
        }
