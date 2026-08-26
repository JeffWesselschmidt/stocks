"""
Daily scan: identify good-rated stocks trading below their 504-day P10.

Fetches latest quotes, updates daily_prices, computes 504d price percentile,
and emails any stocks below the threshold.

Run via CLI:
    python -m backend.app.cli daily-scan
    python -m backend.app.cli daily-scan --dry-run
"""

import logging
import smtplib
from datetime import date, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape

import httpx
import psycopg2

from backend.app.config import settings
from backend.app.services.fmp_client import FMPClientSync

logger = logging.getLogger(__name__)

PERCENTILE_WINDOW = 504
PERCENTILE_THRESHOLD = 10


def run_daily_scan(
    dsn: str,
    recipient: str | None = None,
    dry_run: bool = False,
) -> list[dict]:
    fmp = FMPClientSync()
    conn = psycopg2.connect(dsn)

    try:
        symbols, notes = _get_good_symbols(conn)
        logger.info("Scanning %d good-rated stocks", len(symbols))

        quotes = _fetch_batch_quotes(fmp, symbols)
        logger.info("Got quotes for %d/%d symbols", len(quotes), len(symbols))

        _update_daily_prices(conn, quotes)

        alerts = []
        for sym in symbols:
            quote = quotes.get(sym)
            if not quote or not quote.get("price"):
                continue

            current_price = float(quote["price"])
            history = _get_price_history(conn, sym, PERCENTILE_WINDOW)

            if len(history) < 100:
                logger.debug("%s: only %d prices, skipping", sym, len(history))
                continue

            count_below = sum(1 for p in history if p <= current_price)
            percentile = count_below / len(history) * 100

            if percentile <= PERCENTILE_THRESHOLD:
                alerts.append(
                    {
                        "symbol": sym,
                        "price": current_price,
                        "percentile": round(percentile, 1),
                        "low_504d": round(min(history), 2),
                        "high_504d": round(max(history), 2),
                        "company_name": quote.get("name", sym),
                        "note": notes.get(sym, ""),
                    }
                )

        alerts.sort(key=lambda a: a["percentile"])

        if recipient and not dry_run:
            _send_email(recipient, alerts)

        return alerts

    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Data helpers
# --------------------------------------------------------------------------- #


def _get_good_symbols(conn) -> tuple[list[str], dict[str, str]]:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT c.symbol, c.note FROM companies c
               WHERE c.rating = 'good'
                 AND EXISTS (SELECT 1 FROM daily_prices dp WHERE dp.symbol = c.symbol)
               ORDER BY c.symbol"""
        )
        rows = cur.fetchall()
        symbols = [r[0] for r in rows]
        notes = {r[0]: r[1] for r in rows if r[1]}
        return symbols, notes


def _fetch_batch_quotes(fmp: FMPClientSync, symbols: list[str]) -> dict[str, dict]:
    result = {}
    for i in range(0, len(symbols), 50):
        chunk = symbols[i : i + 50]
        joined = ",".join(chunk)
        url = f"{fmp.base_url}/api/v3/quote/{joined}"
        params = {"apikey": fmp.api_key}
        fmp._limiter.acquire()
        resp = httpx.get(url, params=params, timeout=30.0)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            for q in data:
                if q.get("symbol"):
                    result[q["symbol"]] = q
    return result


def _trading_date_for_today() -> date:
    today = date.today()
    if today.weekday() == 5:  # Saturday
        return today - timedelta(days=1)
    if today.weekday() == 6:  # Sunday
        return today - timedelta(days=2)
    return today


def _update_daily_prices(conn, quotes: dict[str, dict]):
    trading_date = _trading_date_for_today()
    with conn.cursor() as cur:
        for sym, q in quotes.items():
            price = q.get("price")
            if price:
                cur.execute(
                    """INSERT INTO daily_prices (symbol, price_date, adj_close)
                       VALUES (%s, %s, %s)
                       ON CONFLICT (symbol, price_date)
                       DO UPDATE SET adj_close = EXCLUDED.adj_close""",
                    (sym, trading_date, price),
                )
    conn.commit()
    logger.info(
        "Updated daily_prices for %d symbols on %s", len(quotes), trading_date
    )


def _get_price_history(conn, symbol: str, days: int) -> list[float]:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT adj_close FROM daily_prices
               WHERE symbol = %s
               ORDER BY price_date DESC
               LIMIT %s""",
            (symbol, days),
        )
        return [float(r[0]) for r in cur.fetchall()]


