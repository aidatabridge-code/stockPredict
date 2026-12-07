import hashlib
import json
import math
import os
import re
from datetime import UTC, datetime
from pathlib import Path

WATCHLIST = {
    'GOOGL': 'Alphabet', 'ANT': 'Anthropic', 'AMZN': 'Amazon',
    'NVDA': 'Nvidia', 'AAPL': 'Apple',
}
ALIASES = {
    'GOOGL': r'alphabet|google|deepmind|gemini',
    'ANT': r'anthropic|claude',
    'AMZN': r'amazon|aws',
    'NVDA': r'nvidia|geforce',
    'AAPL': r'apple|iphone|macbook|ipad',
}
AWS = re.compile(r'\b(?:AWS|Amazon Web Services)\b', re.IGNORECASE)
DATA = Path(os.environ.get('STOCKPREDICT_DATA', 'data'))
MODEL_DIR = DATA / 'finbert'
MODEL_ID = 'ProsusAI/finbert'
TOPIC = 'stock-events-v1'


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError('Timestamp must include a UTC offset')
    return parsed.astimezone(UTC)


def utc_now():
    return datetime.now(UTC).replace(microsecond=0)


def identify(text):
    return [ticker for ticker, aliases in ALIASES.items()
            if re.search(rf'\b(?:{aliases})\b', text, re.IGNORECASE)]


def news(ticker, text, source, category, published, available, url=''):
    # Identical headlines for a ticker count once across syndicated feeds.
    normalized = ' '.join(re.findall(r'\w+', text.casefold()))
    digest = hashlib.sha256(normalized.encode()).hexdigest()
    return normalize({
        'id': f'news/{ticker}/{digest}', 'kind': 'news', 'ticker': ticker,
        'time': published.isoformat(), 'available': available.isoformat(),
        'text': text, 'source': source, 'category': category, 'url': url,
        'aws': ticker == 'AMZN' and bool(AWS.search(text)),
    })


def normalize(event):
    if not isinstance(event, dict):
        raise ValueError('Expected an event object')
    ticker = event.get('ticker')
    kind = event.get('kind')
    if ticker not in WATCHLIST or kind not in {'bar', 'news'}:
        raise ValueError('Unknown ticker or event kind')
    if not isinstance(event.get('id'), str) or not event['id']:
        raise ValueError('Missing event ID')
    try:
        event_time = timestamp(event['time'])
        available = timestamp(event['available'])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError('Invalid event timestamps') from error
    if available < event_time:
        raise ValueError('Availability precedes the event timestamp')
    value = dict(event, time=event_time.isoformat(), available=available.isoformat())
    if kind == 'bar':
        try:
            price, volume = float(value['price']), float(value['volume'])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError('Invalid bar values') from error
        if not math.isfinite(price) or price <= 0 or not math.isfinite(volume) or volume < 0:
            raise ValueError('Invalid bar values')
        value.update(price=price, volume=volume)
    elif not isinstance(value.get('text'), str) or not value['text'].strip():
        raise ValueError('News event requires text')
    # Sentiment is always computed locally using the installed model.
    value.pop('sentiment', None)
    return value


def read_archive(file):
    with file.open(encoding='utf-8-sig') as stream:
        return sorted((normalize(json.loads(line)) for line in stream if line.strip()),
                      key=lambda event: (event['available'], event['id']))
