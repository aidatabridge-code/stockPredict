import calendar
import logging
import os
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser

import feedparser
import requests

from .events import WATCHLIST, identify, news, normalize, timestamp, utc_now
from .forecast import BAR, sessions

LOG = logging.getLogger(__name__)
CIKS = {'GOOGL': 1652044, 'ANT': 2130357, 'AMZN': 1018724, 'NVDA': 1045810, 'AAPL': 320193}
RSS = (
    ('Google', 'company', 'https://blog.google/rss/', 'GOOGL'),
    ('AWS', 'company', 'https://aws.amazon.com/blogs/aws/feed/', 'AMZN'),
    ('Amazon', 'company', 'https://www.aboutamazon.com/rss/feed.rss', 'AMZN'),
    ('Nvidia', 'company', 'https://nvidianews.nvidia.com/releases.xml', 'NVDA'),
    ('Apple', 'company', 'https://www.apple.com/newsroom/rss-feed.rss', 'AAPL'),
    ('AP via Google News', 'general', 'https://news.google.com/rss/search?q=site%3Aapnews.com+%28Google+OR+Anthropic+OR+Amazon+OR+Nvidia+OR+Apple%29&hl=en-US&gl=US&ceid=US%3Aen', None),
    ('TechCrunch', 'technology', 'https://techcrunch.com/feed/', None),
    ('Ars Technica', 'technology', 'https://feeds.arstechnica.com/arstechnica/index', None),
)
ALPACA_BARS = 'https://data.alpaca.markets/v2/stocks/bars'


def delay_setting():
    minutes = int(os.getenv('PRICE_DELAY_MINUTES', '15'))
    if minutes < 0 or minutes > 60 or minutes % 15:
        raise ValueError('PRICE_DELAY_MINUTES must be 0, 15, 30, 45 or 60')
    if os.getenv('ALPACA_FEED', 'sip') == 'sip' and minutes < 15:
        raise ValueError('Free SIP requires a modeled delay of at least 15 minutes')
    return timedelta(minutes=minutes)


