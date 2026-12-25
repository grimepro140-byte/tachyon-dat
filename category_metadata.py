"""Russian display descriptions. Content and routing policies are never changed."""
from pathlib import Path
import io
import json
import os
import re
import tarfile
import threading

COUNTRIES=json.loads((Path(__file__).parent/'country-names-ru.json').read_text(encoding='utf-8-sig'))
SERVICE_GROUPS=json.loads((Path(__file__).parent/'service-groups-ru.json').read_text(encoding='utf-8-sig'))
SERVICES={key:label for label,keys in SERVICE_GROUPS.items() for key in keys}
LOCK=threading.Lock()
TAXONOMY=None

GROUPS={
 'ai':'Искусственный интеллект', 'ai-chat':'Чат-боты с искусственным интеллектом',
 'netdisk':'Облачные хранилища и обмен файлами', 'games':'Игры и игровые сервисы',
 'game-platforms-download':'Магазины игр и серверы загрузки',
 'enhance-gaming':'Сервисы для игровых приложений', 'game-accelerator':'Ускорители игровых соединений',
 'flight-simulator':'Авиасимуляторы', 'vpnservices':'VPN и прокси-сервисы',
 'proxy-tunnels':'Прокси и сетевые туннели', 'anticensorship':'Инструменты доступа к заблокированным ресурсам',
 'social-media':'Социальные сети', 'voip':'Голосовая связь через интернет',
 'communication':'Связь и обмен сообщениями', 'acg':'Аниме, комиксы и игры',
 'media':'Медиа и потоковые сервисы', 'entertainment':'Развлекательные сервисы',
 'ads':'Рекламные домены', 'ads-all':'Реклама и трекеры',
 'ads-and-telemetry':'Реклама и телеметрия', 'telemetry':'Телеметрия и сбор статистики',
 'bank':'Банки и банковские сервисы', 'finance':'Финансовые сервисы',
 'bourse':'Биржевые сервисы', 'securities':'Рынок ценных бумаг',
 'insurance':'Страховые сервисы', 'payment':'Платёжные сервисы',
 'cryptocurrency':'Криптовалютные сервисы', 'betting':'Ставки и азартные игры',
 'dev':'Разработка программного обеспечения', 'container':'Контейнеры и реестры образов',
 'cdn':'Сети доставки контента', 'ddns':'Динамический DNS', 'doh':'Зашифрованные DNS-сервисы',
 'httpdns':'DNS по HTTP', 'ntp':'Синхронизация времени', 'stun':'Определение сетевых адресов для связи',
 'captcha':'Проверки CAPTCHA', 'ip-geo-detect':'Проверка IP и географического положения',
 'antivirus':'Антивирусные сервисы', 'network-security':'Сетевая безопасность',
 'password-management':'Хранение и управление паролями', 'remote-control':'Удалённый доступ',
 'browser':'Браузеры и связанные сервисы', 'ipfs':'Распределённое хранение IPFS',
 'web-archive':'Архивы веб-страниц', 'urlshortner':'Сокращение ссылок',
 'ecommerce':'Интернет-магазины', 'shopping':'Покупки в интернете', 'retail':'Розничная торговля',
 'logistics':'Доставка и логистика', 'food':'Еда и доставка продуктов', 'travel':'Путешествия и бронирование',
 'automobile':'Автомобили и автомобильные сервисы', 'electronic':'Электроника и устройства',
 'mobile-repair':'Ремонт мобильных устройств',
 'education':'Образовательные ресурсы', 'mooc':'Образовательные онлайн-курсы',
 'scholar':'Научные публикации и исследования', 'olympiad-in-informatics':'Олимпиады по информатике',
 'wiki':'Энциклопедии', 'documents':'Документы и справочные ресурсы',
 'news':'Новостные ресурсы', 'tech-media':'Новости технологий', 'tech':'Технологические ресурсы',
 'forums':'Форумы и сообщества', 'blog':'Блоги', 'novel':'Литература и книги',
 'porn':'Материалы для взрослых', 'public-tracker':'Публичные торрент-трекеры', 'pt':'Закрытые торрент-трекеры',
 'emby':'Медиасерверы Emby', 'speedtest':'Проверка скорости соединения',
 'medicine':'Медицинские сервисы', 'hospital':'Медицинские учреждения',
 'gov':'Государственные ресурсы', 'orgs':'Организации',
 'companies':'Сервисы компаний', 'enterprise-query-platform':'Поиск сведений о компаниях',
 'outsource':'Услуги и работа с подрядчиками', 'collaborate':'Совместная работа',
 'number-verification':'Подтверждение телефонных номеров', 'consent-management':'Управление согласием на обработку данных',
 'cn-expat':'Сервисы для китайских пользователей за рубежом',
 'cas':'Китайская академия наук', 'ru':'Российские ресурсы', 'ir':'Иранские ресурсы',
 'tm':'Инфраструктура товарных знаков'
}
CURATED={
 'tor':('Tor — анонимный доступ через распределённую сеть','https://www.torproject.org/'),
 '0x0':('0x0.st — временное размещение файлов','https://0x0.st/'),
 '115':('115 — облачное хранилище и обмен файлами','https://115.com/'),
 '4399':('4399 — игровой портал и браузерные игры','https://www.4399.com/'),
 'linguee':('Linguee и DeepL — словарь и перевод текстов','https://www.linguee.com/'),
 'justmysocks':('Just My Socks — прокси-сервис','https://justmysocks.net/'),
}
REGIONS={'cn':'Китай','!cn':'вне Китая','ru':'Россия','ir':'Иран','jp':'Япония','hk':'Гонконг','uk':'Великобритания','mm':'Мьянма'}


