"""
CLI for bulk data ingestion.

Usage:
    python -m backend.app.cli ingest-universe
    python -m backend.app.cli ingest-fundamentals [--limit N] [--force]
    python -m backend.app.cli ingest-symbol COST [--force]
    python -m backend.app.cli status
"""

import logging
import time

import click

from backend.app.config import settings
from backend.app.db.migrations import run_migrations_sync
from backend.app.services.fmp_client import FMPClientSync
from backend.app.services.ingestion import IngestionServiceSync

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


def _get_service() -> IngestionServiceSync:
    """Create ingestion service with migrations."""
    run_migrations_sync(settings.database_url)
    fmp = FMPClientSync()
    return IngestionServiceSync(fmp, settings.database_url)


@click.group()
def cli():
    """Stocks data ingestion CLI."""


@cli.command("ingest-universe")
def ingest_universe():
    """Fetch all NYSE/NASDAQ symbols and store in the symbols table."""
    svc = _get_service()
    count = svc.ingest_universe()
    click.echo(f"Done. {count} symbols upserted.")


@cli.command("ingest-fundamentals")
@click.option("--limit", default=0, help="Max symbols to process (0 = all)")
@click.option("--force", is_flag=True, help="Re-ingest even if data is fresh")
@click.option(
    "--stale-before",
    default=None,
    metavar="DATE",
    help="Re-ingest symbols not refreshed since DATE (YYYY-MM-DD). "
         "Unlike --force this IS resumable: rerun with the same date to pick "
         "up where an interrupted run left off.",
)
def ingest_fundamentals(limit: int, force: bool, stale_before: str | None):
    """Bulk-ingest quarterly fundamentals for all symbols in the universe.

    Resumable: skips symbols already marked 'complete' in ingestion_state
    unless --force is set.

    --force is NOT resumable -- it selects every active symbol every time, so
    an interrupted run restarts from the beginning.  For a full refresh that
    can survive a crash, use --stale-before instead: it selects on
    companies.last_updated, which advances as each symbol succeeds.
    """
    import psycopg2
    import psycopg2.extras

    svc = _get_service()

    # Get symbols that haven't been ingested yet (or all if force)
    conn = psycopg2.connect(settings.database_url)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            if stale_before:
                # Also retry anything marked 'error'.  ingest_symbol writes the
                # profile before the statements, so a symbol whose fundamentals
                # failed still has companies.last_updated stamped to NOW() --
                # selecting on that column alone would skip exactly the symbols
                # that need repairing.
                cur.execute(
                    """SELECT s.symbol FROM symbols s
                       LEFT JOIN companies c ON c.symbol = s.symbol
                       LEFT JOIN ingestion_state i
                         ON i.symbol = s.symbol AND i.job_type = 'fundamentals'
                       WHERE s.is_active = TRUE
                         AND (c.last_updated IS NULL
                              OR c.last_updated < %s
                              OR i.status = 'error')
                       ORDER BY s.symbol""",
                    (stale_before,),
                )
            elif force:
                cur.execute("SELECT symbol FROM symbols WHERE is_active = TRUE ORDER BY symbol")
            else:
                cur.execute(
                    """SELECT s.symbol FROM symbols s
                       LEFT JOIN ingestion_state i ON s.symbol = i.symbol AND i.job_type = 'fundamentals'
                       WHERE s.is_active = TRUE AND (i.status IS NULL OR i.status != 'complete')
                       ORDER BY s.symbol"""
                )
            symbols = [r["symbol"] for r in cur.fetchall()]
    finally:
        conn.close()

    if limit > 0:
        symbols = symbols[:limit]

    total = len(symbols)
    click.echo(f"Processing {total} symbols...")

    success = 0
    errors = 0
    start = time.time()

    for i, sym in enumerate(symbols, 1):
        try:
            svc.ingest_symbol(sym, force=force or bool(stale_before))
            success += 1
        except Exception as e:
            errors += 1
            logger.error("%s: %s", sym, e)

        # Progress every 50 symbols
        if i % 50 == 0 or i == total:
            elapsed = time.time() - start
            rate = i / elapsed * 60 if elapsed > 0 else 0
            click.echo(f"  [{i}/{total}] {success} ok, {errors} errors, {rate:.0f} symbols/min")

    elapsed = time.time() - start
    click.echo(f"Done in {elapsed:.0f}s. {success} succeeded, {errors} errors out of {total}.")


