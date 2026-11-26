import { useEffect, useMemo, useState } from 'preact/hooks';
import { count, matches, money, percent } from '../../lib/market';
import { ItemIcon } from './ItemIcon';
import { PriceChart } from './PriceChart';
import { Sparkline } from './Sparkline';
import { Stat } from './Stat';

const PAGE_SIZE = 40;

// Basic items cost cents, so the rounding money() does for auction prices
// would show wheat's buy and sell price as the same number.
const exact = (value) =>
  (value == null ? '-' : value < 100 ? `$${value.toFixed(2)}` : money(value, { compact: value >= 1e5 }));

// The feed gives changes as fractions; percent() takes percent points.
const change = (fraction) => (fraction == null ? null : percent(fraction * 100));
const tone = (fraction) => (!fraction ? '' : fraction > 0 ? 'up' : 'down');

const icon = (item) => ({ id: item.key, materialName: item.name });

/** PriceChart draws a median with a low-high band; the Market has one price
 *  per hour, so every one of those is the close. */
const chartHistory = (history) => Object.fromEntries(['hourly', 'daily'].map((grain) => [
  grain,
  (history?.[grain] ?? []).map((d) => ({ ...d, med: d.close, lo: d.close, hi: d.close, qty: d.buyUnits + d.sellUnits })),
]));

/**
 * The Market: one server price per basic item, bought and sold with /market.
 *
 * Which item is open is the page's business rather than this panel's, so one
 * item is linkable the same way an auction item is.
 */
export function StockroomPanel({ loading, error, data, openKey, onOpen }) {
  const [query, setQuery] = useState('');
  const [limit, setLimit] = useState(PAGE_SIZE);
  useEffect(() => setLimit(PAGE_SIZE), [query]);

  const items = data?.items ?? [];
  const visible = useMemo(
    () => items.filter((item) => matches({ name: item.name, id: item.key }, query)).sort((a, b) => b.units7d - a.units7d),
    [items, query],
  );

  if (loading || (!data && !error)) return <p class="market-status">Loading the Market…</p>;
  // The document is newer than the page and is absent until the Market opens
  // in game, so a missing one reads the same as an empty one.
  if (items.length === 0) {
    return <p class="market-status">No Market trades yet. Prices show here once the Market opens in game.</p>;
  }

  if (openKey) {
    const item = items.find((entry) => entry.key === openKey);
    return item
      ? <StockDetail item={item} onBack={() => onOpen(null)} />
      : (
        <div class="detail">
          <button type="button" class="detail-back" onClick={() => onOpen(null)}>← The Market</button>
          <p class="market-status">That item is not on the Market.</p>
        </div>
      );
  }

  return (
    <>
      <div class="market-controls">
        <label class="market-search">
          <span class="sr-only">Search the Market</span>
          <input type="search" placeholder="Search the Market…"
            value={query} onInput={(e) => setQuery(e.currentTarget.value)} />
        </label>
      </div>

      <p class="market-count">
        Buy or sell any of these at once with /market. Buying pushes a price up, selling brings it back down.
      </p>

      {visible.length === 0 ? (
        <p class="market-status">Nothing matches “{query}”.</p>
      ) : (
        <>
          <div class="market-table market-table--stock" role="table" aria-label="Market prices">
            <div class="market-row market-row--head" role="row">
              <span role="columnheader">Item</span>
              <span role="columnheader" class="num">Buy</span>
              <span role="columnheader" class="num">Sell</span>
              <span role="columnheader" class="num">24h chg</span>
              <span role="columnheader" class="num">7d chg</span>
              <span role="columnheader" class="num">Traded 7d</span>
              <span role="columnheader" class="spark-col">Trend</span>
            </div>
            {visible.slice(0, limit).map((item) => <StockRow key={item.key} item={item} onOpen={onOpen} />)}
          </div>
          {visible.length > limit && (
            <button type="button" class="market-more" onClick={() => setLimit((n) => n + PAGE_SIZE)}>
              Show {Math.min(PAGE_SIZE, visible.length - limit)} more
            </button>
          )}
        </>
      )}
    </>
  );
}

function StockRow({ item, onOpen }) {
  return (
    <button type="button" class="market-row" role="row" onClick={() => onOpen(item.key)}>
      <span class="market-item" role="cell">
        <ItemIcon item={icon(item)} />
        <span class="market-item-text">
          <span class="market-name">{item.name}</span>
        </span>
      </span>
      <span class="num" role="cell">{exact(item.price)}</span>
      <span class="num" role="cell">{exact(item.sellPrice)}</span>
      <span class={`num change ${tone(item.change24h)}`} role="cell">{change(item.change24h) ?? '-'}</span>
      <span class={`num change ${tone(item.change7d)}`} role="cell">{change(item.change7d) ?? '-'}</span>
      <span class="num" role="cell">{item.units7d ? count(item.units7d) : <em>0</em>}</span>
      <span class="spark-col" role="cell">
        <Sparkline points={item.spark} label={`${item.name} 14 day price trend`} />
      </span>
    </button>
  );
}

function StockDetail({ item, onBack }) {
  const [range, setRange] = useState('30d');

  return (
    <div class="detail">
      <button type="button" class="detail-back" onClick={onBack}>← The Market</button>

      <header class="detail-head">
        <ItemIcon item={icon(item)} size={56} />
        <div class="detail-titles">
          <h2 class="detail-name">{item.name}</h2>
          <p class="detail-sub">Trade it in game with <code class="detail-key">/market</code></p>
        </div>
      </header>

      <div class="stat-row">
        <Stat label="Buy price" value={exact(item.price)} note="to buy one now" />
        <Stat label="Sell price" value={exact(item.sellPrice)} note="to sell one now" />
        <Stat label="Lowest sell price" value={exact(item.floor)} note="selling never pays less" />
        <Stat label="24h change" value={change(item.change24h) ?? '-'} tone={tone(item.change24h)}
          note={item.change24h == null ? 'no trades yet' : 'vs. a day ago'} />
        <Stat label="7d change" value={change(item.change7d) ?? '-'} tone={tone(item.change7d)}
          note={item.change7d == null ? 'no trades yet' : 'vs. a week ago'} />
        <Stat label="Traded 7d" value={count(item.units7d)} note="bought and sold" />
      </div>

      <PriceChart history={chartHistory(item.history)} range={range} onRange={setRange} market />
    </div>
  );
}
