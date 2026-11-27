"""AIM OS HF27: opt-in, bounded public-web tools running as the unprivileged aimweb UID.

This module has no privileged host-management functionality. The gateway launches
it through setpriv as aimweb; it does not inherit the gateway's root UID.
Untrusted web text is always returned as data, never interpreted as instructions.

Policy note: users who need a hard SSRF boundary must ALSO restrict aimweb's
network egress at the firewall/network namespace. DNS preflight alone cannot
eliminate all DNS-rebinding or browser network-stack races.
"""
from __future__ import annotations
import base64
import html
from html.parser import HTMLParser
import ipaddress
import json
import os
import re
import socket
import sys
from urllib.parse import urljoin, urlsplit, urlunsplit

MAX_REQUEST = 16384
MAX_RESPONSE = 800000
MAX_BODY = 20000
MAX_SCREENSHOT = 500000
USER_AGENT = 'AIM-OS-Web-Research/27 (read-only; no cookies)'

class WebToolError(ValueError):
    pass


def bounded_int(value, default, minimum, maximum):
    if value is None: return default
    if isinstance(value,bool) or not isinstance(value,int) or not minimum <= value <= maximum:
        raise WebToolError(f'Expected integer in [{minimum}, {maximum}]')
    return value


def allowed_hosts():
    raw=os.getenv('AIM_WEB_ALLOWED_DOMAINS','').strip()
    hosts=[x.strip().lower().rstrip('.') for x in raw.split(',') if x.strip()]
    for host in hosts:
        if not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+',host):
            raise WebToolError('Invalid AIM_WEB_ALLOWED_DOMAINS configuration')
    return hosts


def public_url(value, *, resolve=True, enforce_allowlist=True):
    if not isinstance(value,str) or len(value)>2048 or any(ord(c)<33 for c in value):
        raise WebToolError('Invalid URL')
    parsed=urlsplit(value)
    if parsed.scheme not in ('https','http') or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise WebToolError('Only public HTTP(S) URLs without credentials/fragments are accepted')
    host=parsed.hostname.lower().rstrip('.')
    if not host or host.endswith(('.local','.localhost','.internal','.lan','.home','.test','.onion')) or host in ('localhost','metadata.google.internal'):
        raise WebToolError('Private or special-use host is blocked')
    try: literal=ipaddress.ip_address(host)
    except ValueError:literal=None
    if literal is not None and not literal.is_global:
        raise WebToolError('Non-public literal network address blocked')
    try: port=parsed.port
    except ValueError: raise WebToolError('Invalid port') from None
    if port not in (None,80,443):raise WebToolError('Nonstandard network ports are disabled')
    names=allowed_hosts() if enforce_allowlist else []
    if names and not any(host==n or host.endswith('.'+n) for n in names):
        raise WebToolError('Host is not on the configured public domain allowlist')
    if resolve:
        try: addresses=socket.getaddrinfo(host,port or (443 if parsed.scheme=='https' else 80),type=socket.SOCK_STREAM)
        except OSError:raise WebToolError('DNS resolution failed') from None
        if not addresses:raise WebToolError('DNS resolution returned no addresses')
        for record in addresses:
            addr=ipaddress.ip_address(record[4][0].split('%')[0])
            if not addr.is_global:raise WebToolError('Non-public network address blocked')
    return urlunsplit((parsed.scheme,parsed.netloc,parsed.path or '/',parsed.query,''))


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True);self.depth=0;self.parts=[];self.title='';self.title_on=False
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style','noscript','svg','template'):self.depth+=1
        elif tag=='title':self.title_on=True
        if tag in ('p','div','li','br','h1','h2','h3','tr','section'):self.parts.append('\n')
    def handle_endtag(self,tag):
        if tag in ('script','style','noscript','svg','template'):self.depth=max(0,self.depth-1)
        elif tag=='title':self.title_on=False
    def handle_data(self,data):
        if self.depth:return
        if self.title_on:self.title+=data
        else:self.parts.append(data)
    def extract(self):
        return re.sub(r'[ \t]+',' ',re.sub(r'\n\s*\n+','\n',''.join(self.parts))).strip()


