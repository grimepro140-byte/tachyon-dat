"""GitHub browser sign-in and managed DAT release publishing for the desktop app."""
from __future__ import annotations
import base64
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser

import httpx

TAG = 'tachyon-dat'
MARKER = '<!-- tachyon-release-center -->'
FILES = ('TachyonGeoSite.dat', 'TachyonGeoIP.dat', 'TachyonGeoSite.dat.sha256', 'TachyonGeoIP.dat.sha256', 'TachyonBuild.txt')


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def protect(data: bytes, decrypt=False) -> bytes:
    if os.name != 'nt':
        raise RuntimeError('Хранение входа GitHub доступно в Windows-приложении')
    memory = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(memory, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    if decrypt:
        ok = ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target))
    else:
        ok = ctypes.windll.crypt32.CryptProtectData(ctypes.byref(source), 'Tachyon GitHub', None, None, None, 1, ctypes.byref(target))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        free(ctypes.cast(target.data, ctypes.c_void_p))


def validate_repo(repo):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo) or any(p in ('.', '..') for p in repo.split('/')):
        raise ValueError('Репозиторий должен иметь вид owner/name')
    return repo


class GitHubService:
    def __init__(self, data: Path):
        self.data = data
        self.data.mkdir(parents=True, exist_ok=True)
        self.settings_path = data / 'github-settings.json'
        self.credential = data / 'github-credential.bin'
        self.mutex = threading.RLock()
        self.login_process = None
        self.cancel_login = threading.Event()
        self.job = {'running': False, 'message': 'Публикация ещё не выполнялась', 'error': None}
        self.login_state = {'running': False, 'code': '', 'message': '', 'error': None}

    def settings(self):
        return json.loads(self.settings_path.read_text(encoding='utf-8')) if self.settings_path.exists() else {'repo': '', 'auto_publish': False, 'user': None}

    def save(self, value):
        temp = self.settings_path.with_suffix('.tmp')
        temp.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        temp.replace(self.settings_path)

    def token(self):
        if not self.credential.exists():
            raise RuntimeError('Сначала войдите в GitHub')
        return protect(self.credential.read_bytes(), decrypt=True).decode()

    def client(self):
        return httpx.Client(base_url='https://api.github.com', timeout=120, follow_redirects=False, headers={'Authorization': 'Bearer ' + self.token(), 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'Tachyon-Release-Center/1.0'})

    @staticmethod
    def checked(response):
        if response.is_error:
            try:
                message = response.json().get('message', response.reason_phrase)
            except ValueError:
                message = response.reason_phrase
            if response.status_code == 401:
                message = 'Вход GitHub истёк или отозван. Войдите заново.'
            raise RuntimeError(f'GitHub {response.status_code}: {message}')
        return response.json() if response.content else None

    def status(self):
        with self.mutex:
            settings = self.settings()
            return {'connected': self.credential.exists(), 'user': settings.get('user'), 'repo': settings.get('repo', ''), 'auto_publish': settings.get('auto_publish', False), 'last_publication': settings.get('last_publication'), 'login': dict(self.login_state), 'job': dict(self.job)}

    def login(self):
        with self.mutex:
            if self.job['running']:
                raise RuntimeError('Дождитесь завершения публикации')
            if self.login_state['running']:
                return self.status()
            self.cancel_login.clear()
            self.login_state = {'running': True, 'code': '', 'message': 'Получение кода входа GitHub…', 'error': None}
        threading.Thread(target=self._login_worker, daemon=True).start()
        return self.status()

    def _login_worker(self):
        bundle = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
        gh = bundle / 'bin' / 'gh.exe'
        try:
            if self.cancel_login.is_set():
                raise RuntimeError('Вход отменён')
            with tempfile.TemporaryDirectory(prefix='github-login-', dir=self.data) as config:
                env = {k: v for k, v in os.environ.items() if k not in ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN', 'GH_BROWSER', 'GH_DEBUG', 'GH_CONFIG_DIR')}
                env.update(GH_CONFIG_DIR=config, GH_PROMPT_DISABLED='1', GH_NO_UPDATE_NOTIFIER='1', NO_COLOR='1')
                process = subprocess.Popen([str(gh), 'auth', 'login', '--web', '--hostname', 'github.com', '--git-protocol', 'https', '--skip-ssh-key', '--clipboard=false'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', env=env, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                self.login_process = process
                if self.cancel_login.is_set():
                    process.terminate()
                timer = threading.Timer(930, process.terminate)
                timer.daemon = True
                timer.start()
                try:
                    for line in process.stdout:
                        code = re.search(r'\b[A-Z0-9]{4}-[A-Z0-9]{4}\b', line)
                        if code:
                            with self.mutex:
                                self.login_state.update(code=code.group(), message='Подтвердите вход в открывшемся браузере GitHub')
                    process.wait()
                    if self.cancel_login.is_set():
                        raise RuntimeError('Вход отменён')
                    if process.returncode:
                        raise RuntimeError('Вход не завершён. Повторите вход и подтвердите код в браузере GitHub.')
                    result = subprocess.run([str(gh), 'auth', 'token', '--hostname', 'github.com'], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', env=env, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                    token = result.stdout.strip()
                    if result.returncode or not token:
                        raise RuntimeError('GitHub не вернул подтверждённую сессию')
                    with httpx.Client(timeout=30, headers={'Authorization': 'Bearer ' + token}) as client:
                        user = self.checked(client.get('https://api.github.com/user'))
                    encrypted = protect(token.encode())
                    with self.mutex:
                        temporary = self.credential.with_suffix('.tmp')
                        temporary.write_bytes(encrypted)
                        temporary.replace(self.credential)
                        settings = self.settings()
                        if settings.get('user') != user['login']:
                            settings.update(repo='', auto_publish=False, last_publication=None)
                        settings['user'] = user['login']
                        self.save(settings)
                        self.login_state.update(message='Вход выполнен: ' + user['login'], code='')
                finally:
                    timer.cancel()
                    if process.poll() is None:
                        process.terminate()
                        process.wait(timeout=10)
                    self.login_process = None
        except Exception as exc:
            with self.mutex:
                self.login_state.update(error=str(exc), message='Вход не выполнен', code='')
        finally:
            with self.mutex:
                self.login_state['running'] = False

    def cancel(self):
        self.cancel_login.set()
        process = self.login_process
        if process and process.poll() is None:
            process.terminate()

    def logout(self):
        with self.mutex:
            if self.job['running']:
                raise RuntimeError('Дождитесь завершения публикации')
            if self.login_state['running']:
                raise RuntimeError('Сначала отмените текущий вход')
            self.credential.unlink(missing_ok=True)
            settings = self.settings()
            settings.update(user=None, auto_publish=False)
            self.save(settings)
            self.login_state = {'running': False, 'code': '', 'message': 'Выполнен выход из приложения', 'error': None}
        return self.status()

    def repos(self):
        rows = []
        with self.client() as client:
            for page in range(1, 101):
                batch = self.checked(client.get('/user/repos', params={'visibility': 'public', 'affiliation': 'owner,collaborator,organization_member', 'per_page': 100, 'sort': 'updated', 'page': page}))
                rows.extend({'name': r['full_name'], 'description': r.get('description') or ''} for r in batch if not r['private'] and r.get('permissions', {}).get('push'))
                if len(batch) < 100:
                    break
        return rows

    def configure(self, repo, auto_publish):
        repo = validate_repo(repo)
        if not isinstance(auto_publish, bool):
            raise ValueError('Некорректная настройка автопубликации')
        with self.mutex:
            if self.job['running']:
                raise RuntimeError('Дождитесь завершения публикации')
            with self.client() as client:
                info = self.checked(client.get('/repos/' + repo))
            if info['private'] or not info.get('permissions', {}).get('push'):
                raise RuntimeError('Нужен публичный репозиторий с правом записи, чтобы 3x-ui мог скачать DAT без входа')
            settings = self.settings()
            if settings.get('repo') != info['full_name']:
                settings['last_publication'] = None
            settings.update(repo=info['full_name'], auto_publish=auto_publish)
            self.save(settings)
        return self.status()

    def create_repo(self, name):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}', name):
            raise ValueError('Имя репозитория: латинские буквы, цифры, точка, дефис и подчёркивание')
        with self.client() as client:
            info = self.checked(client.post('/user/repos', json={'name': name, 'description': 'Tachyon GeoSite and GeoIP DAT builds', 'private': False, 'auto_init': True}))
        return self.configure(info['full_name'], False)

    def publish(self):
        with self.mutex:
            if self.login_state['running']:
                raise RuntimeError('Сначала завершите вход')
            if self.job['running']:
                return self.status()
            self.token()
            settings = self.settings()
            if not settings.get('repo'):
                raise RuntimeError('Выберите репозиторий и сохраните настройки')
            self.job = {'running': True, 'message': 'Подготовка DAT к публикации…', 'error': None}
            repo = settings['repo']
        threading.Thread(target=self._publish_worker, args=(repo,), daemon=True).start()
        return self.status()

    def maybe_publish(self):
        import app
        settings = self.settings()
        if not settings.get('auto_publish') or not self.credential.exists() or not settings.get('repo') or not app.current():
            return
        fingerprint = self.fingerprint(app.current())
        last = settings.get('last_publication') or {}
        if last.get('fingerprint') != fingerprint or last.get('repo') != settings['repo']:
            self.publish()

    @staticmethod
    def fingerprint(meta):
        return hashlib.sha256(json.dumps({'id': meta['id'], 'files': meta['files']}, sort_keys=True).encode()).hexdigest()

    def _publish_worker(self, repo):
        import app
        import viewer_publish
        try:
            meta = app.current()
            if not meta:
                raise RuntimeError('Сначала загрузите релиз Tachyon и соберите DAT')
            source = app.version_path(meta['id'])
            with self.client() as client:
                pages = client.get('/repos/' + repo + '/pages')
                viewer_enabled = pages.status_code == 200 and (pages.json().get('source') or {}).get('branch') == viewer_publish.BRANCH
            viewer_assets = viewer_publish.prepare(source, meta, repo) if viewer_enabled else None
            with tempfile.TemporaryDirectory(prefix='github-upload-', dir=self.data) as temporary:
                output = Path(temporary)
                for original in ('geosite.dat', 'geoip.dat'):
                    name = app.export_name(original)
                    data = (source / original).read_bytes()
                    digest = hashlib.sha256(data).hexdigest()
                    if digest != meta['files'][original]['sha256']:
                        raise RuntimeError('Контрольная сумма локального DAT не совпала')
                    (output / name).write_bytes(data)
                    (output / (name + '.sha256')).write_text(digest + '  ' + name + '\n')
                notes = f'Tachyon DAT\n\nСборка: {meta["imported_at"]}\nРелиз списков: {meta.get("generated_at")}\nИдентификатор: {meta["id"]}\n'
                (output / 'TachyonBuild.txt').write_text(notes, encoding='utf-8-sig')
                self.publish_files(repo, output, MARKER + '\n' + notes)
            if viewer_assets is not None:
                with self.mutex:
                    self.job['message'] = 'DAT опубликованы. Обновление просмотрщика…'
                try:
                    if not viewer_publish.publish(self, repo, viewer_assets):
                        raise RuntimeError('GitHub Pages отключён')
                except Exception as exc:
                    raise RuntimeError(f'DAT опубликованы, просмотрщик не обновлён: {exc}') from exc
            links = {name: f'https://github.com/{repo}/releases/download/{TAG}/{name}' for name in FILES[:2]}
            with self.mutex:
                settings = self.settings()
                settings['last_publication'] = {'repo': repo, 'release_id': meta['id'], 'fingerprint': self.fingerprint(meta), 'links': links, 'published_at': time.time()}
                self.save(settings)
                message = 'DAT опубликованы. Просмотрщик обновляется.' if viewer_enabled else 'DAT опубликованы. Ссылки для 3x-ui готовы.'
                self.job.update(message=message, error=None)
        except Exception as exc:
            with self.mutex:
                self.job.update(message='Публикация не выполнена', error=str(exc))
        finally:
            with self.mutex:
                self.job['running'] = False

    def publish_files(self, repo, output, notes, *, check_push=True, tag=TAG, marker=MARKER, title='Tachyon DAT', files=FILES):
        validate_repo(repo)
        prefix = '/repos/' + repo
        with self.client() as client:
            info = self.checked(client.get(prefix))
            if info['private'] or (check_push and not info.get('permissions', {}).get('push')):
                raise RuntimeError('Для публикации нужен публичный репозиторий с правом записи')
            commits = client.get(prefix + '/commits', params={'per_page': 1})
            if commits.status_code in (404, 409):
                raise RuntimeError('Репозиторий пуст. Добавьте README на GitHub или создайте репозиторий кнопкой в приложении.')
            self.checked(commits)
            response = client.get(prefix + '/releases/tags/' + tag)
            created = response.status_code == 404
            if created:
                release = self.checked(client.post(prefix + '/releases', json={'tag_name': tag, 'target_commitish': info['default_branch'], 'name': title, 'body': notes, 'draft': True, 'make_latest': 'false'}))
            else:
                release = self.checked(response)
                if marker not in (release.get('body') or ''):
                    raise RuntimeError('Тег tachyon-dat уже занят чужим релизом. Выберите отдельный репозиторий.')
                if release.get('immutable'):
                    raise RuntimeError('GitHub запретил изменение этого релиза (immutable). Нужен репозиторий с изменяемыми релизами.')
            # Upload replacements first; preserve live assets until every upload succeeds.
            upload_url = release['upload_url'].split('{')[0]
            if not upload_url.startswith('https://uploads.github.com/'):
                raise RuntimeError('GitHub вернул неожиданный адрес загрузки')
            nonce = uuid.uuid4().hex[:12]
            staged, renamed, promoted = [], [], []
            existing = {asset['name']: asset for asset in release.get('assets', [])}
            try:
                for name in files:
                    with self.mutex:
                        self.job['message'] = 'Загрузка ' + name + '…'
                    data = (output / name).read_bytes()
                    asset = self.checked(client.post(upload_url, params={'name': nonce + '-' + name}, content=data, headers={'Content-Type': 'application/octet-stream'}, timeout=300))
                    staged.append((name, asset))
                    if asset.get('size') != len(data) or (asset.get('digest') and asset['digest'] != 'sha256:' + hashlib.sha256(data).hexdigest()):
                        raise RuntimeError('GitHub не подтвердил размер или SHA-256 файла ' + name)
                for name, asset in staged:
                    if name in existing:
                        old = existing[name]
                        self.checked(client.patch(prefix + '/releases/assets/' + str(old['id']), json={'name': nonce + '-previous-' + name}))
                        renamed.append(old)
                    self.checked(client.patch(prefix + '/releases/assets/' + str(asset['id']), json={'name': name}))
                    promoted.append((name, asset))
                self.checked(client.patch(prefix + '/releases/' + str(release['id']), json={'body': notes, 'draft': False, 'make_latest': 'false'}))
            except Exception:
                for name, asset in reversed(promoted):
                    client.patch(prefix + '/releases/assets/' + str(asset['id']), json={'name': nonce + '-' + name})
                for old in reversed(renamed):
                    client.patch(prefix + '/releases/assets/' + str(old['id']), json={'name': old['name']})
                for _, asset in staged:
                    client.delete(prefix + '/releases/assets/' + str(asset['id']))
                raise
            for old in renamed:
                client.delete(prefix + '/releases/assets/' + str(old['id']))


_service = None
_service_lock = threading.Lock()


def service():
    global _service
    with _service_lock:
        if _service is None:
            _service = GitHubService(Path(os.environ['DATA_DIR']))
        return _service
