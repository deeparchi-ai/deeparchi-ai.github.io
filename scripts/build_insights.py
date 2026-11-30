#!/usr/bin/env python3
"""Reprint the seven authorized public originals as script-free static HTML.

Inputs are raw UTF-8 public WeChat captures, kept outside the repository. No
fallback text is supplied: a missing original, date, credit or image fails the
build. --download-assets uses the environment's existing network configuration;
it never changes proxies or tries to solve a CAPTCHA. Standard library only.
"""
import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = 'https://www.deeparchi.com.cn'
UA = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 MicroMessenger/8.0.50'
SOURCES = [
    ('blm-framework', '2026-05-15', '-WVQ5_ZzYOx5vtstK0HlOw', 'strategy'),
    ('leader-coding', '2026-11-08', 'm1YKJeBDUe_YZN_DbnbAaw', 'strategy'),
    ('collaboration-ai', '2026-05-25', '_4BRAfhHLcn3Ke_WbCBvLA', 'strategy'),
    ('architecture-transformation', '2026-06-04', 'W-yaxe_TxA3HN7-JkUfuKg', 'strategy'),
    ('tacit-knowledge', '2026-06-26', '-87NRHhzDBDxZ_HhChgPTA', 'strategy'),
    ('a2a-verifiable-delegation', '2026-10-20', 'UCoNh_YRjykbPDAULXUzHQ', 'agents'),
    ('a2a-http', '2026-11-07', 'iIL57aL44GOcY5IpoNylLA', 'agents'),
]
VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}
DROP = {'script', 'style', 'noscript', 'template'}
ALLOWED = set('div section p span br strong b em i u s del blockquote h1 h2 h3 h4 h5 h6 ul ol li table thead tbody tfoot tr th td pre code hr a img figure figcaption dl dt dd sup sub colgroup col wbr'.split())
TRACKING = {'scene', 'from', 'clicktime', 'enterid', 'ascene', 'wx_header', 'srcid', 'sharer_shareinfo', 'sharer_shareinfo_first', 'exportkey', 'pass_ticket'}
FOOTER_ENTRY = '<a href="insights/">核心洞察文章</a>'
# Missing source alt text is supplemented only after visual review of the exact
# downloaded originals. Values describe the existing image title/caption; they
# never add text to the reprinted article body.
REVIEWED_IMAGE_ALT = {
    'f95f953549df99c0590594db': '三类证据，回答三个不同的问题',
    '5ffcfb195f94483a1840204f': '图1：A2A 的逻辑协议架构及其与本域工具集成的关系',
    'e7989f35f626bd0e8d2d3038': '图2：可验证委托的应用层治理反馈',
    '0d9d6a826a28ea35cf9b1c33': 'A2A 能否成为默认协议：四个决定性问题',
}


@dataclass
class Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)

    def all(self, tag=None):
        if tag is None or self.tag == tag:
            yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.all(tag)

    def text(self):
        if self.tag in DROP:
            return ''
        return ''.join(c.text() if isinstance(c, Node) else c for c in self.children)

    def by_id(self, identifier):
        return next((n for n in self.all() if n.attrs.get('id') == identifier), None)


