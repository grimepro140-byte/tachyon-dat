"""Publish a read-only view of the exact DAT bytes in a build."""
import base64
import gzip
import hashlib
import json
import re


BRANCH = 'gh-pages'


def prepare(source, meta, repo):
    import app
    from github_sync import TAG, validate_repo

    validate_repo(repo)
    if not re.fullmatch(r'[0-9a-f]{20}', meta['id']):
        raise ValueError('Некорректный идентификатор сборки')
    assets = {path.name: path.read_bytes() for path in
              (app.APP_DIR / 'static' / 'viewer').iterdir() if path.is_file()}
    assets['.nojekyll'] = b''
    manifest = {'id': meta['id'], 'imported_at': meta['imported_at'], 'source_date': meta.get('generated_at'),
                'data': {}, 'files': {}, 'categories': {}}
    for kind in ('geosite', 'geoip'):
        original = kind + '.dat'
        data = (source / original).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != meta['files'][original]['sha256']:
            raise ValueError(f'{original}: контрольная сумма сборки не совпала')
        name = app.export_name(original)
        filename = f'data/{meta["id"]}-{digest[:12]}-{kind}.gz'
        assets[filename] = gzip.compress(data, compresslevel=5, mtime=0)
        manifest['data'][kind] = './' + filename
        manifest['files'][kind] = {
            'name': name, 'sha256': digest,
            'release': f'https://github.com/{repo}/releases/download/{TAG}/{name}',
        }
        manifest['categories'][kind] = {
            row['id']: {'count': row['count'], 'title': row['title'],
                        'action': row['recommended_action'], 'sources': row['source_links']}
            for row in app.categories(meta['id'], kind)
        }
    assets['build.json'] = json.dumps(manifest, ensure_ascii=False, separators=(',', ':')).encode()
    return assets


def publish(service, repo, assets, *, enable=False):
    prefix = '/repos/' + repo
    ref = '/git/ref/heads/' + BRANCH
    checked = service.checked
    with service.client() as client:
        pages = client.get(prefix + '/pages')
        if pages.status_code == 404 and not enable:
            return False
        if pages.status_code != 404:
            source = checked(pages).get('source') or {}
            if source.get('branch') != BRANCH or source.get('path') != '/':
                raise RuntimeError('GitHub Pages уже использует другой источник')

        response = client.get(prefix + ref)
        existing = response.status_code != 404
        if existing:
            parent = checked(response)['object']['sha']
            previous = checked(client.get(prefix + '/contents/build.json', params={'ref': BRANCH}))
            previous_manifest = json.loads(base64.b64decode(previous['content']))
            old_data = {path.removeprefix('./') for path in previous_manifest['data'].values()}
            commit = checked(client.get(prefix + '/git/commits/' + parent))
            old_tree = checked(client.get(prefix + '/git/trees/' + commit['tree']['sha'],
                                          params={'recursive': '1'}))['tree']
        else:
            info = checked(client.get(prefix))
            parent = checked(client.get(prefix + '/git/ref/heads/' + info['default_branch']))['object']['sha']
            old_data, old_tree = set(), []

        tree = []
        for path, data in assets.items():
            sha = checked(client.post(prefix + '/git/blobs', json={
                'encoding': 'base64', 'content': base64.b64encode(data).decode('ascii'),
            }))['sha']
            tree.append({'path': path, 'mode': '100644', 'type': 'blob', 'sha': sha})
        # Keep one previous payload for tabs that loaded the previous manifest.
        for item in old_tree:
            if item['path'] in old_data and item['path'] not in assets:
                tree.append({key: item[key] for key in ('path', 'mode', 'type', 'sha')})
        result = checked(client.post(prefix + '/git/trees', json={'tree': tree}))
        if not existing or result['sha'] != commit['tree']['sha']:
            build_id = json.loads(assets['build.json'])['id']
            new_commit = checked(client.post(prefix + '/git/commits', json={
                'message': 'Publish Tachyon DAT Viewer ' + build_id,
                'tree': result['sha'], 'parents': [parent],
            }))
            if existing:
                checked(client.patch(prefix + '/git/refs/heads/' + BRANCH,
                                     json={'sha': new_commit['sha'], 'force': False}))
            else:
                checked(client.post(prefix + '/git/refs', json={
                    'ref': 'refs/heads/' + BRANCH, 'sha': new_commit['sha'],
                }))
        if pages.status_code == 404:
            checked(client.post(prefix + '/pages', json={'source': {'branch': BRANCH, 'path': '/'}}))
    return True
