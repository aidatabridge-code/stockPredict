const $ = (id) => document.getElementById(id);
const horizons = {'30m': '30 minutes', '1d': '1 session', '3d': '3 sessions', '5d': '5 sessions'};
const currency = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
const date = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
});
const when = (value) => date.format(new Date(value));
let plot = [];
let busy = false;
let queued = false;
let displayedForecast = null;

const initialDataset = new URLSearchParams(window.location.search).get('dataset');

function node(tag, text, className) {
  const element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  return element;
}

async function json(url) {
  const response = await fetch(url, {cache: 'no-store', signal: AbortSignal.timeout(10000)});
  const value = await response.json();
  if (!response.ok) throw new Error(value.detail || `Request failed (${response.status})`);
  return value;
}

function options(select, choices) {
  const current = select.value;
  select.replaceChildren(...choices.map(([value, label]) => new Option(label, value)));
  if (choices.some(([value]) => value === current)) select.value = current;
}

function drawChart() {
  const canvas = $('price-chart');
  canvas.hidden = plot.length < 2;
  $('chart-empty').hidden = !canvas.hidden;
  if (canvas.hidden) return;
  const scale = window.devicePixelRatio || 1;
  const {width, height} = canvas.getBoundingClientRect();
  canvas.width = width * scale;
  canvas.height = height * scale;
  const context = canvas.getContext('2d');
  context.scale(scale, scale);
  const prices = plot.map((item) => item.price);
  const min = Math.min(...prices);
  const max = Math.max(...prices);
  const range = Math.max(.01, max - min);
  const left = 72;
  const bottom = height - 24;
  const top = 12;
  const right = width - 8;
  context.font = '12px Segoe UI, sans-serif';
  context.fillStyle = '#b0c0c2';
  context.strokeStyle = '#293638';
  for (let step = 0; step <= 4; step++) {
    const y = top + (bottom - top) * step / 4;
    context.beginPath();
    context.moveTo(left, y);
    context.lineTo(right, y);
    context.stroke();
    context.fillText(currency.format(max - range * step / 4), 0, y + 4);
  }
  context.lineWidth = 2;
  context.strokeStyle = '#8be0c3';
  context.beginPath();
  prices.forEach((price, index) => {
    const x = left + index * (right - left) / (prices.length - 1);
    const y = top + (max - price) / range * (bottom - top);
    if (index) context.lineTo(x, y);
    else context.moveTo(x, y);
  });
  context.stroke();
  context.fillText(when(plot[0].time), left, height - 3);
  const last = when(plot.at(-1).time);
  if (width > 360) context.fillText(last, right - context.measureText(last).width, height - 3);
  canvas.setAttribute('aria-label', `Recent observed prices ranged from ${currency.format(min)} to ${currency.format(max)}`);
}

function renderForecast(result, name) {
  $('company').textContent = `${name} (${result.ticker})`;
  $('price').textContent = result.price == null ? '—' : currency.format(result.price);
  const age = result.price_time ? Math.max(0, Math.floor((Date.parse(result.as_of) - Date.parse(result.price_time)) / 60000)) : 0;
  $('freshness').textContent = result.price_time
    ? `Bar closed ${when(result.price_time)} · ${age} min before cutoff · ${result.delay_minutes} min modeled feed delay`
    : result.market_data;
  $('forecast-time').textContent = `As of ${when(result.as_of)}`;
  plot = result.chart;
  drawChart();
  const cards = [];
  const rows = [];
  for (const [key, label] of Object.entries(horizons)) {
    const data = result.forecasts[key];
    const card = node('article', '', 'card');
    card.append(node('h3', label), node('p', data?.price ? currency.format(data.price) : '—', 'estimate'));
    card.append(node('p', data?.target ? `Target ${when(data.target)}` : 'Awaiting a forecast cutoff', 'muted'));
    if (data?.issue) card.append(node('p', `Issued ${when(data.issue)} · ${data.status}`, 'muted'));
    cards.push(card);
    const row = node('tr', '');
    const heading = node('th', label);
    heading.scope = 'row';
    row.append(heading);
    for (const model of ['last_price', 'price_only', 'with_sentiment']) {
      const error = data?.backtest.models[model]?.mae_pct;
      row.append(node('td', error == null ? '—' : `${error.toFixed(3)}%`));
    }
    row.append(node('td', data?.backtest.samples ?? 0));
    rows.push(row);
  }
  $('forecast-cards').replaceChildren(...cards);
  $('backtest-body').replaceChildren(...rows);
  const articles = result.news.map((event) => {
    const item = node('li', '');
    const title = event.headline || event.text;
    const validLink = typeof event.url === 'string' && /^https?:\/\//i.test(event.url);
    const heading = node(validLink ? 'a' : 'span', title);
    if (validLink) {
      heading.href = event.url;
      heading.target = '_blank';
      heading.rel = 'noopener noreferrer';
    }
    const [label, confidence] = Object.entries(event.sentiment).sort((a, b) => b[1] - a[1])[0];
    item.append(heading, node('p', `${event.source} · ${when(event.time)} · ${label} ${Math.round(confidence * 100)}%`, 'muted'));
    return item;
  });
  $('news').replaceChildren(...(articles.length ? articles : [node('li', 'No scored text at this cutoff.', 'muted')]));
}

