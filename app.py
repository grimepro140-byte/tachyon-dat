from __future__ import annotations
import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

ROOT = Path(os.environ.get('DATA_DIR', '/data'))
VERSIONS = ROOT / 'versions'
BUILD_LIMIT = 5
VERSIONS.mkdir(parents=True, exist_ok=True)
TOKEN = os.environ['ADMIN_TOKEN']
APP_DIR = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
SINGBOX = os.environ.get('SINGBOX_BIN', str(APP_DIR / 'bin' / 'sing-box.exe') if os.name == 'nt' else '/usr/local/bin/sing-box')
REPO = 'Dushnilin/tachyon-lists'
BASE = f'https://github.com/{REPO}/releases/download/latest/'
lock = threading.Lock()
export_lock = threading.Lock()
state = {'running': False, 'message': 'Ожидание', 'error': None}
app = FastAPI(title='Tachyon Release Center')


def auth(authorization: str = Header('')):
    import secrets
    if not secrets.compare_digest(authorization, f'Bearer {TOKEN}'):
        raise HTTPException(401, 'Неверный токен')


def write_json(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)


def read_json(path, default=None):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else default


def current():
    return read_json(ROOT / 'current.json', {})


def export_name(name):
    return name.replace('geosite.dat', 'TachyonGeoSite.dat').replace('geoip.dat', 'TachyonGeoIP.dat')


def brand_export_folder(folder, metadata):
    for name, info in metadata.items():
        branded = export_name(name)
        old, target = folder / name, folder / branded
        if old.exists() and not target.exists():
            old.replace(target)
        old_checksum = folder / (name + '.sha256')
        if old_checksum.exists() and not (folder / (branded + '.sha256')).exists():
            old_checksum.replace(folder / (branded + '.sha256'))
        if target.exists():
            (folder / (branded + '.sha256')).write_text(info['sha256'] + '  ' + branded + '\n')
    summary = folder / 'Сборка.txt'
    if summary.exists():
        text = summary.read_text(encoding='utf-8-sig')
        branded_text = export_name(text)
        if text != branded_text:
            summary.write_text(branded_text, encoding='utf-8-sig')


def publish_desktop_exports():
    with export_lock:
        result = _publish_desktop_exports()
        destination = os.environ.get('EXPORT_DIR')
        if destination and result:
            root = Path(destination).resolve()
            builds = []
            for folder in root.iterdir():
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2} — сборка \d+', folder.name) or not folder.is_dir() or folder.resolve() != folder:
                    continue
                manifest = read_json(folder / 'build.json', {})
                if isinstance(manifest.get('number'), int) and manifest.get('signature', {}).get('release_id'):
                    builds.append((folder == result.resolve(), manifest['number'], folder))
            for _, _, folder in sorted(builds, reverse=True)[BUILD_LIMIT:]:
                shutil.rmtree(folder)
        return result


