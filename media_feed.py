"""Run from repository root. Writes only media.json."""
import json, re, html, email.utils, time, os, subprocess
from pathlib import Path
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
import xml.etree.ElementTree as ET
cities={'Dallas':26137,'Austin':28521,'Irving':2945}
kinds=['NewsArticles','BlogPosts','Podcasts','Slideshows','Infographics','VideoPrs']
def clean(s):
 return html.unescape(re.sub('<[^>]+>','',re.sub(r'</p>|<br[^>]*>|</li>', '\n\n',s or ''))).strip()[:50000]
def safe(s):
 s=(s or '').strip().replace('https://clientcabin.com/files/uploaded_images/https://','https://')
 p=urlsplit(s)
 return s if p.scheme=='https' and p.netloc in ('clientcabin.com','ampifire.com','ampifire-ugr.ams3.digitaloceanspaces.com','ampifire-ugr.ams3.cdn.digitaloceanspaces.com') else ''
def get(url,head=False):
 return subprocess.check_output(['curl','-fsS','--max-time','18','--max-filesize','6000000','--proto','=https']+(['-I'] if head else [])+[url])
def fetch(pair):
 c,k=pair
 try:
  file=Path('feeds')/f'{cities[c]}-{k}'
  xml=file.read_bytes() if os.getenv('TEST_FEEDS') else get(f'https://clientcabin.com/distribution_feeds/company/{cities[c]}/{k}/rss')
  if b'<!DOCTYPE' in xml.upper():raise ValueError('unexpected DTD')
  r=ET.fromstring(xml)
  if r.find('channel') is None:raise ValueError('no channel')
  def stamp(x):return int(email.utils.parsedate_to_datetime(x.findtext('pubDate')).timestamp())
  rows=[]
  for x in sorted(r.findall('channel/item'),key=stamp,reverse=True)[:18]:
   title=clean(x.findtext('title'))
   if not title or any(i['t']==title for i in rows):continue
   u=safe(x.find('enclosure').get('url') if x.find('enclosure') is not None else x.findtext('url') or x.findtext('link'))
   img=safe(next((n.get('url') or n.get('href') for n in x if n.tag.endswith(('}thumbnail','}image'))),''))
   if k=='Podcasts':
    if not u.lower().split('?')[0].endswith('.mp3'):continue
    if os.getenv('TEST_FEEDS'):
     if '200 '+u not in Path('results').read_text():continue
    else:
     try:
      if b'content-type: audio/' not in get(u,True).lower():continue
     except subprocess.CalledProcessError:continue
    img=img or safe(r.findtext('channel/image/url'))
   if k=='Infographics' or (k in ('NewsArticles','BlogPosts') and re.search(r'\.(png|jpe?g|webp)',u,re.I)):img=u or img
   rows.append(dict(t=title,d=stamp(x),s=clean(x.findtext('description'))[:750],b=clean(x.findtext('{*}encoded')) if k in ('NewsArticles','BlogPosts') else '',u=u if k in ('Podcasts','VideoPrs') else '',img=img))
   if len(rows)==6:break
  if not rows and r.findall('channel/item'):raise ValueError('no usable entries')
  return c,k,rows
 except Exception as e:
  print('Could not refresh',c,k,str(e)[:160]);return c,k,None
p=Path('media.json')
data=json.loads(p.read_text()) if p.exists() else {}
ok=0
with ThreadPoolExecutor(5) as pool:
 for c,k,rows in pool.map(fetch,[(c,k) for c in cities for k in kinds]):
  old=data.setdefault(c,{}).setdefault(k,[])
  if rows is not None:
   ok+=1
   if rows or not old:data[c][k]=rows
if not ok or not any(any(v.values()) for v in data.values()):raise SystemExit('No usable feed data')
p.write_text(json.dumps(data,ensure_ascii=False,indent=1))
print(ok,'feeds checked')