# --------------------------------------------------------------------------- #
# Email
# --------------------------------------------------------------------------- #


def _send_email(recipient: str, alerts: list[dict]):
    today_str = date.today().strftime("%Y-%m-%d")

    if alerts:
        n = len(alerts)
        subject = f"Stock Alert ({today_str}): {n} stock{'s' if n != 1 else ''} below P10"
    else:
        subject = f"Stock Scan ({today_str}): No stocks below P10"

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from
    msg["To"] = recipient
    msg.attach(MIMEText(_build_text(alerts, today_str), "plain"))
    msg.attach(MIMEText(_build_html(alerts, today_str), "html"))

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port) as server:
        server.starttls()
        server.login(settings.smtp_user, settings.smtp_password)
        server.sendmail(settings.smtp_from, recipient, msg.as_string())

    logger.info("Email sent to %s: %s", recipient, subject)


def _build_text(alerts: list[dict], today_str: str) -> str:
    if not alerts:
        return (
            f"Daily Stock Scan — {today_str}\n\n"
            f"No good-rated stocks are below P10 (504d percentile) today."
        )

    lines = [
        f"Daily Stock Scan — {today_str}",
        "",
        f"{len(alerts)} stock(s) below P10 (504d percentile):",
        "",
    ]
    for a in alerts:
        line = (
            f"  {a['symbol']:>6}  ${a['price']:>8.2f}  P{a['percentile']:>4}  "
            f"(504d: ${a['low_504d']:.2f} - ${a['high_504d']:.2f})  "
            f"{a['company_name']}"
        )
        if a.get("note"):
            line += f"\n         {a['note']}"
        lines.append(line)
    return "\n".join(lines)


def _build_html(alerts: list[dict], today_str: str) -> str:
    if not alerts:
        return (
            "<html><body style='font-family:sans-serif'>"
            f"<h2>Daily Stock Scan &mdash; {today_str}</h2>"
            "<p>No good-rated stocks are below P10 (504d percentile) today.</p>"
            "</body></html>"
        )

    n = len(alerts)
    rows = ""
    for a in alerts:
        name = escape(a["company_name"])
        note = escape(a.get("note", ""))
        note_row = ""
        if note:
            note_row = (
                f"<tr><td colspan='6' style='padding:2px 12px 8px 12px;"
                f"color:#555;font-size:13px;font-style:italic'>{note}</td></tr>"
            )
        rows += (
            "<tr>"
            f"<td style='padding:4px 12px;font-weight:bold'>{a['symbol']}</td>"
            f"<td style='padding:4px 12px'>{name}</td>"
            f"<td style='padding:4px 12px;text-align:right'>${a['price']:.2f}</td>"
            f"<td style='padding:4px 12px;text-align:right;color:#b91c1c'>"
            f"P{a['percentile']}</td>"
            f"<td style='padding:4px 12px;text-align:right'>${a['low_504d']:.2f}</td>"
            f"<td style='padding:4px 12px;text-align:right'>${a['high_504d']:.2f}</td>"
            "</tr>"
            f"{note_row}"
        )

    return (
        "<html><body style='font-family:sans-serif'>"
        f"<h2>Daily Stock Scan &mdash; {today_str}</h2>"
        f"<p><strong>{n}</strong> good-rated stock{'s' if n != 1 else ''} "
        "below P10 (504d percentile):</p>"
        "<table style='border-collapse:collapse;border:1px solid #ddd'>"
        "<tr style='background:#f3f4f6'>"
        "<th style='padding:6px 12px;text-align:left'>Symbol</th>"
        "<th style='padding:6px 12px;text-align:left'>Company</th>"
        "<th style='padding:6px 12px;text-align:right'>Price</th>"
        "<th style='padding:6px 12px;text-align:right'>Percentile</th>"
        "<th style='padding:6px 12px;text-align:right'>504d Low</th>"
        "<th style='padding:6px 12px;text-align:right'>504d High</th>"
        "</tr>"
        f"{rows}"
        "</table>"
        "<p style='color:#666;font-size:12px;margin-top:16px'>"
        "P10 = stock is in the bottom 10% of its 2-year price range.<br>"
        "Historically, buying below P10 yields ~33% median 1-year P85 return."
        "</p>"
        "</body></html>"
    )