class Document(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.root = Node('document')
        self.stack = [self.root]
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = Node(tag, dict(attrs))
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def normalized(text):
    """Ignore Unicode layout whitespace only; preserve every other character/order."""
    return re.sub(r'\s+', '', text)


def digest(value):
    return sha256(value.encode('utf-8') if isinstance(value, str) else value).hexdigest()


def progress(scratch, path, state):
    with (scratch / 'progress.md').open('a', encoding='utf-8') as stream:
        stream.write(f'{datetime.now(timezone.utc).isoformat(timespec="seconds")}:{path.resolve()}:{state}\n')


def write(scratch, path, content, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding='utf-8')
    progress(scratch, path, state)


def source_article(raw, expected_date):
    doc = Document(raw).root
    body = doc.by_id('js_content')
    if body is None or not normalized(body.text()):
        raise ValueError('Original body missing/empty; CAPTCHA or unavailable source is a blocker')
    title_node = doc.by_id('activity-name')
    if title_node is None:
        title_node = next((n for n in doc.all('h1') if 'rich_media_title' in n.attrs.get('class', '')), None)
    if title_node is None or not title_node.text().strip():
        raise ValueError('Missing original public title')
    title = title_node.text().strip()
    credit = doc.by_id('js_author_name')
    author = credit.text().strip() if credit is not None else ''
    if not author:
        # Public byline is frequently an unnamed rich_media_meta_text span.
        credit = next((n for n in doc.all() if n.tag in ('span', 'a') and
                       'rich_media_meta_text' in n.attrs.get('class', '').split() and
                       n.attrs.get('id') not in ('publish_time', 'js_name') and n.text().strip()), None)
        author = credit.text().strip() if credit is not None else ''
    publisher_node = doc.by_id('js_name')
    publisher = publisher_node.text().strip() if publisher_node is not None else ''
    if not author or not publisher:
        raise ValueError('Original author/account credit requires inspection; never infer a universal author')
    time_node = doc.by_id('publish_time')
    time_text = time_node.text().strip() if time_node is not None else ''
    date_match = re.search(r'(20\d{2})[-年/.](\d{1,2})[-月/.](\d{1,2})', time_text)
    date_evidence = time_text
    if date_match:
        source_date = '-'.join([date_match[1], date_match[2].zfill(2), date_match[3].zfill(2)])
    else:
        timestamp = re.search(r'\b(?:var\s+)?ct\s*[:=]\s*[\"\']?(\d{10})', raw)
        if not timestamp:
            raise ValueError('No original publication time in public HTML; inspect source')
        from datetime import timedelta
        source_date = datetime.fromtimestamp(int(timestamp[1]), timezone(timedelta(hours=8))).date().isoformat()
        date_evidence = timestamp[0]
    if source_date != expected_date:
        raise ValueError(f'Publication date differs from authorized source: {source_date} != {expected_date}')
    return dict(title=title, author=author, publisher=publisher, date=source_date,
                date_evidence=date_evidence, body=body, doc=doc)


def safe_link(value, source_url):
    value = urljoin(source_url, value.strip())
    parts = urlsplit(value)
    if parts.scheme not in ('https', 'http', 'mailto') or parts.username or parts.password:
        return None
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if k.lower() not in TRACKING and not k.lower().startswith('utm_')])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def image_type(data):
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if data.startswith((b'GIF87a', b'GIF89a')):
        return 'gif'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'webp'
    raise ValueError('Downloaded image has unsupported/unsafe format, or is an error response')


def image_dimensions(data, extension):
    if extension == 'png':
        return int.from_bytes(data[16:20], 'big'), int.from_bytes(data[20:24], 'big')
    if extension == 'gif':
        return int.from_bytes(data[6:8], 'little'), int.from_bytes(data[8:10], 'little')
    return None


