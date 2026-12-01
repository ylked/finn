import { useMutation, useQuery } from '@tanstack/react-query'
import { Copy, Pencil, Plus, Sparkles, Target, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { AccountBudgetSheet, BudgetSheet, CumulativeChart, LineSheet, PlanBar, StatusBadge, SuggestSheet, useRefreshBudgets } from '../components/Budget'
import { Kpi } from '../components/Charts'
import { AccountLink } from '../components/Links'
import { Empty, Money, PageTitle, Segmented, Spinner, useToast } from '../components/ui'
import { api } from '../lib/api'
import { fmtDate, money, num, today } from '../lib/format'
import { useI18n } from '../lib/i18n'
import type { BudgetBrief, BudgetLine, BudgetRow, BudgetSide, BudgetView } from '../lib/types'

type Editing = { kind: 'budget'; budget?: BudgetBrief } | { kind: 'line'; line?: BudgetLine; accountId?: number } | { kind: 'suggest' } | null

/** Budgets: the plan per account against the books, with forecasts. The budget shown is in the URL (?id=). */
export function BudgetPage() {
  const { t } = useI18n()
  const toast = useToast()
  const refresh = useRefreshBudgets()
  const [sp, setSp] = useSearchParams()
  const [editing, setEditing] = useState<Editing>(null)
  const [openRow, setOpenRow] = useState<number | null>(null)
  const list = useQuery({ queryKey: ['budgets'], queryFn: () => api.get<BudgetBrief[]>('/api/budgets') })
  const budgets = list.data ?? []
  const now = today()
  const id = Number(sp.get('id')) || (budgets.find((b) => b.start <= now && now <= b.end) ?? budgets[0])?.id
  const view = useQuery({ queryKey: ['budgets', id], queryFn: () => api.get<BudgetView>(`/api/budgets/${id}`), enabled: !!id })
  const select = (bid: number) => setSp({ id: String(bid) }, { replace: true })
  const err = (e: unknown) => toast(String((e as Error).message), 'error')
  const copy = useMutation({
    mutationFn: (b: BudgetBrief) => api.post<BudgetBrief>(`/api/budgets/${b.id}/copy`, { name: /^\d{4}$/.test(b.name) ? String(Number(b.name) + 1) : `${b.name} (+1)`, years: 1 }),
    onSuccess: (b) => { toast(t('bu_copy_done')); refresh(); select(b.id) },
    onError: err,
  })
  const del = useMutation({
    mutationFn: (b: BudgetBrief) => api.del(`/api/budgets/${b.id}`),
    onSuccess: () => { setSp({}, { replace: true }); refresh() },
    onError: err,
  })

  if (list.isLoading) return <Spinner />
  const v = view.data
  const current = budgets.find((b) => b.id === id)
  const rows = v ? [...v.expense.rows, ...v.income.rows] : []

  return (
    <div className="space-y-4">
      <PageTitle actions={budgets.length > 0 && <button className="btn-secondary" onClick={() => setEditing({ kind: 'budget' })}><Plus className="h-4 w-4" /> {t('bu_new')}</button>}>
        {t('nav_budget')}
      </PageTitle>

      {!budgets.length ? (
        <div className="card space-y-3 p-6 text-center">
          <Target className="mx-auto h-8 w-8 text-brand-600 dark:text-brand-400" />
          <p className="mx-auto max-w-xl text-sm text-slate-600 dark:text-slate-300">{t('bu_help')}</p>
          <button className="btn-primary" onClick={() => setEditing({ kind: 'budget' })}><Plus className="h-4 w-4" /> {t('bu_new')}</button>
        </div>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            {budgets.length > 1 && (
              <select className="input w-auto" value={id} onChange={(e) => select(Number(e.target.value))} aria-label={t('nav_budget')}>
                {budgets.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
              </select>
            )}
            {v && <Progress v={v} />}
            {current && (
              <div className="ml-auto flex gap-1">
                <button className="btn-ghost p-2" title={t('bu_edit')} aria-label={t('bu_edit')} onClick={() => setEditing({ kind: 'budget', budget: current })}><Pencil className="h-4 w-4" /></button>
                <button className="btn-ghost p-2" title={t('bu_copy')} aria-label={t('bu_copy')} disabled={copy.isPending} onClick={() => copy.mutate(current)}><Copy className="h-4 w-4" /></button>
                <button className="btn-ghost p-2 text-red-600 dark:text-red-400" title={t('delete')} aria-label={t('delete')} disabled={del.isPending}
                  onClick={() => confirm(t('bu_delete_confirm')) && del.mutate(current)}><Trash2 className="h-4 w-4" /></button>
              </div>
            )}
          </div>

          {!v ? <Spinner /> : (
            <>
              <Overview v={v} />
              <div className="flex flex-wrap gap-2">
                <button className="btn-primary" onClick={() => setEditing({ kind: 'line' })}><Plus className="h-4 w-4" /> {t('bu_add_line')}</button>
                <button className="btn-secondary" onClick={() => setEditing({ kind: 'suggest' })}><Sparkles className="h-4 w-4" /> {t('bu_suggest')}</button>
              </div>
              <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-2">
                <Side title={t('bu_spent')} side={v.expense} v={v} onOpen={setOpenRow} onPlan={(a) => setEditing({ kind: 'line', accountId: a })} />
                <Side title={t('bu_received')} side={v.income} v={v} onOpen={setOpenRow} onPlan={(a) => setEditing({ kind: 'line', accountId: a })} income />
              </div>
              <p className="text-xs text-slate-500 dark:text-slate-400">{t('bu_method')}</p>
              <AccountBudgetSheet view={v} row={rows.find((r) => r.account.id === openRow) ?? null} onClose={() => setOpenRow(null)}
                onEditLine={(line) => setEditing({ kind: 'line', line })} onAddLine={(accountId) => setEditing({ kind: 'line', accountId })} />
            </>
          )}
        </>
      )}

      {editing?.kind === 'budget' && (
        <BudgetSheet budget={editing.budget} onClose={() => setEditing(null)} onSaved={(b) => { setEditing(null); refresh(); select(b.id) }} />
      )}
      {editing?.kind === 'line' && v && <LineSheet budget={v.budget} line={editing.line} accountId={editing.accountId} onClose={() => setEditing(null)} />}
      {editing?.kind === 'suggest' && v && <SuggestSheet budget={v.budget} onClose={() => setEditing(null)} />}
    </div>
  )
}

function Progress({ v }: { v: BudgetView }) {
  const { t, locale } = useI18n()
  const text = v.elapsed_days === 0 ? t('bu_not_started', { d: fmtDate(v.budget.start, locale) })
    : v.elapsed_days >= v.days ? t('bu_finished') : t('bu_progress', { d: v.elapsed_days, n: v.days })
  return <span className="text-sm text-slate-500 dark:text-slate-400">{fmtDate(v.budget.start, locale)} – {fmtDate(v.budget.end, locale)} · {text}</span>
}

const pct = (p: number) => `${Math.round(p * 100)} %`

/** Totals, the forecast and the cumulative chart. */
function Overview({ v }: { v: BudgetView }) {
  const { t } = useI18n()
  const [kind, setKind] = useState<'expense' | 'income'>('expense')
  const e = v.expense.total
  const i = v.income.total
  const shown = v[kind]
  const fc = shown.total.forecast
  return (
    <>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Kpi label={t('bu_spent')} value={<Money value={e.actual} />}
          sub={<>{t('bu_of', { v: money(e.planned) })} · {t('bu_to_date', { v: money(e.planned_to_date) })}</>} />
        <Kpi label={t('bu_forecast')} value={<Money value={e.forecast.expected} />}
          sub={<>{t('bu_range', { a: money(e.forecast.low), b: money(e.forecast.high) })} · {t('bu_p_over', { p: pct(e.forecast.p_unfavourable) })}</>} />
        <Kpi label={t('bu_received')} value={<Money value={i.actual} />}
          sub={<>{t('bu_of', { v: money(i.planned) })} · {t('bu_p_short', { p: pct(i.forecast.p_unfavourable) })}</>} />
        <Kpi label={t('bu_unbudgeted')} value={<Money value={e.unbudgeted} />} sub={t('bu_n_accounts', { n: v.expense.unbudgeted.length })} />
      </div>
      <div className="card space-y-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-sm font-semibold">{t('bu_cumulative')}</div>
          <Segmented value={kind} onChange={setKind} options={[{ value: 'expense', label: t('bu_spent') }, { value: 'income', label: t('bu_received') }]} />
        </div>
        <CumulativeChart data={shown.cumulative} />
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-500 dark:text-slate-400">
          <StatusBadge status={shown.total.status} income={kind === 'income'} />
          <span>{t('bu_forecast')} <b className="tnum text-slate-700 dark:text-slate-200">{money(fc.expected)}</b> · {t('bu_range', { a: money(fc.low), b: money(fc.high) })}</span>
          {fc.run_rate != null && <span>{t('bu_run_rate')} {money(fc.run_rate)}</span>}
          <span>{t('bu_last_year')} {money(shown.total.last_year)}</span>
        </div>
      </div>
    </>
  )
}

/** The planned accounts of one side (spending or income), then what is outside the budget. */
function Side({ title, side, v, onOpen, onPlan, income = false }: { title: string; side: BudgetSide; v: BudgetView; onOpen: (accountId: number) => void; onPlan: (accountId: number) => void; income?: boolean }) {
  const { t } = useI18n()
  return (
    <section className="space-y-3">
      <div className="card overflow-hidden">
        <div className="flex items-baseline justify-between gap-2 border-b border-slate-100 px-4 py-3 dark:border-slate-800">
          <h2 className="font-semibold">{title}</h2>
          <span className="text-sm text-slate-500 dark:text-slate-400"><Money value={side.total.budgeted_actual} /> / <Money value={side.total.planned} /></span>
        </div>
        {!side.rows.length ? <Empty>{t('bu_none_planned')}</Empty> : (
          <div className="divide-y divide-slate-100 dark:divide-slate-800">
            {side.rows.map((r) => <RowItem key={r.account.id} r={r} income={income} onOpen={() => onOpen(r.account.id)} />)}
          </div>
        )}
      </div>
      {side.unbudgeted.length > 0 && (
        <div className="card overflow-hidden">
          <div className="border-b border-slate-100 px-4 py-3 dark:border-slate-800">
            <h3 className="text-sm font-semibold">{t('bu_unbudgeted')} <span className="font-normal text-slate-500 dark:text-slate-400">· <Money value={side.total.unbudgeted} /></span></h3>
            {!income && <p className="text-xs text-slate-500 dark:text-slate-400">{t('bu_unbudgeted_help')}</p>}
          </div>
          <div className="divide-y divide-slate-100 dark:divide-slate-800">
            {side.unbudgeted.map((u) => (
              <div key={u.account.id} className="flex items-center gap-3 px-4 py-2 text-sm">
                <AccountLink account={u.account} period={{ start: v.budget.start, end: v.as_of }} className="min-w-0 flex-1 truncate">
                  {u.account.name} <span className="font-mono text-xs text-slate-400">{u.account.code}</span>
                </AccountLink>
                <Money value={u.actual} />
                <button className="btn-ghost px-2 py-1 text-xs" onClick={() => onPlan(u.account.id)}><Plus className="h-3.5 w-3.5" /> {t('bu_plan_it')}</button>
              </div>
            ))}
          </div>
        </div>
      )}
    </section>
  )
}

function RowItem({ r, income, onOpen }: { r: BudgetRow; income: boolean; onOpen: () => void }) {
  const { t } = useI18n()
  return (
    <button className="block w-full space-y-1.5 px-4 py-3 text-left hover:bg-slate-50 dark:hover:bg-slate-800/50" onClick={onOpen}>
      <div className="flex items-center gap-2">
        <span className="min-w-0 flex-1 truncate text-sm font-medium">{r.account.name} <span className="font-mono text-xs font-normal text-slate-400">{r.account.code}</span></span>
        <StatusBadge status={r.status} income={income} />
      </div>
      <PlanBar actual={num(r.actual)} planned={num(r.planned)} toDate={num(r.planned_to_date)} status={r.status} />
      <div className="flex flex-wrap justify-between gap-x-3 text-xs text-slate-500 dark:text-slate-400">
        <span><b className="tnum font-medium text-slate-700 dark:text-slate-200">{money(r.actual)}</b> {t('bu_of', { v: money(r.planned) })}</span>
        <span>{t('bu_expected')} {money(r.forecast.expected)}</span>
      </div>
    </button>
  )
}
