"""Build the statically hosted releases on a GitHub Actions runner."""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import httpx


ROOT = Path(__file__).resolve().parent
REPOS = {
    'runetfreedom': 'runetfreedom/russia-v2ray-rules-dat',
    'loyalsoldier': 'Loyalsoldier/v2ray-rules-dat',
}
DOMAIN_KEYS = {'full': 'domain', 'suffix': 'domain_suffix', 'keyword': 'domain_keyword', 'regex': 'domain_regex'}


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')


def convert(command, output):
    result = subprocess.run(command, timeout=180, capture_output=True)
    if result.returncode:
        raise ValueError(f'{output.name}: {result.stderr.decode(errors="replace").strip()}')
    if output.stat().st_size == 0:
        raise ValueError(f'empty output: {output}')


def export_category(item, kind, site):
    name = item['id'].lower()
    if not re.fullmatch(r'[a-z0-9_.!@-]+', name) or name in ('.', '..'):
        raise ValueError(f'invalid category: {name}')
    folder = site / kind
    files = {}
    values = {}
    for row in item['entries']:
        values.setdefault(row['type'], set()).add(row['value'])
    if item.get('inverse') or not values:
        return {'id': name, 'count': len(item['entries']), 'files': files,
                'note': 'Инвертированный GeoIP' if item.get('inverse') else 'Пустая категория'}

    text = folder / (name + '.lst')
    if kind == 'geoip':
        cidrs = sorted({str(ipaddress.ip_network(value, strict=False)) for value in values['cidr']})
        rules = {'ip_cidr': cidrs}
        lines = cidrs
        mrs_mode = 'ipcidr'
    else:
        rules = {DOMAIN_KEYS[key]: sorted(entries) for key, entries in values.items()}
        lines = sorted({(key + ':' if key != 'suffix' else '') + value
                        for key, entries in values.items() for value in entries})
        mrs_mode = 'domain'
    text.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    files['lst'] = f'{kind}/{text.name}'

    source = folder / (name + '.json')
    write_json(source, {'version': 3, 'rules': [rules]})
    files['json'] = f'{kind}/{source.name}'
    srs = source.with_suffix('.srs')
    convert(['sing-box', 'rule-set', 'compile', str(source), '-o', str(srs)], srs)
    files['srs'] = f'{kind}/{srs.name}'

    if kind == 'geoip' or (set(values) <= {'full', 'suffix'} and all(
            re.fullmatch(r'[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*', value)
            for entries in values.values() for value in entries)):
        mrs = source.with_suffix('.mrs')
        mrs_input = site.parent / 'mrs-input.txt'
        if kind == 'geoip':
            mrs_input.write_text('\n'.join(cidrs) + '\n', encoding='utf-8')
        else:
            domains = sorted(set(values.get('full', ())) | {'+.' + value for value in values.get('suffix', ())})
            mrs_input.write_text('\n'.join(domains) + '\n', encoding='utf-8')
        convert(['mihomo', 'convert-ruleset', mrs_mode, 'text', str(mrs_input), str(mrs)], mrs)
        files['mrs'] = f'{kind}/{mrs.name}'
    return {'id': name, 'count': len(item['entries']), 'files': files}


def published_manifest(name):
    repo = os.environ.get('GITHUB_REPOSITORY')
    if not repo or os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch':
        return {}
    owner, repository = repo.split('/')
    try:
        response = httpx.get(f'https://{owner}.github.io/{repository}/{name}',
                             headers={'Cache-Control': 'no-cache'}, follow_redirects=True, timeout=15)
        if response.status_code == 200:
            return response.json()
    except (httpx.HTTPError, ValueError):
        pass
    return {}