def group_label(name):
    key=name.removeprefix('category-')
    region=None
    for suffix in sorted(REGIONS,key=len,reverse=True):
        if key.endswith('-'+suffix):
            key,region=key[:-len(suffix)-1],REGIONS[suffix]
            break
    title=GROUPS.get(key)
    if not title:return None
    return title+(' · '+region if region else '')


def load_taxonomy():
    global TAXONOMY
    with LOCK:
        if TAXONOMY is not None:return TAXONOMY
        import httpx
        try:
            headers={'Authorization':'Bearer '+os.environ['GH_TOKEN']} if os.environ.get('GH_TOKEN') else {}
            with httpx.Client(timeout=40,follow_redirects=True,headers=headers) as client:
                response=client.get('https://api.github.com/repos/v2fly/domain-list-community/tarball/master')
                response.raise_for_status()
                if len(response.content)>20_000_000:raise ValueError('Metadata archive too large')
            documents={}
            with tarfile.open(fileobj=io.BytesIO(response.content),mode='r:gz') as arc:
                for m in arc.getmembers():
                    parts=m.name.split('/')
                    if m.isfile() and len(parts)==3 and parts[-2]=='data' and m.size<1_000_000:
                        documents[parts[-1]]=arc.extractfile(m).read().decode('utf8')
            TAXONOMY=taxonomy(documents)
        except (httpx.HTTPError,ValueError,tarfile.TarError,UnicodeError) as e:
            print('Optional source descriptions unavailable: '+type(e).__name__,flush=True)
            TAXONOMY={}
        return TAXONOMY


def taxonomy(documents):
    edges={key:re.findall(r'^include:([^\s#@]+)',text,re.M) for key,text in documents.items()}
    result={}
    for category in sorted(k for k in documents if k.startswith('category-')):
        title=group_label(category)
        if not title:continue
        queue=list(edges[category]);seen=set()
        while queue:
            key=queue.pop()
            if key in seen:continue
            seen.add(key)
            result.setdefault(key,[]).append((category,title))
            queue.extend(edges.get(key,()))
    return result


