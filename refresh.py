"""Insurance4Dallas. Read fixed public feeds and prepare a small static JSON file.
No publishing credentials, site login, user input, network calls to media, or HTML output.
"""
import argparse
import datetime as dt
import email.utils
import html
import json
import os
import pyexpat
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit

CITIES = {'dallas': '26137', 'austin': '28521', 'irving': '2945'}
KINDS = ('NewsArticles','BlogPosts','Podcasts','Slideshows','Infographics','VideoPrs')
SOURCES = {city+'-'+kind:'https://clientcabin.com/distribution_feeds/company/'+num+'/'+kind+'/rss'
           for city,num in CITIES.items() for kind in KINDS}
BLOGS = ('www.evernote.com','www.dailymoss.com','telegra.ph','lifestyle.q923radio.com',
         'lifestyle.sharism.org','lifestyle.menstyle1.com','write.as','www.freeprnow.com','www.viv-media.com')
RULES = {
    'NewsArticles':{'markets.financialcontent.com':r'/[A-Za-z0-9_./-]+/article/[A-Za-z0-9_./-]+'},
    'BlogPosts':{host:r'/[A-Za-z0-9_.~/-]+' for host in BLOGS},
    'Podcasts':{'ampifire-ugr.ams3.cdn.digitaloceanspaces.com':r'/files/podcasts/[0-9]+\.mp3'},
    'VideoPrs':{'clientcabin.com':r'/files/video_rendered_files/[0-9]+\.mp4','vimeo.com':r'/[0-9]{5,14}/?'},
    'Infographics':{'ampifire.com':r'/infographics/image/[0-9]+'},
    'Slideshows':{'www.slideshare.net':r'/[A-Za-z0-9_./-]+','ampifire.com':r'/slideshows/[A-Za-z0-9_./-]+'}
}
MAX_XML = 2_097_152
MAX_JSON = 131072
BASE = Path(__file__).resolve().parent
BAD = re.compile(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069<>\[\]]')