def _publish_desktop_exports():
    destination = os.environ.get('EXPORT_DIR')
    meta = current()
    if not destination or not meta:
        return
    root = Path(destination)
    root.mkdir(parents=True, exist_ok=True)
    signature = {'release_id': meta['id'], 'files': meta['files']}
    number = 1
    names = ('TachyonGeoSite.dat', 'TachyonGeoIP.dat', 'TachyonGeoSite.dat.sha256', 'TachyonGeoIP.dat.sha256', 'Сборка.txt')
    for folder in root.iterdir():
        if not folder.is_dir():
            continue
        manifest = read_json(folder / 'build.json', {})
        if manifest.get('signature', {}).get('files'):
            brand_export_folder(folder, manifest['signature']['files'])
        number = max(number, manifest.get('number', 0) + 1)
        if manifest.get('signature') == signature and all((folder / name).is_file() for name in names):
            return folder
    date = datetime.fromisoformat(meta['imported_at']).astimezone()
    target = root / f'{date:%Y-%m-%d} — сборка {number:03d}'
    while target.exists():
        number += 1
        target = root / f'{date:%Y-%m-%d} — сборка {number:03d}'
    output = Path(tempfile.mkdtemp(prefix='.export-', dir=root))
    source = version_path(meta['id'])
    for name in ('geosite.dat', 'geoip.dat', 'geosite.dat.sha256', 'geoip.dat.sha256'):
        temporary = output / (name + '.tmp')
        shutil.copyfile(source / name, temporary)
        temporary.replace(output / name)
    built = datetime.fromisoformat(meta['imported_at']).astimezone().strftime('%d.%m.%Y %H:%M:%S %z')
    release_date = meta.get('generated_at') or 'не указана'
    text = f'Номер сборки: {number:03d}\nДата сборки DAT: {built}\nДата списков Tachyon: {release_date}\nВерсия релиза: {meta["tag"]}\nИдентификатор: {meta["id"]}\n\n'
    for name, info in meta['files'].items():
        text += f'{name}: {info["size"]} байт\nSHA-256: {info["sha256"]}\n\n'
    temporary = output / 'Сборка.txt.tmp'
    temporary.write_text(text, encoding='utf-8-sig')
    temporary.replace(output / 'Сборка.txt')
    brand_export_folder(output, meta['files'])
    write_json(output / 'build.json', {'number': number, 'signature': signature, 'built_at': meta['imported_at']})
    output.replace(target)
    return target


def version_path(version):
    if version == 'current':
        version = current().get('id', '')
    if not re.fullmatch(r'[a-f0-9]{20}', version):
        raise HTTPException(404, 'Версия не найдена')
    path = VERSIONS / version
    if not (path / 'meta.json').is_file():
        raise HTTPException(404, 'Версия не найдена')
    return path


def saved_versions():
    versions = []
    root = VERSIONS.resolve()
    for folder in root.iterdir():
        if not re.fullmatch(r'[a-f0-9]{20}', folder.name) or folder.resolve() != folder:
            continue
        meta = read_json(folder / 'meta.json', {})
        if meta.get('id') == folder.name and isinstance(meta.get('imported_at'), str):
            versions.append(meta)
    return sorted(versions, key=lambda meta: meta['imported_at'], reverse=True)


def prune_versions():
    active = current().get('id')
    versions = sorted(saved_versions(), key=lambda meta: meta['id'] == active, reverse=True)
    root = VERSIONS.resolve()
    for meta in versions[BUILD_LIMIT:]:
        folder = root / meta['id']
        if folder.resolve() == folder and folder.is_dir():
            shutil.rmtree(folder)


def rule_values(rule, key):
    values = rule.get(key, [])
    if isinstance(values, str):
        return [values]
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise ValueError(f'{key}: ожидалась строка или список строк')
    return values


def records(document):
    result = set()
    mapping = {'domain': 'full', 'domain_suffix': 'suffix', 'domain_keyword': 'keyword', 'domain_regex': 'regex', 'ip_cidr': 'cidr'}
    for rule in document.get('rules', []):
        unsupported = set(rule) - set(mapping)
        if unsupported:
            raise ValueError(f'Неподдерживаемые поля rule-set: {sorted(unsupported)}')
        for key, kind in mapping.items():
            result.update((kind, value) for value in rule_values(rule, key))
    return result


def category_records(path, category):
    return records(read_json(path / 'json' / f'{category}.json', {'rules': []}))


def varint(value):
    out = bytearray()
    while value > 127:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def field(number, value):
    return varint(number * 8 + 2) + varint(len(value)) + value


def export_dat(path):
    import ipaddress
    from dat_reader import read_dat
    types = {'keyword': 0, 'regex': 1, 'suffix': 2, 'full': 3}
    with (path / 'geosite.dat').open('wb') as sites, (path / 'geoip.dat').open('wb') as ips:
        for source in sorted((path / 'json').glob('*.json')):
            code = field(1, source.stem.upper().encode())
            domains, networks = [], []
            for kind, value in sorted(category_records(path, source.stem)):
                if kind == 'cidr':
                    network = ipaddress.ip_network(value, strict=False)
                    networks.append(field(2, field(1, network.network_address.packed) + varint(16) + varint(network.prefixlen)))
                else:
                    domains.append(field(2, varint(8) + varint(types[kind]) + field(2, value.encode())))
            if domains:
                sites.write(field(1, code + b''.join(domains)))
            if networks:
                ips.write(field(1, code + b''.join(networks)))
    for name in ('geosite.dat', 'geoip.dat'):
        decoded = read_dat(path / name, name.removesuffix('.dat'))
        if not decoded:
            raise ValueError(f'{name}: получен пустой DAT')
        digest = hashlib.sha256((path / name).read_bytes()).hexdigest()
        (path / (name + '.sha256')).write_text(digest + '  ' + name + '\n')


