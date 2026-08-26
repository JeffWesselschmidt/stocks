import { useEffect, useState } from 'react';
import { getLatestBacktest, getBacktestRuns, getBacktestResults } from '../api/client';
import QuintileChart from '../components/QuintileChart';
import type { BacktestResultsResponse, BacktestRunSummary } from '../types';

const SIGNAL_GROUPS: { label: string; signals: { key: string; title: string; signalLabel: string }[] }[] = [
  {
    label: 'Absolute Valuation',
    signals: [
      { key: 'ev_ebit', title: 'EV / EBIT', signalLabel: 'EV/EBIT' },
      { key: 'price_gross_profit', title: 'Price / Gross Profit', signalLabel: 'P/GP' },
      { key: 'price_sales', title: 'Price / Sales', signalLabel: 'P/S' },
    ],
  },
  {
    label: 'Relative Valuation (per-stock z-score)',
    signals: [
      { key: 'ev_ebit_zscore', title: 'EV/EBIT Z-Score', signalLabel: 'z-score' },
      { key: 'price_gross_profit_zscore', title: 'P/GP Z-Score', signalLabel: 'z-score' },
      { key: 'price_sales_zscore', title: 'P/S Z-Score', signalLabel: 'z-score' },
    ],
  },
  {
    label: 'Technical',
    signals: [
      { key: 'price_zscore', title: 'Price Z-Score (252d)', signalLabel: 'z-score' },
      { key: 'price_percentile', title: 'Price Percentile (100d)', signalLabel: 'percentile' },
    ],
  },
];

export default function BacktestPage() {
  const [data, setData] = useState<BacktestResultsResponse | null>(null);
  const [runs, setRuns] = useState<BacktestRunSummary[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getBacktestRuns()
      .then(setRuns)
      .catch(() => {});
  }, []);

  useEffect(() => {
    setLoading(true);
    setError(null);
    const promise = selectedRunId
      ? getBacktestResults(selectedRunId)
      : getLatestBacktest();

    promise
      .then((d) => {
        setData(d);
        if (!selectedRunId) setSelectedRunId(d.run.id);
      })
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, [selectedRunId]);

  if (loading) {
    return <div className="text-center py-20 text-gray-400">Loading backtest results...</div>;
  }

  if (error || !data) {
    return (
      <div className="text-center py-20 text-gray-400">
        <p className="text-lg mb-2">No backtest results available</p>
        <p className="text-sm">
          Run <code className="bg-gray-100 px-1 rounded">python -m backend.app.cli ingest-prices</code>{' '}
          then <code className="bg-gray-100 px-1 rounded">python -m backend.app.cli run-backtest</code>
        </p>
      </div>
    );
  }

  const { run, signals } = data;
  const fwdPct = (run.params?.forward_percentile as number) || 85;
  const fwdDays = (run.params?.forward_days as number) || 252;

  return (
    <div>
      <div className="flex items-baseline justify-between mb-6">
        <div>
          <h1 className="text-xl font-bold text-gray-800">Timing Backtest</h1>
          <p className="text-sm text-gray-500 mt-1">
            {run.symbol_count} stocks, {run.observation_count?.toLocaleString()} observations
            &middot; {fwdDays}d forward, P{fwdPct} return
          </p>
        </div>

        {runs.length > 1 && (
          <select
            className="text-sm border border-gray-300 rounded px-2 py-1"
            value={selectedRunId ?? ''}
            onChange={(e) => setSelectedRunId(Number(e.target.value))}
          >
            {runs
              .filter((r) => r.status === 'complete')
              .map((r) => (
                <option key={r.id} value={r.id}>
                  Run #{r.id} &mdash; {new Date(r.run_date).toLocaleDateString()}
                </option>
              ))}
          </select>
        )}
      </div>

      {SIGNAL_GROUPS.map((group) => {
        const hasData = group.signals.some((s) => signals[s.key]?.length > 0);
        if (!hasData) return null;

        return (
          <div key={group.label} className="mb-8">
            <h2 className="text-sm font-semibold text-gray-600 uppercase tracking-wide mb-3">
              {group.label}
            </h2>
            <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-4">
              {group.signals.map((s) => {
                const quintiles = signals[s.key];
                if (!quintiles || quintiles.length === 0) return null;
                return (
                  <QuintileChart
                    key={s.key}
                    quintiles={quintiles}
                    title={s.title}
                    signalLabel={s.signalLabel}
                  />
                );
              })}
            </div>
          </div>
        );
      })}
    </div>
  );
}
