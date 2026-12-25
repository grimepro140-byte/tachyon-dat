"""Build the statically hosted releases on a GitHub Actions runner."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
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


def write_category_pages(site, kind, item, version):
    count = len(item['entries'])
    if not count:
        return None
    size = 2000
    key = hashlib.sha256(item['id'].lower().encode()).hexdigest()[:20]
    folder = Path('category-pages') / version / kind / key
    (site / folder).mkdir(parents=True, exist_ok=True)
    for offset in range(0, count, size):
        values = [entry['value'] for entry in item['entries'][offset:offset + size]]
        if kind == 'geoip':
            for index, value in enumerate(values):
                address, bits = value.rsplit('/', 1)
                if ':' in address:
                    address = ':'.join(format(int(group, 16), 'x')
                                       for group in ipaddress.IPv6Address(address).exploded.split(':'))
                    values[index] = address + '/' + bits
        body = json.dumps(values, ensure_ascii=False, separators=(',', ':')).encode()
        (site / folder / f'{offset // size}.json.gz').write_bytes(gzip.compress(body, compresslevel=5, mtime=0))
    return {'path': folder.as_posix() + '/', 'size': size}


def convert(command, output):
    result = subprocess.run(command, timeout=180, capture_output=True)
    if result.returncode:
        raise ValueError(f'{output.name}: {result.stderr.decode(errors="replace").strip()}')
    if output.stat().st_size == 0:
        raise ValueError(f'empty output: {output}')


def export_mrs(name, kind, site, values, *, details=None):
    from mrs_format import plan
    lines, mode, info = plan(kind, values)
    if details is not None:
        details.update(info)
    if not lines:
        return None
    output = site / kind / (name + '.mrs')
    output.parent.mkdir(exist_ok=True)
    source = site / '.mrs-input.txt'
    try:
        source.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        convert(['mihomo', 'convert-ruleset', mode, 'text', str(source), str(output)], output)
    finally:
        source.unlink(missing_ok=True)
    return f'{kind}/{output.name}'


def export_category(item, kind, site, *, compile_rules=True):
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
    else:
        rules = {DOMAIN_KEYS[key]: sorted(entries) for key, entries in values.items()}
        lines = sorted({(key + ':' if key != 'suffix' else '') + value
                        for key, entries in values.items() for value in entries})
    text.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    files['lst'] = f'{kind}/{text.name}'

    source = folder / (name + '.json')
    write_json(source, {'version': 3, 'rules': [rules]})
    files['json'] = f'{kind}/{source.name}'
    if not compile_rules:
        return {'id': name, 'count': len(item['entries']), 'files': files}
    srs = source.with_suffix('.srs')
    convert(['sing-box', 'rule-set', 'compile', str(source), '-o', str(srs)], srs)
    files['srs'] = f'{kind}/{srs.name}'

    info = {}
    mrs = export_mrs(name, kind, site, values, details=info)
    result = {'id': name, 'count': len(item['entries']), 'files': files}
    if mrs:
        from mrs_format import notice
        files['mrs'] = mrs
        if info['partial']:
            result.update(mrs_info=info, mrs_note=notice(info))
    return result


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


def build_categories(site, catalog, kind, body):
    from dat_reader import read_dat

    name = kind + '.dat'
    dat = site / name
    dat.write_bytes(body)
    (site / kind).mkdir()
    version = hashlib.sha256(body).hexdigest()[:20]
    categories = []
    for item in read_dat(dat, kind):
        category = export_category(item, kind, site, compile_rules=catalog['project'] != 'roscomvpn')
        category['pages'] = write_category_pages(site, kind, item, version)
        if catalog['project'] in REPOS:
            from category_metadata import enrich
            enrich(catalog['project'], kind, category, item)
        categories.append(category)
    catalog['categories'][kind] = categories


# RoscomVPN HAPP/DEFAULT.JSON and HAPP/WHITELIST.JSON. Informational only.
ROSCOM_LABELS = {
    'geosite': {
        'apple': ('direct', 'Apple — сервисы iCloud, загрузка приложений и обновлений'),
        'category-ads': ('block', 'Рекламные серверы Mail.ru — ad.mail.ru и alt-ad.mail.ru'),
        'category-geoblock-ru': ('default', 'Зарубежные сервисы с региональными ограничениями для России'),
        'category-ru': ('direct', 'Российские сайты и сервисы — банки, порталы и онлайн-площадки'),
        'epicgames': ('direct', 'Epic Games — магазин, игровые сервисы и инфраструктура Unreal Engine'),
        'escapefromtarkov': ('direct', 'Escape from Tarkov — сайт игры, магазин и сервисы Battlestate Games'),
        'faceit': ('direct', 'FACEIT — соревновательная платформа и доставка контента'),
        'github': ('proxy', 'GitHub — репозитории, исходный код и загрузка файлов'),
        'google-deepmind': ('default', 'Google AI — Gemini, AI Studio и инструменты для разработчиков'),
        'google-play': ('proxy', 'Google Play — магазин приложений и сервисы Android'),
        'microsoft': ('direct', 'Microsoft — Windows, OneDrive и облачные службы'),
        'origin': ('default', 'Electronic Arts — Origin, игровые сервисы EA и Apex Legends'),
        'pinterest': ('direct', 'Pinterest — изображения, доски и короткие ссылки'),
        'private': ('direct', 'Локальные имена и служебные домены частных сетей'),
        'push': ('default', 'Push-уведомления — серверы доставки сообщений на устройства'),
        'riot': ('direct', 'Riot Games — игровые сервисы, League of Legends и киберспорт'),
        'steam': ('direct', 'Steam и Valve — магазин, обновления игр и серверы загрузки'),
        'telegram': ('proxy', 'Telegram — мессенджер, веб-клиенты и доставка медиафайлов'),
        'torrent': ('block', 'Торрент-трекеры и сайты обмена файлами'),
        'twitch': ('direct', 'Twitch — трансляции, видеопотоки и доставка контента'),
        'twitch-ads': ('proxy', 'Twitch — рекламные запросы, API и плейлисты трансляций'),
        'whitelist': ('direct', 'Белый список RoscomVPN — сайты и сервисы для прямого доступа'),
        'win-spy': ('block', 'Телеметрия Windows — сбор статистики и диагностических данных'),
        'youtube': ('proxy', 'YouTube — просмотр видео, медиасерверы Google Video и изображения'),
    },
    'geoip': {
        'direct': ('direct', 'Подсети прямого доступа RoscomVPN — трафик идёт в обход VPN'),
        'private': ('direct', 'Частные и служебные сети IPv4 и IPv6 — локальные устройства и специальные адреса'),
        'whitelist': ('whitelist', 'Белый список IP-сетей для прямого доступа в профиле Whitelist'),
    },
}


def roscom_label(kind, key):
    route, title = ROSCOM_LABELS[kind].get(key, (None, None))
    if not route:
        return {'title': ('Домены' if kind == 'geosite' else 'Подсети') + ' RoscomVPN · ' + key}
    if route == 'default':
        return {'title': title + ' · прокси по умолчанию', 'action': 'proxy',
                'route_hint': 'Профиль Default · глобальный прокси без отдельного правила категории'}
    return {'title': title, 'action': 'direct' if route == 'whitelist' else route,
            'route_hint': 'RoscomVPN · профиль ' + ('Whitelist' if route == 'whitelist' else 'Default')}


def export_roscomvpn(site):
    from combined_build import cached_source
    site.mkdir(exist_ok=True)
    catalog = {'project': 'roscomvpn', 'categories': {}, 'assets': {}}
    dates = []
    versions = []
    token = os.environ.get('GH_TOKEN')
    headers = {'Authorization': 'Bearer ' + token} if token else {}
    with httpx.Client(timeout=120, follow_redirects=True) as client:
        for kind, label in [('geosite', 'GeoSite'), ('geoip', 'GeoIP')]:
            repo = 'hydraponique/roscomvpn-' + kind
            name = kind + '.dat'
            response = client.get(f'https://api.github.com/repos/{repo}/commits',
                                  params={'sha': 'master', 'path': 'release/' + name, 'per_page': 1},
                                  headers=headers)
            response.raise_for_status()
            commit = response.json()[0]
            sha = commit['sha']
            date = commit['commit']['committer']['date']
            url = f'https://raw.githubusercontent.com/{repo}/{sha}/release/{name}'
            checksum = client.get(url + '.sha256')
            checksum.raise_for_status()
            response = client.get(url)
            response.raise_for_status()
            body = response.content
            digest = hashlib.sha256(body).hexdigest()
            if digest != checksum.text.split()[0].lower():
                raise ValueError(f'RoscomVPN checksum mismatch: {name}')
            build_categories(site, catalog, kind, body)
            from dat_reader import read_dat
            roscom_entries = {item['id'].lower():item for item in read_dat(site / name,kind)}
            cached_source(site.parent, 'roscomvpn', kind).write_bytes(body)
            (site / name).unlink()
            tree = client.get(f'https://api.github.com/repos/{repo}/git/trees/master',
                              params={'recursive': 1}, headers=headers)
            tree.raise_for_status()
            paths = {entry['path'] for entry in tree.json()['tree'] if entry['type'] == 'blob'}
            formats = {'mrs': 'mihomo', 'srs': 'sing-box', 'txt': 'text'}
            for category in catalog['categories'][kind]:
                category.update(roscom_label(kind, category['id']))
                for extension, folder in formats.items():
                    path = f"release/{folder}/{category['id']}.{extension}"
                    if path in paths:
                        category['files'][extension] = f'https://raw.githubusercontent.com/{repo}/master/{path}'
                from mrs_format import plan, notice, author_notice
                item = roscom_entries[category['id'].lower()]
                values = {}
                for row in item['entries']:
                    values.setdefault(row['type'], set()).add(row['value'])
                if category['files'].get('mrs'):
                    note = author_notice(values) if kind == 'geosite' else ''
                    if note:
                        category.update(mrs_note=note, mrs_info={'partial':True,'origin':'author'})
                elif not item.get('inverse') and values:
                    info = {}
                    partial = export_mrs(item['id'].lower(),kind,site,values,details=info)
                    if partial:
                        category['files']['mrs']=partial
                        if info['partial']:
                            category.update(mrs_info=info,mrs_note=notice(info))
            if not catalog['categories'][kind]:
                raise ValueError(f'Empty RoscomVPN database: {name}')
            catalog['assets'][name] = [sha, date, len(body)]
            catalog.setdefault('sha256', {})[name] = digest
            dates.append(date)
            versions.append(f'{label} {date[:10]}')
    catalog.update(tag=' · '.join(versions), source_date=max(dates),
                   checked_at=datetime.now(timezone.utc).isoformat())
    write_json(site / 'catalog.json', catalog)


# Only explicit upstream README entries. A category name alone is not a policy.
RUNET_ASN = {
    'cloudflare': 'Cloudflare', 'cloudfront': 'CloudFront', 'facebook': 'Facebook',
    'fastly': 'Fastly', 'google': 'Google', 'netflix': 'Netflix', 'telegram': 'Telegram',
    'twitter': 'Twitter', 'ddos-guard': 'DDoS-Guard', 'yandex': 'Яндекс',
}
SOURCE_TITLES = {
    'runetfreedom': {
        'geosite': {
            'ru-blocked': 'Блокировки в России — объединение списка сообщества Antifilter и re:filter',
            'ru-blocked-all': 'Полная подборка блокировок в России из всех источников. Очень большой список.',
            'ru-available-only-inside': 'Сайты, доступные только с территории России',
            'antifilter-download': 'Полный доменный список antifilter.download. Большой объём данных.',
            'antifilter-download-community': 'Домены из подборки сообщества Antifilter',
            'refilter': 'Домены из проекта re:filter',
            'category-ads-all': 'Сводный список рекламных доменов',
            'win-spy': 'Телеметрия и сбор статистики Windows',
            'win-update': 'Серверы обновления Windows',
            'win-extra': 'Другие домены служб Windows',
        },
        'geoip': {
            'ru-blocked': 'Адреса и подсети Antifilter из ipresolve.lst и subnet.lst',
            'ru-blocked-community': 'Адреса из community.lst сообщества Antifilter',
            're-filter': 'IP-адреса из списка ipsum.lst проекта re:filter',
            'ru-whitelist': 'Белый список сетей мобильного интернета России из cidrwhitelist.txt',
            **{key: f'Подсети {name}, собранные по номерам автономных систем (ASN)'
               for key, name in RUNET_ASN.items()},
        },
    },
    'loyalsoldier': {
        'geosite': {
            'china-list': 'Домены из dnsmasq-china-list для раздельной обработки DNS-запросов',
            'cn': 'Включает домены из accelerated-domains.china.conf',
            'apple-cn': 'Список Apple из apple.china.conf для прямого доступа в Китае',
            'google-cn': 'Список Google из google.china.conf для прямого доступа в Китае',
            'geolocation-!cn': 'Включает GFWList и китайские списки Apple и Google. Исключения ставят выше этого правила.',
            'gfw': 'Домены GFWList для выборочного проксирования',
            'category-ads-all': 'Реклама и трекеры из EasyList, EasyListChina, AdGuard и других источников',
            'win-spy': 'Телеметрия Windows из списка WindowsSpyBlocker. Автор советует соблюдать осторожность.',
            'win-update': 'Автообновления Windows. Блокировка может помешать установке обновлений.',
            'win-extra': 'Дополнительные домены отслеживания Windows. Автор рекомендует осторожность.',
        },
        'geoip': {
            'cn': 'IPv4 и IPv6 материкового Китая из проекта china-operator-ip',
            'jp': 'В примере V2Ray трафик идёт через прокси, в примере Trojan-Go блокируется.',
        },
    },
}
# Examples from Loyalsoldier/v2ray-rules-dat README. No inferred defaults.
LOYAL_EXAMPLES = {
    'geosite': {
        'direct': {'cn', 'private', 'tld-cn', 'icloud', 'apple-cn', 'google-cn'},
        'proxy': {'geolocation-!cn', 'gfw', 'google'},
        'block': {'category-ads-all'},
    },
    'geoip': {'direct': {'cn', 'private'}, 'proxy': {'us', 'telegram', 'facebook'}},
}


def add_source_labels(project, kind, categories):
    for item in categories:
        key = item['id']
        title = SOURCE_TITLES[project][kind].get(key)
        if title:
            item['title'] = title
            item['title_origin'] = 'upstream'
        if project != 'loyalsoldier':
            continue
        for action, keys in LOYAL_EXAMPLES[kind].items():
            if key in keys:
                hint = 'Пример автора для Китая'
                item.update(action=action, route_hint=hint,
                            title=f"{item.get('title', title) or key} · {hint}")
                break


def export_upstream(project, site, *, force=False):
    repo = REPOS[project]
    template = ROOT / 'static' / 'export-catalog.html'
    search_worker = ROOT / 'static' / 'viewer' / 'search-worker.js'
    template_digest = hashlib.sha256(template.read_bytes() + search_worker.read_bytes()).hexdigest()
    token = os.environ.get('GH_TOKEN')
    api_headers = {'Authorization': 'Bearer ' + token} if token else {}
    with httpx.Client(timeout=120, follow_redirects=True) as client:
        response = client.get(f'https://api.github.com/repos/{repo}/releases/latest', headers=api_headers)
        response.raise_for_status()
        release = response.json()
        assets = {asset['name']: asset for asset in release['assets']}
        required = {'geosite.dat', 'geoip.dat'}
        if not required.issubset(assets):
            print(f'{repo}: latest release incomplete, checking recent releases', flush=True)
            response = client.get(f'https://api.github.com/repos/{repo}/releases',
                                  params={'per_page': 10}, headers=api_headers)
            response.raise_for_status()
            for candidate in response.json():
                if candidate['draft'] or candidate['prerelease']:
                    continue
                files = {a['name']: a for a in candidate['assets'] if a['state'] == 'uploaded'}
                if required.issubset(files):
                    release, assets = candidate, files
                    break
            else:
                raise ValueError(f'{repo}: no complete DAT release')
        fingerprint = {f'{kind}.dat': [assets[f'{kind}.dat'][key] for key in ('id', 'updated_at', 'size')]
                       for kind in ('geosite', 'geoip')}
        published = published_manifest('catalog.json')
        if not force and published.get('assets') == fingerprint and published.get('template_sha256') == template_digest:
            print('Source DAT assets unchanged')
            return False
        catalog = {'project': project, 'release': release['html_url'], 'tag': release['tag_name'],
                   'assets': fingerprint, 'template_sha256': template_digest, 'categories': {},
                   'checked_at': datetime.now(timezone.utc).isoformat(),
                   'source_date': max(assets[f'{kind}.dat']['updated_at'] for kind in ('geosite', 'geoip'))}
        site.mkdir(parents=True, exist_ok=True)
        license_response = client.get(f'https://api.github.com/repos/{repo}/license',
                                      headers={**api_headers, 'Accept': 'application/vnd.github.raw+json'})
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
            build_categories(site, catalog, kind, body)
            add_source_labels(project, kind, catalog['categories'][kind])
    write_json(site / 'catalog.json', catalog)
    shutil.copyfile(template, site / 'index.html')
    shutil.copyfile(search_worker, site / 'search-worker.js')
    return True


def add_tachyon_exports(site, source, *, stale=False):
    from dat_reader import read_dat

    manifest_path = site / 'build.json'
    manifest = json.loads(manifest_path.read_bytes())
    manifest['checked_at'] = datetime.now(timezone.utc).isoformat()
    manifest['stale'] = stale
    for kind, categories in manifest['categories'].items():
        version = manifest['files'][kind]['sha256'][:20]
        for item in read_dat(source / (kind + '.dat'), kind):
            name = item['id'].lower()
            if name not in categories:
                continue
            categories[name]['pages'] = write_category_pages(site, kind, item, version)
            if item.get('inverse') or not item['entries']:
                continue
            if not re.fullmatch(r'[a-z0-9_.!@-]+', name) or name in ('.', '..'):
                raise ValueError(f'invalid category: {name}')
            values = {}
            for row in item['entries']:
                values.setdefault(row['type'], set()).add(row['value'])
            info = {}
            path = export_mrs(name, kind, site, values, details=info)
            if path:
                categories[name]['sources']['mrs'] = './' + path
                from mrs_format import notice
                if info['partial']:
                    categories[name].update(mrs_info=info, mrs_note=notice(info))
    write_json(manifest_path, manifest)

def reuse_published_tachyon(site, repo):
    owner, repository = repo.split('/')
    base = f'https://{owner}.github.io/{repository}/'
    source = site.parent / 'published-tachyon'
    source.mkdir()
    with httpx.Client(timeout=120, follow_redirects=True) as client:
        response = client.get(base + 'build.json')
        response.raise_for_status()
        manifest = response.json()
        for kind in ('geosite', 'geoip'):
            path = manifest['data'][kind].removeprefix('./')
            if not re.fullmatch(r'data/[0-9a-f]{20}-[0-9a-f]{12}-' + kind + r'\.gz', path):
                raise ValueError(f'Invalid published DAT path: {path}')
            response = client.get(base + path)
            response.raise_for_status()
            body = gzip.decompress(response.content)
            if hashlib.sha256(body).hexdigest() != manifest['files'][kind]['sha256']:
                raise ValueError(f'Invalid published DAT checksum: {kind}')
            (source / (kind + '.dat')).write_bytes(body)
            target = site / path
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(response.content)
    for static in (ROOT / 'static' / 'viewer').iterdir():
        if static.is_file():
            shutil.copyfile(static, site / static.name)
    write_json(site / 'build.json', manifest)
    add_tachyon_exports(site, source, stale=True)


def export_tachyon(site, repo, *, force=False):
    os.environ.setdefault('ADMIN_TOKEN', 'ci')
    os.environ['DATA_DIR'] = str(site.parent / 'tachyon-data')
    os.environ['SINGBOX_BIN'] = 'sing-box'
    import app
    import viewer_publish
    from github_sync import FILES, MARKER, GitHubService

    app.update()
    if error := app.state.get('error'):
        if 'SHA-256 не совпадает' not in error:
            raise RuntimeError(error)
        print(f'{error} Using the previously published, verified Tachyon DAT.', flush=True)
        reuse_published_tachyon(site, repo)
        return True
    meta = app.current()
    source = app.version_path(meta['id'])
    for name, body in viewer_publish.prepare(source, meta, repo).items():
        target = site / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)

    add_tachyon_exports(site, source)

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
    if not force and same_dat and published_manifest('build.json').get('id') == meta['id']:
        print('Tachyon DAT assets unchanged')
        return False
    if not same_dat:
        # Installation tokens omit the user-specific permissions object.
        service.publish_files(repo, output, MARKER + '\n' + notes, check_push=False)
    return True


def export_combined(site, repo):
    from combined_build import build, validate_dat, TAG, MARKER
    from github_sync import GitHubService

    output, catalog = build(site, repo)
    validate_dat(output)

    class ActionsGitHub(GitHubService):
        def token(self):
            return os.environ['GH_TOKEN']

    service = ActionsGitHub(site.parent / 'github-combined')
    with service.client() as client:
        response = client.get('https://api.github.com/repos/hydraponique/roscomvpn-geosite/license',
                              headers={'Accept': 'application/vnd.github.raw+json'})
        response.raise_for_status()
        (output / 'roscomvpn-geosite-LICENSE.txt').write_bytes(response.content)

    with service.client() as client:
        response = client.get(f'/repos/{repo}/releases/tags/{TAG}')
        assets = {x['name']: x.get('digest') for x in response.json().get('assets', [])} if response.status_code == 200 else {}
    if all(assets.get(path.name) == 'sha256:' + hashlib.sha256(path.read_bytes()).hexdigest()
           for path in output.iterdir() if path.is_file()):
        print('Combined DAT unchanged', flush=True)
        return
    service.publish_files(repo, output, MARKER + '\\nFour equal sources. Unified categories and deduplicated rules.\\n' + catalog['id'],
                          check_push=False, tag=TAG, marker=MARKER,
                          title='Combined DAT · 4 sources',
                          files=tuple(path.name for path in sorted(output.iterdir())))
    print('Combined DAT release published', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', choices=(*REPOS, 'tachyon', 'all'))
    parser.add_argument('site', type=Path)
    args = parser.parse_args()
    site = args.site.resolve()
    site.mkdir(parents=True)
    if args.project == 'all':
        with ThreadPoolExecutor(max_workers=len(REPOS)) as pool:
            builds = [pool.submit(export_upstream, project, site / project, force=True) for project in REPOS]
            export_roscomvpn(site / 'roscomvpn')
            for build in builds:
                build.result()
        changed = export_tachyon(site, os.environ['GITHUB_REPOSITORY'], force=True)
        from category_metadata import apply_routes
        apply_routes(site)
        export_combined(site, os.environ['GITHUB_REPOSITORY'])
    elif args.project == 'tachyon':
        changed = export_tachyon(site, os.environ['GITHUB_REPOSITORY'])
    else:
        changed = export_upstream(args.project, site)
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
