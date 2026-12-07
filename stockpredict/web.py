from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from threading import Event, Thread

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .events import MODEL_DIR, MODEL_ID, WATCHLIST, timestamp, utc_now
from .forecast import MODEL_VERSION, forecast
from .sources import delay_setting
from .store import Store
from .stream import consume

STATIC = Path(__file__).with_name('static')


@asynccontextmanager
async def lifespan(app):
    app.state.store = Store()
    app.state.status = {'kafka': 'Connecting'}
    app.state.delay = delay_setting()
    stop = Event()
    worker = Thread(target=consume, args=(app.state.store, stop, app.state.status), daemon=True)
    worker.start()
    yield
    stop.set()
    worker.join(timeout=3)


app = FastAPI(title='StockPredict', lifespan=lifespan)
app.mount('/assets', StaticFiles(directory=STATIC), name='assets')


@app.get('/', include_in_schema=False)
def dashboard():
    return FileResponse(STATIC / 'index.html')


@app.get('/api/status')
def status():
    return {**app.state.status, 'watchlist': WATCHLIST, 'datasets': app.state.store.datasets(),
            'finbert_ready': (MODEL_DIR / 'model.safetensors').is_file()}


@app.get('/api/forecast/{ticker}')
def forecast_api(ticker: str, dataset: str = 'live', as_of: str | None = None):
    if ticker not in WATCHLIST:
        raise HTTPException(404, 'Ticker is outside the watchlist')
    selected = next((item for item in app.state.store.datasets() if item['name'] == dataset), None)
    if not selected:
        raise HTTPException(404, 'Dataset was not found')
    if not selected['complete']:
        raise HTTPException(409, 'Kafka is still processing this replay')
    now = utc_now()
    try:
        requested = timestamp(as_of) if as_of else None
    except (ValueError, TypeError) as error:
        raise HTTPException(422, 'Use an ISO-8601 cutoff with a UTC offset') from error
    if requested and (requested > now or dataset == 'live'):
        raise HTTPException(422, 'A historical cutoff is available for replay datasets only')
    latest = now
    if dataset != 'live':
        archived = app.state.store.events(dataset, ticker)
        if archived:
            latest = timestamp(archived[-1]['available'])
    cutoff = requested or latest
    start = cutoff - timedelta(days=365)
    events = [event for event in app.state.store.events(dataset, ticker, cutoff)
              if timestamp(event['available']) >= start]
    delay = timedelta(minutes=15) if dataset.startswith('demo-') else app.state.delay
    return {**forecast(events, cutoff, delay), 'ticker': ticker, 'dataset': dataset,
            'as_of': cutoff.isoformat(), 'latest_cutoff': latest.isoformat(), 'model': MODEL_VERSION,
            'sentiment_model': MODEL_ID, 'delay_minutes': delay.total_seconds() / 60}
