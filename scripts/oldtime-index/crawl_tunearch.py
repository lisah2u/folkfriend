"""Politely crawl tune pages from the Traditional Tune Archive (tunearch.org).

What it fetches, and why it is allowed: tunearch.org's robots.txt opens the
sitemap and the ordinary ``/wiki/`` pages to generic crawlers with a
``Crawl-delay`` of 5 seconds, and closes ``/w/`` (the API) and named bots.
This crawler therefore:

* reads only the sitemap and ``/wiki/<Title>`` pages, never the API;
* checks every URL against robots.txt for its own user agent first;
* waits at least the site's Crawl-delay (5 s) between requests, and backs
  off for minutes on HTTP 429/5xx;
* sends an honest user agent naming the project.

At 5 s a page the full run (~60k pages, most of them tunes) takes about
3.5 days. Progress is saved to SQLite after every page: stop it any time
(Ctrl-C, sleep, shut down) and rerun the same command to resume.

Usage::

    python crawl_tunearch.py crawl  [--db tunearch.sqlite] [--limit N]
    python crawl_tunearch.py status [--db tunearch.sqlite]
    python crawl_tunearch.py export tunes.json [--db tunearch.sqlite]

``export`` writes the tune-record JSON that build_index.py reads.
"""

import argparse
import gzip
import json
import random
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.robotparser

import requests
from lxml import html as lxml_html

SITE = 'https://tunearch.org'
SITEMAP_INDEX = SITE + '/w/sitemap/tta.xml'
SITEMAP_PREFIX = SITE + '/w/sitemap/sitemap-tunearch_wikidb-NS_0-'  # main namespace
USER_AGENT = ('folkfriend-oldtime-index/0.1 (personal, non-commercial tune '
              'recognition index; one page every 5+ s)')