def dat_index(path):
    cached = read_json(path / 'dat-index.json')
    if cached is not None:
        return cached
    result = {'geosite': [], 'geoip': []}
    for source in sorted((path / 'json').glob('*.json')):
        values = category_records(path, source.stem)
        ip_count = sum(kind == 'cidr' for kind, _ in values)
        for kind, count in [('geoip', ip_count), ('geosite', len(values) - ip_count)]:
            if count:
                result[kind].append({'id': source.stem, 'count': count})
    write_json(path / 'dat-index.json', result)
    return result


def compare(old, new):
    if old is None:
        return {'baseline': True, 'categories': [], 'added': 0, 'removed': 0}
    old_ids = {p.stem for p in (old / 'json').glob('*.json')} if old else set()
    new_ids = {p.stem for p in (new / 'json').glob('*.json')}
    rows = []
    for category in sorted(old_ids | new_ids):
        before = category_records(old, category) if old else set()
        after = category_records(new, category)
        added, removed = len(after - before), len(before - after)
        if added or removed or category not in old_ids or category not in new_ids:
            rows.append({'id': category, 'status': 'new' if category not in old_ids else 'removed' if category not in new_ids else 'changed', 'added': added, 'removed': removed})
    return {'baseline': old is None, 'categories': rows, 'added': sum(x['added'] for x in rows), 'removed': sum(x['removed'] for x in rows)}


def download(client, url, maximum=100_000_000):
    with client.stream('GET', url) as response:
        response.raise_for_status()
        chunks, size = [], 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > maximum:
                raise ValueError('Файл превышает допустимый размер')
            chunks.append(chunk)
        return b''.join(chunks)


def release_catalog(client, assets, release_headers):
    data = download(client, assets['catalog.json']['browser_download_url'], 5_000_000)

    def matches_assets(catalog_data):
        items = json.loads(catalog_data).get('lists', [])
        return bool(items) and all(
            re.fullmatch(r'[0-9a-f]{64}', item.get('sha256_srs') or '')
            and assets.get(item['id'] + '.srs', {}).get('digest') == 'sha256:' + item['sha256_srs']
            for item in items
        )

    if matches_assets(data):
        return data

    # The mutable release tag can contain an old catalog alongside newer assets.
    response = client.get(f'https://api.github.com/repos/{REPO}/commits/main', headers=release_headers)
    response.raise_for_status()
    commit = response.json()['sha']
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('Некорректный идентификатор коммита Tachyon')
    candidate = download(client, f'https://raw.githubusercontent.com/{REPO}/{commit}/release/catalog.json',
                         5_000_000)
    if not matches_assets(candidate):
        raise ValueError('SHA-256 не совпадает: каталог Tachyon не соответствует файлам релиза')
    print(f'Using Tachyon catalog from {commit}; all SRS digests match release metadata.', flush=True)
    return candidate


