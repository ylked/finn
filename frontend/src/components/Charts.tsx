import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { cls, money, num } from '../lib/format'
import { useI18n } from '../lib/i18n'

/** Chart building blocks shared by the pages: theme tokens, axis helpers, tooltip, bars, KPI tile. */
export function useDark() {
  const mq = typeof window !== 'undefined' ? window.matchMedia('(prefers-color-scheme: dark)') : null
  const [dark, setDark] = useState(!!mq?.matches)
  useEffect(() => {
    if (!mq) return
    const on = () => setDark(mq.matches)
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [mq])
  return dark
}

/** Chart tokens: one brand hue for single-series bars, recessive grid and axis ink. */
export function useChartColors() {
  const dark = useDark()
  return dark
    ? { bar: '#14b8a6', barMuted: '#134e4a', grid: '#1e293b', axis: '#94a3b8', cursor: '#ffffff10' }
    : { bar: '#0d9488', barMuted: '#99f6e4', grid: '#e2e8f0', axis: '#64748b', cursor: '#0f172a0a' }
}

export function compact(n: number) {
  const a = Math.abs(n)
  if (a >= 1_000_000) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`
  if (a >= 10_000) return `${Math.round(n / 1000)}k`
  if (a >= 1000) return `${(n / 1000).toFixed(1).replace(/\.0$/, '')}k`
  return String(Math.round(n))
}

/** Round axis ticks: 0, step, 2·step… with step in 1/2/2.5/5 × 10^k. */
export function niceTicks(max: number, n = 4): number[] {
  if (!(max > 0)) return [0]
  const raw = max / n
  const pow = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 2.5, 5, 10].map((m) => m * pow).find((x) => x >= raw) ?? raw
  return Array.from({ length: Math.ceil(max / step) + 1 }, (_, i) => i * step)
}

export function monthLabel(ym: string, locale: string, withYear = true) {
  const d = new Date(ym + '-01T00:00')
  const m = new Intl.DateTimeFormat(locale === 'fr' ? 'fr-CH' : 'en-GB', { month: 'short' }).format(d).replace('.', '')
  return withYear ? `${m} ${ym.slice(2, 4)}` : m
}

export function ChartTip({ active, payload, label, fmtLabel }: { active?: boolean; payload?: { value: number }[]; label?: string; fmtLabel: (l: string) => string }) {
  if (!active || !payload?.length) return null
  return (
    <div className="rounded-xl bg-white px-3 py-2 text-xs shadow-lg ring-1 ring-slate-200 dark:bg-slate-900 dark:ring-slate-700">
      <div className="text-slate-500 dark:text-slate-400">{fmtLabel(String(label))}</div>
      <div className="text-sm font-semibold tnum">{money(payload[0].value)}</div>
    </div>
  )
}

/** Single-series monthly columns; a click on a column calls onPick(month). */
export function MonthlyBars({ data, onPick, highlight }: { data: { month: string; value: number }[]; onPick?: (m: string) => void; highlight?: string }) {
  const { locale } = useI18n()
  const c = useChartColors()
  const long = data.length > 14
  const ticks = niceTicks(Math.max(0, ...data.map((d) => d.value)))
  return (
    <div className="h-56">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ left: -12, right: 4, top: 8 }}>
          <CartesianGrid vertical={false} stroke={c.grid} />
          <XAxis dataKey="month" tickFormatter={(m) => monthLabel(m, locale, !long || m.endsWith('-01'))} fontSize={11} tickLine={false} axisLine={false} stroke={c.axis} interval="preserveStartEnd" minTickGap={8} />
          <YAxis tickFormatter={compact} fontSize={11} tickLine={false} axisLine={false} stroke={c.axis} width={48} ticks={ticks} domain={[0, ticks[ticks.length - 1]]} />
          <Tooltip cursor={{ fill: c.cursor }} content={<ChartTip fmtLabel={(m) => monthLabel(m, locale)} />} />
          <Bar dataKey="value" radius={[4, 4, 0, 0]} maxBarSize={24} onClick={(d) => { const m = (d as unknown as { payload?: { month?: string } }).payload?.month; if (m) onPick?.(m) }} className={onPick ? 'cursor-pointer' : undefined}>
            {data.map((d) => (
              <Cell key={d.month} fill={!highlight || highlight === d.month ? c.bar : c.barMuted} />
            ))}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

export function WeekdayBars({ data }: { data: { day: number; amount: number | string }[] }) {
  const { t, locale } = useI18n()
  const c = useChartColors()
  const names = useMemo(() => {
    const f = new Intl.DateTimeFormat(locale === 'fr' ? 'fr-CH' : 'en-GB', { weekday: 'short' })
    // 2024-01-01 is a Monday
    return Array.from({ length: 7 }, (_, i) => f.format(new Date(2024, 0, 1 + i)).replace('.', ''))
  }, [locale])
  const rows = data.map((d) => ({ day: names[d.day], value: num(d.amount) }))
  const ticks = niceTicks(Math.max(0, ...rows.map((r) => r.value)))
  const top = rows.reduce((a, b) => (b.value > a.value ? b : a), rows[0])
  return (
    <div>
      {top && top.value > 0 && <p className="mb-2 text-sm text-slate-500 dark:text-slate-400">{t('weekday_top', { day: top.day })}</p>}
      <div className="h-40">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={rows} margin={{ left: -12, right: 4, top: 4 }}>
            <CartesianGrid vertical={false} stroke={c.grid} />
            <XAxis dataKey="day" fontSize={11} tickLine={false} axisLine={false} stroke={c.axis} />
            <YAxis tickFormatter={compact} fontSize={11} tickLine={false} axisLine={false} stroke={c.axis} width={48} ticks={ticks} domain={[0, ticks[ticks.length - 1]]} />
            <Tooltip cursor={{ fill: c.cursor }} content={<ChartTip fmtLabel={(d) => d} />} />
            <Bar dataKey="value" radius={[4, 4, 0, 0]} maxBarSize={24} fill={c.bar} />
          </BarChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

export function Kpi({ label, value, sub, className = '' }: { label: string; value: ReactNode; sub?: ReactNode; className?: string }) {
  return (
    <div className={cls('card p-4', className)}>
      <div className="text-xs text-slate-500 dark:text-slate-400">{label}</div>
      <div className="mt-0.5 text-xl font-semibold tracking-tight md:text-2xl">{value}</div>
      {sub && <div className="mt-1 text-xs text-slate-500 dark:text-slate-400">{sub}</div>}
    </div>
  )
}