@cli.command("ingest-symbol")
@click.argument("symbol")
@click.option("--force", is_flag=True, help="Re-ingest even if data is fresh")
def ingest_symbol(symbol: str, force: bool):
    """Ingest a single symbol (profile + fundamentals)."""
    svc = _get_service()
    svc.ingest_symbol(symbol, force=force)
    click.echo(f"Done. {symbol.upper()} ingested.")


@cli.command("ingest-prices")
@click.option("--limit", default=0, help="Max symbols to process (0 = all)")
@click.option("--force", is_flag=True, help="Re-ingest even if already done")
@click.option(
    "--universe",
    default="good",
    help="Universe: 'good' (default), 'screener' (everything ranked by screener_metrics), "
         "'all' (any active symbol with fundamentals)",
)
def ingest_prices(limit: int, force: bool, universe: str):
    """Bulk-ingest daily historical prices.

    Resumable: skips symbols already marked 'complete' in ingestion_state
    for job_type='prices' unless --force is set.

    'screener' is the useful universe for valuation work -- it matches exactly
    the rows the screener ranks, so every screenable name gets a price series.
    Both 'screener' and 'all' restrict to symbols.is_active, which keeps the
    retired warrants and preferreds out of the price backfill.
    """
    import psycopg2
    import psycopg2.extras

    svc = _get_service()

    conn = psycopg2.connect(settings.database_url)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            if universe == "screener":
                where_clause = (
                    "WHERE EXISTS (SELECT 1 FROM screener_metrics sm WHERE sm.symbol = c.symbol) "
                    "AND EXISTS (SELECT 1 FROM symbols s WHERE s.symbol = c.symbol AND s.is_active)"
                )
            elif universe == "all":
                where_clause = (
                    "WHERE EXISTS (SELECT 1 FROM quarterly_income qi WHERE qi.symbol = c.symbol) "
                    "AND EXISTS (SELECT 1 FROM symbols s WHERE s.symbol = c.symbol AND s.is_active)"
                )
            else:
                where_clause = "WHERE c.rating = 'good'"

            if force:
                cur.execute(f"SELECT symbol FROM companies c {where_clause} ORDER BY symbol")
            else:
                cur.execute(
                    f"""SELECT c.symbol FROM companies c
                       LEFT JOIN ingestion_state i ON c.symbol = i.symbol AND i.job_type = 'prices'
                       {where_clause} AND (i.status IS NULL OR i.status != 'complete')
                       ORDER BY c.symbol"""
                )
            symbols = [r["symbol"] for r in cur.fetchall()]
    finally:
        conn.close()

    if limit > 0:
        symbols = symbols[:limit]

    total = len(symbols)
    if total == 0:
        click.echo("No symbols need price ingestion.")
        return

    click.echo(f"Processing {total} symbols ({universe} universe)...")

    success = 0
    errors = 0
    start = time.time()

    for i, sym in enumerate(symbols, 1):
        try:
            svc.ingest_prices(sym)
            svc.update_ingestion_state(sym, "prices", "complete")
            success += 1
        except Exception as e:
            errors += 1
            svc.update_ingestion_state(sym, "prices", "error", str(e))
            logger.error("%s: %s", sym, e)

        if i % 10 == 0 or i == total:
            elapsed = time.time() - start
            rate = i / elapsed * 60 if elapsed > 0 else 0
            click.echo(f"  [{i}/{total}] {success} ok, {errors} errors, {rate:.0f} symbols/min")

    elapsed = time.time() - start
    click.echo(f"Done in {elapsed:.0f}s. {success} succeeded, {errors} errors out of {total}.")


