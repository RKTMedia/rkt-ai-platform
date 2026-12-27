"""
title: RKT Web
author: RKT
version: 1.1.0
description: Read live web pages and search the public web.
"""
import asyncio
import os, shutil
import html
import ipaddress
import re
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from xml.etree import ElementTree

USER_AGENT = 'Mozilla/5.0 (compatible; RKTWeb/1.0)'
MAX_BYTES = 3 * 1024 * 1024
MAX_CHARS = 18000

class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ignored = 0
        self.in_title = False
        self.title = []
        self.parts = []
        self.links = []
        self.current_href = None
        self.current_link = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('script', 'style', 'noscript', 'svg', 'template'):
            self.ignored += 1
        if tag == 'title': self.in_title = True
        if self.ignored: return
        if tag in ('p', 'h1', 'h2', 'h3', 'h4', 'li', 'article', 'main', 'br', 'section'):
            self.parts.append('\n')
        if tag == 'a' and attrs.get('href'):
            self.current_href = attrs['href']
            self.current_link = []

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'noscript', 'svg', 'template') and self.ignored:
            self.ignored -= 1
        if tag == 'title': self.in_title = False
        if not self.ignored and tag == 'a' and self.current_href:
            text = ' '.join(' '.join(self.current_link).split())
            if text: self.links.append((text, self.current_href))
            self.current_href = None

    def handle_data(self, data):
        if self.in_title: self.title.append(data)
        if self.ignored or self.in_title: return
        content = ' '.join(data.split())
        if content:
            self.parts.append(content + ' ')
            if self.current_href: self.current_link.append(content)

