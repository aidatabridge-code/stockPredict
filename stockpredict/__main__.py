import argparse
import json
import logging
import os
import time
from datetime import timedelta
from pathlib import Path
from random import Random
from uuid import uuid4

from .events import MODEL_DIR, MODEL_ID, WATCHLIST, news, normalize, read_archive, utc_now


def demo_data(days):
    from .forecast import BAR, sessions

    end = utc_now().date() - timedelta(days=1)
    schedule = sessions(end - timedelta(days=days * 2 + 10), end)[-days:]
    random = Random(7309)
    events = []
    for index, ticker in enumerate(WATCHLIST):
        price = 100 + index * 35
        for day, (opening, closing) in enumerate(schedule):
            direction = 1 if day % 3 else -1
            headline = (f'{WATCHLIST[ticker]} announces stronger demand and improved margins' if direction > 0
                        else f'{WATCHLIST[ticker]} reports lower revenue and rising costs')
            published = opening - timedelta(minutes=5)
            event = news(ticker, headline, 'Synthetic sample', 'demo', published, published)
            events.append(dict(event, id=f'demo/news/{ticker}/{day}'))
            for period in range(1, (closing - opening) // BAR + 1):
                close = opening + period * BAR
                price *= 1 + direction * 0.0008 + random.gauss(0, 0.0018)
                events.append(normalize({'id': f'demo/bar/{ticker}/{close.isoformat()}', 'kind': 'bar',
                    'ticker': ticker, 'time': close.isoformat(), 'available': (close + BAR).isoformat(),
                    'price': round(price, 2), 'volume': random.randint(30000, 150000), 'source': 'Synthetic sample'}))
    return sorted(events, key=lambda event: (event['available'], event['id']))


def write_archive(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    with temp.open('w', encoding='utf-8') as stream:
        for event in events:
            stream.write(json.dumps(normalize(event)) + '\n')
    temp.replace(path)


def main():
    parser = argparse.ArgumentParser(description='Kafka-backed FinBERT forecasts')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('serve', help='Run the dashboard and Kafka consumer')
    commands.add_parser('prepare-model', help='Download FinBERT files for local use')
    collect = commands.add_parser('collect', help='Collect prices, RSS and SEC material')
    collect.add_argument('--watch', action='store_true')
    collect.add_argument('--days', type=int, default=2)
    collect.add_argument('--prices-only', action='store_true')
    collect.add_argument('--news-only', action='store_true')
    replay = commands.add_parser('replay', help='Publish an archived JSONL dataset through Kafka')
    replay.add_argument('file', type=Path)
    export = commands.add_parser('export', help='Save the collected live events to JSONL')
    export.add_argument('file', type=Path)
    demo = commands.add_parser('demo', help='Publish a labeled synthetic replay dataset')
    demo.add_argument('--sessions', type=int, default=48, choices=range(2, 101), metavar='2-100')
    demo.add_argument('--file', type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if args.command == 'prepare-model':
        from huggingface_hub import snapshot_download

        snapshot_download(MODEL_ID, revision='0bc2ac1', local_dir=MODEL_DIR,
                          allow_patterns=['*.json', 'vocab.txt', 'model.safetensors', 'README.md'])
        print(f'FinBERT is available at {MODEL_DIR}')
        return
    if args.command == 'serve':
        import uvicorn

        uvicorn.run('stockpredict.web:app', host='0.0.0.0', port=8080)
        return
    if args.command == 'export':
        from .store import Store

        events = Store().events('live')
        if not events:
            parser.error('No live events are stored yet')
        write_archive(args.file, events)
        print(f'Exported {len(events)} events to {args.file}')
        return

    from .stream import publish

    if args.command in {'replay', 'demo'}:
        if not (MODEL_DIR / 'model.safetensors').is_file():
            parser.error('Run prepare-model first so the consumer can score archived text offline')
        events = read_archive(args.file) if args.command == 'replay' else demo_data(args.sessions)
        if not events:
            parser.error('Replay archive is empty')
        if args.command == 'demo' and args.file:
            write_archive(args.file, events)
        prefix = 'demo' if args.command == 'demo' or all(event.get('source') == 'Synthetic sample' for event in events) else 'replay'
        name = f'{prefix}-{uuid4().hex[:8]}'
        publish(events, name, replay=True)
        print(f'Sent {len(events)} events to {name}. Select this dataset in the dashboard.')
        return

    from .sources import collect_news, delay_setting, prices

    if not 1 <= args.days <= 365 or args.news_only and args.prices_only:
        parser.error('Use 1–365 days and at most one source filter')
    if not args.prices_only and not (MODEL_DIR / 'model.safetensors').is_file():
        parser.error('Run prepare-model before ingesting news')
    if not args.news_only and not (os.getenv('ALPACA_KEY_ID') and os.getenv('ALPACA_SECRET_KEY')):
        parser.error('Set the Alpaca keys in .env or use --news-only')
    cycle = 0
    while True:
        errors = []
        if not args.news_only:
            try:
                now = utc_now()
                delay = delay_setting()
                start = now - (timedelta(days=args.days) if not cycle else timedelta(hours=2))
                records = prices(start, now - delay - timedelta(seconds=2))
                publish(records)
                print(f'Published {len(records)} price bars')
            except Exception as error:
                errors.append(f'Prices: {error}')
        if not args.prices_only and cycle % 5 == 0:
            try:
                records, failed = collect_news(days=args.days if not cycle else 2)
                publish(records)
                errors.extend(failed)
                print(f'Published {len(records)} text events')
            except Exception as error:
                errors.append(f'News: {error}')
        if errors:
            logging.warning('Collection issues: %s', '; '.join(errors))
        if not args.watch:
            return int(bool(errors))
        cycle += 1
        time.sleep(60)


if __name__ == '__main__':
    raise SystemExit(main())