def allowed(kind, value):
    if not isinstance(value,str) or not value.startswith('https://') or len(value)>1100:
        return False
    if not re.fullmatch(r'https://[a-z0-9.-]+/[A-Za-z0-9_.~/-]+',value) or '//' in value[8:] or '..' in value:
        return False
    u = urlsplit(value)
    return u.netloc in RULES[kind] and bool(re.fullmatch(RULES[kind][u.netloc], u.path))

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def fetch(url, max_bytes):
    req = urllib.request.Request(url, headers={'User-Agent':'Insurance4Dallas-Media/1.0',
                                              'Accept-Encoding':'identity'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(req,timeout=12) as f:
        if f.status != 200 or f.geturl() != url or f.headers.get('Content-Encoding','identity')!='identity':
            raise ValueError('Unexpected HTTP response')
        body = f.read(max_bytes+1)
        if not body or len(body)>max_bytes:
            raise ValueError('Unexpected response size')
        return body

def date(value):
    try:
        d=email.utils.parsedate_to_datetime(value)
    except (ValueError, TypeError, IndexError, OverflowError):
        try: d=dt.datetime.fromisoformat(value.replace('Z','+00:00'))
        except (AttributeError, TypeError, ValueError): return 0
    if d.tzinfo is None: d=d.replace(tzinfo=dt.timezone.utc)
    return max(0,int(d.timestamp()))

def plain(value):
    text=html.unescape((value or '')[:8192])
    text=re.sub(r'<(script|style)\b[^>]*>.*?</\1\s*>',' ',text,flags=re.I|re.S)
    text=re.sub(r'<[^>]{0,2048}>',' ',text)
    return ' '.join(BAD.sub(' ',text).split()).replace(' ,',',').replace(' .','.')

def limit(kind): return 2 if kind=='VideoPrs' else 3

def read_feed(key, data, now):
    if not (0<len(data)<=MAX_XML) or b'\x00' in data:
        raise ValueError('Invalid XML size/encoding')
    text=data.decode('utf-8-sig','strict')
    if re.search(r'<!\s*(?:doctype|entity)\b',text,re.I):
        raise ValueError('DTD and entities are disabled')
    root=ET.fromstring(text)
    ch=root.find('channel')
    if (root.tag!='rss' or len(root.findall('channel'))!=1 or ch is None
        or ch.findtext('link','').strip()!=SOURCES[key]):
        raise ValueError('Unexpected RSS channel')
    kind=key.split('-')[1]
    nodes=ch.findall('item')
    if len(nodes)>1600: raise ValueError('Oversized channel')
    entries=[]
    for node in nodes:
        stamp=date(node.findtext('pubDate',''))
        title=plain(node.findtext('title'))
        if stamp>now+300 or not title or len(title)>300: continue
        candidates=[node.findtext('link',''),node.findtext('url','')]
        candidates.extend(e.get('url','') for e in node.findall('enclosure'))
        url=next((v.strip() for v in candidates if v and allowed(kind,v.strip())),'')
        if kind in ('VideoPrs','Podcasts','Infographics') and not url: continue
        # A missing or non-HTTPS editorial link yields plain text, never a guessed URL.
        summary=''
        if kind in ('NewsArticles','BlogPosts','Slideshows'):
            source=node.findtext('description') or node.findtext('{http://purl.org/rss/1.0/modules/content/}encoded','')
            if kind=='Slideshows': source=source.split('</p>',1)[0]
            summary=plain(source)
            if summary.casefold().startswith(title.casefold()): summary=summary[len(title):].strip()
            words=summary.split()
            summary=' '.join(words[:40])
            if len(words)>40 or len(summary)>510: summary=summary[:510].rstrip()+'…'
        entries.append(dict(title=title, stamp=stamp, url=url, summary=summary))
    ordered=[]; urls=set(); titles=set()
    for e in sorted(entries,key=lambda item:-item['stamp']):
        label=e['title'].casefold()
        target=e['url'].rstrip('/')
        if label in titles or (target and target in urls): continue
        ordered.append(e); urls.add(target); titles.add(label)
        if len(ordered)==limit(kind): break
    if nodes and not ordered: raise ValueError('No usable entries')
    return ordered, date(ch.findtext('pubDate',''))

def validate(doc, now):
    if doc.get('schema')!=1 or set(doc['feeds'])!=set(SOURCES): raise ValueError('Unknown edition')
    for key,feed in doc['feeds'].items():
        kind=key.split('-')[1]
        if set(feed)!={'checked','items'} or type(feed['checked'])!=int or not 0<feed['checked']<=now+300:
            raise ValueError('Invalid check time')
        if type(feed['items'])!=list or len(feed['items'])>limit(kind): raise ValueError('Wrong count')
        last=now+300
        for e in feed['items']:
            if set(e)!={'title','stamp','url','summary'} or type(e['stamp'])!=int or not 0<=e['stamp']<=last:
                raise ValueError('Malformed item')
            for k,n in [('title',300),('summary',511)]:
                if not isinstance(e[k],str) or len(e[k])>n or BAD.search(e[k]): raise ValueError('Unsafe text')
            if not e['title'].strip(): raise ValueError('Empty title')
            if not allowed(kind,e['url']) and not (kind in ('BlogPosts','NewsArticles','Slideshows') and e['url']==''):
                raise ValueError('Unapproved destination')
            last=e['stamp']
    return doc

def previous(owner, now):
    seed=validate(json.loads((BASE/'seed.json').read_text(encoding='utf8')),now)
    if not owner or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,38}',owner):
        raise ValueError('Expected GitHub owner')
    url='https://'+owner+'.github.io/news-and-media/news.json'
    try:
        state=validate(json.loads(fetch(url,MAX_JSON)),now)
        for key in SOURCES:
            if state['feeds'][key]['checked']<seed['feeds'][key]['checked']:
                raise ValueError('Stale previous edition')
        return state
    except urllib.error.HTTPError as e:
        if e.code==404: return seed
        raise

def refresh(state, now, reader=fetch):
    count=0
    for key,url in SOURCES.items():
        old=state['feeds'][key]
        try:
            items,source_time=read_feed(key,reader(url,MAX_XML),now)
            if not items and old['items']: raise ValueError('Empty response for a populated feed')
            if items and old['items'] and items[0]['stamp']<old['items'][0]['stamp']:
                raise ValueError('Older than saved entries')
            state['feeds'][key]={'checked':now, 'items':items}
            count+=1
            print(key,len(items),'items')
        except (ValueError,ET.ParseError,OSError,OverflowError,TimeoutError) as exc:
            reason='HTTP '+str(exc.code) if isinstance(exc,urllib.error.HTTPError) else type(exc).__name__
            print('::warning::'+key+' kept its saved items ('+reason+')')
    if not count: raise RuntimeError('All feeds unavailable. Previous publication unchanged.')
    print('Successful channel checks',count,'of',len(SOURCES))
    return validate(state,now)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--owner',required=True)
    args=parser.parse_args()
    if pyexpat.version_info<(2,7,2): raise RuntimeError('Use an updated Python build with Expat 2.7.2 or later.')
    now=int(time.time())
    doc=refresh(previous(args.owner.lower(),now),now)
    raw=json.dumps(doc,ensure_ascii=False,separators=(',',':')).encode('utf8')
    if len(raw)>MAX_JSON: raise ValueError('Edition too large')
    folder=BASE/'public'
    folder.mkdir(exist_ok=True)
    draft=folder/'news.tmp'
    draft.write_bytes(raw)
    os.replace(draft,folder/'news.json')

if __name__=='__main__': main()
