"""
Timing backtest engine.

Tests whether valuation and technical timing signals predict better forward
returns for good-rated stocks.  Evaluates monthly, computes 8 signals per
observation, measures 1-year forward return using 85th-percentile price.

Run via CLI:
    python -m backend.app.cli run-backtest
"""

import bisect
import json
import logging
import math
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from statistics import mean, median, stdev

import psycopg2
import psycopg2.extras

logger = logging.getLogger(__name__)


@dataclass
class BacktestConfig:
    forward_days: int = 252
    forward_percentile: int = 85
    trailing_zscore_years: int = 5
    trailing_price_days: int = 252
    percentile_rank_days: int = 100


SIGNAL_NAMES = [
    "ev_ebit",
    "price_gross_profit",
    "price_sales",
    "ev_ebit_zscore",
    "price_gross_profit_zscore",
    "price_sales_zscore",
    "price_zscore",
    "price_percentile",
    "rsi_14",
    "drawdown_from_ath",
    "price_vs_200d_ma",
    "momentum_63d",
    "momentum_126d",
]


def _safe_div(a, b):
    if a is None or b is None:
        return None
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return None
    if b == 0:
        return None
    return a / b


def _zscore(current, values):
    if len(values) < 12 or current is None:
        return None
    vals = [v for v in values if v is not None]
    if len(vals) < 12:
        return None
    m = mean(vals)
    s = stdev(vals)
    if s == 0:
        return None
    return (current - m) / s