class Sanitizer:
    def __init__(self, scratch, slug, source_url, download):
        self.scratch, self.slug, self.source_url, self.download = scratch, slug, source_url, download
        self.images, self.removed, self.links = [], [], []
        self.asset_cache = scratch / 'asset-cache'
        self.asset_cache.mkdir(exist_ok=True)

    def image(self, node):
        attrs = node.attrs
        original = next((attrs[k] for k in ('data-src', 'data-original', 'data-wxsrc', 'src') if attrs.get(k) and not attrs[k].startswith('data:')), '')
        if not original:
            if not attrs.get('alt', '').strip():
                self.removed.append(dict(tag='img', reason='Empty image without any source/alt', attributes=attrs))
                return ''
            raise ValueError('Image with useful alt has no downloadable source')
        url = urljoin(self.source_url, original)
        parts = urlsplit(url)
        if parts.scheme != 'https' or parts.username or parts.password:
            raise ValueError(f'Unsafe image URL: {url}')
        key = digest(url)
        cache = self.asset_cache / key
        if not cache.exists():
            if not self.download:
                raise ValueError(f'Missing local image cache: {url}; run --download-assets in authorized network environment')
            with urlopen(Request(url, headers={'User-Agent': UA}), timeout=40) as response:
                data = response.read(25 * 1024 * 1024 + 1)
            if len(data) > 25 * 1024 * 1024:
                raise ValueError(f'Image exceeds 25 MiB: {url}')
            image_type(data)
            write(self.scratch, cache, data, f'Public image downloaded from {url}')
        data = cache.read_bytes()
        extension = image_type(data)
        dimensions = image_dimensions(data, extension)
        if dimensions and max(dimensions) <= 2 and not attrs.get('alt', '').strip():
            self.removed.append(dict(tag='img', reason='Decoded <=2px empty tracking/decorative image',
                                     url=url, dimensions=dimensions, sha256=digest(data), attributes=attrs))
            return ''
        path = ROOT / 'insights' / 'images' / f'{key[:24]}.{extension}'
        write(self.scratch, path, data, 'Local public inline article image; source mapping in integrity.json')
        source_alt = attrs.get('alt', '').strip()
        alt = source_alt or REVIEWED_IMAGE_ALT.get(key[:24], '')
        self.images.append(dict(source_url=url, path=path.relative_to(ROOT).as_posix(),
                                sha256=digest(data), bytes=len(data), alt=alt, source_alt=source_alt,
                                alt_provenance='source attribute' if source_alt else 'visually reviewed original image title/caption',
                                local_exists=path.is_file(), dimensions=dimensions))
        dim = f' width="{dimensions[0]}" height="{dimensions[1]}"' if dimensions else ''
        return f'<img src="images/{path.name}" alt="{escape(alt, quote=True)}"{dim} loading="lazy" decoding="async">'

    def render(self, node):
        if isinstance(node, str):
            return escape(node, quote=False)
        if node.tag in DROP:
            self.removed.append(dict(tag=node.tag, reason='Non-body script/style/template'))
            return ''
        if node.tag == 'img':
            return self.image(node)
        if node.tag in ('iframe', 'video', 'audio', 'object', 'embed', 'svg', 'canvas'):
            raise ValueError(f'Embedded {node.tag} requires source-specific preservation review')
        children = ''.join(self.render(c) for c in node.children)
        if node.tag not in ALLOWED:
            return children
        tag = 'h2' if node.tag == 'h1' else node.tag
        attrs = {}
        if node.attrs.get('id'):
            attrs['id'] = 'source-' + node.attrs['id']
        if tag == 'a' and node.attrs.get('href'):
            href = node.attrs['href']
            href = '#source-' + href[1:] if href.startswith('#') else safe_link(href, self.source_url)
            if href:
                attrs['href'] = href
                self.links.append(href)
        if node.attrs.get('title'):
            attrs['title'] = node.attrs['title']
        if tag in ('td', 'th'):
            for key in ('colspan', 'rowspan'):
                value = node.attrs.get(key, '')
                if re.fullmatch(r'[1-9]\d{0,2}', value):
                    attrs[key] = value
            if tag == 'th' and node.attrs.get('scope') in ('row', 'col', 'rowgroup', 'colgroup'):
                attrs['scope'] = node.attrs['scope']
        if tag == 'ol' and re.fullmatch(r'-?\d+', node.attrs.get('start', '')):
            attrs['start'] = node.attrs['start']
        classes = []
        if re.search(r'text-align\s*:\s*center', node.attrs.get('style', ''), re.I):
            classes.append('source-center')
        if tag == 'table':
            classes.append('source-table')
        if classes:
            attrs['class'] = ' '.join(classes)
        rendered_attrs = ''.join(f' {k}="{escape(v, quote=True)}"' for k, v in attrs.items())
        result = f'<{tag}{rendered_attrs}>' + ('' if tag in VOID else children + f'</{tag}>')
        if tag == 'table':
            result = f'<div class="table-scroll" role="region" aria-label="原文表格，可横向滚动" tabindex="0">{result}</div>'
        return result


