import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, ChevronRight, Clock, FileWarning, GitMerge, Info } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { TxSheet } from '../components/Tx'
import { Badge, Money, PageTitle, Spinner, useToast } from '../components/ui'
import { api } from '../lib/api'
import { cls, fmtDate, num } from '../lib/format'
import { useI18n } from '../lib/i18n'

interface Item {
  transaction_id: number
  line_id: number
  date: string
  description: string
  amount: string
  source: string
  state: string
  duplicate_of?: { entry_id: number; transaction_id: number; date: string; description: string; accounts: string[]; can_merge: boolean }
}

export interface AccountCheck {
  account_id: number
  code: string
  name: string
  kind: string
  first_date: string | null
  last_date: string | null
  days_since: number | null
  stale: boolean
  balance: { date: string; statement: string; books: string; difference: string; lines_complete: boolean } | null
  gaps: { after: string; before: string; missing_amount: string | null }[]
  unbooked: { entry_id: number; date: string; amount: string; description: string }[]
  unbooked_count: number
  unbacked: Item[]
  unbacked_count: number
  waiting: Item[]
  waiting_count: number
}

export interface BooksCheck {
  accounts: AccountCheck[]
  errors: number
  stale: number
  date: string
}

export const useChecks = () => useQuery({ queryKey: ['checks'], queryFn: () => api.get<BooksCheck>('/api/reports/checks') })

export function problems(a: AccountCheck): number {
  return (a.balance && num(a.balance.difference) !== 0 ? 1 : 0) + (a.balance && !a.balance.lines_complete ? 1 : 0)
    + a.gaps.length + a.unbooked_count + a.unbacked_count
}