def prices(start, end):
    key, secret = os.getenv('ALPACA_KEY_ID'), os.getenv('ALPACA_SECRET_KEY')
    if not key or not secret:
        raise ValueError('Set ALPACA_KEY_ID and ALPACA_SECRET_KEY to collect prices')
    feed = os.getenv('ALPACA_FEED', 'sip')
    delay = delay_setting()
    # Query by bar start, and record each 15-minute candle at its close.
    calendar_sessions = dict((opening.date(), (opening, closing))
                             for opening, closing in sessions(start.date(), end.date()))
    params = {'symbols': ','.join(WATCHLIST), 'timeframe': '15Min',
              'start': start.isoformat(), 'end': end.isoformat(),
              'limit': 10000, 'feed': feed, 'adjustment': 'split'}
    headers = {'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret}
    records = []
    with requests.Session() as session:
        while True:
            response = session.get(ALPACA_BARS, params=params, headers=headers, timeout=30)
            response.raise_for_status()
            payload = response.json()
            for ticker, bars in (payload.get('bars') or {}).items():
                for bar in bars:
                    opened = timestamp(bar['t'])
                    market = calendar_sessions.get(opened.date())
                    closed = opened + BAR
                    if not market or not market[0] <= opened < closed <= market[1]:
                        continue
                    if closed + delay > utc_now():
                        continue
                    records.append(normalize({'id': f'bar/{ticker}/{closed.isoformat()}',
                        'ticker': ticker, 'kind': 'bar', 'time': closed.isoformat(),
                        'available': (closed + delay).isoformat(), 'price': bar['c'],
                        'volume': bar['v'], 'source': f'Alpaca {feed.upper()}'}))
            token = payload.get('next_page_token')
            if not token:
                return sorted(records, key=lambda event: (event['available'], event['id']))
            params['page_token'] = token


class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = set()

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style', 'ix:header'}:
            self.hidden.add(tag)

    def handle_endtag(self, tag):
        self.hidden.discard(tag)

    def handle_data(self, text):
        if not self.hidden and text.strip():
            self.parts.append(text.strip())


def clean_html(text):
    parser = TextExtractor()
    parser.feed(text)
    return ' '.join(parser.parts)


def rss_events(http, errors):
    results = []
    feeds = (*RSS, ('Anthropic via Google News', 'company',
                    'https://news.google.com/rss/search?q=site%3Aanthropic.com%2Fnews&hl=en-US&gl=US&ceid=US%3Aen', 'ANT'))
    for source, category, url, issuer in feeds:
        try:
            response = http.get(url, timeout=12)
            response.raise_for_status()
            parsed = feedparser.parse(response.content)
            found = utc_now()
            if not parsed.entries and not parsed.version:
                raise ValueError('Response is not an RSS or Atom feed')
            for entry in parsed.entries[:50]:
                published = entry.get('published_parsed') or entry.get('updated_parsed')
                title = clean_html(entry.get('title', ''))
                if not title or not published:
                    continue
                published = datetime.fromtimestamp(calendar.timegm(published), UTC)
                if published > found:
                    continue
                if source == 'AWS' and not title.startswith('AWS'):
                    title = f'AWS: {title}'
                summary = clean_html(entry.get('summary', ''))
                if category != 'company' or summary == title:
                    summary = ''
                for ticker in [issuer] if issuer else identify(title):
                    event = news(ticker, title, source, category, published, found, entry.get('link', ''))
                    if summary:
                        event['text'] = f'{title}. {summary[:1400]}'
                    event['headline'] = title
                    results.append(event)
        except (requests.RequestException, ValueError) as error:
            LOG.warning('%s: %s', source, error)
            errors.append(source)
    return results


def filings(http, days, errors):
    agent = os.getenv('SEC_USER_AGENT')
    if not agent:
        errors.append('SEC filings (SEC_USER_AGENT missing)')
        return []
    headers = {'User-Agent': agent}
    since = utc_now() - timedelta(days=days)
    results = []
    for ticker, cik in CIKS.items():
        try:
            response = http.get(f'https://data.sec.gov/submissions/CIK{cik:010d}.json',
                                headers=headers, timeout=15)
            response.raise_for_status()
            recent = response.json()['filings']['recent']
            columns = ('form', 'acceptanceDateTime', 'accessionNumber', 'primaryDocument', 'primaryDocDescription')
            for form, accepted, accession, document, description in zip(*(recent[name] for name in columns), strict=True):
                if form not in {'8-K', '10-Q', '10-K', 'S-1', 'S-1/A'} or not accepted or not document:
                    continue
                published = timestamp(accepted)
                if not since <= published <= utc_now():
                    continue
                url = f'https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace("-", "")}/{document}'
                headline = f'{WATCHLIST[ticker]} filed {form}: {description or document}'
                event = news(ticker, headline, 'SEC EDGAR', 'filing', published, published, url)
                event['id'] = f'filing/{ticker}/{accession}'
                event['headline'] = headline
                detail = http.get(url, headers=headers, timeout=15)
                if detail.ok:
                    document_text = clean_html(detail.text)
                    item = document_text.casefold().find('results of operations')
                    event['text'] = f'{headline}. {document_text[max(0, item):max(0, item)+1800]}'
                    results.append(event)
                else:
                    errors.append(f'SEC document {ticker} ({detail.status_code})')
        except (requests.RequestException, ValueError, KeyError) as error:
            LOG.warning('SEC %s: %s', ticker, error)
            errors.append(f'SEC {ticker}')
    return results


def collect_news(*, days=7, include_rss=True):
    errors = []
    with requests.Session() as http:
        http.headers['User-Agent'] = 'StockPredict/1.0 (local research dashboard)'
        events = rss_events(http, errors) if include_rss else []
        events.extend(filings(http, days, errors))
    return sorted(events, key=lambda event: (event['available'], event['id'])), errors