class BacktestEngine:
    def __init__(self, dsn: str, config: BacktestConfig | None = None, universe: str = "good"):
        self.dsn = dsn
        self.config = config or BacktestConfig()
        self.universe = universe

    def _conn(self):
        return psycopg2.connect(self.dsn)

    def run(self) -> int:
        run_id = self._create_run()
        try:
            symbols = self._load_symbols()
            if not symbols:
                self._update_run(run_id, "complete", 0, 0)
                logger.warning("No symbols with both price and quarterly data")
                return run_id

            logger.info("Loaded %d symbols", len(symbols))
            prices = self._load_prices(symbols)
            quarterly = self._load_quarterly_data(symbols)
            eval_dates = self._generate_eval_dates(prices)
            logger.info("Generated %d monthly eval dates", len(eval_dates))

            observations = []
            for sym in symbols:
                sym_prices = prices.get(sym, [])
                sym_q = quarterly.get(sym)
                if not sym_prices or not sym_q:
                    continue
                obs = self._process_symbol(sym, sym_prices, sym_q, eval_dates)
                observations.extend(obs)

            logger.info("Computed %d observations", len(observations))
            self._store_observations(run_id, observations)
            self._compute_and_store_quintiles(run_id, observations)
            self._update_run(run_id, "complete", len(symbols), len(observations))
            return run_id

        except Exception as e:
            self._update_run(run_id, "error", error_message=str(e))
            logger.error("Backtest failed: %s", e)
            raise

    def _create_run(self) -> int:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO backtest_runs (params, status) VALUES (%s, 'running') RETURNING id",
                    (json.dumps({**asdict(self.config), "universe": self.universe}),),
                )
                run_id = cur.fetchone()[0]
            conn.commit()
            return run_id
        finally:
            conn.close()

    def _update_run(
        self,
        run_id: int,
        status: str,
        symbol_count: int | None = None,
        observation_count: int | None = None,
        error_message: str | None = None,
    ):
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """UPDATE backtest_runs
                       SET status = %s, symbol_count = %s, observation_count = %s,
                           error_message = %s
                       WHERE id = %s""",
                    (status, symbol_count, observation_count, error_message, run_id),
                )
            conn.commit()
        finally:
            conn.close()

    def _load_symbols(self) -> list[str]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                if self.universe == "good":
                    cur.execute(
                        """SELECT c.symbol
                           FROM companies c
                           WHERE c.rating = 'good'
                             AND EXISTS (SELECT 1 FROM daily_prices dp WHERE dp.symbol = c.symbol)
                             AND EXISTS (SELECT 1 FROM quarterly_income qi WHERE qi.symbol = c.symbol)
                           ORDER BY c.symbol"""
                    )
                elif self.universe == "quality_wide":
                    cur.execute(
                        """SELECT c.symbol
                           FROM companies c
                           WHERE EXISTS (SELECT 1 FROM daily_prices dp WHERE dp.symbol = c.symbol)
                             AND EXISTS (SELECT 1 FROM quarterly_income qi WHERE qi.symbol = c.symbol)
                             AND EXISTS (SELECT 1 FROM quarterly_balance_sheet bs WHERE bs.symbol = c.symbol)
                           ORDER BY c.symbol"""
                    )
                else:
                    cur.execute(
                        """SELECT c.symbol
                           FROM companies c
                           WHERE c.rating = %s
                             AND EXISTS (SELECT 1 FROM daily_prices dp WHERE dp.symbol = c.symbol)
                             AND EXISTS (SELECT 1 FROM quarterly_income qi WHERE qi.symbol = c.symbol)
                           ORDER BY c.symbol""",
                        (self.universe,),
                    )
                return [r[0] for r in cur.fetchall()]
        finally:
            conn.close()

    def _load_prices(self, symbols: list[str]) -> dict[str, list[tuple[date, float]]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT symbol, price_date, adj_close
                       FROM daily_prices
                       WHERE symbol = ANY(%s)
                       ORDER BY symbol, price_date""",
                    (symbols,),
                )
                result: dict[str, list[tuple[date, float]]] = {}
                for sym, dt, price in cur.fetchall():
                    result.setdefault(sym, []).append((dt, float(price)))
                return result
        finally:
            conn.close()

    def _load_quarterly_data(self, symbols: list[str]) -> dict[str, dict]:
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                result: dict[str, dict] = {}

                cur.execute(
                    """SELECT symbol, period_end_date, filing_date, fiscal_year, fiscal_quarter,
                              revenue, gross_profit, operating_income, net_income,
                              income_before_tax, income_tax_expense, ebitda,
                              weighted_avg_shares_diluted
                       FROM quarterly_income
                       WHERE symbol = ANY(%s)
                       ORDER BY symbol, period_end_date""",
                    (symbols,),
                )
                for r in cur.fetchall():
                    result.setdefault(r["symbol"], {"income": [], "bs": [], "cf": []})
                    result[r["symbol"]]["income"].append(dict(r))

                cur.execute(
                    """SELECT symbol, period_end_date, filing_date, fiscal_year, fiscal_quarter,
                              total_equity, cash_and_equivalents, long_term_debt, short_term_debt,
                              total_assets
                       FROM quarterly_balance_sheet
                       WHERE symbol = ANY(%s)
                       ORDER BY symbol, period_end_date""",
                    (symbols,),
                )
                for r in cur.fetchall():
                    result.setdefault(r["symbol"], {"income": [], "bs": [], "cf": []})
                    result[r["symbol"]]["bs"].append(dict(r))

                cur.execute(
                    """SELECT symbol, period_end_date, filing_date, fiscal_year, fiscal_quarter,
                              free_cash_flow
                       FROM quarterly_cash_flow
                       WHERE symbol = ANY(%s)
                       ORDER BY symbol, period_end_date""",
                    (symbols,),
                )
                for r in cur.fetchall():
                    result.setdefault(r["symbol"], {"income": [], "bs": [], "cf": []})
                    result[r["symbol"]]["cf"].append(dict(r))

                return result
        finally:
            conn.close()

    def _generate_eval_dates(self, prices: dict[str, list[tuple[date, float]]]) -> list[date]:
        all_min = None
        all_max = None
        for sym_prices in prices.values():
            if not sym_prices:
                continue
            first_date = sym_prices[0][0]
            last_date = sym_prices[-1][0]
            if all_min is None or first_date < all_min:
                all_min = first_date
            if all_max is None or last_date > all_max:
                all_max = last_date

        if all_min is None or all_max is None:
            return []

        start = all_min + timedelta(days=self.config.trailing_price_days + 30)
        end = all_max - timedelta(days=int(self.config.forward_days * 1.5))

        if start >= end:
            return []

        dates = []
        current = date(start.year, start.month, 1)
        while current <= end:
            dates.append(current)
            if current.month == 12:
                current = date(current.year + 1, 1, 1)
            else:
                current = date(current.year, current.month + 1, 1)

        return dates

    def _process_symbol(
        self,
        symbol: str,
        sym_prices: list[tuple[date, float]],
        sym_q: dict,
        eval_dates: list[date],
    ) -> list[dict]:
        price_dates = [p[0] for p in sym_prices]
        price_values = [p[1] for p in sym_prices]

        signal_history: dict[str, list[tuple[date, float]]] = {
            "ev_ebit": [],
            "price_gross_profit": [],
            "price_sales": [],
        }

        observations = []
        for eval_date in eval_dates:
            price = self._get_price_at(price_dates, price_values, eval_date)
            if price is None:
                continue

            ttm = self._compute_ttm_at_date(sym_q["income"], eval_date)
            if ttm is None:
                continue

            latest_bs = self._get_latest_bs(sym_q["bs"], eval_date)
            market_cap = self._compute_market_cap(price, ttm)
            ev = self._compute_ev(price, ttm, latest_bs)

            ev_ebit = _safe_div(ev, ttm.get("operating_income"))
            p_gp = _safe_div(market_cap, ttm.get("gross_profit"))
            p_sales = _safe_div(market_cap, ttm.get("revenue"))

            trailing_cutoff = eval_date - timedelta(days=self.config.trailing_zscore_years * 365)
            ev_ebit_z = _zscore(
                ev_ebit,
                [v for d, v in signal_history["ev_ebit"] if d >= trailing_cutoff],
            )
            p_gp_z = _zscore(
                p_gp,
                [v for d, v in signal_history["price_gross_profit"] if d >= trailing_cutoff],
            )
            p_sales_z = _zscore(
                p_sales,
                [v for d, v in signal_history["price_sales"] if d >= trailing_cutoff],
            )

            if ev_ebit is not None:
                signal_history["ev_ebit"].append((eval_date, ev_ebit))
            if p_gp is not None:
                signal_history["price_gross_profit"].append((eval_date, p_gp))
            if p_sales is not None:
                signal_history["price_sales"].append((eval_date, p_sales))

            price_z = self._compute_price_zscore(price_dates, price_values, eval_date)
            price_pct = self._compute_price_percentile(price_dates, price_values, eval_date)

            rsi = self._compute_rsi(price_dates, price_values, eval_date)
            dd_ath = self._compute_drawdown_from_ath(price_dates, price_values, eval_date)
            pv_ma = self._compute_price_vs_ma(price_dates, price_values, eval_date)
            mom_63 = self._compute_momentum(price_dates, price_values, eval_date, 63)
            mom_126 = self._compute_momentum(price_dates, price_values, eval_date, 126)

            fwd_ret = self._compute_forward_return(price_dates, price_values, eval_date)
            if fwd_ret is None:
                continue

            observations.append({
                "symbol": symbol,
                "eval_date": eval_date,
                "close_price": round(price, 4),
                "ev_ebit": round(ev_ebit, 4) if ev_ebit is not None else None,
                "price_gross_profit": round(p_gp, 4) if p_gp is not None else None,
                "price_sales": round(p_sales, 4) if p_sales is not None else None,
                "ev_ebit_zscore": round(ev_ebit_z, 4) if ev_ebit_z is not None else None,
                "price_gross_profit_zscore": round(p_gp_z, 4) if p_gp_z is not None else None,
                "price_sales_zscore": round(p_sales_z, 4) if p_sales_z is not None else None,
                "price_zscore": round(price_z, 4) if price_z is not None else None,
                "price_percentile": round(price_pct, 4) if price_pct is not None else None,
                "rsi_14": round(rsi, 4) if rsi is not None else None,
                "drawdown_from_ath": round(dd_ath, 4) if dd_ath is not None else None,
                "price_vs_200d_ma": round(pv_ma, 4) if pv_ma is not None else None,
                "momentum_63d": round(mom_63, 4) if mom_63 is not None else None,
                "momentum_126d": round(mom_126, 4) if mom_126 is not None else None,
                "forward_return": round(fwd_ret, 4),
            })

        return observations

    def _get_price_at(
        self, dates: list[date], values: list[float], target: date
    ) -> float | None:
        idx = bisect.bisect_right(dates, target) - 1
        if idx < 0:
            return None
        if (target - dates[idx]).days > 5:
            return None
        return values[idx]

    def _filing_date_effective(self, row: dict) -> date:
        fd = row.get("filing_date")
        if fd:
            return fd
        ped = row.get("period_end_date")
        if ped:
            return ped + timedelta(days=60)
        return date.max

    def _compute_ttm_at_date(self, income_rows: list[dict], eval_date: date) -> dict | None:
        available = [
            r for r in income_rows
            if self._filing_date_effective(r) <= eval_date
        ]
        available.sort(key=lambda r: r["period_end_date"], reverse=True)

        if len(available) < 4:
            return None

        last_4 = available[:4]

        ttm: dict = {}
        sum_fields = [
            "revenue", "gross_profit", "operating_income", "net_income",
            "income_before_tax", "income_tax_expense", "ebitda",
        ]
        for f in sum_fields:
            vals = [r.get(f) for r in last_4 if r.get(f) is not None]
            ttm[f] = sum(vals) if len(vals) == 4 else None

        shares_vals = [r.get("weighted_avg_shares_diluted") for r in last_4 if r.get("weighted_avg_shares_diluted")]
        ttm["weighted_avg_shares_diluted"] = shares_vals[0] if shares_vals else None

        return ttm

    def _get_latest_bs(self, bs_rows: list[dict], eval_date: date) -> dict | None:
        available = [
            r for r in bs_rows
            if self._filing_date_effective(r) <= eval_date
        ]
        if not available:
            return None
        available.sort(key=lambda r: r["period_end_date"], reverse=True)
        return available[0]

    def _compute_market_cap(self, price: float, ttm: dict) -> float | None:
        shares = ttm.get("weighted_avg_shares_diluted")
        if shares is None or shares == 0:
            return None
        return price * float(shares)

    def _compute_ev(self, price: float, ttm: dict, bs: dict | None) -> float | None:
        mc = self._compute_market_cap(price, ttm)
        if mc is None:
            return None
        if bs is None:
            return mc
        ltd = float(bs.get("long_term_debt") or 0)
        std = float(bs.get("short_term_debt") or 0)
        cash = float(bs.get("cash_and_equivalents") or 0)
        return mc + ltd + std - cash

    def _compute_price_zscore(
        self, dates: list[date], values: list[float], eval_date: date
    ) -> float | None:
        idx = bisect.bisect_right(dates, eval_date)
        start = max(0, idx - self.config.trailing_price_days)
        window = values[start:idx]
        if len(window) < 60:
            return None
        m = mean(window)
        s = stdev(window)
        if s == 0:
            return None
        return (window[-1] - m) / s

    def _compute_price_percentile(
        self, dates: list[date], values: list[float], eval_date: date
    ) -> float | None:
        idx = bisect.bisect_right(dates, eval_date)
        start = max(0, idx - self.config.percentile_rank_days)
        window = values[start:idx]
        if len(window) < 20:
            return None
        current = window[-1]
        count_below = sum(1 for v in window if v <= current)
        return count_below / len(window) * 100

    def _compute_rsi(
        self, dates: list[date], values: list[float], eval_date: date, period: int = 14
    ) -> float | None:
        idx = bisect.bisect_right(dates, eval_date)
        if idx < period + 1:
            return None
        window = values[idx - period - 1 : idx]
        gains = 0.0
        losses = 0.0
        for i in range(1, len(window)):
            change = window[i] - window[i - 1]
            if change > 0:
                gains += change
            else:
                losses += abs(change)
        avg_gain = gains / period
        avg_loss = losses / period
        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return 100 - (100 / (1 + rs))

    def _compute_drawdown_from_ath(
        self, dates: list[date], values: list[float], eval_date: date
    ) -> float | None:
        idx = bisect.bisect_right(dates, eval_date)
        if idx == 0:
            return None
        current = values[idx - 1]
        ath = max(values[:idx])
        if ath == 0:
            return None
        return (current / ath) - 1

    def _compute_price_vs_ma(
        self, dates: list[date], values: list[float], eval_date: date, period: int = 200
    ) -> float | None:
        idx = bisect.bisect_right(dates, eval_date)
        start = max(0, idx - period)
        window = values[start:idx]
        if len(window) < period:
            return None
        current = window[-1]
        ma = mean(window)
        if ma == 0:
            return None
        return (current / ma) - 1

    def _compute_momentum(
        self, dates: list[date], values: list[float], eval_date: date, days: int = 63
    ) -> float | None:
        idx = bisect.bisect_right(dates, eval_date)
        past_idx = idx - 1 - days
        if past_idx < 0 or idx == 0:
            return None
        current = values[idx - 1]
        past = values[past_idx]
        if past == 0:
            return None
        return (current / past) - 1

    def _compute_forward_return(
        self, dates: list[date], values: list[float], eval_date: date
    ) -> float | None:
        idx = bisect.bisect_right(dates, eval_date)
        forward = values[idx : idx + self.config.forward_days]
        if len(forward) < int(self.config.forward_days * 0.8):
            return None
        current = values[idx - 1] if idx > 0 else None
        if current is None or current == 0:
            return None
        pct_idx = int(len(forward) * self.config.forward_percentile / 100)
        pct_idx = min(pct_idx, len(forward) - 1)
        sorted_fwd = sorted(forward)
        p_value = sorted_fwd[pct_idx]
        return (p_value / current) - 1

    def _store_observations(self, run_id: int, observations: list[dict]):
        if not observations:
            return
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                sql = """INSERT INTO backtest_observations
                    (run_id, symbol, eval_date, close_price,
                     ev_ebit, price_gross_profit, price_sales,
                     ev_ebit_zscore, price_gross_profit_zscore, price_sales_zscore,
                     price_zscore, price_percentile,
                     rsi_14, drawdown_from_ath, price_vs_200d_ma,
                     momentum_63d, momentum_126d,
                     forward_return)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (run_id, symbol, eval_date) DO NOTHING"""
                for o in observations:
                    cur.execute(sql, (
                        run_id, o["symbol"], o["eval_date"], o["close_price"],
                        o["ev_ebit"], o["price_gross_profit"], o["price_sales"],
                        o["ev_ebit_zscore"], o["price_gross_profit_zscore"],
                        o["price_sales_zscore"],
                        o["price_zscore"], o["price_percentile"],
                        o["rsi_14"], o["drawdown_from_ath"], o["price_vs_200d_ma"],
                        o["momentum_63d"], o["momentum_126d"],
                        o["forward_return"],
                    ))
            conn.commit()
            logger.info("Stored %d observations for run %d", len(observations), run_id)
        finally:
            conn.close()

    def _compute_and_store_quintiles(self, run_id: int, observations: list[dict]):
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                for signal in SIGNAL_NAMES:
                    valid = [
                        o for o in observations
                        if o.get(signal) is not None and o.get("forward_return") is not None
                    ]
                    if len(valid) < 10:
                        continue

                    valid.sort(key=lambda o: o[signal])
                    n = len(valid)
                    bucket_size = n // 10

                    for q in range(10):
                        start = q * bucket_size
                        end = start + bucket_size if q < 9 else n
                        bucket = valid[start:end]

                        returns = [o["forward_return"] for o in bucket]
                        sig_vals = [o[signal] for o in bucket]

                        cur.execute(
                            """INSERT INTO backtest_quintiles
                                (run_id, signal_name, quintile, observation_count,
                                 mean_forward_return, median_forward_return,
                                 min_signal_value, max_signal_value)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                               ON CONFLICT (run_id, signal_name, quintile) DO UPDATE SET
                                 observation_count = EXCLUDED.observation_count,
                                 mean_forward_return = EXCLUDED.mean_forward_return,
                                 median_forward_return = EXCLUDED.median_forward_return,
                                 min_signal_value = EXCLUDED.min_signal_value,
                                 max_signal_value = EXCLUDED.max_signal_value""",
                            (
                                run_id,
                                signal,
                                q + 1,
                                len(bucket),
                                round(mean(returns), 4),
                                round(median(returns), 4),
                                round(min(sig_vals), 4),
                                round(max(sig_vals), 4),
                            ),
                        )
            conn.commit()
            logger.info("Stored quintile results for run %d", run_id)
        finally:
            conn.close()