def update():
    if not lock.acquire(blocking=False):
        return
    staging = None
    state.update(running=True, error=None, message='Проверка последнего релиза Tachyon…')
    try:
        with httpx.Client(follow_redirects=True, timeout=120, headers={'User-Agent': 'Tachyon-Release-Center/1.0'}) as client:
            runner_token = os.environ.get('GH_TOKEN') if os.environ.get('GITHUB_ACTIONS') == 'true' else None
            release_headers = {'Authorization': f'Bearer {runner_token}'} if runner_token else {}
            release = client.get(f'https://api.github.com/repos/{REPO}/releases/latest', headers=release_headers)
            release.raise_for_status()
            assets = {a['name']: a for a in release.json()['assets']}
            if 'catalog.json' not in assets:
                raise ValueError('В релизе отсутствует catalog.json')
            catalog_data = release_catalog(client, assets, release_headers)
            catalog = json.loads(catalog_data)
            identity = hashlib.sha256(catalog_data).hexdigest()[:20]
            previous = current()
            if previous.get('id') == identity:
                publish_desktop_exports()
                state['message'] = 'Установлена последняя версия. Изменений нет.'
                return
            staging = ROOT / f'.staging-{identity}'
            if staging.exists():
                shutil.rmtree(staging)
            (staging / 'json').mkdir(parents=True)
            (staging / 'srs').mkdir()
            items = catalog.get('lists', [])
            if not items:
                raise ValueError('Пустой каталог релиза')
            completed = 0
            progress_lock = threading.Lock()

            def fetch(item):
                nonlocal completed
                category = item['id']
                if not re.fullmatch(r'[a-zA-Z0-9_-]+', category):
                    raise ValueError('Недопустимый ID категории')
                name = category + '.srs'
                body = download(client, assets[name]['browser_download_url'])
                expected = item.get('sha256_srs')
                if not expected or hashlib.sha256(body).hexdigest() != expected:
                    raise ValueError(f'{category}: SHA-256 не совпадает; релиз мог обновиться во время загрузки. Повторите обновление.')
                binary = staging / 'srs' / name
                binary.write_bytes(body)
                subprocess.run([SINGBOX, 'rule-set', 'decompile', str(binary), '-o', str(staging / 'json' / f'{category}.json')], check=True, capture_output=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                records(read_json(staging / 'json' / f'{category}.json'))
                with progress_lock:
                    completed += 1
                    state['message'] = f'Получение готовых списков: {completed}/{len(items)}'

            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(fetch, items))
            state['message'] = 'Формирование geosite.dat и geoip.dat…'
            export_dat(staging)
            dat_index(staging)
            state['message'] = 'Сравнение с предыдущей версией…'
            old = version_path(previous['id']) if previous.get('id') else None
            diff = compare(old, staging)
            write_json(staging / 'changes.json', diff)
            (staging / 'catalog.json').write_bytes(catalog_data)
            meta = {'id': identity, 'tag': release.json()['tag_name'], 'generated_at': catalog.get('generated_at'), 'imported_at': datetime.now(timezone.utc).isoformat(), 'previous': previous.get('id'), 'categories': len(items), 'added': diff['added'], 'removed': diff['removed'], 'baseline': old is None, 'files': {name: {'size': (staging / name).stat().st_size, 'sha256': hashlib.sha256((staging / name).read_bytes()).hexdigest()} for name in ('geosite.dat', 'geoip.dat')}}
            write_json(staging / 'meta.json', meta)
            destination = VERSIONS / identity
            if destination.exists():
                shutil.rmtree(staging)
            else:
                staging.replace(destination)
            write_json(ROOT / 'current.json', meta)
            prune_versions()
            publish_desktop_exports()
            state['message'] = 'Готово. Первая версия сохранена как база сравнения.' if old is None else 'Новая версия установлена. Изменения доступны.'
    except Exception as exc:
        state.update(error=str(exc), message='Обновление не выполнено. Предыдущая версия сохранена.')
    finally:
        if staging and staging.exists():
            shutil.rmtree(staging)
        state['running'] = False
        state['checked_at'] = datetime.now(timezone.utc).isoformat()
        write_json(ROOT / 'status.json', state)
        lock.release()
        if os.environ.get('GITHUB_INTEGRATION') == '1' and not state.get('error'):
            try:
                import github_sync
                github_sync.service().maybe_publish()
            except Exception:
                pass


@app.get('/healthz')
def health():
    return {'status': 'ok'}


@app.get('/api/status', dependencies=[Depends(auth)])
def status():
    return {'job': state, 'current': current(), 'versions': saved_versions()}


