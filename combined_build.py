"""Build separate DATs by renaming category identifiers, preserving every other byte."""
from __future__ import annotations
import gzip
import hashlib
import json
from pathlib import Path
from dat_reader import _varint

SOURCES = ('tachyon', 'runetfreedom', 'loyalsoldier', 'roscomvpn')
TAG = 'combined-dat'
MARKER = '<!-- combined-dat-four-sources -->'


def varint(value):
    out = bytearray()
    while value > 127:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def field(number, data):
    return varint(number * 8 + 2) + varint(len(data)) + data


def chunks(body):
    pos = 0
    while pos < len(body):
        start = pos
        key, pos = _varint(body, pos)
        wire = key & 7
        if wire == 2:
            size, pos = _varint(body, pos)
            end = pos + size
            if end > len(body):
                raise ValueError('Truncated protobuf')
            payload = body[pos:end]
            pos = end
        elif wire == 0:
            payload, pos = _varint(body, pos)
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
            payload, pos = body[pos:pos + size], pos + size
            if pos > len(body):
                raise ValueError('Truncated protobuf')
        else:
            raise ValueError('Unsupported protobuf')
        yield key >> 3, wire, payload, body[start:pos]


def rename(raw, source):
    parts, identifier = [], None
    for number, wire, value, encoded in chunks(raw):
        if number == 1 and wire == 2:
            if identifier is not None:
                raise ValueError('Duplicate category identifier')
            identifier = value.decode('utf-8')
            parts.append(field(1, (source.upper() + '_' + identifier).encode()))
        else:
            parts.append(encoded)
    if not identifier:
        raise ValueError('Missing category identifier')
    result = b''.join(parts)
    # Attributes, inverse_match, regex, unknown fields, duplicates and entry order stay intact.
    before = b''.join(e for n, w, v, e in chunks(raw) if not (n == 1 and w == 2))
    after = b''.join(e for n, w, v, e in chunks(result) if not (n == 1 and w == 2))
    if before != after:
        raise ValueError('Combined category content changed')
    return identifier.lower(), result


def join_dat(bodies):
    result, keys = bytearray(), []
    for source, body in bodies:
        if source not in SOURCES:
            raise ValueError('Unexpected source')
        for n, w, raw, encoded in chunks(body):
            if (n, w) != (1, 2):
                raise ValueError('Unexpected top-level DAT field')
            key, renamed = rename(raw, source)
            name = source + '_' + key
            if name in keys:
                raise ValueError('Duplicate combined category ' + name)
            keys.append(name)
            result.extend(field(1, renamed))
    return bytes(result), keys


def cached_source(site, source, kind):
    return Path(site).parent / ('combined-source-' + source + '-' + kind + '.dat')


def validate_dat(output):
    import os
    import shutil
    import subprocess
    import tempfile
    output = Path(output)
    with tempfile.TemporaryDirectory(prefix='combined-core-', dir=output.parent) as work:
        home = Path(work)
        for kind, name in [('geosite', 'GeoSite.dat'), ('geoip', 'GeoIP.dat')]:
            shutil.copyfile(output / (kind + '.dat'), home / name)
        config = home / 'config.yaml'
        config.write_text('mode: rule\ngeodata-mode: true\nrules:\n'
                          '  - GEOSITE,youtube,DIRECT\n'
                          '  - GEOSITE,ru_blocked_all,DIRECT\n'
                          '  - GEOIP,us,DIRECT,no-resolve\n'
                          '  - MATCH,DIRECT\n')
        result = subprocess.run(['mihomo', '-t', '-d', str(home.resolve()), '-f', str(config.resolve())],
                                capture_output=True, timeout=180)
        if result.returncode:
            raise ValueError('Mihomo rejected unified DAT: ' +
                             (result.stdout + result.stderr).decode(errors='replace')[-3000:])
        print('Mihomo accepted unified DAT', flush=True)


