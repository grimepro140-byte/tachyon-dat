import unittest
import tempfile
import json
import gzip
import hashlib
import sys
import types
from pathlib import Path
from unittest.mock import patch
from combined_build import field
from dat_reader import _site, _ip
from unified_merge import categories, scalar, canonical, ranges
import ipaddress

def dom(value, kind=2, attr=b''):
    return field(2, scalar(1,kind)+field(2,value.encode())+attr)

def cat(name, rules, meta=b''):
    return field(1, field(1,name.encode())+b''.join(rules)+meta)

def cidr(value, extras=b''):
    net=ipaddress.ip_network(value)
    return field(2,field(1,net.network_address.packed)+scalar(2,net.prefixlen)+extras)

class UnionTests(unittest.TestCase):
    def test_symmetric_domains_and_updates(self):
        a=cat('youtube',[dom('example.org'),dom('a.example.org'),dom('a.example.org',3),dom('^yt[0-9]+$',1)])
        b=cat('YOUTUBE',[dom('example.org'),dom('unique.test',3)])
        sources=[('tachyon',a),('runetfreedom',b)]
        first=list(categories('geosite',sources))
        second=list(categories('geosite',list(reversed(sources))))
        self.assertEqual(first[0][1],second[0][1])
        values={(e['type'],e['value']) for e in _site(first[0][1])['entries']}
        self.assertEqual(values,{('suffix','example.org'),('regex','^yt[0-9]+$'),('full','unique.test')})
        self.assertEqual(first[0][3]['exact_duplicates'],1)
        self.assertEqual(first[0][3]['covered_rules'],2)
        changed=list(categories('geosite',[('runetfreedom',b)]))
        self.assertEqual(len(_site(changed[0][1])['entries']),2)
    def test_attributes_and_types(self):
        attr=field(3,field(1,b'cn'))
        unknown=field(19,b'unknown')
        data=cat('youtube',[dom('example.org',2,attr),dom('child.example.org',3),
                            dom('example.org',3,attr),dom('example.org',0),
                            dom('unknown.example',3,unknown)])
        merged=list(categories('geosite',[('loyalsoldier',data)]))[0][1]
        self.assertIn(attr,merged)
        self.assertIn(unknown,merged)
        records=_site(merged)['entries']
        self.assertEqual(len(records),4)
        self.assertIn({'type':'full','value':'child.example.org'},records)
    def test_ip_coverage(self):
        a=cat('GEOIP_US',[cidr('192.0.2.0/25'),cidr('2001:db8::/33')])
        b=cat('US',[cidr('192.0.2.128/25'),cidr('192.0.2.0/25'),cidr('2001:db8:8000::/33')])
        merged=list(categories('geoip',[('tachyon',a),('runetfreedom',b)]))
        self.assertEqual(merged[0][0],'us')
        values={v['value'] for v in _ip(merged[0][1])['entries']}
        self.assertEqual({ipaddress.ip_network(x) for x in values},{ipaddress.ip_network('192.0.2.0/24'),ipaddress.ip_network('2001:db8::/32')})
    def test_inverse_stays_separate(self):
        a=cat('PRIVATE',[cidr('10.0.0.0/8')])
        b=cat('PRIVATE',[cidr('172.16.0.0/12')],scalar(3,1))
        merged=list(categories('geoip',[('runetfreedom',a),('loyalsoldier',b)]))
        self.assertEqual({x[0] for x in merged},{'private','private_inverse'})
        self.assertEqual(sum(bool(_ip(x[1]).get('inverse')) for x in merged),1)
    def test_aliases_and_future_categories(self):
        self.assertEqual(canonical('geosite','tachyon','ru_blocked_all'),'ru_blocked_all')
        self.assertEqual(canonical('geosite','runetfreedom','antifilter-download'),'ru_blocked_all')
        self.assertEqual(canonical('geosite','roscomvpn','new-project-list'),'new_project_list')
        self.assertNotEqual(canonical('geosite','loyalsoldier','category-games-!cn'),canonical('geosite','tachyon','games_all'))

class BuildIntegrationTests(unittest.TestCase):
    def test_artifacts_are_readable_and_sources_unchanged(self):
        from combined_build import build, SOURCES, cached_source
        with tempfile.TemporaryDirectory() as work:
            site=Path(work)/'site'
            site.mkdir()
            root={'id':'test','checked_at':'2026-01-01T00:00:00Z','categories':{},'files':{},'data':{}}
            for source in SOURCES:
                catalog={'id':source,'tag':'test','categories':{},'sha256':{}}
                for kind in ('geosite','geoip'):
                    raw=cat('YOUTUBE',[dom(source+'.test')]) if kind=='geosite' else cat('US',[cidr('192.0.2.0/24')])
                    name=kind+'.dat'
                    key='youtube' if kind=='geosite' else 'us'
                    digest=hashlib.sha256(raw).hexdigest()
                    catalog['categories'][kind]=[{'id':key,'count':1}]
                    catalog['sha256'][name]=digest
                    if source=='tachyon':
                        root['categories'][kind]={key:{'count':1}}
                        root['files'][kind]={'sha256':digest}
                        root['data'][kind]='data/'+kind+'.gz'
                        path=site/root['data'][kind]
                        path.parent.mkdir(exist_ok=True)
                        path.write_bytes(gzip.compress(raw))
                    elif source=='roscomvpn':
                        cached_source(site,source,kind).write_bytes(raw)
                    else:
                        path=site/source/name
                        path.parent.mkdir(exist_ok=True)
                        path.write_bytes(raw)
                if source!='tachyon':
                    path=site/source/'catalog.json'
                    path.parent.mkdir(exist_ok=True)
                    path.write_text(json.dumps(catalog))
            (site/'build.json').write_text(json.dumps(root))
            originals={p:hashlib.sha256(p.read_bytes()).digest() for p in site.rglob('*') if p.is_file()}
            def render(item,kind,dest):
                return {'id':item['id'],'count':len(item['entries']),'files':{}}
            stub=types.SimpleNamespace(export_category=render,write_category_pages=lambda *a:None)
            with patch.dict(sys.modules,{'online_build':stub}):
                output,manifest=build(site,'example/repo')
            parsed=json.loads((site/'combined/catalog.json').read_bytes())
            self.assertEqual(parsed['categories']['geosite']['youtube']['count'],4)
            self.assertEqual(parsed['categories']['geoip']['us']['count'],1)
            self.assertEqual(parsed['mapping']['geosite']['roscomvpn_youtube'],'youtube')
            for kind in ('geosite','geoip'):
                name=kind+'.dat'
                sidecar=(output/(name+'.sha256')).read_text().split()
                self.assertEqual(sidecar,[hashlib.sha256((output/name).read_bytes()).hexdigest(),name])
            for name in ('Sources.json','CategoryMapping.json','DeduplicationReport.json'):
                json.loads((output/name).read_bytes())
            for path,digest in originals.items():
                self.assertEqual(hashlib.sha256(path.read_bytes()).digest(),digest)

unittest.main()