function updateSignal(label, detail = '') {
  $('signal-label').textContent = label;
  $('signal-detail').textContent = detail;
}

function tradeSignal(result) {
  const context = result.dataset === 'live' ? 'Live' :
    result.dataset.startsWith('demo-') ? 'Synthetic demo' : 'Historical replay';
  const asOf = Date.parse(result.as_of);
  const prefix = `${context} · As of ${when(result.as_of)}`;
  const horizon = Object.keys(horizons).find((key) => Date.parse(result.forecasts[key]?.target) > asOf);
  if (!horizon) return ['Signal unavailable', `${prefix} · No active forecast for ${result.ticker}.`];

  const data = result.forecasts[horizon];
  const scope = `${prefix} · ${horizons[horizon]} · Target ${when(data.target)}`;
  const model = data.status === 'FinBERT + price' ? 'with_sentiment' : 'price_only';
  const error = data.backtest?.models[model]?.mae_pct;
  if (data.training_samples < 30 || data.backtest?.samples < 10 || !Number.isFinite(error) ||
      !Number.isFinite(data.price) || !(data.reference > 0)) {
    return ['Signal unavailable', `${scope} · ${result.ticker} needs more forecast history.`];
  }

  const change = ((data.price - data.reference) / data.reference) * 100;
  if (change === 0) return ['Signal unavailable', `${scope} · ${result.ticker} is forecast to stay flat.`];

  const label = change > 0 ? 'It is the right time for buying' : 'It is the right time for selling';
  const signed = new Intl.NumberFormat('en-US', {signDisplay: 'exceptZero', maximumFractionDigits: 3});
  const confidence = Math.abs(change) <= error ? ' · Forecast move is within the average backtest error' : '';
  return [label,
    `${result.ticker} · ${scope} · Forecast ${signed.format(change)}% from the ${currency.format(data.reference)} reference price · ${error.toFixed(3)}% average backtest error across ${data.backtest.samples} targets${confidence}`];
}

async function refresh() {
  if (busy) {
    queued = true;
    return;
  }
  busy = true;
  const notice = $('notice');
  try {
    const status = await json('/api/status');
    $('connection').textContent = `Kafka · ${status.kafka}`;
    options($('ticker'), Object.entries(status.watchlist).map(([ticker, name]) => [ticker, `${name} (${ticker})`]));
    const firstLoad = !$('dataset').options.length;
    options($('dataset'), status.datasets.map(({name, complete}) => [name,
      name === 'live' ? 'Live' : `${name}${complete ? '' : ' (processing)'}`]));
    if (firstLoad && status.datasets.some(({name}) => name === initialDataset)) $('dataset').value = initialDataset;
    const dataset = $('dataset').value;
    const ticker = $('ticker').value;
    $('cutoff-label').hidden = dataset === 'live';
    const cutoff = dataset === 'live' ? '' : $('cutoff').value;
    const params = new URLSearchParams({dataset});
    if (cutoff) params.set('as_of', new Date(cutoff).toISOString());
    const result = await json(`/api/forecast/${ticker}?${params}`);
    if (dataset !== $('dataset').value || ticker !== $('ticker').value ||
        (dataset !== 'live' && cutoff !== $('cutoff').value)) return;
    if (dataset.startsWith('demo-')) notice.textContent = 'Synthetic data for testing the pipeline.';
    else if (!status.finbert_ready) notice.textContent = 'FinBERT files are missing. Run the prepare-model command.';
    else if (result.price == null) notice.textContent = 'No price bars at this cutoff. Collect live data or select a replay dataset.';
    else notice.textContent = '';
    displayedForecast = {result, cutoff};
    if (!$('trade-signal').hidden) updateSignal(...tradeSignal(result));
    try {
      renderForecast(result, status.watchlist[ticker]);
    } catch (error) {
      notice.textContent = `Could not update the forecast display. ${error.message}`;
    }
  } catch (error) {
    displayedForecast = null;
    const message = error.name === 'TimeoutError' ? 'The forecast request timed out. Try again.' : error.message;
    notice.textContent = message;
    if (!$('trade-signal').hidden) updateSignal('Signal unavailable', message);
  } finally {
    busy = false;
    if (queued) {
      queued = false;
      refresh();
    }
  }
}

function refreshSelection() {
  if (!$('trade-signal').hidden) updateSignal('Checking trade signal…');
  refresh();
}

$('controls').addEventListener('submit', (event) => { event.preventDefault(); refreshSelection(); });
$('trade-signal-button').addEventListener('click', () => {
  $('trade-signal').hidden = false;
  $('trade-signal-button').setAttribute('aria-expanded', 'true');
  const dataset = $('dataset').value;
  const cutoff = dataset === 'live' ? '' : $('cutoff').value;
  if (displayedForecast?.result.dataset === dataset && displayedForecast.result.ticker === $('ticker').value &&
      displayedForecast.cutoff === cutoff) {
    updateSignal(...tradeSignal(displayedForecast.result));
  } else {
    updateSignal('Checking trade signal…');
  }
  refresh();
});
$('ticker').addEventListener('change', refreshSelection);
$('dataset').addEventListener('change', () => { $('cutoff').value = ''; refreshSelection(); });
$('cutoff').addEventListener('change', refreshSelection);
window.addEventListener('resize', drawChart);
refresh();
setInterval(refresh, 15000);