@app.post('/api/update', dependencies=[Depends(auth)], status_code=202)
def start_update():
    if state['running']:
        raise HTTPException(409, 'Обновление уже выполняется')
    threading.Thread(target=update, daemon=True).start()
    return {'started': True}


@app.get('/api/categories', dependencies=[Depends(auth)])
def categories(version: str = 'current', kind: str = 'geosite'):
    path = version_path(version)
    if kind not in ('geosite', 'geoip'):
        raise HTTPException(422, 'Неизвестный тип DAT')
    catalog = read_json(path / 'catalog.json')
    metadata = {item['id']: item for item in catalog['lists']}
    result = []
    raw_base = f'https://raw.githubusercontent.com/{REPO}/main/'
    formats = ('trs', 'srs', 'json', 'domains' if kind == 'geosite' else 'subnets')
    for item in dat_index(path)[kind]:
        category_id = item['id']
        info = metadata.get(category_id, {})
        files = info.get('files') or {}
        source_links = {}
        for format_key in formats:
            file_path = files.get(format_key)
            if isinstance(file_path, str) and re.fullmatch(r'release/[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+', file_path):
                extension = file_path.rsplit('.', 1)[-1]
                source_links[extension] = raw_base + file_path
        result.append({
            **item,
            'source_links': source_links,
            'title': info.get('title', category_id),
            'recommended_action': info.get('recommended_action'),
        })
    return result


