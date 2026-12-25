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


def build(site, repo):
    """Reuse the four completed builds; never fetch or merge categories by name."""
    site = Path(site)
    dest = site / 'combined'
    dest.mkdir()
    output = site.parent / 'combined-release'
    output.mkdir()
    main = json.loads((site / 'build.json').read_bytes())
    catalogs = {'tachyon': main}
    for source in SOURCES[1:]:
        catalogs[source] = json.loads((site / source / 'catalog.json').read_bytes())
    catalog = {'project': 'combined', 'categories': {}, 'data': {}, 'files': {},
               'checked_at': main['checked_at'], 'source_date': main['checked_at'],
               'source_versions': {s: {'version': c.get('tag', c.get('id')),
                                      'date': c.get('source_date'),
                                      'stale': c.get('stale', False)}
                                   for s, c in catalogs.items()}}
    provenance = {}
    for kind in ('geosite', 'geoip'):
        bodies = []
        for source in SOURCES:
            if source == 'tachyon':
                data = gzip.decompress((site / main['data'][kind].removeprefix('./')).read_bytes())
                if hashlib.sha256(data).hexdigest() != main['files'][kind]['sha256']:
                    raise ValueError('Tachyon digest mismatch')
            elif source == 'roscomvpn':
                data = cached_source(site, 'roscomvpn', kind).read_bytes()
                if hashlib.sha256(data).hexdigest() != catalogs[source]['sha256'][kind + '.dat']:
                    raise ValueError('RoscomVPN digest mismatch')
            else:
                data = (site / source / (kind + '.dat')).read_bytes()
            provenance.setdefault(source, {})[kind] = hashlib.sha256(data).hexdigest()
            bodies.append((source, data))
        data, keys = join_dat(bodies)
        sha = hashlib.sha256(data).hexdigest()
        filename = kind + '.dat'
        (output / filename).write_bytes(data)
        (output / (filename + '.sha256')).write_text(sha + '  ' + filename + '\n', encoding='ascii')
        compressed = 'data/' + sha[:20] + '-' + kind + '.dat.gz'
        (dest / 'data').mkdir(exist_ok=True)
        (dest / compressed).write_bytes(gzip.compress(data, compresslevel=5, mtime=0))
        catalog['data'][kind] = compressed
        catalog['files'][kind] = {'name': filename, 'sha256': sha, 'size': len(data),
                                 'release': f'https://github.com/{repo}/releases/download/{TAG}/{filename}'}
        categories = {}
        for source in SOURCES:
            original = catalogs[source]['categories'][kind]
            if isinstance(original, list):
                original = {x['id'].lower(): x for x in original}
            for key, info in original.items():
                target = source + '_' + key.lower()
                item = dict(info)
                title = info.get('title')
                item['title'] = source + ' · ' + (title or key)
                item['origin'] = source
                if source != 'tachyon':
                    item['sources'] = dict(info.get('files', {}))
                    item['routeHint'] = info.get('route_hint')
                def link(path):
                    return path if path.startswith(('https://', 'http://')) else (
                        '../' + (source + '/' if source != 'tachyon' else '') + path.removeprefix('./'))
                item['sources'] = {fmt: link(path) for fmt, path in item.get('sources', {}).items()}
                if info.get('pages'):
                    item['pages'] = {**info['pages'], 'path': link(info['pages']['path'])}
                categories[target] = item
        if set(keys) != set(categories):
            raise ValueError('Combined index differs from DAT categories')
        catalog['categories'][kind] = categories
    catalog['id'] = hashlib.sha256(json.dumps(provenance, sort_keys=True).encode()).hexdigest()[:20]
    catalog['tag'] = catalog['id']
    (dest / 'catalog.json').write_text(json.dumps(catalog, ensure_ascii=False, separators=(',', ':')) + '\n')
    notice = {'sources': catalog['source_versions'], 'sha256': provenance,
              'repositories': {'tachyon': 'https://github.com/Dushnilin/tachyon-lists',
                               'runetfreedom': 'https://github.com/runetfreedom/russia-v2ray-rules-dat',
                               'loyalsoldier': 'https://github.com/Loyalsoldier/v2ray-rules-dat',
                               'roscomvpn': ['https://github.com/hydraponique/roscomvpn-geosite',
                                            'https://github.com/hydraponique/roscomvpn-geoip']},
              'description': 'Only category identifiers are prefixed. Original rules and order are preserved.'}
    (output / 'Sources.json').write_text(json.dumps(notice, ensure_ascii=False, indent=2) + '\n')
    for source in SOURCES[1:]:
        license_file = site / source / 'LICENSE.txt'
        if license_file.exists():
            (output / (source + '-LICENSE.txt')).write_bytes(license_file.read_bytes())
    return output, catalog