def build(site, repo):
    """Build the fifth project as a symmetric union, with its own categories and exports."""
    from unified_merge import categories as merge_categories, POLICY
    from dat_reader import _site, _ip
    from online_build import export_category, write_category_pages

    site = Path(site)
    dest = site / 'combined'
    dest.mkdir()
    output = site.parent / 'combined-release'
    output.mkdir()
    main = json.loads((site / 'build.json').read_bytes())
    from category_metadata import recommendation, reference_actions
    route_reference = reference_actions(main)
    catalogs = {'tachyon': main}
    for source in SOURCES[1:]:
        catalogs[source] = json.loads((site / source / 'catalog.json').read_bytes())
    catalog = {'project': 'combined', 'categories': {}, 'mapping': {}, 'data': {}, 'files': {},
               'checked_at': main['checked_at'], 'source_date': main['checked_at'],
               'mode': 'union', 'policy_version': POLICY['version'],
               'stale': any(c.get('stale') for c in catalogs.values()),
               'source_versions': {s: {'version': c.get('tag', c.get('id')),
                                      'date': c.get('source_date'),
                                      'stale': c.get('stale', False)}
                                   for s, c in catalogs.items()},
               'statistics': {}}
    provenance = {}
    report = {}
    for kind in ('geosite', 'geoip'):
        bodies = []
        original_metadata = {}
        for source in SOURCES:
            if source == 'tachyon':
                data = gzip.decompress((site / main['data'][kind].removeprefix('./')).read_bytes())
                if hashlib.sha256(data).hexdigest() != main['files'][kind]['sha256']:
                    raise ValueError('Tachyon digest mismatch')
            elif source == 'roscomvpn':
                data = cached_source(site, source, kind).read_bytes()
                if hashlib.sha256(data).hexdigest() != catalogs[source]['sha256'][kind + '.dat']:
                    raise ValueError('RoscomVPN digest mismatch')
            else:
                data = (site / source / (kind + '.dat')).read_bytes()
            provenance.setdefault(source, {})[kind] = hashlib.sha256(data).hexdigest()
            bodies.append((source, data))
            items = catalogs[source]['categories'][kind]
            if isinstance(items, list):
                items = {x['id'].lower(): x for x in items}
            for key, info in items.items():
                original_metadata[source, key.lower()] = info
        filename = kind + '.dat'
        categories, mapping, detail = {}, {}, {}
        (dest / kind).mkdir()
        totals = {'input_categories': len(original_metadata), 'output_categories': 0,
                  'input_bytes': sum(len(body) for _, body in bodies),
                  'input_rules': 0, 'exact_duplicates': 0, 'covered_rules': 0, 'output_rules': 0}
        version = hashlib.sha256(json.dumps(provenance, sort_keys=True).encode()).hexdigest()[:20]
        for key, raw, members, stats in merge_categories(kind, bodies):
            with (output / filename).open('ab') as stream:
                stream.write(field(1, raw))
            item = _site(raw) if kind == 'geosite' else _ip(raw)
            item['id'] = key
            if len(item['entries']) != stats['output_rules']:
                raise ValueError('Unified DAT count mismatch')
            info = export_category(item, kind, dest)
            info.pop('id', None)
            info['sources'] = info.pop('files', {})
            info['pages'] = write_category_pages(dest, kind, item, hashlib.sha256(raw).hexdigest()[:20])
            origins = [{'project': source, 'category': name, 'count': original_metadata[source, name]['count']}
                       for source, name in members]
            if len(origins) != len({(x['project'], x['category']) for x in origins}):
                raise ValueError('Duplicate contribution')
            for source, name in members:
                mapping[source + '_' + name] = key
            descriptions = list(dict.fromkeys(original_metadata[p, n].get('title') for p, n in members
                                              if original_metadata[p, n].get('title')))
            title = POLICY['titles'].get(kind, {}).get(key)
            if not title:
                title = ' / '.join(descriptions[:2]) or key.replace('_', ' ')
            sources_label = ', '.join(dict.fromkeys(p for p, n in members))
            info.update(title=title, members=origins, origin_labels=list(dict.fromkeys(
                {'tachyon':'Tachyon','runetfreedom':'RunetFreedom','loyalsoldier':'Loyalsoldier','roscomvpn':'RoscomVPN'}[p]
                for p,n in members)))
            info['action'],info['routeHint']=recommendation(kind,key,route_reference)
            info['route_origin']='viewer-policy'
            categories[key] = info
            detail[key] = {'members': origins, **stats}
            for field_name in ('input_rules', 'exact_duplicates', 'covered_rules', 'output_rules'):
                totals[field_name] += stats[field_name]
        if len(mapping) != len(original_metadata):
            raise ValueError('Some source categories were lost')
        if totals['input_rules'] != sum(info['count'] for info in original_metadata.values()):
            raise ValueError('Input record counts differ from source manifests')
        data = (output / filename).read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        totals.update(output_categories=len(categories), output_bytes=len(data))
        catalog['statistics'][kind] = totals
        report[kind] = detail
        (output / (filename + '.sha256')).write_text(sha + '  ' + filename + '\n', encoding='ascii')
        compressed = 'data/' + sha[:20] + '-' + kind + '.dat.gz'
        (dest / 'data').mkdir(exist_ok=True)
        (dest / compressed).write_bytes(gzip.compress(data, compresslevel=5, mtime=0))
        catalog['data'][kind] = compressed
        catalog['files'][kind] = {'name': filename, 'sha256': sha, 'size': len(data),
                                 'release': f'https://github.com/{repo}/releases/download/{TAG}/{filename}'}
        catalog['categories'][kind] = categories
        catalog['mapping'][kind] = mapping
        print(f'Unified {kind}: {totals}', flush=True)
    identity = {'inputs': provenance, 'policy': POLICY, 'mode': 'union-v1',
                'outputs': {kind: info['sha256'] for kind, info in catalog['files'].items()}}
    catalog['id'] = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
    catalog['tag'] = catalog['id']
    (dest / 'catalog.json').write_text(json.dumps(catalog, ensure_ascii=False, separators=(',', ':')) + '\n')
    notice = {'sources': catalog['source_versions'], 'sha256': provenance,
              'statistics': catalog['statistics'], 'policy': POLICY,
              'description': 'Symmetric union of four sources. No source has priority. Source-specific exclusions do not remove other contributions.'}
    (output / 'Sources.json').write_text(json.dumps(notice, ensure_ascii=False, indent=2) + '\n')
    (output / 'CategoryMapping.json').write_text(json.dumps(catalog['mapping'], ensure_ascii=False) + '\n')
    (output / 'DeduplicationReport.json').write_text(json.dumps(report, ensure_ascii=False) + '\n')
    for source in SOURCES[1:]:
        license_file = site / source / 'LICENSE.txt'
        if license_file.exists():
            (output / (source + '-LICENSE.txt')).write_bytes(license_file.read_bytes())
    return output, catalog