def head(title, description, canonical, structured, image=None):
    og_image = image or '/assets/deeparchi-logo.png'
    data = json.dumps(structured, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')
    return f'''<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)}</title>
  <meta name="description" content="{escape(description, quote=True)}">
  <link rel="canonical" href="{canonical}">
  <meta property="og:type" content="{'article' if image else 'website'}">
  <meta property="og:title" content="{escape(title, quote=True)}">
  <meta property="og:description" content="{escape(description, quote=True)}">
  <meta property="og:url" content="{canonical}">
  <meta property="og:locale" content="zh_CN">
  <meta property="og:site_name" content="DeepArchi">
  <meta property="og:image" content="{ORIGIN}{og_image}">
  <link rel="icon" type="image/png" sizes="128x128" href="../assets/deeparchi-favicon.png">
  <link rel="stylesheet" href="../assets/insights.css">
  <script type="application/ld+json">{data}</script>
</head>
<body id="top">
<a class="skip-link" href="#main">跳到正文</a>
<header class="site-header"><div class="header-inner">
  <a class="brand" href="../"><img src="../assets/deeparchi-logo.png" width="498" height="512" alt="DeepArchi 公司标志"><span>DeepArchi</span></a>
  <nav aria-label="主导航"><a href="../">首页</a><a href="./">洞察文章库</a></nav>
</div></header>
'''


def breadcrumb(title=None, canonical=None):
    items = [('首页', ORIGIN + '/'), ('核心洞察文章', ORIGIN + '/insights/')]
    if title:
        items.append((title, canonical))
    return {'@type': 'BreadcrumbList', 'itemListElement': [
        {'@type': 'ListItem', 'position': i, 'name': name, 'item': url}
        for i, (name, url) in enumerate(items, 1)]}


def article_page(item, others, republished):
    canonical = f'{ORIGIN}/insights/{item["slug"]}.html'
    image = '/' + item['images'][0]['path'] if item['images'] else '/assets/deeparchi-logo.png'
    structured = {'@context': 'https://schema.org', '@graph': [
        {'@type': 'Article', '@id': canonical + '#article', 'headline': item['title'],
         'description': item['description'], 'inLanguage': 'zh-CN', 'url': canonical,
         'mainEntityOfPage': canonical, 'datePublished': item['date'],
         'dateModified': republished, 'author': {'@type': 'Person' if item['author'] == '邝谧' else 'Organization', 'name': item['author']},
         'publisher': {'@type': 'Organization', 'name': 'DeepArchi', 'url': ORIGIN + '/',
                       'logo': {'@type': 'ImageObject', 'url': ORIGIN + '/assets/deeparchi-logo.png'}},
         'isBasedOn': item['source_url'], 'image': ORIGIN + image},
        breadcrumb(item['title'], canonical)]}
    related = ''.join(f'<li><a href="{o["slug"]}.html">{escape(o["title"])}</a></li>' for o in others if o['slug'] != item['slug'])
    return head(item['title'] + '｜DeepArchi 核心洞察', item['description'], canonical, structured, image) + f'''
<main id="main" class="article-layout">
  <nav class="breadcrumbs" aria-label="面包屑"><a href="../">首页</a><span aria-hidden="true"> / </span><a href="./">核心洞察文章</a></nav>
  <article aria-labelledby="article-title">
    <header class="article-header"><p class="eyebrow">{'战略与 AI 转型' if item['group'] == 'strategy' else 'Agent 架构'}</p>
      <h1 id="article-title">{escape(item['title'])}</h1>
      <p class="byline">原文署名：{escape(item['author'])} · 公众号：{escape(item['publisher'])}</p>
      <p class="byline">原文发表于 <time datetime="{item['date']}">{item['date']}</time> · <a href="{item['source_url']}">阅读公众号原文</a></p>
      <aside class="reprint-note" aria-label="历史转载说明">历史文章全文转载 · 本站于 <time datetime="{republished}">{republished}</time> 转载。正文保留原文表述、参考资料与图表，观点和事实对应原发表日期；转载日期不表示原文观点已更新。</aside>
    </header>
    <div id="article-body" class="article-body">{item['html_body']}</div>
  </article>
  <aside class="related" aria-labelledby="related-title"><p class="eyebrow">继续阅读</p><h2 id="related-title">同一文章库中的其他洞察</h2><ul>{related}</ul></aside>
  <aside class="service-link"><p>围绕具体问题进一步交流：<a href="../index.html#insight-details">了解技术与战略洞察服务</a>。<a href="../apps/deepblm.html">使用 Deep BLM 规划工具</a>（推荐电脑端 ≥1024px；手工填写无需 AI，工具试用不代表 A2A 服务可用）。</p></aside>
</main>
<footer class="site-footer"><p>© 2026 DeepArchi · 上海申渡架固信息技术有限公司</p><p><a href="./">返回文章库</a><a href="../">首页</a><a href="#top">返回顶部 ↑</a></p></footer>
</body></html>
'''


def library_page(items):
    title = '核心洞察文章｜战略、AI 转型与 Agent 架构｜DeepArchi'
    description = '七篇公开发表的核心洞察全文：从 BLM 战略、AI 转型与隐性知识，到 A2A 架构与可验证委托。保留原文署名、发表日期、图表和参考资料。'
    structured = {'@context': 'https://schema.org', '@graph': [
        breadcrumb(), {'@type': 'CollectionPage', 'name': title, 'description': description,
                       'url': ORIGIN + '/insights/', 'inLanguage': 'zh-CN',
                       'mainEntity': {'@type': 'ItemList', 'numberOfItems': 7, 'itemListElement': [
                           {'@type': 'ListItem', 'position': i, 'name': a['title'],
                            'url': f'{ORIGIN}/insights/{a["slug"]}.html'} for i, a in enumerate(items, 1)]}}]}
    output = head(title, description, ORIGIN + '/insights/', structured) + '''
<main id="main" class="library-layout">
<header class="library-intro"><p class="eyebrow">DEEPARCHI INSIGHTS · 核心洞察</p><h1>从战略判断，<br>走向 AI 时代的架构实践。</h1><p class="lead">七篇核心文章，连接企业转型、知识创造与智能体协作。</p><p>这里收录已公开发表的历史文章全文。每篇保留原署名、发表时间、正文图表与参考资料，便于沿着同一问题深入阅读。</p><nav class="topic-nav" aria-label="文章主题"><a href="#strategy">战略与 AI 转型 <span>05</span></a><a href="#agents">Agent 架构 <span>02</span></a></nav></header>
'''
    for group, number, name, intro in [
        ('strategy', '01', '战略与 AI 转型', '从战略框架、领导者实践到企业架构，理解转型如何发生。'),
        ('agents', '02', 'Agent 架构', '从智能体互联到可验证委托，讨论 A2A 的协议与架构问题。')]:
        output += f'<section id="{group}" class="topic-section" aria-labelledby="{group}-title"><header class="topic-heading"><p class="eyebrow">{number} / 阅读主题</p><h2 id="{group}-title">{name}</h2><p>{intro}</p></header><div class="article-grid">'
        for article in sorted((a for a in items if a['group'] == group), key=lambda a: a['date'], reverse=True):
            output += f'''<article class="article-card"><p class="card-date"><time datetime="{article['date']}">{article['date']}</time> · 历史原文</p><h3><a href="{article['slug']}.html">{escape(article['title'])}</a></h3><p>{escape(article['description'])}</p><p class="card-author">{escape(article['author'])}</p><a class="read-link" href="{article['slug']}.html" aria-label="阅读全文：{escape(article['title'], quote=True)}">阅读全文 <span aria-hidden="true">↗</span></a></article>'''
        output += '</div></section>'
    return output + '''<aside class="library-end"><h2>从阅读，回到具体问题。</h2><p><a href="../index.html#insight-details">了解技术与战略洞察服务</a>，或返回首页查看现有工具。</p></aside></main>
<footer class="site-footer"><p>© 2026 DeepArchi · 上海申渡架固信息技术有限公司</p><p><a href="../">首页</a><a href="#top">返回顶部 ↑</a></p></footer></body></html>
'''


def sitemap(scratch):
    # Public HTML entries only. preview-host is an editor implementation frame,
    # not a public landing page. Documentation/test fixtures are not site pages.
    paths = [p for p in ROOT.rglob('*.html') if p.relative_to(ROOT).parts[0] not in
             {'.git', '.venv', 'tests', 'docs', 'test-results', 'context'} and p.name != 'preview-host.html']
    urls = set()
    for path in paths:
        relative = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding='utf-8')
        if re.search(r'<meta[^>]+name=[\"\']robots[\"\'][^>]+noindex', text, re.I):
            continue
        url = ORIGIN + '/' + (relative[:-10] if relative.endswith('index.html') else relative)
        urls.add(url)
    target = ROOT / 'sitemap.xml'
    if target.exists():
        old = ET.fromstring(target.read_text())
        urls.update(n.text for n in old.iter() if n.tag.endswith('loc') and n.text)
    xml = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
    xml += ''.join(f'  <url><loc>{escape(url)}</loc></url>\n' for url in sorted(urls)) + '</urlset>\n'
    write(scratch, target, xml, 'Sitemap of current legitimate pages plus the article library; no invented lastmod')
    robots = ROOT / 'robots.txt'
    content = robots.read_text() if robots.exists() else 'User-agent: *\nAllow: /\n'
    line = f'Sitemap: {ORIGIN}/sitemap.xml'
    if line not in content:
        content = content.rstrip() + '\n\n' + line + '\n'
    write(scratch, robots, content, 'Preserved robots rules; added sitemap declaration')