@cli.command("refresh-profiles")
@click.option("--limit", default=0, help="Max symbols to process (0 = all)")
def refresh_profiles(limit: int):
    """Refresh company profiles (market cap, exchange, sector) for active symbols.

    Market cap moves daily, so this is worth rerunning; it is one API call per
    symbol.  Deliberately does NOT advance companies.last_updated, which is the
    freshness marker ingest-fundamentals --stale-before selects on.
    """
    import psycopg2
    import psycopg2.extras

    svc = _get_service()

    conn = psycopg2.connect(settings.database_url)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(
                "SELECT symbol FROM symbols WHERE is_active = TRUE ORDER BY symbol"
            )
            symbols = [r["symbol"] for r in cur.fetchall()]
    finally:
        conn.close()

    if limit > 0:
        symbols = symbols[:limit]

    total = len(symbols)
    click.echo(f"Refreshing {total} profiles...")

    success = 0
    errors = 0
    start = time.time()
    for i, sym in enumerate(symbols, 1):
        try:
            svc.ingest_profile(sym, touch_last_updated=False)
            success += 1
        except Exception as e:
            errors += 1
            logger.error("%s: %s", sym, e)
        if i % 100 == 0 or i == total:
            elapsed = time.time() - start
            rate = i / elapsed * 60 if elapsed > 0 else 0
            click.echo(f"  [{i}/{total}] {success} ok, {errors} errors, {rate:.0f} symbols/min")

    elapsed = time.time() - start
    click.echo(f"Done in {elapsed:.0f}s. {success} succeeded, {errors} errors out of {total}.")


@cli.command("refresh-screener")
def refresh_screener():
    """Refresh the screener_metrics materialized view.

    Run this after ingesting new data so the screener reflects the latest
    quarterly fundamentals.
    """
    import psycopg2

    run_migrations_sync(settings.database_url)
    conn = psycopg2.connect(settings.database_url)
    try:
        # Use CONCURRENTLY so readers are not blocked during refresh.
        # Requires the unique index on screener_metrics(symbol).
        conn.autocommit = True
        with conn.cursor() as cur:
            click.echo("Refreshing screener_metrics materialized view...")
            start = time.time()
            cur.execute("REFRESH MATERIALIZED VIEW CONCURRENTLY screener_metrics")
            elapsed = time.time() - start
            click.echo(f"Done in {elapsed:.1f}s.")
    finally:
        conn.close()


@cli.command("status")
def status():
    """Show ingestion progress summary."""
    import psycopg2
    import psycopg2.extras

    run_migrations_sync(settings.database_url)
    conn = psycopg2.connect(settings.database_url)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT COUNT(*) as cnt FROM symbols WHERE is_active = TRUE")
            total_symbols = cur.fetchone()["cnt"]

            cur.execute(
                "SELECT status, COUNT(*) as cnt FROM ingestion_state WHERE job_type = 'fundamentals' GROUP BY status"
            )
            states = {r["status"]: r["cnt"] for r in cur.fetchall()}

            cur.execute("SELECT COUNT(DISTINCT symbol) as cnt FROM quarterly_income")
            symbols_with_data = cur.fetchone()["cnt"]

            cur.execute("SELECT COUNT(*) as cnt FROM quarterly_income")
            income_rows = cur.fetchone()["cnt"]

            cur.execute("SELECT COUNT(*) as cnt FROM quarterly_balance_sheet")
            bs_rows = cur.fetchone()["cnt"]

            cur.execute("SELECT COUNT(*) as cnt FROM quarterly_cash_flow")
            cf_rows = cur.fetchone()["cnt"]

    finally:
        conn.close()

    click.echo(f"Symbol universe: {total_symbols}")
    click.echo(f"Ingestion state:")
    click.echo(f"  complete: {states.get('complete', 0)}")
    click.echo(f"  error:    {states.get('error', 0)}")
    click.echo(f"  pending:  {states.get('pending', 0)}")
    remaining = total_symbols - sum(states.values())
    click.echo(f"  not started: {remaining}")
    click.echo(f"Symbols with data: {symbols_with_data}")
    click.echo(f"Quarterly rows: {income_rows} income, {bs_rows} balance sheet, {cf_rows} cash flow")


