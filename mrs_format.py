"""MRS contains supported rules only. Full DAT/SRS/JSON are never filtered."""
import ipaddress
import re

LABELS={'regex':'регулярные выражения','keyword':'ключевые слова','invalid_domains':'неподдерживаемые доменные записи'}

def plan(kind,values):
    excluded={}
    if kind=='geoip':
        lines=sorted({str(ipaddress.ip_network(v,strict=False)) for v in values.get('cidr',())})
        mode='ipcidr'
        for key,items in values.items():
            if key!='cidr' and items:excluded[key]=len(items)
    elif kind=='geosite':
        lines=set()
        mode='domain'
        for key,items in values.items():
            if key not in ('full','suffix'):
                if items:excluded[key]=len(items)
                continue
            for value in items:
                if re.fullmatch(r'[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*',value):
                    lines.add(('+.' if key=='suffix' else '')+value)
                else:excluded['invalid_domains']=excluded.get('invalid_domains',0)+1
        lines=sorted(lines)
    else:raise ValueError('Unknown MRS kind')
    info={'partial':bool(excluded),'included':len(lines),'excluded':excluded}
    return lines,mode,info

def notice(info):
    if not info.get('partial'):return ''
    skipped='; '.join(LABELS.get(k,k)+' — '+str(n) for k,n in info['excluded'].items())
    return 'Частичный MRS: не вошли '+skipped+'. Полные правила сохранены в DAT/SRS/JSON.'

def author_notice(values):
    regex=len(values.get('regex',()))
    keywords=len(values.get('keyword',()))
    if not(regex or keywords):return ''
    parts=[]
    if regex:parts.append('регулярные выражения пропущены — '+str(regex))
    if keywords:parts.append('keyword преобразованы автором в доменные шаблоны — '+str(keywords))
    return 'MRS автора: '+'; '.join(parts)+'. Поведение может отличаться от полного DAT/SRS.'