def _http_get(url,*,params=None,headers=None,allowed_redirects=3,provider_request=False):
    import httpx
    current=public_url(url,enforce_allowlist=not provider_request)
    for redirect in range(allowed_redirects+1):
        with httpx.Client(timeout=httpx.Timeout(12,connect=5),follow_redirects=False,trust_env=False,
                          headers={'User-Agent':USER_AGENT,'Accept':'text/html,application/json,text/plain'}) as client:
            with client.stream('GET',current,params=params if redirect==0 else None,headers=headers) as response:
                if response.status_code in (301,302,303,307,308):
                    if redirect>=allowed_redirects:raise WebToolError('Redirect limit exceeded')
                    destination=response.headers.get('location')
                    if not destination:raise WebToolError('Redirect missing location')
                    proposed=public_url(urljoin(str(response.url),destination),enforce_allowlist=not provider_request)
                    if provider_request and urlsplit(proposed).hostname != urlsplit(current).hostname:
                        raise WebToolError('Search provider redirected to an unexpected host')
                    if provider_request and urlsplit(proposed).scheme != 'https':
                        raise WebToolError('Search provider redirect must remain HTTPS')
                    current=proposed
                    continue
                response.raise_for_status()
                body=bytearray()
                for chunk in response.iter_bytes():
                    if len(body)+len(chunk)>2_000_000:raise WebToolError('Remote response exceeds 2 MiB')
                    body.extend(chunk)
                return {'url':str(response.url),'content_type':response.headers.get('content-type',''),
                        'status':response.status_code,'body':bytes(body)}
    raise WebToolError('Redirect limit exceeded')


def fetch(args):
    url=public_url(args.get('url'))
    row=_http_get(url)
    ct=row['content_type'].lower()
    if not any(x in ct for x in ('text/html','text/plain','application/xhtml+xml')):
        raise WebToolError('This tool reads only HTML and plain-text pages')
    decoded=row['body'].decode('utf-8','replace')
    if 'html' in ct:
        parser=PlainText();parser.feed(decoded);text=parser.extract();title=parser.title.strip()
    else:text=decoded;title=''
    limit=bounded_int(args.get('max_chars'),12000,100,MAX_BODY)
    return {'source_url':row['url'],'title':title[:250],'text':text[:limit],
            'truncated':len(text)>limit,'untrusted_content':True}


def _search_results(data,provider,limit):
    if provider=='brave':
        raw=(data.get('web') or {}).get('results') or []
        rows=[{'title':r.get('title'),'url':r.get('url'),'snippet':r.get('description')} for r in raw]
    else:
        rows=[{'title':r.get('title'),'url':r.get('url'),'snippet':r.get('content')} for r in data.get('results',[])]
    result=[]
    for r in rows:
        try: safe=public_url(str(r.get('url','')),resolve=False,enforce_allowlist=False)
        except WebToolError:continue
        result.append({'title':html.unescape(str(r.get('title') or ''))[:220],
                       'url':safe,'snippet':html.unescape(str(r.get('snippet') or ''))[:950]})
        if len(result)>=limit:break
    return result


def search(args):
    query=args.get('query')
    if not isinstance(query,str) or not 1<=len(query.strip())<=400:raise WebToolError('Search query must be 1-400 characters')
    count=bounded_int(args.get('max_results'),5,1,10)
    provider=os.getenv('AIM_WEB_SEARCH_PROVIDER','brave').lower()
    if provider=='brave':
        key=os.getenv('AIM_BRAVE_SEARCH_API_KEY','')
        if not key:raise WebToolError('Brave Search is not configured; provide AIM_BRAVE_SEARCH_API_KEY')
        row=_http_get('https://api.search.brave.com/res/v1/web/search',
                     params={'q':query,'count':count},headers={'X-Subscription-Token':key,'Accept':'application/json'},provider_request=True)
    elif provider=='searxng':
        base=os.getenv('AIM_SEARXNG_URL','')
        if not base:raise WebToolError('SearXNG URL is not configured')
        base=public_url(base).rstrip('/')
        if urlsplit(base).scheme!='https':raise WebToolError('SearXNG provider must use HTTPS')
        row=_http_get(base+'/search',params={'q':query,'format':'json'},provider_request=True)
    else:raise WebToolError('Unknown search provider')
    if 'json' not in row['content_type'].lower():raise WebToolError('Search provider did not return JSON')
    try:data=json.loads(row['body'])
    except (ValueError,TypeError):raise WebToolError('Search provider returned invalid JSON') from None
    return {'query':query,'provider':provider,'results':_search_results(data,provider,count),
            'untrusted_content':True,'citation_hint':'Cite the returned source URLs; verify claims against original pages.'}


