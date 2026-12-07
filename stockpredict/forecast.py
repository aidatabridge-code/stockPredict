from bisect import bisect_left, bisect_right
from datetime import timedelta
from functools import lru_cache

import numpy as np
import pandas_market_calendars as market_calendars

from .events import timestamp

BAR = timedelta(minutes=15)
DAILY = (1, 3, 5)
MIN_TRAIN = 30
MODEL_VERSION = 'ridge-v1'


@lru_cache(maxsize=24)
def sessions(first, last):
    schedule = market_calendars.get_calendar('NYSE').schedule(first, last)
    return tuple((row.market_open.to_pydatetime(), row.market_close.to_pydatetime())
                 for row in schedule.itertuples())


def ridge(training, features, with_sentiment):
    columns = len(features) if with_sentiment else 3
    inputs = np.asarray([row['features'][:columns] for row in training])
    targets = np.asarray([row['actual_return'] for row in training])
    center = inputs.mean(axis=0)
    spread = inputs.std(axis=0)
    spread[spread < 1e-8] = 1
    standardized = (inputs - center) / spread
    penalty = 10 * np.eye(columns)
    weights = np.linalg.solve(standardized.T @ standardized + penalty,
                              standardized.T @ (targets - targets.mean()))
    return float(((np.asarray(features[:columns]) - center) / spread) @ weights + targets.mean())


def price_at_return(price, predicted_return):
    return round(price * (1 + max(-0.99, predicted_return)), 2)


def training_for(rows, cutoff):
    return [row for row in rows if row['resolved'] and row['resolved'] <= cutoff][-1000:]


def evaluate(rows):
    errors = {'last_price': [], 'price_only': [], 'with_sentiment': []}
    directions = {name: [] for name in errors}
    for row in [item for item in rows if item['resolved']][-60:]:
        training = training_for(rows, row['issue'])
        if len(training) < MIN_TRAIN:
            continue
        changes = {'last_price': 0.0, 'price_only': ridge(training, row['features'], False),
                   'with_sentiment': ridge(training, row['features'], True)}
        for name, change in changes.items():
            errors[name].append(abs(change - row['actual_return']))
            directions[name].append(np.sign(change) == np.sign(row['actual_return']))
    count = len(errors['last_price'])
    return {'samples': count, 'models': {
        name: {'mae_pct': round(float(np.mean(values)) * 100, 3),
               'direction_pct': round(float(np.mean(directions[name])) * 100, 1)}
        for name, values in errors.items() if values
    }}


def forecast(events, as_of, delay):
    bars = {}
    articles = []
    for event in events:
        available = timestamp(event['available'])
        if available > as_of:
            continue
        event_time = timestamp(event['time'])
        if event['kind'] == 'bar':
            previous = bars.get(event_time)
            if previous is None or previous[0] > available:
                bars[event_time] = (available, event['price'], event['volume'])
        elif event.get('sentiment'):
            articles.append((available, event))
    articles.sort(key=lambda item: item[0])
    article_times = [available for available, _event in articles]
    bar_times = sorted(bars)
    if not bar_times:
        return {'price': None, 'chart': [], 'news': [event for _, event in articles[-8:]][::-1],
                'forecasts': {}, 'market_data': 'Waiting for price bars'}

    def row_for(issue, target, lookback, exact_bar=None):
        end = bisect_right(bar_times, issue)
        recent = [time for time in bar_times[max(0, end - 20):end] if bars[time][0] <= issue]
        if len(recent) < 2 or (exact_bar and recent[-1] != exact_bar):
            return None
        current = recent[-1]
        if issue - current > delay + BAR * 2:
            return None
        _, price, volume = bars[current]
        previous_price = bars[recent[-2]][1]
        four_bars_ago = bars[recent[max(0, len(recent) - 5)]][1]
        first = bisect_left(article_times, issue - lookback)
        last = bisect_right(article_times, issue)
        window = [event for _, event in articles[first:last]]
        polarity = [event['sentiment']['positive'] - event['sentiment']['negative'] for event in window]
        aws = [value for value, event in zip(polarity, window, strict=True) if event.get('aws')]
        average_volume = np.mean([bars[time][2] for time in recent[:-1]])
        target_bar = bars.get(target)
        return {'issue': issue, 'target': target, 'price': price, 'bar': current,
                'resolved': target_bar[0] if target_bar else None,
                'actual_return': target_bar[1] / price - 1 if target_bar else None,
                'features': [price / previous_price - 1, price / four_bars_ago - 1,
                             np.log1p(volume) - np.log1p(average_volume),
                             np.mean(polarity) if polarity else 0, np.log1p(len(polarity)),
                             np.mean(aws) if aws else 0, np.log1p(len(aws))]}

    calendar = sessions(bar_times[0].date(), (as_of + timedelta(days=25)).date())
    rows = {'30m': [], **{f'{days}d': [] for days in DAILY}}
    intraday_issue = None
    daily_issue = None
    active_intraday = False
    for index, (opening, closing) in enumerate(calendar):
        if opening > as_of:
            break
        if opening <= as_of < closing:
            active_intraday = True
        # Live forecasts are issued on quarter-hours, with targets inside the session.
        issue = opening + max(BAR, delay + BAR)
        while issue <= as_of and issue + 2 * BAR <= closing:
            row = row_for(issue, issue + 2 * BAR, timedelta(hours=2))
            if row and row['bar'] > opening:
                rows['30m'].append(row)
            if opening <= as_of < closing:
                intraday_issue = issue
            issue += BAR
        issue = closing + delay
        if issue <= as_of:
            daily_issue = issue
            for days in DAILY:
                if index + days < len(calendar):
                    row = row_for(issue, calendar[index + days][1], timedelta(days=3), closing)
                    if row:
                        rows[f'{days}d'].append(row)

    output = {}
    for horizon, history in rows.items():
        desired_issue = intraday_issue if horizon == '30m' else daily_issue
        latest = history[-1] if history and history[-1]['issue'] == desired_issue else None
        if horizon == '30m' and (not active_intraday or latest and latest['target'] <= as_of):
            latest = None
        output[horizon] = {'backtest': evaluate(history), 'training_samples': 0,
                           'status': 'No forecast for the current cutoff'}
        if latest:
            training = training_for(history, latest['issue'])
            enough = len(training) >= MIN_TRAIN
            observed_sentiment = any(row['features'][4] > 0 for row in training)
            use_sentiment = enough and observed_sentiment
            predicted = ridge(training, latest['features'], use_sentiment) if enough else 0
            status = ('FinBERT + price' if use_sentiment else 'Price-only model' if enough
                      else 'Last-price baseline · limited training data')
            output[horizon].update(issue=latest['issue'].isoformat(), target=latest['target'].isoformat(),
                                   reference_time=latest['bar'].isoformat(), reference=latest['price'],
                                   price=price_at_return(latest['price'], predicted), status=status,
                                   training_samples=len(training))

    latest = bar_times[-1]
    return {'price': bars[latest][1], 'price_time': latest.isoformat(), 'price_available': bars[latest][0].isoformat(),
            'market_data': '15-minute bars', 'forecasts': output,
            'chart': [{'time': time.isoformat(), 'price': bars[time][1]} for time in bar_times[-100:]],
            'news': [event for _, event in articles[-8:]][::-1]}
