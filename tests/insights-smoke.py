"""Real-browser acceptance for the eight static insights pages.

Run with source/.venv/bin/python. Screenshots, results and progress stay in the
task scratch via INSIGHTS_EVIDENCE_DIR, or worktree/test-results/insights.
BASE_URL and CHROME_PATH have the same meaning as existing browser checks.
Socket/browser failures exit nonzero and are never treated as a skipped pass.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get('INSIGHTS_EVIDENCE_DIR', ROOT / 'test-results/insights')).resolve()
WIDTHS = (320, 390, 820, 1440)
PAGES = ['index'] + sorted(p.stem for p in (ROOT / 'insights').glob('*.html') if p.stem != 'index')


def log(path, state):
    with (OUT / 'progress.md').open('a') as f:
        f.write(f'{datetime.now(timezone.utc).isoformat(timespec="seconds")}:{path.resolve()}:{state}\n')


@contextmanager
def site_url():
    base = os.environ.get('BASE_URL')
    if base:
        if urlsplit(base).scheme not in ('http', 'https'):
            raise ValueError('BASE_URL must be HTTP(S)')
        yield base.rstrip('/')
        return
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT))
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join()


def check(browser, base, width, javascript, slug):
    context = browser.new_context(viewport={'width': width, 'height': 960},
                                  java_script_enabled=javascript, reduced_motion='reduce')
    failures, activity = [], []
    origin = urlsplit(base).netloc

    def guard(route):
        request = route.request
        if request.method != 'GET' or urlsplit(request.url).netloc != origin:
            activity.append(f'{request.method} {request.url}')
            route.abort()
        else:
            route.continue_()

    context.route('**/*', guard)
    page = context.new_page()
    page.on('pageerror', lambda error: failures.append(str(error)))
    page.on('response', lambda response: failures.append(f'{response.status} {response.url}') if response.status >= 400 else None)
    page.on('requestfailed', lambda request: failures.append(f'{request.url}: {request.failure}'))
    try:
        route = '/insights/' if slug == 'index' else f'/insights/{slug}.html'
        page.goto(base + route + '?internal_test=1', wait_until='networkidle')
        page.locator('h1').wait_for(state='visible')
        assert page.locator('h1').count() == 1
        assert page.locator('main').count() == 1
        # Evaluations are test instrumentation and work with page JS disabled.
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'), (width, slug, 'overflow')
        assert page.locator('script:not([type="application/ld+json"])').count() == 0
        assert page.evaluate('getComputedStyle(document.documentElement).getPropertyValue("--blue").trim()') == '#0066cc'
        assert page.locator('nav[aria-label="主导航"] a').count() == 2
        if slug != 'index':
            assert page.locator('#article-body').is_visible()
            tiny = page.locator('#article-body p, #article-body td, #article-body th, #article-body pre, #article-body code').evaluate_all(
                'els => els.filter(e => parseFloat(getComputedStyle(e).fontSize) < 16).map(e => e.outerHTML.slice(0,100))')
            assert not tiny, (slug, width, tiny)
            assert page.locator('.related a').count() == 6
            assert page.locator('.reprint-note').is_visible()
            for table in page.locator('.table-scroll').all():
                assert table.evaluate('e => e.clientWidth <= e.parentElement.clientWidth + 1')
                if table.evaluate('e => e.scrollWidth > e.clientWidth + 1'):
                    table.evaluate('e => e.scrollLeft = 60')
                    assert table.evaluate('e => e.scrollLeft > 0'), (slug, width, 'table cannot scroll')
            for block in page.locator('#article-body pre').all():
                assert block.evaluate('e => e.clientWidth <= e.parentElement.clientWidth + 1')
            for img in page.locator('#article-body img').all():
                img.scroll_into_view_if_needed()
                img.evaluate('e => e.loading = "eager"')
                page.wait_for_function('(src) => {const e=[...document.images].find(e=>e.src===src);return e && e.complete && e.naturalWidth>2}', arg=img.get_attribute('src') and img.evaluate('e=>e.src'))
                # The original wrapper can be an inline span with clientWidth=0.
                # Measure actual rendered bounds against the article, not that span.
                assert img.evaluate('''e => {
                    const image = e.getBoundingClientRect();
                    const article = e.closest('#article-body').getBoundingClientRect();
                    return image.left >= article.left - 1 && image.right <= article.right + 1;
                }'''), (slug, width, 'image overflows article')
        else:
            assert page.locator('.article-card').count() == 7
            assert page.locator('#strategy .article-card').count() == 5
            assert page.locator('#agents .article-card').count() == 2
        assert not failures, failures
        assert not activity, activity
        if javascript and slug in ('index', 'architecture-transformation', 'tacit-knowledge'):
            page.evaluate('scrollTo(0,0)')
            path = OUT / f'{slug}-{width}.png'
            page.screenshot(path=str(path), full_page=False)
            log(path, 'Real Chromium screenshot; page assertions passed')
        return {'slug': slug, 'width': width, 'javascript': javascript, 'passed': True,
                'unexpected_network_activity': activity, 'errors': failures}
    finally:
        context.close()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    results = []
    error = None
    try:
        with site_url() as base, sync_playwright() as playwright:
            options = {'headless': True}
            if os.environ.get('CHROME_PATH'):
                options['executable_path'] = os.environ['CHROME_PATH']
            with playwright.chromium.launch(**options) as browser:
                for width in WIDTHS:
                    for javascript in (True, False):
                        for slug in PAGES:
                            results.append(check(browser, base, width, javascript, slug))
                            print(f'PASS {width} js={javascript} {slug}', flush=True)
    except Exception as exc:
        error = f'{type(exc).__name__}: {exc}'
    target = OUT / 'browser-results.json'
    target.write_text(json.dumps({'passed': error is None, 'error': error, 'checks': results}, ensure_ascii=False, indent=2) + '\n')
    log(target, 'PASS: real browser acceptance' if error is None else 'BLOCKED/FAILED: ' + error)
    if error:
        raise SystemExit(error)


if __name__ == '__main__':
    main()
