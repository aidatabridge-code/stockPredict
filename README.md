# StockPredict

StockPredict is a local Python dashboard for Alphabet (`GOOGL`), Anthropic (`ANT`), Amazon (`AMZN`, with an AWS sentiment feature), Nvidia (`NVDA`), and Apple (`AAPL`). Docker Compose runs the application and one bundled Apache Kafka broker. FinBERT runs locally on CPU.

## Start on Windows

Start Docker Desktop in Linux-container mode. From PowerShell in this folder, run:

```powershell
docker compose build
docker compose run --rm --no-deps app python -m stockpredict prepare-model
docker compose up -d --wait
docker compose exec -T app python -m stockpredict demo --file /data/sample.jsonl
```

Open [http://localhost:8080](http://localhost:8080) and select the `demo-…` dataset. The dataset stays marked as processing until Kafka delivers its last event and the app finishes scoring it. The demo is synthetic and exercises the actual FinBERT model. The default replay cutoff is the last available event. Set a cutoff during a historical NYSE session to see an intraday forecast while it is active. Forecast timestamps use Eastern Time and the replay input uses your PC’s local time.

The initial model download is about 438 MB. The pinned [ProsusAI FinBERT checkpoint](https://huggingface.co/ProsusAI/finbert) is distributed under CC BY-NC-SA 4.0. The download is kept under `data/finbert`, with its model card.

## Collect live data and backfill prices

Copy `.env.example` to `.env`. Enter your free Alpaca market-data key and secret. Set `SEC_USER_AGENT` to a descriptive identity and your contact email for SEC requests. Docker passes those values to the app. Restart it after editing `.env`.

```powershell
Copy-Item .env.example .env
# Edit .env with your own values.
docker compose up -d
docker compose exec -T app python -m stockpredict collect --days 90
docker compose --profile live up -d
```

The default is delayed SIP with a 15-minute modeled delay. To use free live IEX data instead, set `ALPACA_FEED=iex` and `PRICE_DELAY_MINUTES=0` in `.env` before collecting. Select one feed for a dataset so its training and observed bars use the same coverage. Alpaca requires credentials and ultimately controls availability for each symbol. The collector paginates through available bars and includes the regular NYSE session only. The `live` profile polls prices every minute and news every five cycles. Check feed errors with `docker compose --profile live logs collector`. `--news-only` and `--prices-only` run individual collectors.

Text comes from issuer communications, SEC filings, and general and technology news feeds. RSS is captured as observed, including at the first collection. An older article discovered today becomes available today. Recent SEC filings use their public acceptance timestamp. A price backfill therefore adds historical prices, while timestamped historical sentiment depends on archived articles and filings. For a historical dataset you already have permission to store, import it in the format below.

## Archive and replay offline

While the live stack is running, export its event archive:

```powershell
docker compose exec -T app python -m stockpredict export /data/history.jsonl
docker compose --profile live down
docker compose -f compose.yaml -f compose.offline.yaml up -d --no-build --pull never --wait
docker compose -f compose.yaml -f compose.offline.yaml exec -T app python -m stockpredict replay /data/history.jsonl
```

Use `/data/sample.jsonl` in the replay command to run the synthetic sample. The offline Compose override places the forecast service and Kafka on an internal Docker network and sets Hugging Face offline mode. A small gateway publishes the browser dashboard on localhost without giving the forecast service an external route. Replay requires the images, archive, and FinBERT files to already be present. Kafka receives normalized events in availability order, and SQLite stores replay runs separately from the live stream. The dashboard reloads the selected cutoff from local data. Use the same feed and delay settings as the original collection when replaying real bars.

The JSONL archive has one object per line, with `id`, `kind`, `ticker`, `time`, and `available`. Times must be ISO 8601 with offsets. A `bar` has `price` and `volume`, and its `time` is the close of a regular-session 15-minute bar. A `news` event has `text` and can include `headline`, `source`, `category`, `url`, and the `aws` boolean. Each event’s `available` must be at or after its `time`. For example:

```json
{"id":"press-example","kind":"news","ticker":"AMZN","time":"2026-11-20T15:00:00Z","available":"2026-11-20T15:00:25Z","text":"AWS announces an expansion of its cloud infrastructure","source":"Issuer release","category":"company","aws":true}
```

To move the app to another compatible Docker Desktop machine, save the `stockpredict:local` and `apache/kafka:4.1.1` images with `docker save`, then copy the image archive, Compose files, model folder and JSONL history. Load the image archive with `docker load` before starting offline. Use a local path for large archives if you prefer to keep them outside OneDrive. `STOCKPREDICT_DATA_DIR` overrides the default `./data` bind mount.

## Forecast and backtest behavior

- Intraday forecasts target the close of a bar 30 minutes after a quarter-hour issue time within the regular session. They appear once enough current-session bars are available and expire when the target is reached. The session calendar includes holidays and early closes.
- Multi-day forecasts target the close 1, 3, or 5 trading sessions ahead. The issue cutoff is the latest close plus the configured delay, once its closing bar is available.
- For each ticker and horizon, the app fits regularized regression to already resolved outcomes. It compares the last-price baseline, price-only regression, and regression using FinBERT probabilities, article counts, and AWS sentiment features. Fewer than 30 resolved training rows yields an explicitly labeled last-price baseline. If labeled price history is sufficient but the training period has no text coverage, the app uses the price-only model.
- **Check trade signal** uses the shortest active forecast (30 minutes or the next session close) for the selected company and cutoff. An upward forecast shows **It is the right time for buying** and a downward forecast shows **It is the right time for selling**. The result displays the forecasted move from its reference price and flags moves within the model's average walk-forward error. If the dashboard already has a forecast for the current selection, the button shows it immediately and checks for newer data. A flat forecast, fewer than 30 training rows, or fewer than 10 backtest samples yields **Signal unavailable**. Demo and replay signals are labeled, and the rule does not account for trading costs.
- Walk-forward metrics use up to 60 recent targets per horizon. The dashboard shows mean absolute return error and the number of comparable samples. The API also returns directional accuracy. Split-adjusted historical bars and modeled price delays can differ from the data known in a production point-in-time feed.