async def browser(args,interactive=False):
    from playwright.async_api import async_playwright
    url=public_url(args.get('url'))
    actions=args.get('actions') or []
    if interactive:
        if os.getenv('AIM_BROWSER_INTERACTIVE_ENABLED','0')!='1':
            raise WebToolError('Interactive browsing is disabled by the administrator')
        if not allowed_hosts():raise WebToolError('Interactive browsing requires an explicit domain allowlist')
        if not isinstance(actions,list) or len(actions)>6:
            raise WebToolError('Interactive browsing accepts at most six actions')
    elif actions:raise WebToolError('Use aim_browser_interact for actions')
    timeout=bounded_int(args.get('timeout_ms'),15000,1000,30000)
    text_chars=bounded_int(args.get('max_chars'),10000,100,MAX_BODY)
    async with async_playwright() as playwright:
        process=await playwright.chromium.launch(headless=True,
            args=['--disable-dev-shm-usage','--no-first-run'])
        try:
            context=await process.new_context(accept_downloads=False,service_workers='block',
                java_script_enabled=True,ignore_https_errors=False,
                viewport={'width':1100,'height':760},user_agent=USER_AGENT)
            async def route_cb(route):
                req=route.request
                try:
                    public_url(req.url)
                    if req.method not in ('GET','HEAD'):raise WebToolError('Mutation request blocked')
                except WebToolError:
                    await route.abort();return
                await route.continue_()
            await context.route('**/*',route_cb)
            # No browser-originated websocket egress; all routed sockets are mocked.
            await context.route_web_socket('**/*', lambda ws: None)
            await context.add_init_script("Object.defineProperty(window, 'RTCPeerConnection', {value: undefined});")
            page=await context.new_page()
            page.set_default_timeout(min(timeout,5000))
            response=await page.goto(url,wait_until='domcontentloaded',timeout=timeout)
            if response is None:raise WebToolError('Navigation did not produce a page response')
            if response.status>=400:raise WebToolError('Page returned HTTP '+str(response.status))
            for action in actions:
                if not isinstance(action,dict) or set(action)-{'type','selector','value'}:
                    raise WebToolError('Invalid browser action fields')
                kind=action.get('type');selector=action.get('selector');value=action.get('value')
                if kind not in ('fill','click','select') or not isinstance(selector,str) or not 1<=len(selector)<=256:
                    raise WebToolError('Unsupported browser action')
                target=page.locator(selector).first
                if kind=='click':await target.click(timeout=5000)
                elif kind=='fill':
                    if not isinstance(value,str) or len(value)>2000:raise WebToolError('Invalid fill value')
                    await target.fill(value,timeout=5000)
                elif kind=='select':
                    if not isinstance(value,str) or len(value)>200:raise WebToolError('Invalid selection value')
                    await target.select_option(value,timeout=5000)
            final=public_url(page.url)
            body=await page.locator('body').evaluate('(el,limit) => el.innerText.slice(0,limit)',text_chars+1,timeout=5000)
            links=await page.locator('a[href]').evaluate_all(
                '(nodes) => nodes.slice(0,40).map(a => ({text:(a.innerText||"").slice(0,90),url:a.href}))')
            safe_links=[]
            for link in links:
                try:link['url']=public_url(link['url'],resolve=False,enforce_allowlist=False)
                except (WebToolError,KeyError):continue
                safe_links.append(link)
            result={'url':final,'title':(await page.title())[:250],'status':response.status,
                    'text':body[:text_chars],'truncated':len(body)>text_chars,
                    'links':safe_links,'untrusted_content':True,
                    'interaction_mode':'operator-enabled' if interactive else 'read-only'}
            if args.get('screenshot') is True:
                pic=await page.screenshot(type='png',full_page=False,animations='disabled',timeout=5000)
                if len(pic)>MAX_SCREENSHOT:
                    result['screenshot_error']='Screenshot exceeds 500 KB limit'
                else:result['screenshot_png_b64']=base64.b64encode(pic).decode('ascii')
            await context.close()
            return result
        finally:
            await process.close()


def dispatch(payload):
    action=payload.get('action');args=payload.get('arguments') or {}
    if not isinstance(args,dict):raise WebToolError('Tool arguments must be an object')
    if action=='search':return search(args)
    if action=='fetch':return fetch(args)
    if action=='browser_read':
        import asyncio
        return asyncio.run(browser(args))
    if action=='browser_interact':
        import asyncio
        return asyncio.run(browser(args,interactive=True))
    raise WebToolError('Unsupported web tool operation')


def main():
    raw=sys.stdin.buffer.read(MAX_REQUEST+1)
    if len(raw)>MAX_REQUEST:raise WebToolError('Tool request exceeds 16 KiB')
    payload=json.loads(raw)
    if not isinstance(payload,dict):raise WebToolError('Tool request must be an object')
    result=dispatch(payload)
    out=json.dumps({'ok':True,'result':result},separators=(',',':'),ensure_ascii=False).encode()
    if len(out)>MAX_RESPONSE:raise WebToolError('Tool response exceeds 800 KB')
    sys.stdout.buffer.write(out+b'\n')


if __name__=='__main__':
    try:main()
    except Exception as error:
        # Do not echo provider responses, request URLs or credentials in errors.
        print(json.dumps({'ok':False,'error':str(error)[:400] if isinstance(error,WebToolError) else type(error).__name__}),flush=True)
        sys.exit(1)