def fetch(url):
    deadline = time.monotonic() + 35
    for _ in range(6):
        remaining = deadline - time.monotonic()
        if remaining <= 0: raise TimeoutError('Истекло время чтения страницы.')
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password:
            raise ValueError('Укажите публичный HTTP(S)-адрес без логина и пароля.')
        port = parts.port or (443 if parts.scheme == 'https' else 80)
        if port not in (80, 443): raise ValueError('Поддерживаются публичные веб-порты 80 и 443.')
        host = parts.hostname.encode('idna').decode('ascii')
        addresses = {item[4][0].split('%', 1)[0] for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
        if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):
            raise ValueError('Для этого инструмента доступны только публичные адреса.')
        ipv4 = sorted(ip for ip in addresses if ipaddress.ip_address(ip).version == 4)
        if not ipv4: raise ValueError('Не найден публичный IPv4-адрес сайта.')
        # Pin the validated DNS result and disable proxy/redirect handling, so each hop is checked.
        p = subprocess.run([r'C:\Windows\System32\curl.exe' if os.name=='nt' else (shutil.which('curl') or 'curl'), '--disable', '--silent', '--show-error',
                            '--globoff', '--noproxy', '*', '--proto', '=http,https', '--max-time', str(round(remaining,2)),
                            '--max-filesize', str(MAX_BYTES), '--user-agent', USER_AGENT,
                            '--resolve', f'{host}:{port}:{ipv4[0]}', '--dump-header', '-', '--', url],
                           capture_output=True, timeout=remaining+2,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if p.returncode != 0:
            raise RuntimeError('Ошибка HTTP-запроса, код curl ' + str(p.returncode))
        headers, sep, body = p.stdout.partition(b'\r\n\r\n')
        if not sep: raise RuntimeError('Не удалось прочитать ответ сайта.')
        header_lines = headers.decode('iso-8859-1', errors='replace').split('\r\n')
        match = re.match(r'HTTP/\S+\s+(\d{3})', header_lines[0])
        if not match: raise RuntimeError('Не удалось определить статус ответа.')
        status = int(match.group(1))
        headers_map = {}
        for line in header_lines[1:]:
            key, sep, value = line.partition(':')
            if sep: headers_map[key.lower().strip()] = value.strip()
        if 300 <= status < 400 and headers_map.get('location'):
            url = urllib.parse.urljoin(url, headers_map['location'])
            continue
        if status >= 400: raise RuntimeError(f'Сайт вернул HTTP {status}.')
        content_type = headers_map.get('content-type', 'application/octet-stream')
        match = re.search(r'charset\s*=\s*([\w-]+)', content_type, flags=re.I)
        charset = match.group(1) if match else 'utf-8'
        try: text = body.decode(charset, errors='replace')
        except LookupError: text = body.decode('utf-8', errors='replace')
        return url, content_type.split(';', 1)[0].strip().lower(), text, False
    raise ValueError('Слишком много перенаправлений.')

class BingParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_result = False
        self.result_depth = 0
        self.in_heading = False
        self.href = None
        self.title = []
        self.results = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'li' and 'b_algo' in attrs.get('class', '').split():
            self.in_result, self.result_depth = True, 1
        elif self.in_result and tag == 'li': self.result_depth += 1
        if self.in_result and tag == 'h2': self.in_heading = True
        if self.in_result and self.in_heading and tag == 'a' and attrs.get('href'):
            self.href, self.title = attrs['href'], []

    def handle_endtag(self, tag):
        if tag == 'a' and self.href:
            title = ' '.join(' '.join(self.title).split())
            if title: self.results.append((title, self.href))
            self.href = None
        if tag == 'h2': self.in_heading = False
        if tag == 'li' and self.in_result:
            self.result_depth -= 1
            if not self.result_depth: self.in_result = False

    def handle_data(self, data):
        if self.href: self.title.append(data)

class Tools:
    def __init__(self):
        pass

    async def read_web_page(self, url: str) -> str:
        """
        Open a live web page by URL and read its title, text and links. Use when the user asks to open, read or inspect an actual page. This fetches HTML; JavaScript-only content may not appear.
        :param url: Complete http or https URL to inspect.
        :return: Page title, extracted text, links and truncation notice, or an explicit error.
        """
        try:
            final_url, content_type, text, limited = await asyncio.to_thread(fetch, url.strip())
            if content_type == 'text/plain':
                body = text
                links = []
                title = ''
            elif content_type in ('text/html', 'application/xhtml+xml'):
                parser = PageParser()
                parser.feed(text)
                title = ' '.join(' '.join(parser.title).split())
                body = re.sub(r'\n\s*\n+', '\n', ''.join(parser.parts)).strip()
                links = [(label, urllib.parse.urljoin(final_url, href)) for label, href in parser.links[:35]]
            else:
                return f'Открыт {final_url}, но тип {content_type} не поддерживается этим инструментом.'
            truncated = limited or len(body) > MAX_CHARS
            body = body[:MAX_CHARS]
            link_text = '\n'.join(f'- {label[:140]}: {href}' for label, href in links)
            result = f'URL: {final_url}\nЗаголовок: {title}\nТекст страницы:\n{body}'
            if link_text: result += '\nСсылки:\n' + link_text
            if truncated: result += '\n[Содержимое сокращено по длине.]'
            if not body: result += '\n[Текст не найден; странице может требоваться JavaScript.]'
            return result
        except Exception as exc:
            return f'Не удалось открыть страницу: {type(exc).__name__}: {str(exc)[:350]}'

    async def search_web(self, query: str) -> str:
        """
        Search the public web for current information and return result titles and URLs. Open important results using read_web_page before drawing conclusions.
        :param query: Search terms.
        :return: Search results with titles and links, or an explicit error.
        """
        try:
            query = query.strip()
            if not query or len(query) > 1000: return 'Укажите поисковый запрос длиной до 1000 символов.'
            url = 'https://www.bing.com/search?' + urllib.parse.urlencode({'q': query,'format':'rss'})
            final_url, content_type, text, _ = await asyncio.to_thread(fetch, url)
            if content_type in ('text/xml','application/xml','application/rss+xml'):
                entries=[(item.findtext('title',''),item.findtext('link',''),item.findtext('description',''))
                         for item in ElementTree.fromstring(text).findall('./channel/item')]
            else:
                parser=BingParser()
                parser.feed(text)
                entries=[(label,href,'') for label,href in parser.results]
            results = []
            seen = set()
            for label, href, snippet in entries:
                target = urllib.parse.urljoin(final_url, html.unescape(href))
                target_parts = urllib.parse.urlsplit(target)
                if 'duckduckgo.com' in (target_parts.hostname or ''):
                    target = urllib.parse.parse_qs(target_parts.query).get('uddg', [''])[0]
                if not target.startswith(('http://', 'https://')) or target in seen: continue
                seen.add(target)
                summary=' '.join(re.sub('<[^>]*>',' ',html.unescape(snippet)).split())[:400]
                result=f'- {label[:180]}: {target}'
                results.append(result+'\n  '+summary if summary else result)
                if len(results) >= 10: break
            return ('Результаты поиска:\n' + '\n'.join(results)) if results else 'Поисковый сервис не вернул ссылок; попробуйте другой запрос или откройте известный адрес.'
        except Exception as exc:
            return f'Ошибка поиска: {type(exc).__name__}: {str(exc)[:350]}'