MIN_DELAY = 5.0
SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (
    title TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'todo',   -- todo | tune | other | missing | error
    fetched_at REAL,
    record TEXT                            -- JSON, for status = tune
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


# ------------------------------------------------------------------ parsing

INFOBOX_FIELDS = {
    'Also known as': 'aliases',
    'Region': 'region',
    'Genre/Style': 'genre',
    'Meter/Rhythm': 'rhythm',
    'Key/Tonic of': 'key',
    'Mode': 'mode',
    'Time signature': 'meter',
    'History': 'history',
    'Theme code Index': 'theme_code',
}
ARTICLE_ID = re.compile(r'"wgArticleId"\s*:\s*(\d+)')


def _text_with_newlines(element):
    """Element text with <br> turned into newlines."""
    for br in element.iter('br'):
        br.tail = '\n' + (br.tail or '')
    return element.text_content()


def parse_tune_page(page_html, title):
    """Return a tune record, or None if the page is not in Category:Tune."""
    tree = lxml_html.fromstring(page_html)
    categories = [a.text_content().strip()
                  for a in tree.xpath('//*[@id="catlinks"]//a')]
    if 'Tune' not in categories:
        return None

    info = {}
    for row in tree.xpath('//tr'):
        cells = row.xpath('./th|./td')
        if len(cells) == 2:
            label = ' '.join(cells[0].text_content().split())
            if label in INFOBOX_FIELDS:
                info[INFOBOX_FIELDS[label]] = ' '.join(cells[1].text_content().split())

    abcs = []
    for p in tree.xpath('//div[contains(@class, "mw-parser-output")]//*[self::p or self::pre]'):
        text = _text_with_newlines(p).strip()
        if re.match(r'X:\s*\d', text) and re.search(r'^K:', text, re.M):
            abcs.append(text)

    match = ARTICLE_ID.search(page_html)
    split = lambda s: [x.strip() for x in s.split(',') if x.strip()]
    return {
        'tune_id': match.group(1) if match else '',
        'title': title.replace('_', ' '),
        'aliases': split(info.get('aliases', '')),
        'url': f'{SITE}/wiki/{urllib.parse.quote(title)}',
        'genre': info.get('genre', ''),
        'origin': info.get('region', ''),
        'history': info.get('history', ''),
        'rhythm': info.get('rhythm', ''),
        'key': info.get('key', ''),
        'mode': info.get('mode', ''),
        'meter': info.get('meter', ''),
        'theme_code': info.get('theme_code', ''),
        'abc': '\n\n'.join(abcs),
    }


# ------------------------------------------------------------------ crawling

class PoliteSession:
    def __init__(self):
        self.http = requests.Session()
        self.http.headers['User-Agent'] = USER_AGENT
        self.robots = urllib.robotparser.RobotFileParser()
        robots_txt = self.http.get(SITE + '/robots.txt', timeout=30).text
        self.robots.parse(robots_txt.splitlines())
        self.delay = max(MIN_DELAY, float(self.robots.crawl_delay(USER_AGENT) or 0))
        self.last = 0.0

    def get(self, url):
        path = urllib.parse.urlparse(url).path
        if not path.startswith(('/wiki/', '/w/sitemap/')):
            raise PermissionError(f'not a page this crawler fetches: {url}')
        if not self.robots.can_fetch(USER_AGENT, url):
            raise PermissionError(f'robots.txt disallows {url}')
        backoff = 60
        while True:
            wait = self.last + self.delay + random.uniform(0, 1) - time.time()
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            try:
                response = self.http.get(url, timeout=60)
            except requests.RequestException as err:
                print(f'\n  network error ({err}); retrying in {backoff}s')
            else:
                if response.status_code in (429, 500, 502, 503, 504):
                    retry = response.headers.get('Retry-After', '')
                    backoff = int(retry) if retry.isdigit() else backoff
                    print(f'\n  HTTP {response.status_code}; waiting {backoff}s')
                else:
                    return response
            time.sleep(backoff)
            backoff = min(backoff * 2, 3600)


def sitemap_titles(session):
    index = session.get(SITEMAP_INDEX).text
    for url in re.findall(r'<loc>([^<]+)</loc>', index):
        if not url.startswith(SITEMAP_PREFIX):
            continue
        body = session.get(url).content
        if url.endswith('.gz'):
            body = gzip.decompress(body)
        for loc in re.findall(r'<loc>([^<]+)</loc>', body.decode('utf-8')):
            yield urllib.parse.unquote(loc.split('/wiki/', 1)[1])


def open_db(path):
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


def crawl(db, limit):
    session = PoliteSession()
    print(f'Delay between requests: {session.delay:.0f}s')
    if not db.execute("SELECT 1 FROM meta WHERE key = 'sitemap_done'").fetchone():
        print('Reading sitemap...')
        titles = list(sitemap_titles(session))
        db.executemany('INSERT OR IGNORE INTO pages (title) VALUES (?)',
                       ((t,) for t in titles))
        db.execute("INSERT INTO meta VALUES ('sitemap_done', ?)", (str(time.time()),))
        db.commit()
        print(f'{len(titles)} pages queued')

    todo = [r[0] for r in db.execute(
        "SELECT title FROM pages WHERE status IN ('todo', 'error') ORDER BY title")]
    if limit:
        todo = todo[:limit]
    started = time.time()
    for n, title in enumerate(todo, 1):
        url = f'{SITE}/wiki/{urllib.parse.quote(title)}'
        record, status = None, 'error'
        try:
            response = session.get(url)
            if response.status_code == 404:
                status = 'missing'
            elif response.ok:
                record = parse_tune_page(response.text, title)
                status = 'tune' if record else 'other'
            else:
                print(f'\n  {title}: HTTP {response.status_code} '
                      f'(server: {response.headers.get("server", "?")}, '
                      f'cf-mitigated: {response.headers.get("cf-mitigated", "-")})')
        except PermissionError as err:
            print(f'\n  skipping: {err}')
            status = 'other'
        except Exception as err:  # keep crawling; error pages are retried next run
            print(f'\n  {title}: {err!r}')
        db.execute('UPDATE pages SET status = ?, fetched_at = ?, record = ? WHERE title = ?',
                   (status, time.time(), json.dumps(record) if record else None, title))
        db.commit()
        rate = (time.time() - started) / n
        print(f'\r{n}/{len(todo)}  {status:7}  ~{rate * (len(todo) - n) / 3600:.1f}h left  '
              f'{title[:40]:40}', end='', flush=True)
    print()


def status(db):
    for state, count in db.execute('SELECT status, COUNT(*) FROM pages GROUP BY status'):
        print(f'{state:8} {count}')


def export(db, out_path):
    records = [json.loads(r[0]) for r in db.execute(
        "SELECT record FROM pages WHERE status = 'tune' ORDER BY title")]
    with_abc = [r for r in records if r['abc']]
    with open(out_path, 'w') as f:
        json.dump(with_abc, f, ensure_ascii=False)
    print(f'{len(records)} tune pages, {len(with_abc)} with ABC -> {out_path}')


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('command', choices=['crawl', 'status', 'export'])
    parser.add_argument('out', nargs='?', help='output JSON for export')
    parser.add_argument('--db', default='tunearch.sqlite')
    parser.add_argument('--limit', type=int, default=0,
                        help='crawl at most N pages this run (for testing)')
    args = parser.parse_args()
    db = open_db(args.db)
    try:
        if args.command == 'crawl':
            crawl(db, args.limit)
        elif args.command == 'status':
            status(db)
        else:
            if not args.out:
                sys.exit('export needs an output path')
            export(db, args.out)
    except KeyboardInterrupt:
        print('\nStopped. Rerun the same command to resume.')


if __name__ == '__main__':
    main()
