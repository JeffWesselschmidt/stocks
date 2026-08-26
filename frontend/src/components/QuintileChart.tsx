import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  Cell,
  ReferenceLine,
} from 'recharts';
import type { BacktestQuintile } from '../types';

interface Props {
  quintiles: BacktestQuintile[];
  title: string;
  signalLabel?: string;
}

const COLORS = [
  '#15803d', '#16a34a', '#4d7c0f', '#65a30d', '#a16207',
  '#ca8a04', '#c2410c', '#ea580c', '#b91c1c', '#dc2626',
];

function formatPct(val: number | null): string {
  if (val == null) return '—';
  return `${(val * 100).toFixed(1)}%`;
}

function formatSignalRange(min: number | null, max: number | null): string {
  if (min == null || max == null) return '—';
  return `${min.toFixed(1)} – ${max.toFixed(1)}`;
}

export default function QuintileChart({ quintiles, title, signalLabel }: Props) {
  if (!quintiles || quintiles.length === 0) {
    return null;
  }

  const chartData = quintiles.map((q) => ({
    name: `D${q.quintile}`,
    mean: q.mean_forward_return != null ? q.mean_forward_return * 100 : 0,
    median: q.median_forward_return != null ? q.median_forward_return * 100 : 0,
    count: q.observation_count,
    quintile: q.quintile,
  }));

  const totalObs = quintiles.reduce((s, q) => s + q.observation_count, 0);

  return (
    <div className="bg-white border border-gray-200 rounded-lg p-4">
      <div className="flex items-baseline justify-between mb-3">
        <h3 className="text-sm font-semibold text-gray-800">{title}</h3>
        <span className="text-xs text-gray-400">n={totalObs}</span>
      </div>

      {signalLabel && (
        <p className="text-xs text-gray-500 mb-2">
          D1 = lowest {signalLabel} &rarr; D10 = highest
        </p>
      )}

      <ResponsiveContainer width="100%" height={200}>
        <BarChart data={chartData} margin={{ top: 10, right: 10, left: 0, bottom: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
          <XAxis dataKey="name" tick={{ fontSize: 12 }} />
          <YAxis
            tick={{ fontSize: 11 }}
            tickFormatter={(v: number) => `${v.toFixed(0)}%`}
          />
          <Tooltip
            formatter={(value: number, name: string) => [
              `${value.toFixed(1)}%`,
              name === 'mean' ? 'Mean return' : 'Median return',
            ]}
          />
          <ReferenceLine y={0} stroke="#999" strokeDasharray="3 3" />
          <Bar dataKey="mean" radius={[4, 4, 0, 0]}>
            {chartData.map((_entry, i) => (
              <Cell key={i} fill={COLORS[i] || '#999'} />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>

      <table className="w-full text-xs mt-2">
        <thead>
          <tr className="text-gray-500 border-b border-gray-100">
            <th className="text-left py-1 font-medium">Decile</th>
            <th className="text-right py-1 font-medium">n</th>
            <th className="text-right py-1 font-medium">Mean</th>
            <th className="text-right py-1 font-medium">Median</th>
            <th className="text-right py-1 font-medium">Signal Range</th>
          </tr>
        </thead>
        <tbody>
          {quintiles.map((q) => (
            <tr key={q.quintile} className="border-b border-gray-50">
              <td className="py-1 font-medium" style={{ color: COLORS[q.quintile - 1] }}>
                D{q.quintile}
              </td>
              <td className="text-right py-1 text-gray-600">{q.observation_count}</td>
              <td className="text-right py-1 text-gray-800">{formatPct(q.mean_forward_return)}</td>
              <td className="text-right py-1 text-gray-600">{formatPct(q.median_forward_return)}</td>
              <td className="text-right py-1 text-gray-400">
                {formatSignalRange(q.min_signal_value, q.max_signal_value)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