export function Checks() {
  const { t } = useI18n()
  const q = useChecks()
  const [open, setOpen] = useState<number | null>(null)
  if (!q.data) return <Spinner />
  const d = q.data
  return (
    <div className="space-y-4">
      <PageTitle>{t('nav_checks')}</PageTitle>
      <p className="text-sm text-slate-500">{t('checks_help')}</p>
      <div className={cls('card flex items-center gap-3 p-4 text-sm', d.errors ? 'ring-1 ring-red-200 dark:ring-red-900' : '')}>
        {d.errors ? <AlertTriangle className="h-5 w-5 shrink-0 text-red-600" /> : <CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-600" />}
        <div className="flex-1">
          <div className="font-medium">{d.errors ? t('checks_errors', { n: d.errors }) : t('checks_ok')}</div>
          {d.stale > 0 && <div className="text-slate-500">{t('checks_stale', { n: d.stale })}</div>}
        </div>
      </div>
      {!d.accounts.length && <p className="text-sm text-slate-500">{t('checks_none')}</p>}
      {d.accounts.map((a) => <AccountCard key={a.account_id} a={a} onOpen={setOpen} />)}
      <TxSheet id={open} onClose={() => { setOpen(null); q.refetch() }} />
    </div>
  )
}

function AccountCard({ a, onOpen }: { a: AccountCheck; onOpen: (id: number) => void }) {
  const { t, locale } = useI18n()
  const n = problems(a)
  const diff = a.balance ? num(a.balance.difference) : 0
  const unbackedSum = a.unbacked.reduce((s, i) => s + num(i.amount), 0)
  const explained = a.balance && diff !== 0 && Math.abs(unbackedSum - diff) < 0.005
  return (
    <div className="card overflow-hidden">
      <div className="flex items-start gap-3 p-4">
        <div className="min-w-0 flex-1">
          <Link to={`/transactions?account_id=${a.account_id}`} className="font-medium hover:underline">{a.name} <span className="font-mono text-xs text-slate-400">{a.code}</span></Link>
          <div className={cls('mt-0.5 flex items-center gap-1 text-xs', a.stale ? 'text-amber-700 dark:text-amber-400' : 'text-slate-500')}>
            <Clock className="h-3 w-3" />
            {a.last_date ? t('checks_covered', { from: fmtDate(a.first_date, locale), to: fmtDate(a.last_date, locale), n: a.days_since ?? 0 }) : '—'}
          </div>
        </div>
        {n ? <Badge color="red">{t('checks_n_problems', { n })}</Badge> : <Badge color="green"><CheckCircle2 className="h-3 w-3" /> {t('checks_account_ok')}</Badge>}
      </div>

      <div className="space-y-3 border-t border-slate-100 p-4 text-sm dark:border-slate-800">
        {a.balance ? (
          <div className="grid grid-cols-3 gap-2">
            <div><div className="text-xs text-slate-500">{t('statement_balance')} {fmtDate(a.balance.date, locale)}</div><Money value={a.balance.statement} className="font-medium" /></div>
            <div><div className="text-xs text-slate-500">{t('checks_books')}</div><Money value={a.balance.books} className="font-medium" /></div>
            <div><div className="text-xs text-slate-500">{t('difference')}</div><Money value={a.balance.difference} className={cls('font-medium', diff ? 'text-red-600 dark:text-red-400' : 'text-emerald-700 dark:text-emerald-400')} /></div>
          </div>
        ) : <p className="flex items-center gap-1.5 text-xs text-slate-500"><Info className="h-3.5 w-3.5" /> {t('checks_no_balance')}</p>}
        {explained && <p className="text-xs text-slate-500">{t('checks_explained')}</p>}
        {a.balance && !a.balance.lines_complete && <Problem>{t('checks_lines_incomplete')}</Problem>}
        {a.gaps.map((g) => (
          <Problem key={g.after}>
            {t('checks_gap', { a: fmtDate(g.after, locale), b: fmtDate(g.before, locale) })}
            {g.missing_amount != null && <> · <Money value={g.missing_amount} sign /></>}
          </Problem>
        ))}
        {a.unbooked_count > 0 && <Unbooked a={a} />}
        {a.unbacked_count > 0 && (
          <div className="space-y-2">
            <div className="font-medium text-red-700 dark:text-red-400">{t('checks_unbacked', { n: a.unbacked_count })}</div>
            <p className="text-xs text-slate-500">{t('checks_unbacked_help')}</p>
            {a.unbacked.map((i) => <UnbackedItem key={i.line_id} i={i} onOpen={onOpen} />)}
          </div>
        )}
        {a.waiting_count > 0 && (
          <details className="text-xs text-slate-500">
            <summary className="cursor-pointer">{t('checks_waiting', { n: a.waiting_count })}</summary>
            <div className="mt-1 divide-y divide-slate-100 dark:divide-slate-800">
              {a.waiting.map((i) => (
                <button key={i.line_id} className="flex w-full items-center gap-2 py-1.5 text-left" onClick={() => onOpen(i.transaction_id)}>
                  <span className="w-12 shrink-0">{fmtDate(i.date, locale).slice(0, 5)}</span>
                  <span className="min-w-0 flex-1 truncate text-slate-700 dark:text-slate-300">{i.description}</span>
                  <Money value={i.amount} />
                </button>
              ))}
            </div>
          </details>
        )}
      </div>
    </div>
  )
}

function Problem({ children }: { children: React.ReactNode }) {
  return <p className="flex items-start gap-1.5 text-red-700 dark:text-red-400"><FileWarning className="mt-0.5 h-4 w-4 shrink-0" /><span>{children}</span></p>
}

function useRefresh() {
  const qc = useQueryClient()
  return () => {
    qc.invalidateQueries({ queryKey: ['checks'] })
    qc.invalidateQueries({ queryKey: ['transactions'] })
    qc.invalidateQueries({ queryKey: ['dashboard'] })
  }
}

function Unbooked({ a }: { a: AccountCheck }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const refresh = useRefresh()
  const book = useMutation({ mutationFn: (id: number) => api.post(`/api/bank-entries/${id}/book`), onSuccess: refresh, onError: (e) => toast(String((e as Error).message), 'error') })
  return (
    <div className="space-y-1">
      <div className="font-medium text-red-700 dark:text-red-400">{t('checks_unbooked', { n: a.unbooked_count })}</div>
      {a.unbooked.map((e) => (
        <div key={e.entry_id} className="flex items-center gap-2">
          <span className="w-12 shrink-0 text-xs text-slate-500">{fmtDate(e.date, locale).slice(0, 5)}</span>
          <span className="min-w-0 flex-1 truncate">{e.description}</span>
          <Money value={e.amount} />
          <button className="btn-secondary px-2 py-1 text-xs" disabled={book.isPending} onClick={() => book.mutate(e.entry_id)}>{t('book')}</button>
        </div>
      ))}
    </div>
  )
}

function UnbackedItem({ i, onOpen }: { i: Item; onOpen: (id: number) => void }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const refresh = useRefresh()
  const err = (e: unknown) => toast(String((e as Error).message), 'error')
  const dup = i.duplicate_of
  const merge = useMutation({ mutationFn: () => api.post(`/api/bank-entries/${dup!.entry_id}/link/${i.line_id}`), onSuccess: () => { toast(t('checks_merged')); refresh() }, onError: err })
  const drop = useMutation({ mutationFn: () => api.del(`/api/transactions/${i.transaction_id}${dup ? `?keep=${dup.transaction_id}` : ''}`), onSuccess: () => { toast(t('deleted')); refresh() }, onError: err })
  const off = useMutation({ mutationFn: () => api.put(`/api/transactions/${i.transaction_id}/off-statement`, { value: true }), onSuccess: refresh, onError: err })
  const busy = merge.isPending || drop.isPending || off.isPending
  return (
    <div className="rounded-xl bg-red-50/60 p-3 dark:bg-red-950/30">
      <button className="flex w-full items-center gap-2 text-left" onClick={() => onOpen(i.transaction_id)}>
        <span className="w-12 shrink-0 text-xs text-slate-500">{fmtDate(i.date, locale).slice(0, 5)}</span>
        <span className="min-w-0 flex-1">
          <span className="block truncate">{i.description}</span>
          <span className="text-xs text-slate-500">{t(`source_${i.source}` as 'source_bank')} · #{i.transaction_id}</span>
        </span>
        <Money value={i.amount} className="font-medium" />
        <ChevronRight className="h-4 w-4 shrink-0 text-slate-400" />
      </button>
      {dup && (
        <p className="mt-2 flex items-start gap-1.5 text-xs text-slate-600 dark:text-slate-300">
          <GitMerge className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>{t('checks_dup', { date: fmtDate(dup.date, locale), desc: dup.description, acc: dup.accounts.join(', ') || '—' })}</span>
        </p>
      )}
      <div className="mt-2 flex flex-wrap gap-2">
        {dup?.can_merge && <button className="btn-primary px-2.5 py-1 text-xs" disabled={busy} onClick={() => merge.mutate()} title={t('checks_merge_help')}>{t('checks_merge')}</button>}
        {dup && <button className="btn-secondary px-2.5 py-1 text-xs" disabled={busy} onClick={() => confirm(t('checks_keep_statement_confirm')) && drop.mutate()} title={t('checks_keep_statement_help')}>{t('checks_keep_statement')}</button>}
        {!dup && <button className="btn-secondary px-2.5 py-1 text-xs" disabled={busy} onClick={() => confirm(t('checks_delete_confirm')) && drop.mutate()}>{t('delete')}</button>}
        <button className="btn-ghost px-2.5 py-1 text-xs" disabled={busy} onClick={() => off.mutate()} title={t('checks_off_help')}>{t('checks_off')}</button>
      </div>
    </div>
  )
}