def enrich(project,kind,category,item):
    """Add descriptions to UI metadata only, never modify entries, files or actions."""
    key=category['id'].lower()
    entries=item.get('entries',[])
    examples=[]
    for entry in entries:
        if entry['type'] in ('full','suffix','cidr') and entry['value'] not in examples:
            examples.append(entry['value'])
            if len(examples)==3:break
    samples='Примеры: '+', '.join(examples) if examples else 'Условия сопоставления доменов'
    if kind=='geoip':
        if key in COUNTRIES:
            title=COUNTRIES[key]+' — IP-сети страны или территории по исходной базе'
            origin='country-code'
        elif key=='cn-without-bgp':
            title='Китай — дополнительная категория cn-without-bgp из исходной базы'
            origin='category-code'
        else:
            title=key.replace('-',' ').replace('_',' ').upper()+' — список IP-сетей. '+samples
            origin='records'
        category.update(title=title,title_origin=origin)
        return
    if key in SERVICES and kind=='geosite' and key not in CURATED:
        category.update(title=key.replace('-',' ').upper()+' — '+SERVICES[key].lower(),title_origin='editorial')
        return
    if key in CURATED:
        title,url=CURATED[key]
        category.update(title=title,title_origin='verified-service',description_url=url)
        return
    if key.startswith('category-') and group_label(key):
        category.update(title=group_label(key)+' — тематический список доменов',title_origin='upstream-taxonomy')
        return
    memberships=load_taxonomy().get(key,[])
    broad={'companies','entertainment','media','ru','ir','orgs'}
    def rank(row):
        group=row[0].removeprefix('category-')
        for suffix in REGIONS:
            group=group.removesuffix('-'+suffix)
        return (group in broad, list(GROUPS).index(group) if group in GROUPS else 999, row[0])
    labels=list(dict.fromkeys(title for _,title in sorted(memberships,key=rank)))[:1]
    if labels:
        category.update(title=labels[0]+' — домены и поддомены сервиса',title_origin='upstream-taxonomy')
    else:
        category.update(title='Список доменов и поддоменов. '+samples,title_origin='records')

def reference_actions(main):
    from unified_merge import canonical
    return {kind:{canonical(kind,'tachyon',key):item['action']
                  for key,item in items.items() if item.get('action') in ('direct','proxy','block')}
            for kind,items in main['categories'].items()}


def recommendation(kind,key,reference):
    """Viewer suggestions for an RF-oriented policy; does not alter DAT contents."""
    name=key.lower().replace('-','_')
    if name in reference.get(kind,{}):
        return reference[kind][name],'Рекомендация Tachyon для соответствующей категории'
    if kind=='geoip':
        return ('direct' if name in {'private','ru','ru_whitelist','direct'} else 'proxy',
                'Рекомендация просмотрщика для РФ. Проверьте под свою схему.')
    if any(word in name for word in ('blocked','blocklist','antifilter','refilter','geoblock')):
        return 'proxy','Рекомендация для РФ — списки ограниченного доступа'
    if any(word in name for word in ('category_ads','category_betting','category_gambling','telemetry','win_spy','win_extra','phishing','malware','botnet')):
        return 'block','Рекомендация — реклама, телеметрия или вредоносные ресурсы'
    if name in {'private','category_ru','ru_whitelist','ru_only_inside','ru_available_only_inside'} or name.endswith(('_bank_ru','_gov_ru')):
        return 'direct','Рекомендация для РФ — локальные или российские сервисы'
    return 'proxy','Рекомендация просмотрщика для РФ. Сервис идёт через прокси по умолчанию.'


def apply_routes(site):
    from unified_merge import canonical
    site=Path(site)
    reference=reference_actions(json.loads((site/'build.json').read_bytes()))
    for project in ('runetfreedom','loyalsoldier'):
        path=site/project/'catalog.json'
        catalog=json.loads(path.read_bytes())
        for kind,items in catalog['categories'].items():
            for item in items:
                item['title']=item.get('title',item['id']).removesuffix(' · Пример автора для Китая')
                item['action'],item['route_hint']=recommendation(kind,canonical(kind,project,item['id']),reference)
                item['route_origin']='viewer-policy'
        path.write_text(json.dumps(catalog,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf8')
