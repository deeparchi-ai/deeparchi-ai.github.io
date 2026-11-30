"""Offline publication/integrity checks, plus adversarial extraction tests.

The publication parser is independent of the build parser. Expected body hashes
were pinned from the seven exact public captures, including references/captions.
No network or third-party Python package is needed.
"""
from collections import Counter
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

from scripts.build_insights import Document, Sanitizer, safe_link, source_article

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = 'https://www.deeparchi.com.cn'
EXPECTED_SLUGS = {'blm-framework', 'leader-coding', 'collaboration-ai',
                  'architecture-transformation', 'tacit-knowledge',
                  'a2a-verifiable-delegation', 'a2a-http'}
FIXTURE = json.loads((ROOT / 'tests/fixtures/insights-source-integrity.json').read_text())
VOID = {'img', 'link', 'meta', 'br', 'hr', 'col', 'wbr', 'input', 'source'}


class PublishedPage(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.nodes, self.stack, self.body, self.h1, self.title, self.scripts = [], [], [], [], [], []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.nodes.append((tag, attrs))
        if tag not in VOID:
            self.stack.append((tag, attrs))
        if tag == 'script':
            self.scripts.append({'attrs': attrs, 'text': ''})

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if any(a.get('id') == 'article-body' for _, a in self.stack):
            self.body.append(data)
        if any(t == 'h1' for t, _ in self.stack):
            self.h1.append(data)
        if any(t == 'title' for t, _ in self.stack):
            self.title.append(data)
        if self.stack and self.stack[-1][0] == 'script':
            self.scripts[-1]['text'] += data

    def attributes(self, tag):
        return [a for t, a in self.nodes if t == tag]

    def normalized_body(self):
        return re.sub(r'\s+', '', ''.join(self.body))


def assert_complete(test, page, evidence):
    text = page.normalized_body()
    test.assertEqual(len(text), evidence['normalized_body_length'])
    test.assertEqual(sha256(text.encode()).hexdigest(), evidence['source_body_sha256'])


class InsightsPublicationTests(unittest.TestCase):
    def test_exactly_seven_authorized_articles_and_one_library(self):
        actual = {p.stem for p in (ROOT / 'insights').glob('*.html')}
        self.assertEqual(actual, EXPECTED_SLUGS | {'index'})
        self.assertEqual({a['slug'] for a in FIXTURE['articles']}, EXPECTED_SLUGS)
        library = PublishedPage((ROOT / 'insights/index.html').read_text())
        self.assertEqual(sum(t == 'h1' for t, _ in library.nodes), 1)
        links = {a.get('href') for a in library.attributes('a')}
        for slug in EXPECTED_SLUGS:
            self.assertIn(slug + '.html', links)
        self.assertIn('#strategy', links)
        self.assertIn('#agents', links)

    def test_every_complete_body_including_references_captions_and_tables(self):
        for evidence in FIXTURE['articles']:
            with self.subTest(slug=evidence['slug']):
                page = PublishedPage((ROOT / 'insights' / (evidence['slug'] + '.html')).read_text())
                assert_complete(self, page, evidence)
                counts = Counter(t for t, _ in page.nodes)
                self.assertEqual(counts['table'], evidence['table_count'])
                self.assertEqual(counts['figcaption'], evidence['source_caption_count'])
                self.assertEqual(counts['h1'], 1)
                self.assertEqual(counts['main'], 1)
                self.assertEqual(counts['article'], 1)
                self.assertEqual(''.join(page.h1), evidence['title'])

    def test_completeness_guard_detects_missing_appendix_or_changed_character(self):
        evidence = FIXTURE['articles'][0]
        path = ROOT / 'insights' / (evidence['slug'] + '.html')
        html = path.read_text()
        start = html.index('<div id="article-body"')
        needle = 'Christensen'
        self.assertIn(needle, html[start:])
        for replacement in ('', 'CHRISTENSEN'):
            mutated = html[:start] + html[start:].replace(needle, replacement, 1)
            with self.assertRaises(AssertionError):
                assert_complete(self, PublishedPage(mutated), evidence)

    def test_unique_metadata_canonicals_og_and_valid_article_breadcrumb_jsonld(self):
        titles, descriptions = set(), set()
        for evidence in FIXTURE['articles']:
            slug = evidence['slug']
            page = PublishedPage((ROOT / 'insights' / (slug + '.html')).read_text())
            canonical = f'{ORIGIN}/insights/{slug}.html'
            titles.add(''.join(page.title))
            meta = {a.get('name', a.get('property')): a.get('content') for a in page.attributes('meta')}
            descriptions.add(meta['description'])
            self.assertGreater(len(meta['description']), 30)
            self.assertEqual(meta['og:url'], canonical)
            self.assertEqual(meta['og:type'], 'article')
            self.assertIn(evidence['title'], meta['og:title'])
            self.assertEqual(meta['og:description'], meta['description'])
            self.assertTrue((ROOT / urlsplit(meta['og:image']).path.lstrip('/')).is_file())
            self.assertEqual([a['href'] for a in page.attributes('link') if a.get('rel') == 'canonical'], [canonical])
            self.assertEqual(len(page.scripts), 1)
            structured = json.loads(page.scripts[0]['text'])
            self.assertEqual(structured['@context'], 'https://schema.org')
            article, breadcrumb = structured['@graph']
            self.assertEqual(article['@type'], 'Article')
            self.assertEqual(article['headline'], evidence['title'])
            self.assertEqual(article['datePublished'], evidence['date'])
            self.assertEqual(article['dateModified'], FIXTURE['republished'])
            self.assertEqual(article['author']['name'], evidence['author'])
            self.assertEqual(article['isBasedOn'], evidence['source_url'])
            self.assertEqual(article['mainEntityOfPage'], canonical)
            self.assertEqual(breadcrumb['@type'], 'BreadcrumbList')
            self.assertEqual([i['position'] for i in breadcrumb['itemListElement']], [1, 2, 3])
            self.assertEqual(breadcrumb['itemListElement'][-1]['item'], canonical)
            self.assertIn(evidence['source_url'], [a.get('href') for a in page.attributes('a')])
            self.assertIn(evidence['date'], [t.get('datetime') for t in page.attributes('time')])
            self.assertNotIn('noindex', meta.get('robots', ''))
        self.assertEqual(len(titles), 7)
        self.assertEqual(len(descriptions), 7)
        library = PublishedPage((ROOT / 'insights/index.html').read_text())
        self.assertEqual([a['href'] for a in library.attributes('link') if a.get('rel') == 'canonical'], [ORIGIN + '/insights/'])
        data = json.loads(library.scripts[0]['text'])
        self.assertEqual(data['@graph'][1]['mainEntity']['numberOfItems'], 7)

    def test_local_images_preserve_exact_bytes_and_source_alt_without_hotlinks(self):
        expected_paths = set()
        for evidence in FIXTURE['articles']:
            page = PublishedPage((ROOT / 'insights' / (evidence['slug'] + '.html')).read_text())
            images = [a for a in page.attributes('img') if a.get('src', '').startswith('images/')]
            self.assertEqual(len(images), evidence['source_image_count'])
            for image, expected in zip(images, evidence['images']):
                path = (ROOT / 'insights' / image['src']).resolve()
                self.assertTrue(path.is_relative_to(ROOT / 'insights/images'))
                self.assertTrue(path.is_file())
                self.assertEqual(sha256(path.read_bytes()).hexdigest(), expected['sha256'])
                self.assertEqual(image['alt'], expected['alt'])
                if expected['source_alt']:
                    self.assertEqual(image['alt'], expected['source_alt'])
                self.assertTrue(image['alt'])
                self.assertGreater(int(image['width']), 2)
                self.assertGreater(int(image['height']), 2)
                expected_paths.add(path)
        self.assertEqual({p.resolve() for p in (ROOT / 'insights/images').iterdir()}, expected_paths)
        self.assertEqual(len(expected_paths), 6)

    def test_no_executable_scripts_tracking_unsafe_attributes_or_external_resources(self):
        for path in (ROOT / 'insights').glob('*.html'):
            with self.subTest(page=path.name):
                html = path.read_text()
                page = PublishedPage(html)
                self.assertNotRegex(html, r'(?i)(?:google-analytics|googletagmanager|data-analytics|data-intent|data-consent|mmbiz\.qpic|wx_fmt|noindex|http-equiv=)')
                for script in page.scripts:
                    self.assertEqual(script['attrs'], {'type': 'application/ld+json'})
                    json.loads(script['text'])
                for tag, attrs in page.nodes:
                    self.assertNotIn(tag, {'iframe', 'object', 'embed', 'video', 'audio', 'svg', 'canvas', 'form', 'base'})
                    for key in attrs:
                        self.assertFalse(key.lower().startswith(('on', 'data-')))
                        self.assertNotIn(key, ('style', 'srcset', 'ping', 'srcdoc'))
                    if 'src' in attrs:
                        self.assertFalse(urlsplit(attrs['src']).scheme)
                        self.assertFalse(attrs['src'].startswith('//'))
                        self.assertTrue((path.parent / attrs['src']).resolve().is_file())
                    if tag == 'link' and attrs.get('rel') in ('stylesheet', 'icon'):
                        self.assertFalse(urlsplit(attrs['href']).scheme)
                        self.assertTrue((path.parent / attrs['href']).resolve().is_file())
                    if tag == 'a' and attrs.get('href'):
                        self.assertIn(urlsplit(attrs['href']).scheme, ('', 'https', 'http', 'mailto'))
        css = (ROOT / 'assets/insights.css').read_text()
        self.assertNotRegex(css, r'(?i)url\(|@import')

    def test_added_related_links_are_only_the_other_six_authorized_articles(self):
        for slug in EXPECTED_SLUGS:
            html = (ROOT / 'insights' / (slug + '.html')).read_text()
            related = re.search(r'<aside class="related"[\s\S]*?</aside>', html)[0]
            self.assertEqual(set(re.findall(r'href="([^"]+)"', related)),
                             {s + '.html' for s in EXPECTED_SLUGS - {slug}})
            self.assertIn('历史文章全文转载', html)
            self.assertIn('观点和事实对应原发表日期', html)

    def test_sitemap_contains_existing_legitimate_pages_and_all_eight_new_pages(self):
        root = ET.fromstring((ROOT / 'sitemap.xml').read_text())
        urls = [e.text for e in root.findall('{*}url/{*}loc')]
        self.assertEqual(len(urls), len(set(urls)))
        expected = {ORIGIN + '/', ORIGIN + '/en.html', ORIGIN + '/privacy.html', ORIGIN + '/developers.html',
                    ORIGIN + '/workshop/', ORIGIN + '/apps/deepblm.html',
                    ORIGIN + '/apps/patent-health-selfcheck.html', ORIGIN + '/apps/sanctions-quickcheck.html',
                    ORIGIN + '/apps/source-slide-editor/', ORIGIN + '/insights/'}
        expected.update(f'{ORIGIN}/insights/{slug}.html' for slug in EXPECTED_SLUGS)
        self.assertEqual(set(urls), expected)
        self.assertFalse(root.findall('.//{*}lastmod'), 'no invented updated timestamps')
        for url in urls:
            path = ROOT / urlsplit(url).path.lstrip('/')
            path = path / 'index.html' if path.is_dir() else path
            self.assertTrue(path.is_file(), url)
        robots = (ROOT / 'robots.txt').read_text()
        self.assertIn('User-agent: *', robots)
        self.assertIn('Sitemap: ' + ORIGIN + '/sitemap.xml', robots)
        self.assertNotRegex(robots, r'(?im)^Disallow:\s*(?:/insights/?|/)\s*$')

    def test_homepage_entry_is_one_plain_footer_link(self):
        html = (ROOT / 'index.html').read_text()
        entry = '<a href="insights/">核心洞察文章</a>'
        self.assertEqual(html.count(entry), 1)
        self.assertIn(entry, re.search(r'<footer\b[^>]*>[\s\S]*?</footer>', html)[0])


class ExtractionSafetyTests(unittest.TestCase):
    def setUp(self):
        temp_root = ROOT / 'test-results'
        temp_root.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=temp_root)
        self.addCleanup(self.temp.cleanup)
        self.scratch = Path(self.temp.name)

    def test_scripts_tracking_and_unsafe_links_are_removed_without_changing_body_text(self):
        sample = '''<div id="js_content"><h1>测试标题</h1><p style="font-size:1px" onclick="evil()">正文 &amp; <a href="javascript:evil()" ping="https://tracker.invalid">参考文献</a></p><script>fetch('https://tracker.invalid')</script><table><tr><td colspan="2" onmouseover="evil()">图注</td></tr></table><pre><code>A\n B</code></pre></div>'''
        body = Document(sample).root.by_id('js_content')
        sanitizer = Sanitizer(self.scratch, 'test', 'https://mp.weixin.qq.com/s/test', False)
        with patch('scripts.build_insights.urlopen') as network:
            result = ''.join(sanitizer.render(c) for c in body.children)
            network.assert_not_called()
        parsed = PublishedPage('<div id="article-body">' + result + '</div>')
        self.assertEqual(parsed.normalized_body(), '测试标题正文&参考文献图注AB')
        self.assertNotRegex(result, r'evil|script|style=|onclick|ping=|onmouseover|javascript:')
        self.assertIn('colspan="2"', result)
        self.assertIn('class="table-scroll"', result)
        self.assertIn('<h2>测试标题</h2>', result)

    def test_missing_captcha_original_author_or_date_is_a_blocker(self):
        sample = '''<h1 id="activity-name">测试标题</h1><span id="js_author_name">测试署名</span><a id="js_name">测试公众号</a><div id="js_content"><p>测试正文</p></div><script>var ct = "1778801195";</script>'''
        self.assertEqual(source_article(sample, '2026-05-15')['author'], '测试署名')
        for bad in ('<p>验证码</p>', sample.replace('id="js_content"', 'id="missing"'),
                    sample.replace('id="js_author_name"', 'id="missing"'),
                    sample.replace('1778801195', '1778887595')):
            with self.assertRaises(ValueError):
                source_article(bad, '2026-05-15')

    def test_missing_real_image_or_unsupported_embedded_media_is_not_silently_omitted(self):
        sanitizer = Sanitizer(self.scratch, 'test', 'https://mp.weixin.qq.com/s/test', False)
        for sample in ('<img data-src="https://mmbiz.qpic.cn/test.png" alt="图表">',
                       '<img alt="有用的图注">', '<iframe src="https://video.invalid"></iframe>',
                       '<svg><text>不能遗漏的图表</text></svg>'):
            with self.subTest(sample=sample), self.assertRaises(ValueError):
                sanitizer.render(Document(sample).root.children[0])

    def test_reference_link_tracking_is_removed_and_unsafe_schemes_rejected(self):
        source = 'https://mp.weixin.qq.com/s/test'
        self.assertEqual(safe_link('https://example.org/p?doi=123&utm_source=wx&scene=1#ref', source),
                         'https://example.org/p?doi=123#ref')
        for link in ('javascript:alert(1)', 'data:text/html,hello', 'https://user:pass@example.org'):
            self.assertIsNone(safe_link(link, source))


if __name__ == '__main__':
    unittest.main()