@cli.command("run-backtest")
@click.option("--forward-days", default=252, help="Forward return period in trading days")
@click.option("--forward-percentile", default=85, help="Percentile of forward prices to use")
@click.option("--trailing-zscore-years", default=5, help="Years of trailing data for z-scores")
@click.option("--universe", default="good", help="Universe: 'good' (default), 'quality_wide', or a rating value")
def run_backtest(forward_days: int, forward_percentile: int, trailing_zscore_years: int, universe: str):
    """Run the timing backtest across a stock universe."""
    from backend.app.services.backtest import BacktestConfig, BacktestEngine

    run_migrations_sync(settings.database_url)
    config = BacktestConfig(
        forward_days=forward_days,
        forward_percentile=forward_percentile,
        trailing_zscore_years=trailing_zscore_years,
    )
    click.echo(f"Running backtest: forward={forward_days}d, percentile={forward_percentile}, "
               f"zscore_trailing={trailing_zscore_years}yr, universe={universe}")

    start = time.time()
    engine = BacktestEngine(settings.database_url, config, universe=universe)
    run_id = engine.run()
    elapsed = time.time() - start

    import psycopg2
    import psycopg2.extras
    conn = psycopg2.connect(settings.database_url)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT * FROM backtest_runs WHERE id = %s", (run_id,))
            run = cur.fetchone()
    finally:
        conn.close()

    click.echo(f"Done in {elapsed:.1f}s. Run #{run_id}: {run['status']}")
    click.echo(f"  Symbols: {run['symbol_count']}, Observations: {run['observation_count']}")
    if run["error_message"]:
        click.echo(f"  Error: {run['error_message']}")


@cli.command("backtest-status")
def backtest_status():
    """Show backtest run history and latest results summary."""
    import psycopg2
    import psycopg2.extras

    run_migrations_sync(settings.database_url)
    conn = psycopg2.connect(settings.database_url)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT * FROM backtest_runs ORDER BY run_date DESC LIMIT 10")
            runs = cur.fetchall()

            if not runs:
                click.echo("No backtest runs found.")
                return

            click.echo("Recent backtest runs:")
            for r in runs:
                click.echo(f"  #{r['id']} {r['run_date']:%Y-%m-%d %H:%M} "
                           f"status={r['status']} symbols={r['symbol_count']} "
                           f"observations={r['observation_count']}")

            latest = runs[0]
            if latest["status"] == "complete":
                click.echo(f"\nLatest run #{latest['id']} quintile summary:")
                cur.execute(
                    """SELECT signal_name, quintile, observation_count,
                              mean_forward_return, median_forward_return
                       FROM backtest_quintiles
                       WHERE run_id = %s
                       ORDER BY signal_name, quintile""",
                    (latest["id"],),
                )
                rows = cur.fetchall()
                current_signal = None
                for r in rows:
                    if r["signal_name"] != current_signal:
                        current_signal = r["signal_name"]
                        click.echo(f"\n  {current_signal}:")
                    mean_ret = r["mean_forward_return"]
                    med_ret = r["median_forward_return"]
                    mean_str = f"{mean_ret:+.1%}" if mean_ret is not None else "N/A"
                    med_str = f"{med_ret:+.1%}" if med_ret is not None else "N/A"
                    click.echo(f"    Q{r['quintile']}: n={r['observation_count']:>4}  "
                               f"mean={mean_str:>7}  median={med_str:>7}")
    finally:
        conn.close()


@cli.command("daily-scan")
@click.option("--dry-run", is_flag=True, help="Compute signals but don't send email")
@click.option("--recipient", default=None, help="Override email recipient")
def daily_scan(dry_run: bool, recipient: str | None):
    """Scan good-rated stocks for buy signals and email results.

    Fetches latest quotes, computes 504d price percentile for each
    good-rated stock, and emails any below P10.
    """
    from backend.app.services.daily_scan import run_daily_scan

    run_migrations_sync(settings.database_url)

    email = recipient or settings.alert_recipient
    if not email and not dry_run:
        click.echo("Error: no recipient configured. Set ALERT_RECIPIENT in .env or use --recipient.")
        raise SystemExit(1)

    click.echo("Running daily scan...")
    start = time.time()
    alerts = run_daily_scan(settings.database_url, recipient=email, dry_run=dry_run)
    elapsed = time.time() - start

    if alerts:
        click.echo(f"\n{len(alerts)} stock(s) below P10:")
        for a in alerts:
            click.echo(
                f"  {a['symbol']:>6}  ${a['price']:>8.2f}  P{a['percentile']:>4.1f}  "
                f"(504d: ${a['low_504d']:.2f} - ${a['high_504d']:.2f})  {a['company_name']}"
            )
            if a.get("note"):
                click.echo(f"         {a['note']}")
    else:
        click.echo("No stocks below P10 today.")

    if dry_run:
        click.echo(f"\nDone in {elapsed:.1f}s (dry run — no email sent).")
    else:
        click.echo(f"\nDone in {elapsed:.1f}s. Email sent to {email}.")


if __name__ == "__main__":
    cli()