def build(args):
    scratch = args.source_dir.resolve()
    republished = args.republish_date
    datetime.strptime(republished, '%Y-%m-%d')
    items = []
    # Validate all originals before writing any public page.
    for slug, expected_date, token, group in SOURCES:
        raw_path = scratch / 'raw' / f'{slug}.html'
        raw_bytes = raw_path.read_bytes()
        article = source_article(raw_bytes.decode('utf-8'), expected_date)
        source_url = 'https://mp.weixin.qq.com/s/' + token
        sanitizer = Sanitizer(scratch, slug, source_url, args.download_assets)
        html_body = ''.join(sanitizer.render(c) for c in article['body'].children)
        source_text = normalized(article['body'].text())
        rendered_text = normalized(Document(html_body).root.text())
        if source_text != rendered_text:
            raise ValueError(f'{slug}: body text changed during sanitization')
        # Verbatim short opening, never a rewritten claim or summary.
        opening = re.sub(r'\s+', ' ', article['body'].text()).strip()
        description = opening[:135] + ('…' if len(opening) > 135 else '')
        article.update(slug=slug, source_url=source_url, group=group, description=description,
                       raw_path=str(raw_path), raw_sha256=digest(raw_bytes), raw_bytes=len(raw_bytes),
                       html_body=html_body, normalized_source_text=source_text,
                       images=sanitizer.images, removed=sanitizer.removed,
                       body_links=sanitizer.links)
        items.append(article)
    evidence = []
    for article in items:
        path = ROOT / 'insights' / f'{article["slug"]}.html'
        page = article_page(article, items, republished)
        rendered_body = Document(page).root.by_id('article-body')
        rendered_text = normalized(rendered_body.text())
        source_text = article['normalized_source_text']
        assert rendered_text == source_text, article['slug']
        write(scratch, path, page, 'Full article rendered; exact normalized source-body equality verified')
        source_text_path = scratch / 'normalized' / f'{article["slug"]}.txt'
        write(scratch, source_text_path, source_text, 'Normalized original js_content text (Unicode whitespace only removed)')
        evidence.append({k: article[k] for k in ('slug', 'title', 'author', 'publisher', 'date', 'date_evidence',
                         'source_url', 'raw_path', 'raw_sha256', 'raw_bytes', 'images', 'removed', 'body_links')} | dict(
            output_path=path.relative_to(ROOT).as_posix(), normalized_body_length=len(source_text),
            source_body_sha256=digest(source_text), rendered_body_sha256=digest(rendered_text),
            text_equal=source_text == rendered_text,
            source_body_text_length=len(article['body'].text()),
            rendered_body_text_length=len(rendered_body.text()),
            table_count=sum(1 for _ in article['body'].all('table')),
            rendered_table_count=sum(1 for _ in rendered_body.all('table')),
            source_image_count=sum(1 for _ in article['body'].all('img')),
            rendered_image_count=sum(1 for _ in rendered_body.all('img')),
            source_caption_count=sum(1 for _ in article['body'].all('figcaption')),
            rendered_caption_count=sum(1 for _ in rendered_body.all('figcaption')),
            executable_script_count=sum(1 for n in Document(page).root.all('script') if n.attrs.get('type') != 'application/ld+json'),
            unsafe_attribute_count=sum(1 for n in rendered_body.all() for k in n.attrs
                                       if k.lower().startswith(('on', 'data-')) or k in ('style', 'srcset')),
            external_embedded_resource_count=sum(1 for n in rendered_body.all('img') if urlsplit(n.attrs.get('src', '')).scheme),
            all_local_images_exist=all((ROOT / i['path']).is_file() for i in article['images'])))
    write(scratch, ROOT / 'insights/index.html', library_page(items), 'Seven-article Chinese library grouped by strategy/AI and Agent architecture')
    sitemap(scratch)
    report = dict(republished=republished, normalization='Remove Unicode whitespace only; preserve all other characters and ordering',
                  generated_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), articles=evidence)
    write(scratch, scratch / 'integrity.json', json.dumps(report, ensure_ascii=False, indent=2) + '\n', 'Source provenance, exact full-body hashes/counts, local assets and removals')
    print('PASS: seven exact public originals → seven complete static articles and library')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', type=Path, required=True, help='Task scratch containing raw/<slug>.html; evidence also written here')
    parser.add_argument('--republish-date', required=True, help='Actual website reprint date, YYYY-MM-DD; does not update historical claims')
    parser.add_argument('--download-assets', action='store_true', help='Download public inline images into task cache and local website assets')
    args = parser.parse_args()
    build(args)


if __name__ == '__main__':
    main()
