import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUpRight, Pencil, Plus, Trash2 } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { Bar, BarChart, CartesianGrid, ComposedChart, Area, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { api } from '../lib/api'
import { cls, fmtDate, money, num } from '../lib/format'
import { useI18n, type Key } from '../lib/i18n'
import type { BudgetBrief, BudgetLine, BudgetRow, BudgetStatus, BudgetSuggestion, BudgetView, Frequency } from '../lib/types'
import { AccountPicker } from './AccountPicker'
import { compact, monthLabel, niceTicks, useChartColors } from './Charts'
import { accountPath } from './Links'
import { Badge, Empty, Field, Money, Segmented, Sheet, Spinner, useToast } from './ui'

/** Budget pieces: status, line text, charts, and the sheets that change budgets and lines. */

export const FREQUENCIES: Frequency[] = ['month', 'once', 'quarter', 'year', 'week']

export const useRefreshBudgets = () => {
  const qc = useQueryClient()
  return () => qc.invalidateQueries({ queryKey: ['budgets'] })
}

const pct = (p: number) => `${Math.round(p * 100)} %`

/** First and last day of a month 'YYYY-MM'. */
function monthBounds(ym: string): [string, string] {
  const [y, m] = ym.split('-').map(Number)
  return [`${ym}-01`, `${ym}-${String(new Date(y, m, 0).getDate()).padStart(2, '0')}`]
}

const clamp = (d: string, lo: string, hi: string) => (d < lo ? lo : d > hi ? hi : d)

// ------------------------------------------------------------------ status, text

const STATUS: Record<BudgetStatus, { color: 'green' | 'amber' | 'red'; key: Key }> = {
  ok: { color: 'green', key: 'bu_status_ok' },
  watch: { color: 'amber', key: 'bu_status_watch' },
  risk: { color: 'red', key: 'bu_status_risk' },
  over: { color: 'red', key: 'bu_status_over' },
  reached: { color: 'green', key: 'bu_status_reached' },
}

export function StatusBadge({ status, income }: { status: BudgetStatus; income: boolean }) {
  const { t } = useI18n()
  const s = STATUS[status]
  return <Badge color={s.color}>{t(status === 'risk' && income ? 'bu_status_risk_income' : s.key)}</Badge>
}

/** Bar color by status: the plan's colour while on track, amber to watch, red past or likely past it. */
export function statusTone(status: BudgetStatus) {
  return status === 'over' || status === 'risk' ? 'bg-red-500 dark:bg-red-400' : status === 'watch' ? 'bg-amber-500 dark:bg-amber-400' : 'bg-brand-600 dark:bg-brand-500'
}

/** "400.00 / mois · 01.01.2026 – 31.12.2026" */
export function useLineText() {
  const { t, locale } = useI18n()
  return (l: Pick<BudgetLine, 'amount' | 'frequency' | 'start' | 'end'>) =>
    `${money(l.amount)} ${t(`bu_freq_short_${l.frequency}` as Key)} · ${fmtDate(l.start, locale)} – ${fmtDate(l.end, locale)}`
}

/** Actual against the plan, with a tick where the plan stands today. */
export function PlanBar({ actual, planned, toDate, status }: { actual: number; planned: number; toDate: number; status: BudgetStatus }) {
  const share = planned > 0 ? Math.min(1, actual / planned) : actual > 0 ? 1 : 0
  return (
    <div className="relative h-2 rounded-full bg-slate-100 dark:bg-slate-800">
      <div className={cls('h-2 rounded-full', statusTone(status))} style={{ width: `${share * 100}%` }} />
      {planned > 0 && toDate > 0 && toDate < planned && (
        <div className="absolute -top-0.5 h-3 w-0.5 rounded-full bg-slate-900 dark:bg-white" style={{ left: `${(toDate / planned) * 100}%` }} aria-hidden />
      )}
    </div>
  )
}

// ------------------------------------------------------------------ charts

function Legend({ items }: { items: { label: string; swatch: string }[] }) {
  return (
    <div className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-600 dark:text-slate-300">
      {items.map((i) => <span key={i.label} className="inline-flex items-center gap-1.5"><span className={cls('inline-block', i.swatch)} />{i.label}</span>)}
    </div>
  )
}

type TipRow = { label: string; value: number | null | undefined }

function Tip({ title, rows }: { title: string; rows: TipRow[] }) {
  return (
    <div className="rounded-xl bg-white px-3 py-2 text-xs shadow-lg ring-1 ring-slate-200 dark:bg-slate-900 dark:ring-slate-700">
      <div className="mb-1 text-slate-500 dark:text-slate-400">{title}</div>
      {rows.filter((r) => r.value != null).map((r) => (
        <div key={r.label} className="flex justify-between gap-4"><span>{r.label}</span><span className="tnum font-medium">{money(r.value!)}</span></div>
      ))}
    </div>
  )
}

/** Cumulative planned vs actual over the period, then the forecast with its 80 % range. */
export function CumulativeChart({ data }: { data: BudgetView['expense']['cumulative'] }) {
  const { t, locale } = useI18n()
  const c = useChartColors()
  const rows = data.map((p) => ({
    month: p.month,
    planned: num(p.planned),
    actual: p.actual == null ? null : num(p.actual),
    expected: p.expected == null ? null : num(p.expected),
    band: p.low == null || p.high == null ? null : [num(p.low), num(p.high)],
  }))
  const max = Math.max(0, ...rows.flatMap((r) => [r.planned, r.actual ?? 0, r.band?.[1] ?? 0]))
  const ticks = niceTicks(max)
  const planned = c.axis
  return (
    <div>
      <Legend items={[
        { label: t('bu_planned'), swatch: 'h-0.5 w-4 bg-slate-500 dark:bg-slate-400' },
        { label: t('bu_actual'), swatch: 'h-0.5 w-4 bg-brand-600 dark:bg-brand-500' },
        { label: t('bu_expected'), swatch: 'h-0 w-4 border-t-2 border-dashed border-brand-600 dark:border-brand-500' },
        { label: t('bu_range_short'), swatch: 'h-2.5 w-4 rounded-sm bg-brand-600/20 dark:bg-brand-500/25' },
      ]} />
      <div className="h-60">
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart data={rows} margin={{ left: -12, right: 8, top: 8 }}>
            <CartesianGrid vertical={false} stroke={c.grid} />
            <XAxis dataKey="month" tickFormatter={(m) => monthLabel(m, locale, false)} fontSize={11} tickLine={false} axisLine={false} stroke={c.axis} interval="preserveStartEnd" />
            <YAxis tickFormatter={compact} fontSize={11} tickLine={false} axisLine={false} stroke={c.axis} width={48} ticks={ticks} domain={[0, ticks[ticks.length - 1]]} />
            <Tooltip cursor={{ stroke: c.axis, strokeDasharray: '3 3' }} content={({ active, payload, label }) => {
              if (!active || !payload?.length) return null
              const r = payload[0].payload as (typeof rows)[number]
              return <Tip title={monthLabel(String(label), locale)} rows={[
                { label: t('bu_planned'), value: r.planned },
                { label: t('bu_actual'), value: r.actual },
                { label: t('bu_expected'), value: r.actual == null ? r.expected : null },
              ]} />
            }} />
            <Area dataKey="band" stroke="none" fill={c.bar} fillOpacity={0.18} isAnimationActive={false} connectNulls={false} />
            <Line dataKey="planned" stroke={planned} strokeWidth={2} dot={false} isAnimationActive={false} />
            <Line dataKey="actual" stroke={c.bar} strokeWidth={2} dot={false} isAnimationActive={false} connectNulls={false} />
            <Line dataKey="expected" stroke={c.bar} strokeWidth={2} strokeDasharray="5 4" dot={false} isAnimationActive={false} connectNulls={false} />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

/** Planned and actual side by side, month by month. */
function MonthlyCompare({ months }: { months: BudgetRow['months'] }) {
  const { t, locale } = useI18n()
  const c = useChartColors()
  const rows = months.map((m) => ({ month: m.month, planned: num(m.planned), actual: m.actual == null ? null : num(m.actual) }))
  const ticks = niceTicks(Math.max(0, ...rows.flatMap((r) => [r.planned, r.actual ?? 0])))
  return (
    <div>
      <Legend items={[
        { label: t('bu_planned'), swatch: 'h-2.5 w-2.5 rounded-sm bg-brand-200 dark:bg-brand-900' },
        { label: t('bu_actual'), swatch: 'h-2.5 w-2.5 rounded-sm bg-brand-600 dark:bg-brand-500' },
      ]} />
      <div className="h-48">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={rows} margin={{ left: -12, right: 4, top: 8 }} barGap={2}>
            <CartesianGrid vertical={false} stroke={c.grid} />
            <XAxis dataKey="month" tickFormatter={(m) => monthLabel(m, locale, false)} fontSize={11} tickLine={false} axisLine={false} stroke={c.axis} interval="preserveStartEnd" />
            <YAxis tickFormatter={compact} fontSize={11} tickLine={false} axisLine={false} stroke={c.axis} width={48} ticks={ticks} domain={[0, ticks[ticks.length - 1]]} />
            <Tooltip cursor={{ fill: c.cursor }} content={({ active, payload, label }) => {
              if (!active || !payload?.length) return null
              const r = payload[0].payload as (typeof rows)[number]
              return <Tip title={monthLabel(String(label), locale)} rows={[{ label: t('bu_planned'), value: r.planned }, { label: t('bu_actual'), value: r.actual }]} />
            }} />
            <Bar dataKey="planned" fill={c.barMuted} radius={[4, 4, 0, 0]} maxBarSize={14} isAnimationActive={false} />
            <Bar dataKey="actual" fill={c.bar} radius={[4, 4, 0, 0]} maxBarSize={14} isAnimationActive={false} />
          </BarChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}

// ------------------------------------------------------------------ one account

function Stat({ label, children }: { label: string; children: ReactNode }) {
  return <div><div className="text-xs text-slate-500 dark:text-slate-400">{label}</div><div className="font-medium tnum">{children}</div></div>
}

/** One planned account: where it stands, its forecast and statistics, month by month, and its lines. */
export function AccountBudgetSheet({ view, row, onClose, onEditLine, onAddLine }: { view: BudgetView; row: BudgetRow | null; onClose: () => void; onEditLine: (l: BudgetLine) => void; onAddLine: (accountId: number) => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const refresh = useRefreshBudgets()
  const lineText = useLineText()
  const del = useMutation({
    mutationFn: (id: number) => api.del(`/api/budgets/${view.budget.id}/lines/${id}`),
    onSuccess: refresh,
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  if (!row) return null
  const income = row.account.type === 'income'
  const fc = row.forecast
  return (
    <Sheet open onClose={onClose} wide title={<span>{row.account.name} <span className="font-mono text-sm font-normal text-slate-400">{row.account.code}</span></span>}>
      <div className="space-y-5">
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={row.status} income={income} />
          <Link to={accountPath(row.account, { start: view.budget.start, end: view.as_of })} className="ml-auto inline-flex items-center gap-1 text-sm text-brand-700 hover:underline dark:text-brand-300">
            {t('transactions')} <ArrowUpRight className="h-4 w-4" />
          </Link>
        </div>
        <div className="space-y-2">
          <div className="flex items-baseline justify-between gap-2">
            <span className="text-xl font-semibold"><Money value={row.actual} /></span>
            <span className="text-sm text-slate-500 dark:text-slate-400">{t('bu_of', { v: money(row.planned) })}</span>
          </div>
          <PlanBar actual={num(row.actual)} planned={num(row.planned)} toDate={num(row.planned_to_date)} status={row.status} />
          <div className="text-xs text-slate-500 dark:text-slate-400">{t('bu_to_date', { v: money(row.planned_to_date) })} · {t('bu_variance', { v: money(row.variance, { sign: true }) })}</div>
        </div>

        <div className="grid grid-cols-2 gap-3 rounded-xl bg-slate-50 p-3 text-sm dark:bg-slate-800/50 sm:grid-cols-4">
          <Stat label={t('bu_forecast')}>{money(fc.expected)}</Stat>
          <Stat label={t('bu_range_short')}>{money(fc.low)} – {money(fc.high)}</Stat>
          <Stat label={t(income ? 'bu_p_short' : 'bu_p_over', { p: '' }).trim()}>{pct(fc.p_unfavourable)}</Stat>
          <Stat label={t('bu_run_rate')}>{fc.run_rate == null ? '—' : money(fc.run_rate)}</Stat>
          <Stat label={t('bu_last_year')}>{money(row.last_year)}</Stat>
          <Stat label={t('bu_mean')}>{money(row.stats.mean)}</Stat>
          <Stat label={t('bu_median')}>{money(row.stats.median)}</Stat>
          <Stat label={t('bu_sd')}>{money(row.stats.sd)}</Stat>
        </div>
        {row.stats.active_months < 6 && <p className="text-xs text-amber-700 dark:text-amber-300">{t('bu_short_history')}</p>}

        <div>
          <div className="label">{t('bu_monthly')}</div>
          <MonthlyCompare months={row.months} />
        </div>

        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <div className="label mb-0">{t('bu_lines')}</div>
            <button className="btn-ghost px-2 py-1 text-sm" onClick={() => onAddLine(row.account.id)}><Plus className="h-4 w-4" /> {t('bu_add_line')}</button>
          </div>
          <div className="divide-y divide-slate-100 rounded-xl ring-1 ring-slate-200 dark:divide-slate-800 dark:ring-slate-800">
            {row.lines.map((l) => (
              <div key={l.id} className="flex items-center gap-2 px-3 py-2 text-sm">
                <div className="min-w-0 flex-1">
                  {l.label && <div className="truncate font-medium">{l.label}</div>}
                  <div className={cls('truncate', l.label ? 'text-xs text-slate-500 dark:text-slate-400' : '')}>{lineText(l)}</div>
                </div>
                <Money value={l.total} className="font-medium" />
                <button className="btn-ghost p-1.5" aria-label={t('bu_edit_line')} title={t('bu_edit_line')} onClick={() => onEditLine(l)}><Pencil className="h-4 w-4" /></button>
                <button className="btn-ghost p-1.5 text-red-600 dark:text-red-400" aria-label={t('delete')} title={t('delete')} disabled={del.isPending}
                  onClick={() => confirm(t('bu_delete_line_confirm')) && del.mutate(l.id)}><Trash2 className="h-4 w-4" /></button>
              </div>
            ))}
          </div>
        </div>
      </div>
    </Sheet>
  )
}

// ------------------------------------------------------------------ editing

/** Create a budget (a year by default), or change its name, period or notes. */
export function BudgetSheet({ budget, onClose, onSaved }: { budget?: BudgetBrief; onClose: () => void; onSaved: (b: BudgetBrief) => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const year = new Date().getFullYear() + (new Date().getMonth() >= 9 ? 1 : 0)
  const [name, setName] = useState(budget?.name ?? String(year))
  const [start, setStart] = useState(budget?.start ?? `${year}-01-01`)
  const [end, setEnd] = useState(budget?.end ?? `${year}-12-31`)
  const [notes, setNotes] = useState(budget?.notes ?? '')
  const save = useMutation({
    mutationFn: () => budget
      ? api.patch<BudgetBrief>(`/api/budgets/${budget.id}`, { name, start, end, notes })
      : api.post<BudgetBrief>('/api/budgets', { name, start, end, notes: notes || null }),
    onSuccess: onSaved,
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  const years = [year - 1, year, year + 1]
  return (
    <Sheet open onClose={onClose} title={t(budget ? 'bu_edit' : 'bu_new')}>
      <div className="space-y-3">
        <Field label={t('bu_name')}><input className="input" maxLength={80} value={name} onChange={(e) => setName(e.target.value)} /></Field>
        <div>
          <div className="label">{t('bu_period')}</div>
          <div className="mb-2 flex flex-wrap gap-1">
            {years.map((y) => <button key={y} type="button" className="btn-ghost px-2 py-1 text-xs" onClick={() => { setStart(`${y}-01-01`); setEnd(`${y}-12-31`); if (!budget) setName(String(y)) }}>{y}</button>)}
          </div>
          <div className="grid grid-cols-2 gap-3">
            <Field label={t('bu_from')}><input type="date" className="input" value={start} onChange={(e) => setStart(e.target.value)} /></Field>
            <Field label={t('bu_to')}><input type="date" className="input" value={end} onChange={(e) => setEnd(e.target.value)} /></Field>
          </div>
        </div>
        <Field label={t('notes')}><textarea className="input min-h-[3rem]" value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
        <button className="btn-primary w-full" disabled={!name.trim() || !start || !end || save.isPending} onClick={() => save.mutate()}>{t(budget ? 'save' : 'bu_create')}</button>
      </div>
    </Sheet>
  )
}

/** Add a line (on a given account, or any) or change one. */
export function LineSheet({ budget, line, accountId, onClose }: { budget: BudgetBrief; line?: BudgetLine; accountId?: number; onClose: () => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const refresh = useRefreshBudgets()
  const lineText = useLineText()
  const [account, setAccount] = useState<number | null>(line?.account_id ?? accountId ?? null)
  const [label, setLabel] = useState(line?.label ?? '')
  const [amount, setAmount] = useState(line ? String(num(line.amount)) : '')
  const [frequency, setFrequency] = useState<Frequency>(line?.frequency ?? 'month')
  const [start, setStart] = useState(line?.start ?? budget.start)
  const [end, setEnd] = useState(line?.end ?? budget.end)
  const body = { account_id: account, label, amount, frequency, start, end }
  const save = useMutation({
    mutationFn: () => line
      ? api.patch(`/api/budgets/${budget.id}/lines/${line.id}`, body)
      : api.post(`/api/budgets/${budget.id}/lines`, { lines: [body] }),
    onSuccess: () => { refresh(); onClose() },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  const pickMonth = (ym: string) => {
    if (!ym) return
    const [a, b] = monthBounds(ym)
    setStart(clamp(a, budget.start, budget.end))
    setEnd(clamp(b, budget.start, budget.end))
    setFrequency('once')
  }
  const ok = account != null && num(amount) > 0 && start && end && start <= end
  return (
    <Sheet open onClose={onClose} title={t(line ? 'bu_edit_line' : 'bu_add_line')}>
      <div className="space-y-3">
        <Field label={t('account')}><AccountPicker value={account} onChange={setAccount} types={['expense', 'income']} allowGroups /></Field>
        <Field label={t('bu_line_label')}><input className="input" maxLength={120} placeholder={t('bu_line_label_ph')} value={label} onChange={(e) => setLabel(e.target.value)} /></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label={t('bu_amount')}><input inputMode="decimal" className="input text-right tnum" value={amount} onChange={(e) => setAmount(e.target.value)} placeholder="0.00" /></Field>
          <Field label={t('bu_frequency')}>
            <select className="input" value={frequency} onChange={(e) => setFrequency(e.target.value as Frequency)}>
              {FREQUENCIES.map((f) => <option key={f} value={f}>{t(`bu_freq_${f}` as Key)}</option>)}
            </select>
          </Field>
        </div>
        <div>
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <button type="button" className="btn-ghost px-2 py-1 text-xs" onClick={() => { setStart(budget.start); setEnd(budget.end) }}>{t('bu_whole_period')}</button>
            <label className="inline-flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400">
              {t('bu_one_month')}
              <input type="month" className="input w-auto py-1 text-sm" min={budget.start.slice(0, 7)} max={budget.end.slice(0, 7)} onChange={(e) => pickMonth(e.target.value)} />
            </label>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <Field label={t('bu_from')}><input type="date" className="input" min={budget.start} max={budget.end} value={start} onChange={(e) => setStart(e.target.value)} /></Field>
            <Field label={t('bu_to')}><input type="date" className="input" min={budget.start} max={budget.end} value={end} onChange={(e) => setEnd(e.target.value)} /></Field>
          </div>
        </div>
        {ok && <p className="text-sm font-medium">{lineText({ amount, frequency, start, end })}</p>}
        <p className="text-xs text-slate-500 dark:text-slate-400">{t('bu_line_help')}</p>
        <button className="btn-primary w-full" disabled={!ok || save.isPending} onClick={() => save.mutate()}>{t('save')}</button>
      </div>
    </Sheet>
  )
}

/** Lines proposed from the last 12 months: tick, then add them in one go. */
export function SuggestSheet({ budget, onClose }: { budget: BudgetBrief; onClose: () => void }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const refresh = useRefreshBudgets()
  const lineText = useLineText()
  const q = useQuery({ queryKey: ['budgets', budget.id, 'suggestions'], queryFn: () => api.get<BudgetSuggestion[]>(`/api/budgets/${budget.id}/suggestions`) })
  const [off, setOff] = useState<Set<number>>(new Set())
  const picked = (q.data ?? []).filter((_, i) => !off.has(i))
  const add = useMutation({
    mutationFn: () => api.post(`/api/budgets/${budget.id}/lines`, {
      lines: picked.map((s) => ({ account_id: s.account.id, amount: s.amount, frequency: s.frequency, start: s.start, end: s.end })),
    }),
    onSuccess: () => { refresh(); onClose() },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  const [kind, setKind] = useState<'expense' | 'income'>('expense')
  const shown = (q.data ?? []).map((s, i) => ({ s, i })).filter(({ s }) => s.account.type === kind)
  return (
    <Sheet open onClose={onClose} wide tall title={t('bu_suggest')}>
      <div className="space-y-3">
        <p className="text-sm text-slate-500 dark:text-slate-400">{t('bu_suggest_help')}</p>
        {!q.data ? <Spinner /> : !q.data.length ? <Empty>{t('bu_suggest_none')}</Empty> : (
          <>
            <Segmented value={kind} onChange={setKind} options={[{ value: 'expense', label: t('bu_spent') }, { value: 'income', label: t('bu_received') }]} />
            <div className="divide-y divide-slate-100 rounded-xl ring-1 ring-slate-200 dark:divide-slate-800 dark:ring-slate-800">
              {shown.map(({ s, i }) => (
                <label key={i} className="flex cursor-pointer items-center gap-3 px-3 py-2 text-sm">
                  <input type="checkbox" className="h-4 w-4 accent-brand-700" checked={!off.has(i)}
                    onChange={() => setOff((x) => { const n = new Set(x); if (n.has(i)) n.delete(i); else n.add(i); return n })} />
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium">{s.account.name} <span className="font-mono text-xs font-normal text-slate-400">{s.account.code}</span></div>
                    <div className="truncate text-xs text-slate-500 dark:text-slate-400">{lineText(s)}{s.seen && ` · ${t('bu_seen', { m: monthLabel(s.seen.slice(0, 7), locale) })}`}</div>
                  </div>
                </label>
              ))}
            </div>
            <button className="btn-primary sticky bottom-0 w-full" disabled={!picked.length || add.isPending} onClick={() => add.mutate()}>{t('bu_suggest_add', { n: picked.length })}</button>
          </>
        )}
      </div>
    </Sheet>
  )
}