@app.get('/api/entries/{category}', dependencies=[Depends(auth)])
def entries(category: str, version: str = 'current', kind: str = 'geosite', q: str = '', offset: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=1000), change: str = 'all', focus_value: str = '', focus_type: str = ''):
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', category):
        raise HTTPException(422, 'Недопустимый ID')
    path = version_path(version)
    values = category_records(path, category)
    if change in ('added', 'removed'):
        previous = read_json(path / 'meta.json').get('previous')
        if not previous:
            return {'total': 0, 'entries': []}
        old = category_records(version_path(previous), category)
        values = values - old if change == 'added' else old - values
    elif change != 'all':
        raise HTTPException(422, 'Неизвестный фильтр')
    values = sorted((t, v) for t, v in values if (t == 'cidr') == (kind == 'geoip') and q.lower() in v.lower())
    if focus_value:
        try:
            index = values.index((focus_type, focus_value))
            offset = (index // limit) * limit
        except ValueError:
            index = None
        return {'total': len(values), 'offset': offset, 'focus_index': index, 'entries': [{'type': t, 'value': v} for t, v in values[offset:offset + limit]]}
    return {'total': len(values), 'entries': [{'type': t, 'value': v} for t, v in values[offset:offset + limit]]}


@app.get('/api/changes', dependencies=[Depends(auth)])
def changes(version: str = 'current'):
    path = version_path(version)
    previous = read_json(path / 'meta.json').get('previous')
    if previous and not (VERSIONS / previous / 'meta.json').is_file():
        return {'categories': [], 'previous_pruned': True}
    return read_json(path / 'changes.json')


def normalize_search(query):
    query = query.strip().lower().rstrip('.')
    if not query:
        raise HTTPException(422, 'Введите домен или IP')
    network = None
    try:
        network = ipaddress.ip_network(query, strict=False)
    except ValueError:
        parts = query.split('.')
        if 1 <= len(parts) <= 3 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
            network = ipaddress.ip_network('.'.join(parts + ['0'] * (4 - len(parts))) + f'/{len(parts) * 8}')
    if network is None:
        try:
            query = query.encode('idna').decode('ascii')
        except UnicodeError as exc:
            raise HTTPException(422, 'Некорректный домен') from exc
        if not re.fullmatch(r'[a-z0-9_.-]+', query) or ':' in query or '/' in query:
            raise HTTPException(422, 'Введите домен, IP-адрес или CIDR')
    return query, network


def search_categories(path, query):
    query, network = normalize_search(query)
    kind = 'geoip' if network else 'geosite'
    titles = {item['id']: item.get('title', item['id']) for item in read_json(path / 'catalog.json')['lists']}
    results = []
    for category in dat_index(path)[kind]:
        document = read_json(path / 'json' / (category['id'] + '.json'))
        matches = set()
        for rule in document.get('rules', []):
            if network:
                for value in rule_values(rule, 'ip_cidr'):
                    candidate = ipaddress.ip_network(value, strict=False)
                    if candidate.version == network.version and candidate.overlaps(network):
                        matches.add(('cidr', value))
            else:
                for key, rule_type in [('domain', 'full'), ('domain_suffix', 'suffix'), ('domain_keyword', 'keyword'), ('domain_regex', 'regex')]:
                    for value in rule_values(rule, key):
                        normalized = value.lower().lstrip('.')
                        hit = query == normalized if rule_type == 'full' else (query == normalized or query.endswith('.' + normalized)) if rule_type == 'suffix' else normalized in query if rule_type == 'keyword' else False
                        if rule_type == 'regex':
                            try:
                                hit = re.search(value, query) is not None
                            except re.error:
                                hit = False
                        # A fragment without a dot also serves as a convenient domain-name search.
                        if '.' not in query and rule_type in ('full', 'suffix'):
                            hit = hit or query in normalized
                        if hit:
                            matches.add((rule_type, value))
        if matches:
            results.append({'id': category['id'], 'title': titles.get(category['id'], category['id']), 'count': len(matches), 'matches': [{'type': t, 'value': v} for t, v in sorted(matches)[:20]]})
    return {'query': query, 'kind': kind, 'network': str(network) if network else None, 'categories': results, 'total': len(results)}


@app.get('/api/search', dependencies=[Depends(auth)])
def global_search(q: str = Query(min_length=1, max_length=253), version: str = 'current'):
    return search_categories(version_path(version), q)


@app.get('/files/{name}')
def files(name: str, version: str = 'current'):
    if name not in ('geosite.dat', 'geoip.dat', 'geosite.dat.sha256', 'geoip.dat.sha256', 'catalog.json'):
        raise HTTPException(404)
    path = version_path(version)
    if name.endswith('.sha256'):
        original = name.removesuffix('.sha256')
        digest = read_json(path / 'meta.json')['files'][original]['sha256']
        return Response(digest + '  ' + export_name(original) + '\n', media_type='text/plain', headers={'Content-Disposition': f'attachment; filename="{export_name(name)}"'})
    return FileResponse(path / name, filename=export_name(name))


def scheduler():
    try:
        prune_versions()
        publish_desktop_exports()
    except OSError:
        pass
    while True:
        update()
        time.sleep(6 * 3600)


@app.on_event('startup')
def startup():
    threading.Thread(target=scheduler, daemon=True).start()


@app.get('/api/project-dat/{project}/{kind}', dependencies=[Depends(auth)])
def project_categories(project: str, kind: str, refresh: bool = False, version: str = 'current'):
    import project_dat
    return [{'id': item['id'], 'count': len(item['entries'])}
            for item in project_dat.categories(project, kind, refresh, version)]


@app.get('/api/project-search/{project}', dependencies=[Depends(auth)])
def project_search(project: str, q: str = Query(min_length=1, max_length=253), version: str = 'current'):
    import project_dat
    query, network = normalize_search(q)
    return project_dat.search(project, query, network, version)


@app.get('/api/project-dat/{project}/{kind}/{category}', dependencies=[Depends(auth)])
def project_entries(project: str, kind: str, category: str, version: str = 'current',
                    q: str = '', offset: int = Query(0, ge=0)):
    import project_dat
    item = project_dat.get_category(project, kind, category, version)
    matches = [row for row in item['entries'] if q.casefold() in row['value'].casefold()]
    return {'entries': matches[offset:offset + 200], 'total': len(matches), 'inverse': item.get('inverse', False)}


@app.get('/api/project-mrs/{project}/{kind}/{category}', dependencies=[Depends(auth)])
def project_mrs(project: str, kind: str, category: str, version: str = 'current', allow_partial: bool = False):
    import project_dat
    return project_dat.export_mrs(project, kind, category, version, allow_partial)


app.mount('/', StaticFiles(directory=str(APP_DIR / 'static'), html=True), name='ui')
