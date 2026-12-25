const $ = id => document.getElementById(id);
const pageSize = 200;
const worker = new Worker('./search-worker.js?v=literal-domain');
const pending = new Map();
let requestId = 0, selection = 0, search = 0;
const upstreamRepos = {
  combined: null,
  roscomvpn: 'hydraponique/roscomvpn-',
  runetfreedom: 'runetfreedom/russia-v2ray-rules-dat',
  loyalsoldier: 'Loyalsoldier/v2ray-rules-dat',
};
const manifests = new Map();
let manifest, project = '', navigation = 0, kind = 'geosite', category = '', offset = 0;

function node(tag, text, className) {
  const el = document.createElement(tag);
  el.textContent = text;
  if (className) el.className = className;
  return el;
}
function button(text, action) {
  const el = node('button', text);
  el.type = 'button';
  el.onclick = action;
  return el;
}
function copyButton(text, value) {
  const el = button(text, async () => {
    try { await navigator.clipboard.writeText(value); el.textContent = 'Скопировано'; }
    catch { el.textContent = 'Копирование недоступно'; }
    setTimeout(() => { el.textContent = text; }, 1200);
  });
  return el;
}
function centerInList(list, row) {
  if (!row || !list.clientHeight) return;
  const box = list.getBoundingClientRect();
  const item = row.getBoundingClientRect();
  list.scrollTop += item.top - box.top - list.clientTop - (list.clientHeight - item.height) / 2;
}
function request(options) {
  const id = ++requestId;
  return new Promise((resolve, reject) => {
    pending.set(id, {resolve, reject});
    worker.postMessage({id, files: manifest.data, ...options});
  });
}
worker.onmessage = ({data}) => {
  const result = pending.get(data.id);
  if (!result) return;
  pending.delete(data.id);
  if (data.error) result.reject(Error(data.error));
  else result.resolve(data);
};
worker.onerror = () => {
  for (const job of pending.values()) job.reject(Error('Ошибка поиска'));
  pending.clear();
};
function drawCategories() {
  for (const el of document.querySelectorAll('[data-kind]')) el.setAttribute('aria-pressed', el.dataset.kind === kind);
  const filter = $('filter').value.trim().toLowerCase();
  $('categories').replaceChildren(...Object.entries(manifest.categories[kind]).filter(([id, item]) =>
    (id + ' ' + item.title + ' ' + (item.action || '')).toLowerCase().includes(filter)).map(([id, item]) => {
    const el = button(id.toUpperCase(), () => select(kind, id));
    el.className = 'category';
    el.setAttribute('aria-pressed', id === category);
    el.append(node('span', item.count.toLocaleString('ru-RU'), 'size'));
    if (['block', 'proxy', 'direct'].includes(item.action)) {
      const badge = node('span', item.action.toUpperCase(), 'badge ' + item.action);
      if (item.routeHint || item.route_hint) badge.title = item.routeHint || item.route_hint;
      el.append(badge);
    }
    let caption = item.title || '';
    if (project === 'combined') {
      const comparable = value => value.toLowerCase().replace(/[-_\s]+/g, '');
      const parts = caption.split(/\s+[—–]\s+/);
      if (parts.length > 1 && comparable(parts[0]) === comparable(id)) caption = parts.slice(1).join(' — ');
      if (comparable(caption) === comparable(id)) caption = '';
    }
    if (caption && caption !== id) {
      const description = node('small', caption);
      const origins = {'upstream':'Описание исходного проекта','upstream-taxonomy':'По тематическим группам domain-list-community','records':'Описание по содержимому списка','editorial':'Справочное описание сервиса','verified-service':'Описание сервиса','country-code':'Код страны или территории'};
      if (origins[item.titleOrigin]) description.title = origins[item.titleOrigin];
      el.append(description);
    }
    if (item.origin_labels) el.append(node('small', item.origin_labels.join(' · '), 'category-origins'));
    return el;
  }));
}
function select(nextKind, id = '', fromHash = false, focus) {
  if (!manifest) return;
  kind = nextKind;
  category = Object.hasOwn(manifest.categories[kind], id) ? id : '';
  document.querySelector('.workspace').classList.toggle('has-category', Boolean(category));
  offset = 0;
  $('entry-filter').value = '';
  if (!fromHash) history.replaceState(null, '', projectHash(project, kind, category));
  drawCategories();
  return drawEntries(focus);
}
async function categoryPage(item, start) {
  const {path, size} = item.pages;
  const index = Math.floor(start / size);
  const local = start % size;
  const response = await fetch(new URL(index + '.json.gz', path), {cache:'force-cache'});
  if (!response.ok) throw Error('Не удалось загрузить страницу категории');
  const body = response.body.pipeThrough(new DecompressionStream('gzip'));
  const values = await new Response(body).json();
  return {values:values.slice(local, local + pageSize), offset:start, total:item.count, focusIndex:-1};
}
async function drawEntries(focus) {
  const stamp = ++selection;
  const item = manifest.categories[kind][category];
  $('title').textContent = item ? category.toUpperCase() : 'Выберите категорию';
  $('tools').replaceChildren();
  $('entries').replaceChildren();
  $('entry-filter').hidden = !item;
  $('pager').hidden = true;
  $('count').textContent = item ? 'Загрузка категории…' : '';
  if (!item) return;
  if (project === 'combined' && item.members) {
    $('tools').append(node('small', 'Состав: ' + item.members.map(x => x.project + '/' + x.category).join(' · ')));
  }
  const reference = kind + ':' + category;
  $('tools').append(copyButton('Копировать ' + reference, reference), copyButton('Ссылка на категорию', location.href));
  for (const [format, url] of Object.entries(item.sources)) {
    const partial = format === 'mrs' && item.mrs_info?.partial;
    const link = node('a', '.' + format + (partial ? ' · частичный' : ''), 'file' + (partial ? ' mrs-partial' : ''));
    if (partial) link.title = item.mrs_note;
    link.href = url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    $('tools').append(link);
  }
  try {
    const filter = $('entry-filter').value.trim().toLowerCase();
    const options = {kind, category, count:item.count, offset, limit:pageSize, filter, focus};
    const result = item.pages && !filter && focus === undefined
      ? await categoryPage(item, offset).catch(() => stamp === selection ? request(options) : null)
      : await request(options);
    if (stamp !== selection) return;
    const {values, total, focusIndex} = result;
    offset = result.offset;
    $('entries').start = offset + 1;
    document.getElementById("entries").style.setProperty("--number-gutter", (String(offset + values.length).length + 2) + "ch");
    $('entries').replaceChildren(...values.map(value => {
      const row = node('li', '');
      row.append(node('code', value));
      return row;
    }));
    $('entries').scrollTop = 0;
    if (focusIndex >= offset) {
      const rule = $('entries').children[focusIndex - offset];
      if (rule) {
        rule.classList.add('rule-flash');
        centerInList($('entries'), rule);
      }
    }
    $('count').textContent = total ? total.toLocaleString('ru-RU') + ' записей' + (item.note ? ' · ' + item.note : '') + (item.mrs_note ? ' · ' + item.mrs_note : '') : 'Совпадений нет.';
    $('range').textContent = (offset + 1) + '–' + Math.min(total, offset + pageSize) + ' из ' + total;
    $('pager').hidden = total <= pageSize;
    $('prev').disabled = offset === 0;
    $('next').disabled = offset + pageSize >= total;
  } catch (error) {
    if (stamp === selection) $('count').textContent = error.message;
  }
}
async function download(url, file, el) {
  el.disabled = true;
  try {
    const response = await fetch(url);
    if (!response.ok) throw Error('Не удалось скачать ' + file.name);
    const blob = await new Response(response.body.pipeThrough(new DecompressionStream('gzip'))).blob();
    const link = node('a', '');
    link.href = URL.createObjectURL(blob);
    link.download = file.name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  } catch (error) { if (el.isConnected) $('build').textContent = error.message; }
  finally { el.disabled = false; }
}
function projectHash(source, type, id = '') {
  return '#' + (source === 'tachyon' ? '' : source + ':') + type + (id ? ':' + encodeURIComponent(id) : '');
}
async function loadManifest(source) {
  if (manifests.has(source)) return manifests.get(source);
  const external = source !== 'tachyon';
  const base = new URL(external ? './' + source + '/' : './', location.href);
  const response = await fetch(new URL(external ? 'catalog.json' : 'build.json', base), {cache:'no-cache'});
  if (!response.ok) throw Error('Нет опубликованной сборки проекта');
  const data = await response.json();
  if (!external || source === 'combined') {
    for (const categories of Object.values(data.categories)) {
      for (const item of Object.values(categories)) {
        if (item.pages) item.pages.path = new URL(item.pages.path, base).href;
        if (source === 'combined') item.sources = Object.fromEntries(
          Object.entries(item.sources || {}).map(([fmt, path]) => [fmt, new URL(path, base).href]));

      }
    }
    if (source === 'combined') {
      if (data.project !== 'combined') throw Error('Каталог относится к другому проекту');
      for (const type of ['geosite', 'geoip']) data.data[type] = new URL(data.data[type], base).href;
    }
    manifests.set(source, data);
    return data;
  }
  if (data.project !== source) throw Error('Каталог относится к другому проекту');
  const result = {tag:data.tag, source_date:data.source_date, checked_at:data.checked_at, data:{}, files:{}, categories:{}};
  for (const type of ['geosite', 'geoip']) {
    const name = type + '.dat';
    const asset = new URL(name, base);
    asset.searchParams.set('v', JSON.stringify(data.assets?.[name] || data.tag));
    result.data[type] = asset.href;
    const release = source === 'roscomvpn'
      ? 'https://raw.githubusercontent.com/' + upstreamRepos[source] + type + '/master/release/' + name
      : 'https://github.com/' + upstreamRepos[source] + '/releases/latest/download/' + name;
    if (source === 'roscomvpn') {
      result.data[type] = release.replace('/master/', '/' + data.assets[name][0] + '/');
    }
    result.files[type] = {name:source === 'roscomvpn' ? 'RoscomVPN' + (type === 'geosite' ? 'GeoSite' : 'GeoIP') + '.dat' : name, release, install:result.data[type], sha256:data.sha256?.[name]};
    result.categories[type] = Object.fromEntries(data.categories[type].map(item => [
      item.id, {title:item.title || item.id, titleOrigin:item.title_origin, action:item.action, routeHint:item.route_hint, count:item.count, note:item.note, mrs_info:item.mrs_info, mrs_note:item.mrs_note, pages:item.pages && {...item.pages, path:new URL(item.pages.path, base).href}, sources:Object.fromEntries(
        Object.entries(item.files).map(([format, path]) => {
          if (source === 'roscomvpn' && path.startsWith('https://raw.githubusercontent.com/hydraponique/')) {
            return [format, path];
          }
          return [format, new URL(path.split('/').map(encodeURIComponent).join('/'), base).href];
        })
      )},
    ]));
  }
  manifests.set(source, result);
  return result;
}
async function readHash() {
  const stamp = ++navigation;
  const parts = location.hash.slice(1).split(':');
  const source = Object.hasOwn(upstreamRepos, parts[0]) ? parts.shift() : 'tachyon';
  const type = parts[0] === 'geoip' ? 'geoip' : 'geosite';
  let id = '';
  try { id = decodeURIComponent(parts[1] || ''); } catch {}
  $('project').value = source;
  if (!manifest || project !== source) {
    ++selection;
    ++search;
    manifest = null;
    $('notice').textContent = '';
    $('matches').replaceChildren();
    $('categories').replaceChildren();
    $('entries').replaceChildren();
    $('tools').replaceChildren();
    $('count').textContent = '';
    $('title').textContent = 'Выберите категорию';
    $('entry-filter').hidden = $('pager').hidden = $('download-menu').hidden = true;
    document.querySelector('.workspace').classList.remove('has-category');
    $('filter').value = '';
    $('build').textContent = 'Загрузка проекта…';
    $('project-counts').hidden = true;
    try {
      const loaded = await loadManifest(source);
      if (stamp !== navigation) return;
      project = source;
      manifest = loaded;
      drawDownloads();
    } catch (error) {
      if (stamp === navigation) $('build').textContent = error.message;
      return;
    }
  }
  if (source === 'combined' && manifest.mode === 'union' && !Object.hasOwn(manifest.categories[type], id)) {
    const current = manifest.mapping?.[type]?.[id];
    if (current) { id = current; history.replaceState(null, '', projectHash(source, type, id)); }
  }
  const opening = select(type, id, true);
  centerInList($('categories'), $('categories').querySelector('[aria-pressed=true]'));
  await opening;
}
function drawInstallCommand(files) {
  const quote = value => "'" + value.replaceAll("'", "'\"'\"'") + "'";
  const command = [
    "bash <<'TACHYON_INSTALL'",
    'set -eu',
    'cd /usr/local/x-ui/bin',
    'tmp=$(mktemp -d .tachyon-dat.XXXXXXXX)',
    'trap \'rm -rf -- "$tmp"\' EXIT',
    ...files.flatMap(({name, release, install, sha256}) => sha256 ? [
      'curl -fsSL --retry 3 -o "$tmp"/' + quote(name) + ' ' + quote(install || release),
      'printf ' + quote('%s  %s\n') + ' ' + quote(sha256) + ' ' + quote(name) + ' > "$tmp"/' + quote(name + '.sha256'),
    ] : [
      'curl -fsSL --retry 3 -o "$tmp"/' + quote(name) + ' ' + quote(release),
      'curl -fsSL --retry 3 -o "$tmp"/' + quote(name + '.sha256') + ' ' + quote(release + '.sha256'),
    ]),
    '(cd "$tmp" && sha256sum -c -- ' + files.map(file => quote(file.name + '.sha256')).join(' ') + ')',
    ...files.map(({name}) => 'chmod 644 "$tmp"/' + quote(name)),
    ...files.map(({name}) => 'mv -fT -- "$tmp"/' + quote(name) + ' ' + quote(name)),
    'TACHYON_INSTALL',
    '',
  ].join('\n');
  $('install-command').textContent = command;
  $('install-actions').append(copyButton('Копировать команду', command));
}
function drawDownloads() {
  const external = project !== 'tachyon';
  const sourceDate = manifest.source_date || manifest.imported_at;
  const date = sourceDate ? new Date(sourceDate).toLocaleString('ru-RU') : 'дата не указана';
  const checked = manifest.checked_at ? ' · Проверено ' + new Date(manifest.checked_at).toLocaleString('ru-RU') : '';
  const status = manifest.stale ? ' · Проверенная сборка: контрольная сумма нового релиза не совпала' : '';
  $('build').textContent = 'Версия ' + (external ? manifest.tag : manifest.id.slice(0, 8)) + ' · Данные от ' + date + checked + status;
  const counts = $('project-counts');
  counts.replaceChildren(node('span', 'Категории', 'project-count-label'), ...[['geosite', 'GeoSite'], ['geoip', 'GeoIP']].map(([type, label]) => {
    const count = Object.keys(manifest.categories[type]).length;
    const badge = node('span', label + ' · ', 'project-count');
    const number = count.toLocaleString('ru-RU');
    badge.append(node('strong', number));
    badge.setAttribute('aria-label', label + ', категорий: ' + number);
    return badge;
  }));
  counts.hidden = false;
  $('downloads').replaceChildren();
  $('install-actions').replaceChildren();
  $('download-menu').open = false;
  document.querySelector('.vds-install').hidden = external && !['roscomvpn', 'combined'].includes(project);
  $('download-description').textContent = project === 'combined'
    ? 'Равноправное объединение четырёх источников без повторов внутри общих категорий. Например, geosite:youtube включает уникальные правила YouTube из всех источников. Имена с префиксами заменены общими. В Sources.json и отчёте релиза указаны состав и статистика.'
    : external ? (project === 'roscomvpn' ? 'Оригинальные ссылки автора. В 3x-ui задайте имена RoscomVPNGeoSite.dat и RoscomVPNGeoIP.dat. Команда ниже сохраняет файлы под этими именами.' : 'Ссылки на оригинальные DAT проекта.') :
    'Скачайте файл этой сборки или скопируйте постоянную HTTPS-ссылку для автообновления в 3x-ui.';
  for (const [type, file] of Object.entries(manifest.files)) {
    const row = node('div', '', 'download-row');
    const title = node('strong', file.name);
    const url = node('input', '', 'download-url');
    url.type = 'text';
    url.readOnly = true;
    url.value = file.release;
    url.setAttribute('aria-label', 'Постоянная HTTPS-ссылка для ' + file.name);
    url.addEventListener('click', () => url.select());
    const actions = node('div', '', 'controls download-actions');
    const dataURL = manifest.data[type];
    const save = external ? node('a', 'Скачать файл', 'file') : button('Скачать файл', () => download(dataURL, file, save));
    if (external) save.href = file.release;
    else save.title = 'SHA-256 ' + file.sha256;
    save.setAttribute('aria-label', 'Скачать ' + file.name);
    const copy = copyButton('Копировать URL', file.release);
    copy.setAttribute('aria-label', 'Копировать URL для ' + file.name);
    actions.append(save, copy);
    row.append(title, url, actions);
    $('downloads').append(row);
  }
  if (!external || ['roscomvpn', 'combined'].includes(project)) drawInstallCommand(Object.values(manifest.files));
  $('download-menu').hidden = false;
}
async function start() {
  $('project').onchange = () => {
    history.replaceState(null, '', projectHash($('project').value, kind));
    readHash();
  };
  for (const el of document.querySelectorAll('[data-kind]')) el.onclick = () => select(el.dataset.kind);
  $('back-to-categories').onclick = () => {
    select(kind);
    $('filter').focus();
  };
  $('filter').oninput = () => { if (manifest) drawCategories(); };
  $('entry-filter').oninput = () => { offset = 0; drawEntries(); };
  $('prev').onclick = () => { offset -= pageSize; drawEntries(); };
  $('next').onclick = () => { offset += pageSize; drawEntries(); };
  $('global').onsubmit = async event => {
    event.preventDefault();
    if (!manifest) return;
    const id = ++search;
    $('notice').textContent = 'Поиск по опубликованной сборке…';
    $('matches').replaceChildren();
    try {
      const result = await request({query:$('query').value});
      if (id !== search) return;
      $('notice').textContent = result.matches.length ? 'Найдено категорий: ' + result.matches.length : 'Совпадений нет.';
      $('matches').replaceChildren(...result.matches.map(match => {
        const row = node('div', '');
        row.append(button(match.category.toUpperCase() + ' ↗', async () => {
          $('filter').value = '';
          const opening = select(result.kind, match.category, false, match.values[0]);
          centerInList($('categories'), $('categories').querySelector('[aria-pressed=true]'));
          $('detail').scrollIntoView({block:'nearest'});
          await opening;
        }), node('small', '  Совпадений: ' + match.total + (match.inverse ? ' · исключения GeoIP' : '')), ...match.values.map(value => node('code', value)));
        return row;
      }));
    } catch (error) {
      if (id === search) $('notice').textContent = error.message;
    }
  };
  addEventListener('hashchange', readHash);
  await readHash();
}
start().catch(error => { $('build').textContent = error.message; });
