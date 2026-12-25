"""Symmetric, type-aware union and reduction of DAT category rules."""
from collections import defaultdict
import hashlib
import ipaddress
import json
from pathlib import Path
from combined_build import chunks, field, varint

POLICY = json.loads((Path(__file__).parent / 'combined-policy.json').read_text(encoding='utf-8-sig'))


def canonical(kind, source, name):
    key = name.lower().replace('-', '_')
    aliases = POLICY['aliases'].get(kind, {})
    key = aliases.get(source, {}).get(key, key)
    return aliases.get('*', {}).get(key, key)


def scalar(n, value):
    return varint(n * 8) + varint(value)


def metadata(raw, kind):
    others, inverse = [], False
    for n, w, v, e in chunks(raw):
        if kind == 'geoip' and n == 3 and w == 0:
            inverse = bool(v)
        elif n not in (1, 2):
            others.append(e)
    return (scalar(3, 1) if inverse else b'') + b''.join(others)


def domain(raw):
    dtype, value, extras = 0, None, []
    for n, w, v, e in chunks(raw):
        if (n, w) == (1, 0):
            dtype = v
        elif (n, w) == (2, 2):
            value = v
        else:
            extras.append(e)
    if value is None:
        raise ValueError('Missing domain value')
    # Preserve attributes and unknown fields. Different attribute sets stay separate.
    return dtype, value, b''.join(extras)


def domain_reduce(raws):
    records, input_count = set(), 0
    for raw in raws:
        for n, w, v, encoded in chunks(raw):
            if (n, w) == (2, 2):
                records.add(domain(v))
                input_count += 1
    suffixes = defaultdict(set)
    for dtype, value, extra in records:
        if dtype == 2:
            suffixes[extra].add(value)
    output = []
    removed = 0
    for dtype, value, extra in sorted(records):
        if dtype in (2, 3):
            parts = value.split(b'.')
            candidates = ([value] if dtype == 3 else []) + [
                b'.'.join(parts[i:]) for i in range(1, len(parts))]
            if any(parent in suffixes[extra] for parent in candidates):
                removed += 1
                continue
        encoded = (scalar(1, dtype) if dtype else b'') + field(2, value) + extra
        output.append(field(2, encoded))
    return output, {'input_rules': input_count, 'exact_duplicates': input_count-len(records),
                    'covered_rules': removed, 'output_rules': len(output)}


def network(raw):
    packed, bits, extras = None, 0, []
    for n, w, v, e in chunks(raw):
        if (n, w) == (1, 2):
            packed = v
        elif (n, w) == (2, 0):
            bits = v
        else:
            extras.append(e)
    if packed is None:
        raise ValueError('Missing CIDR address')
    net = ipaddress.ip_network((ipaddress.ip_address(packed), bits), strict=False)
    return net, b''.join(extras)


def ranges(networks):
    out = []
    for net in sorted(networks, key=lambda n: (n.version, int(n.network_address), n.prefixlen)):
        pair = [net.version, int(net.network_address), int(net.broadcast_address)]
        if out and out[-1][0] == pair[0] and pair[1] <= out[-1][2]+1:
            out[-1][2] = max(out[-1][2], pair[2])
        else:
            out.append(pair)
    return out


def ip_reduce(raws):
    groups, total = defaultdict(set), 0
    for raw in raws:
        for n, w, v, e in chunks(raw):
            if (n, w) == (2, 2):
                net, extra = network(v)
                groups[net.version, extra].add(net)
                total += 1
    output = []
    unique = sum(len(v) for v in groups.values())
    for (version, extra), nets in sorted(groups.items()):
        reduced = list(ipaddress.collapse_addresses(nets))
        if ranges(nets) != ranges(reduced):
            raise ValueError('IP coverage changed during reduction')
        for net in reduced:
            rule = field(1, net.network_address.packed) + scalar(2, net.prefixlen) + extra
            output.append(field(2, rule))
    return output, {'input_rules': total, 'exact_duplicates': total-unique,
                    'covered_rules': unique-len(output), 'output_rules': len(output)}


def collect(kind, bodies):
    groups = defaultdict(list)
    identities = set()
    for source, body in bodies:
        for n, w, raw, encoded in chunks(body):
            if (n, w) != (1, 2):
                raise ValueError('Unexpected DAT field')
            name = next((v.decode('utf-8').lower() for n, w, v, e in chunks(raw) if (n,w)==(1,2)), None)
            if not name or (source, name) in identities:
                raise ValueError('Duplicate or absent category')
            identities.add((source, name))
            groups[canonical(kind, source, name), metadata(raw, kind)].append((source, name, raw))
    return groups


def categories(kind, bodies):
    groups = collect(kind, bodies)
    used = set()
    for (key, meta), items in sorted(groups.items()):
        variants = [m for name, m in groups if name == key]
        if len(variants) > 1 and meta:
            key += '_inverse' if meta == scalar(3,1) else '_variant_' + hashlib.sha256(meta).hexdigest()[:10]
        if key in used:
            raise ValueError('Conflicting unified category ' + key)
        used.add(key)
        if kind == 'geosite':
            entries, stats = domain_reduce([raw for _,_,raw in items])
        else:
            entries, stats = ip_reduce([raw for _,_,raw in items])
        raw = field(1, key.upper().encode()) + meta + b''.join(entries)
        yield key, raw, [(source, name) for source, name, _ in items], stats
