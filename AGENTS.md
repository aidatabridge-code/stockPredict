# StockPredict repository guide

These instructions apply to the entire repository. Use `README.md` for operator setup, configuration, and archive examples. When behavior changes, update the relevant operator instructions with it.

## Project and stack

- StockPredict is a local research dashboard for `GOOGL`, `ANT`, `AMZN`, `NVDA`, and `AAPL`. AWS news is a separate sentiment feature for `AMZN`. The app collects price bars and text, scores sentiment, and produces forecasts and backtests.
- The supported development environment is Docker Desktop on Windows with Linux containers. Run project commands from PowerShell at the repository root. The app image uses Python 3.12, and Compose bundles Apache Kafka 4.1.1 in single-node KRaft mode. Keep the pinned runtime and Python dependencies in `Dockerfile`, `compose.yaml`, and `requirements.txt`.
- The backend uses FastAPI and Uvicorn, `confluent-kafka`, and SQLite in WAL mode. The dashboard is plain HTML, CSS, and JavaScript served by FastAPI. Keep dashboard assets local so the page works during offline replay.
- Sentiment inference uses the pinned `ProsusAI/finbert` checkpoint through Hugging Face Transformers and CPU PyTorch. `prepare-model` is the explicit download command. Runtime scoring loads weights from `/data/finbert` with `local_files_only=True`. The return forecaster uses NumPy ridge regression and the NYSE calendar from `pandas-market-calendars`.

## Where changes belong

| Path | Responsibility |
| --- | --- |
| `stockpredict/__main__.py` | CLI for serving, model preparation, collection, export, demo, and replay |
| `stockpredict/sources.py` | Alpaca price bars, RSS news, SEC EDGAR filings, and feed delay settings |
| `stockpredict/events.py` | Watchlist, ticker matching, event normalization, timestamps, and archive parsing |
| `stockpredict/stream.py` | Kafka publishing and consumption, replay markers, and FinBERT inference |
| `stockpredict/store.py` | SQLite transactions, dataset state, and event storage |
| `stockpredict/forecast.py` | Trading calendar, feature windows, regression, baselines, and walk-forward evaluation |
| `stockpredict/web.py` and `stockpredict/static/` | Dashboard and API, including `/api/status` and `/api/forecast/{ticker}` |
| `compose.offline.yaml` and `stockpredict/gateway.py` | Isolated offline stack with a localhost dashboard gateway |

## Data and forecasting contracts

- Route live and replay events through Kafka topic `stock-events-v1` and the same scoring and persistence path. Its single partition preserves replay order. Keep replay datasets separate from `live`, and mark a replay complete after its events are stored. Commit Kafka offsets only after the SQLite batch succeeds. Preserve deduplication by `(dataset, id)` and retain the earliest known availability for repeated events.
- Preserve the JSONL event contract for historical archives. An event has `id`, `kind`, `ticker`, `time`, and `available`. Use offset-aware ISO 8601 timestamps normalized to UTC. `time` is the publication time or bar close. `available` is the earliest time the app can use that event and must be at or after `time`. For RSS, use first observation. For SEC filings, use public acceptance time. For Alpaca bars, apply the configured modeled delay. Recompute sentiment from text on ingest.
- Use regular-session 15-minute bars. Intraday forecasts target 30 minutes after the issue time within the same session. Multi-day targets are the closes 1, 3, and 5 trading sessions ahead. Use the NYSE calendar for holidays and early closes. Show Eastern Time on the dashboard and interpret the replay input in the browser's local time.
- Enforce point-in-time availability throughout forecasting. Features use events available at the issue cutoff, and training uses outcomes already resolved at that cutoff. Compare the last-price, price-only, and FinBERT-enhanced models on the same walk-forward samples. Show the last-price fallback below 30 resolved training rows, and use the price-only model when training has adequate prices but no text coverage.
- Keep the dashboard and API explicit about data freshness, forecast cutoffs, and synthetic datasets. Preserve existing CLI commands, API response fields, and saved-archive compatibility when making changes.

## Configuration and operation

- Keep credentials in the Git-ignored `.env`. Document configuration keys and safe defaults in `.env.example`. Keep credentials, model files, SQLite files, and archives out of Git and Docker build contexts. Use `docker compose config --quiet` when validating configuration containing credentials.
- The normal stack starts the dashboard and Kafka. The `live` Compose profile adds the polling collector. Live prices use the configured Alpaca feed. The sample configuration uses delayed SIP with a 15-minute modeled delay. Free live IEX uses `ALPACA_FEED=iex` and `PRICE_DELAY_MINUTES=0`. Keep feed and delay consistent when collecting and replaying the same data. SEC collection uses the contact identity in `SEC_USER_AGENT`.
- Keep the dashboard bound to localhost and Kafka inside the Compose network. Offline mode uses cached images, stored archives, and local weights. Its dashboard gateway exposes localhost while the app and broker stay on an internal Docker network. Preserve offline operation when changing network configuration, model loading, or dashboard assets.

## Verification

Use the checks that match the change. Run the app in its Python 3.12 container so verification uses the deployed runtime.

```powershell
docker compose config --quiet
docker compose -f compose.yaml -f compose.offline.yaml config --quiet
docker compose up -d --build --wait
Invoke-RestMethod http://127.0.0.1:8080/api/status
docker compose exec -T app python -m stockpredict demo --sessions 48 --file /data/sample.jsonl
```

- Use the configured `APP_PORT` if it differs from 8080. For a fresh setup, prepare the model before running the demo. Select the completed `demo-…` dataset and verify that the dashboard shows scored text, price bars, and all forecast horizons. Choose an in-session replay cutoff to check the 30-minute forecast.
- For model or data changes, verify that adding events after a cutoff leaves that forecast unchanged. Check fallback behavior with limited history. For replay or networking changes, follow the offline setup in `README.md` and compare forecasts for the same archive and cutoff in both stacks.
- For provider changes, use one-shot `collect --prices-only` or `collect --news-only` checks with the required local configuration. Verify that Kafka consumes the batch and the dashboard exposes the resulting bars or scored events. State which checks used synthetic data and which reached live providers.