def export_upstream(project, site):
    from dat_reader import read_dat

    repo = REPOS[project]
    with httpx.Client(timeout=120, follow_redirects=True) as client:
        response = client.get(f'https://api.github.com/repos/{repo}/releases/latest')
        response.raise_for_status()
        release = response.json()
        assets = {asset['name']: asset for asset in release['assets']}
        fingerprint = {f'{kind}.dat': [assets[f'{kind}.dat'][key] for key in ('id', 'updated_at', 'size')]
                       for kind in ('geosite', 'geoip')}
        if published_manifest('catalog.json').get('assets') == fingerprint:
            print('Source DAT assets unchanged')
            return False
        catalog = {'project': project, 'release': release['html_url'], 'tag': release['tag_name'],
                   'assets': fingerprint, 'categories': {}}
        license_response = client.get(f'https://api.github.com/repos/{repo}/license',
                                      headers={'Accept': 'application/vnd.github.raw+json'})
        license_response.raise_for_status()
        (site / 'LICENSE.txt').write_bytes(license_response.content)
        for kind in ('geosite', 'geoip'):
            name = kind + '.dat'
            asset = assets[name]
            response = client.get(asset['browser_download_url'])
            response.raise_for_status()
            body = response.content
            if len(body) != asset['size'] or (asset.get('digest') and
                    asset['digest'] != 'sha256:' + hashlib.sha256(body).hexdigest()):
                raise ValueError(f'upstream asset mismatch: {name}')
            dat = site / name
            dat.write_bytes(body)
            (site / kind).mkdir()
            catalog['categories'][kind] = [export_category(item, kind, site) for item in read_dat(dat, kind)]
    write_json(site / 'catalog.json', catalog)
    shutil.copyfile(ROOT / 'static' / 'export-catalog.html', site / 'index.html')
    return True


def export_tachyon(site, repo):
    os.environ.setdefault('ADMIN_TOKEN', 'ci')
    os.environ['DATA_DIR'] = str(site.parent / 'tachyon-data')
    os.environ['SINGBOX_BIN'] = 'sing-box'
    import app
    import viewer_publish
    from github_sync import FILES, MARKER, GitHubService

    app.update()
    if app.state.get('error'):
        raise RuntimeError(app.state['error'])
    meta = app.current()
    source = app.version_path(meta['id'])
    for name, body in viewer_publish.prepare(source, meta, repo).items():
        target = site / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)

    output = site.parent / 'release'
    output.mkdir()
    for kind in ('geosite', 'geoip'):
        original = kind + '.dat'
        name = app.export_name(original)
        shutil.copyfile(source / original, output / name)
        (output / (name + '.sha256')).write_text(f'{meta["files"][original]["sha256"]}  {name}\n', encoding='ascii')
    notes = f'Tachyon DAT\n\nBuild: {meta["id"]}\nUpstream: {meta.get("generated_at")}\n'
    (output / FILES[-1]).write_text(notes, encoding='utf-8')

    class ActionsGitHub(GitHubService):
        def token(self):
            return os.environ['GH_TOKEN']

    service = ActionsGitHub(site.parent / 'github')
    with service.client() as client:
        response = client.get(f'/repos/{repo}/releases/tags/tachyon-dat')
        remote_assets = {asset['name']: asset.get('digest') for asset in response.json().get('assets', [])} if response.status_code == 200 else {}
    same_dat = all(remote_assets.get(app.export_name(kind + '.dat')) ==
                   'sha256:' + meta['files'][kind + '.dat']['sha256'] for kind in ('geosite', 'geoip'))
    if same_dat and published_manifest('build.json').get('id') == meta['id']:
        print('Tachyon DAT assets unchanged')
        return False
    if not same_dat:
        # Installation tokens omit the user-specific permissions object.
        service.publish_files(repo, output, MARKER + '\n' + notes, check_push=False)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', choices=(*REPOS, 'tachyon'))
    parser.add_argument('site', type=Path)
    args = parser.parse_args()
    site = args.site.resolve()
    site.mkdir(parents=True)
    changed = (export_tachyon(site, os.environ['GITHUB_REPOSITORY']) if args.project == 'tachyon'
               else export_upstream(args.project, site))
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            output.write(f'changed={str(changed).lower()}\n')
    if not changed:
        return
    (site / '.nojekyll').touch()
    size = sum(path.stat().st_size for path in site.rglob('*') if path.is_file())
    if size >= 1_000_000_000:
        raise ValueError(f'Pages artifact exceeds 1 GB: {size}')
    print(f'{args.project}: Pages artifact {size:,} bytes', flush=True)


if __name__ == '__main__':
    main()
