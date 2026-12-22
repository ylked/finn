import { useMutation, useQuery } from '@tanstack/react-query'
import {
  AlertTriangle, ArrowLeft, Download, CheckCircle2, ChevronLeft, ChevronRight, CircleDashed, FileText, Link2, Lock, LockOpen, Paperclip, Unlink,
} from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { TxSheet } from '../components/Tx'
import { Badge, Money, PageTitle, Segmented, Sheet, Spinner, useToast } from '../components/ui'
import { api, download, qs } from '../lib/api'
import { cls, fmtDate, money, num } from '../lib/format'
import { useRefreshLedger } from '../lib/hooks'
import { useI18n } from '../lib/i18n'
import type { CsvProfile } from '../lib/types'
import { AccountCard, problems, useChecks } from './Checks'

// ------------------------------------------------------------------ types
interface TxBrief { id: number; date: string; description: string; counterparty: string | null; state: string; source: string; off_statement: boolean; accounts: string[]; receipts: number }
interface StmtLine { entry_id: number; date: string; amount: string; description: string; counterparty: string | null; transaction: TxBrief | null; line_id: number | null; standalone: boolean; candidates: (TxBrief & { line_id: number })[] }
interface BookLine extends TxBrief { line_id: number; amount: string; in_transit: boolean; candidates: { entry_id: number; date: string; description: string; booked_as: TxBrief | null }[] }
interface Rec {
  account: { id: number; code: string; name: string; kind: string; type: string; reconciled_until: string | null }
  start: string; end: string; statement_until: string | null; has_balance: boolean; covered_until: string | null
  opening: { statement: string | null; books: string }
  closing: { statement: string | null; books: string | null; difference: string | null; in_transit: string }
  statement: StmtLine[]; books: BookLine[]; todo: number
}
interface Month {
  month: string; start: string; end: string; covered_until: string | null; complete: boolean; lines: number; money_in: string; money_out: string
  unbooked: number; unbacked: number; opening: string | null; closing: string | null; books: string; difference: string | null; in_transit: string
  gaps: { after: string; before: string; missing_amount: string | null }[]; files: { id: number; filename: string; from_date: string; to_date: string; lines: number }[]; reconciled: boolean
}
interface Statements { account_id: number; has_balance: boolean; first_date: string; last_date: string; reconciled_until: string | null; months: Month[] }
interface RegRow { line_id: number; transaction_id: number; date: string; entry_date: string; description: string; counterparty: string | null; source: string; state: string; accounts: string[]; amount: string; balance: string; on_statement: boolean; off_statement: boolean; in_transit: boolean }
interface Register { opening_difference: string; rows: RegRow[]; days: { date: string; statement: string; books: string; difference: string }[]; first_difference: string | null; has_balance: boolean; opening: string }

// ------------------------------------------------------------------ helpers
const err = (toast: ReturnType<typeof useToast>) => (e: unknown) => toast(String((e as Error).message), 'error')

function monthLabel(m: string, locale: string) {
  const [y, mo] = m.split('-').map(Number)
  return new Intl.DateTimeFormat(locale === 'fr' ? 'fr-CH' : 'en-GB', { month: 'long', year: 'numeric' }).format(new Date(y, mo - 1, 1))
}
function shiftMonth(m: string, d: number) {
  const [y, mo] = m.split('-').map(Number)
  const x = new Date(y, mo - 1 + d, 1)
  return `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, '0')}`
}
const thisMonth = () => new Date().toISOString().slice(0, 7)

// ------------------------------------------------------------------ hub
export function ReconcileHub() {
  const { t, locale } = useI18n()
  const q = useChecks()
  const [openTx, setOpenTx] = useState<number | null>(null)
  if (!q.data) return <Spinner />
  const d = q.data
  return (
    <div className="space-y-4">
      <PageTitle>{t('nav_reconcile')}</PageTitle>
      <p className="text-sm text-slate-500 dark:text-slate-400">{t('rec_hub_help')}</p>
      <div className={cls('card flex items-center gap-3 p-4 text-sm', d.errors ? 'ring-1 ring-red-200 dark:ring-red-900' : '')}>
        {d.errors ? <AlertTriangle className="h-5 w-5 shrink-0 text-red-600" /> : <CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-600" />}
        <div className="font-medium">{d.errors ? t('checks_errors', { n: d.errors }) : t('checks_ok')}</div>
      </div>
      {d.integrity.length > 0 && (
        <div className="card p-4 text-sm">
          <div className="font-medium">{t('integrity_title')}</div>
          <p className="mb-2 text-xs text-slate-500 dark:text-slate-400">{t('integrity_help')}</p>
          <div className="divide-y divide-slate-100 dark:divide-slate-800">
            {d.integrity.map((i, k) => (
              <button key={k} className="flex w-full items-start gap-2 py-2 text-left disabled:cursor-default" disabled={!i.transaction_id}
                onClick={() => i.transaction_id && setOpenTx(i.transaction_id)}>
                <AlertTriangle className={cls('mt-0.5 h-4 w-4 shrink-0', i.severity === 'error' ? 'text-red-600' : 'text-amber-500')} />
                <span className="min-w-0 flex-1 break-words">{i.message}</span>
                {i.transaction_id && <ChevronRight className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" />}
              </button>
            ))}
          </div>
        </div>
      )}
      <TxSheet id={openTx} onClose={() => setOpenTx(null)} />
      {!d.accounts.length && <p className="text-sm text-slate-500 dark:text-slate-400">{t('checks_none')}</p>}
      <div className="card divide-y divide-slate-100 overflow-hidden dark:divide-slate-800">
        {d.accounts.map((a) => {
          const n = problems(a)
          return (
            <Link key={a.account_id} to={`/reconcile/${a.account_id}`} className="flex items-center gap-3 px-4 py-3 hover:bg-slate-50 dark:hover:bg-slate-800/50">
              <div className="min-w-0 flex-1">
                <div className="truncate font-medium">{a.name} <span className="font-mono text-xs text-slate-400">{a.code}</span></div>
                <div className={cls('text-xs', a.stale ? 'text-amber-700 dark:text-amber-400' : 'text-slate-500 dark:text-slate-400')}>
                  {t('imported_until', { d: fmtDate(a.last_date, locale) })} · {t('days_ago', { n: a.days_since ?? 0 })}
                  {a.reconciled_until && <> · <Lock className="inline h-3 w-3" /> {fmtDate(a.reconciled_until, locale)}</>}
                </div>
              </div>
              {a.balance && <Money value={a.balance.statement} className="hidden text-sm sm:block" />}
              {n ? <Badge color="red">{t('checks_n_problems', { n })}</Badge> : <Badge color="green">{t('checks_account_ok')}</Badge>}
              <ChevronRight className="h-4 w-4 text-slate-400" />
            </Link>
          )
        })}
      </div>
    </div>
  )
}

// ------------------------------------------------------------------ account workspace
type Tab = 'months' | 'month' | 'register' | 'checks'

export function ReconcileAccount() {
  const { t, locale } = useI18n()
  const { id } = useParams()
  const accountId = Number(id)
  const [sp, setSp] = useSearchParams()
  const tab = (sp.get('tab') as Tab) || 'months'
  const month = sp.get('month') || thisMonth()
  const set = (k: Record<string, string>) => setSp({ ...Object.fromEntries(sp), ...k }, { replace: true })
  const checks = useChecks()
  const st = useQuery({ queryKey: ['reconciliation', 'statements', accountId], queryFn: () => api.get<Statements>(`/api/accounts/${accountId}/statements`) })
  const a = checks.data?.accounts.find((x) => x.account_id === accountId)
  const [openTx, setOpenTx] = useState<number | null>(null)
  const [file, setFile] = useState<number | null>(null)

  return (
    <div className="space-y-4">
      <Link to="/reconcile" className="inline-flex items-center gap-1 text-sm text-slate-500 dark:text-slate-400"><ArrowLeft className="h-4 w-4" /> {t('nav_reconcile')}</Link>
      <PageTitle>{a ? `${a.name}` : '…'}</PageTitle>
      {st.data && <Closing accountId={accountId} until={st.data.reconciled_until} lastDate={st.data.last_date} />}
      <Segmented
        value={tab}
        onChange={(v) => set({ tab: v })}
        options={[
          { value: 'months', label: t('rec_tab_months') },
          { value: 'month', label: t('rec_tab_month') },
          { value: 'register', label: t('rec_tab_register') },
          { value: 'checks', label: t('rec_tab_checks') },
        ]}
      />
      {tab === 'months' && (st.data ? <Months st={st.data} onMonth={(m) => set({ tab: 'month', month: m })} onFile={setFile} /> : <Spinner />)}
      {(tab === 'month' || tab === 'register') && (
        <div className="flex items-center justify-between gap-2">
          <button className="btn-ghost p-2" onClick={() => set({ month: shiftMonth(month, -1) })} aria-label="prev"><ChevronLeft className="h-5 w-5" /></button>
          <div className="font-medium capitalize">{monthLabel(month, locale)}</div>
          <button className="btn-ghost p-2" onClick={() => set({ month: shiftMonth(month, 1) })} aria-label="next"><ChevronRight className="h-5 w-5" /></button>
        </div>
      )}
      {tab === 'month' && <MonthReconcile accountId={accountId} month={month} onOpen={setOpenTx} />}
      {tab === 'register' && <RegisterView accountId={accountId} month={month} onOpen={setOpenTx} />}
      {tab === 'checks' && (a ? <AccountCard a={a} onOpen={setOpenTx} /> : <Spinner />)}
      <TxSheet id={openTx} onClose={() => setOpenTx(null)} />
      <FileSheet id={file} onClose={() => setFile(null)} onOpen={setOpenTx} />
    </div>
  )
}

function Closing({ accountId, until, lastDate }: { accountId: number; until: string | null; lastDate: string }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const refresh = useRefreshLedger()
  const m = useMutation({
    mutationFn: (date: string | null) => api.put(`/api/accounts/${accountId}/reconciled-until`, { date }),
    onSuccess: (_, date) => { toast(date ? t('rec_closed_ok', { d: fmtDate(date, locale) }) : t('rec_reopened')); refresh() },
    onError: err(toast),
  })
  return (
    <div className="card flex flex-wrap items-center gap-3 p-3 text-sm">
      {until ? <Lock className="h-4 w-4 text-emerald-600" /> : <LockOpen className="h-4 w-4 text-slate-400" />}
      <span className="min-w-0 flex-1">{until ? t('rec_closed_until', { d: fmtDate(until, locale) }) : t('rec_not_closed')}</span>
      {lastDate && (!until || until < lastDate) && (
        <button className="btn-primary px-3 py-1.5 text-xs" disabled={m.isPending} onClick={() => m.mutate(lastDate)} title={t('rec_close_help')}>
          {t('rec_close', { d: fmtDate(lastDate, locale) })}
        </button>
      )}
      {until && <button className="btn-ghost px-2 py-1.5 text-xs" disabled={m.isPending} onClick={() => confirm(t('rec_reopen_confirm')) && m.mutate(null)}>{t('rec_reopen')}</button>}
    </div>
  )
}

// ------------------------------------------------------------------ months (statements view)
function Months({ st, onMonth, onFile }: { st: Statements; onMonth: (m: string) => void; onFile: (id: number) => void }) {
  const { t, locale } = useI18n()
  const [openM, setOpenM] = useState<string | null>(null)
  if (!st.months.length) return <p className="text-sm text-slate-500 dark:text-slate-400">{t('checks_none')}</p>
  return (
    <div className="card divide-y divide-slate-100 overflow-hidden dark:divide-slate-800">
      {st.months.map((m) => {
        const todo = m.unbooked + m.unbacked + m.gaps.length + (m.difference != null && num(m.difference) !== 0 ? 1 : 0)
        return (
          <div key={m.month}>
            <div className="flex items-center gap-3 px-4 py-3">
              <button className="min-w-0 flex-1 text-left" onClick={() => onMonth(m.month)}>
                <div className="flex items-center gap-2 font-medium capitalize">
                  {monthLabel(m.month, locale)}
                  {m.reconciled && <Lock className="h-3.5 w-3.5 text-emerald-600" />}
                </div>
                <div className="text-xs text-slate-500 dark:text-slate-400">
                  {m.complete ? t('rec_month_complete') : m.covered_until ? t('rec_month_partial', { d: fmtDate(m.covered_until, locale) }) : t('rec_month_missing')}
                  {' · '}{t('rec_n_lines', { n: m.lines })}
                  {m.closing != null && <> · {t('statement_balance')} <Money value={m.closing} /></>}
                </div>
              </button>
              {todo ? <Badge color="red">{t('checks_n_problems', { n: todo })}</Badge> : m.complete ? <Badge color="green">{t('checks_account_ok')}</Badge> : <Badge color="amber">{t('rec_incomplete')}</Badge>}
              <button className="btn-ghost p-1.5 text-slate-400" onClick={() => setOpenM(openM === m.month ? null : m.month)} aria-label={t('rec_files')}><FileText className="h-4 w-4" /></button>
            </div>
            {openM === m.month && (
              <div className="space-y-1 bg-slate-50 px-4 py-2 text-xs dark:bg-slate-800/40">
                <div className="grid grid-cols-2 gap-2 py-1 sm:grid-cols-4">
                  <span>{t('rec_in')} <Money value={m.money_in} /></span>
                  <span>{t('rec_out')} <Money value={m.money_out} /></span>
                  {m.opening != null && <span>{t('rec_opening')} <Money value={m.opening} /></span>}
                  <span>{t('checks_books')} <Money value={m.books} /></span>
                </div>
                {m.gaps.map((g) => <div key={g.after} className="text-red-600">{t('checks_gap', { a: fmtDate(g.after, locale), b: fmtDate(g.before, locale) })}</div>)}
                <div className="font-medium text-slate-500 dark:text-slate-400">{t('rec_files')}</div>
                {m.files.map((f) => (
                  <button key={f.id} className="flex w-full items-center gap-2 py-1 text-left hover:underline" onClick={() => onFile(f.id)}>
                    <FileText className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                    <span className="min-w-0 flex-1 truncate">{f.filename}</span>
                    <span className="text-slate-500 dark:text-slate-400">{fmtDate(f.from_date, locale)} – {fmtDate(f.to_date, locale)} · {t('rec_n_lines', { n: f.lines })}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

export function FileSheet({ id, onClose, onOpen }: { id: number | null; onClose: () => void; onOpen: (tx: number) => void }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const q = useQuery({
    queryKey: ['imports', 'entries', id],
    queryFn: () => api.get<{ filename: string; kind: string; has_file: boolean; account: string; from_date: string; to_date: string; opening_balance: string | null; closing_balance: string | null; entries: { id: number; date: string; amount: string; description: string; transaction: TxBrief | null }[] }>(`/api/imports/${id}/entries`),
    enabled: !!id,
  })
  const f = q.data
  return (
    <Sheet open={!!id} onClose={onClose} title={f?.filename ?? t('loading')} wide>
      {!f ? <Spinner /> : (
        <div className="space-y-3 text-sm">
          <div className="text-xs text-slate-500 dark:text-slate-400">
            {f.account} · {fmtDate(f.from_date, locale)} – {fmtDate(f.to_date, locale)}
            {f.opening_balance != null && <> · {t('rec_opening')} <Money value={f.opening_balance} /></>}
            {f.closing_balance != null && <> · {t('statement_balance')} <Money value={f.closing_balance} /></>}
          </div>
          {f.kind === 'csv' && <Reread id={id!} onDone={() => q.refetch()} />}
          {f.has_file
            ? <button className="btn-secondary px-2.5 py-1 text-xs" onClick={() => download(`/api/imports/${id}/file`).catch((e) => toast(String((e as Error).message), 'error'))}><Download className="h-3.5 w-3.5" /> {t('imp_download')}</button>
            : <p className="text-xs text-slate-500 dark:text-slate-400">{t('imp_no_file')}</p>}
          <div className="divide-y divide-slate-100 dark:divide-slate-800">
            {f.entries.map((e) => (
              <button key={e.id} className="flex w-full items-center gap-2 py-2 text-left" disabled={!e.transaction} onClick={() => e.transaction && onOpen(e.transaction.id)}>
                <span className="w-12 shrink-0 text-xs text-slate-500 dark:text-slate-400">{fmtDate(e.date, locale).slice(0, 5)}</span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate">{e.description}</span>
                  <span className={cls('block truncate text-xs', e.transaction ? 'text-slate-500 dark:text-slate-400' : 'text-red-600')}>
                    {e.transaction ? `→ ${e.transaction.accounts.join(', ')} · ${t(`state_${e.transaction.state}` as 'state_auto')}` : t('rec_not_booked')}
                  </span>
                </span>
                <Money value={e.amount} sign colored />
              </button>
            ))}
          </div>
        </div>
      )}
    </Sheet>
  )
}

/** Read a CSV import again with a corrected profile (a wrong date column): only dates change. */
function Reread({ id, onDone }: { id: number; onDone: () => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const refresh = useRefreshLedger()
  const profiles = useQuery({ queryKey: ['csv-profiles'], queryFn: () => api.get<CsvProfile[]>('/api/csv-profiles') })
  const [profile, setProfile] = useState<number | null>(null)
  const go = useMutation({
    mutationFn: () => api.post<{ redated: number }>(`/api/imports/${id}/reread`, { profile_id: profile }),
    onSuccess: (r) => { toast(t('imp_reread_done', { n: r.redated })); refresh(); onDone() },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  if (!profiles.data?.length) return null
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs" title={t('imp_reread_help')}>
      <span className="text-slate-500 dark:text-slate-400">{t('imp_reread')}</span>
      <select className="input w-auto py-1 text-xs" value={profile ?? ''} onChange={(e) => setProfile(Number(e.target.value) || null)}>
        <option value="">{t('imp_reread_pick')}</option>
        {profiles.data.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
      </select>
      <button className="btn-secondary px-2.5 py-1 text-xs" disabled={!profile || go.isPending} onClick={() => go.mutate()}>{t('imp_reread_go')}</button>
    </div>
  )
}

// ------------------------------------------------------------------ one month: statement vs books
function MonthReconcile({ accountId, month, onOpen }: { accountId: number; month: string; onOpen: (id: number) => void }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const refresh = useRefreshLedger()
  const q = useQuery({ queryKey: ['reconciliation', 'month', accountId, month], queryFn: () => api.get<Rec>(`/api/reconcile/${accountId}${qs({ month })}`) })
  const [selS, setSelS] = useState<number | null>(null) // statement entry id
  const [selB, setSelB] = useState<number | null>(null) // book line id
  const [showMatched, setShowMatched] = useState(false)
  const done = () => { setSelS(null); setSelB(null); refresh(); q.refetch() }
  const link = useMutation({ mutationFn: ({ entry, line }: { entry: number; line: number }) => api.post(`/api/bank-entries/${entry}/link/${line}`), onSuccess: () => { toast(t('rec_matched')); done() }, onError: err(toast) })
  const book = useMutation({ mutationFn: (entry: number) => api.post(`/api/bank-entries/${entry}/book`), onSuccess: done, onError: err(toast) })
  const unmatch = useMutation({ mutationFn: (entry: number) => api.post('/api/reconcile/unmatch', { entry_id: entry }), onSuccess: done, onError: err(toast) })
  const off = useMutation({ mutationFn: ({ id, value }: { id: number; value: boolean }) => api.put(`/api/transactions/${id}/off-statement`, { value }), onSuccess: done, onError: err(toast) })
  const busy = link.isPending || book.isPending || unmatch.isPending || off.isPending

  if (!q.data) return <Spinner />
  const r = q.data
  const unmatchedS = r.statement.filter((s) => !s.transaction)
  const matchedS = r.statement.filter((s) => s.transaction)
  const openBooks = r.books.filter((b) => !b.off_statement)
  const offBooks = r.books.filter((b) => b.off_statement)
  const s = r.statement.find((x) => x.entry_id === selS)
  const b = r.books.find((x) => x.line_id === selB)
  const canPair = s && b && Math.abs(num(s.amount) - num(b.amount)) < 0.005
  const diff = r.closing.difference != null ? num(r.closing.difference) : null
  const carried = r.opening.statement != null ? num(r.opening.books) - num(r.opening.statement) : 0
  const locked = r.account.reconciled_until && r.account.reconciled_until >= r.end

  return (
    <div className="space-y-4">
      {/* balances */}
      <div className="card grid grid-cols-2 gap-3 p-4 text-sm md:grid-cols-4">
        <Stat label={t('rec_opening')} v={r.opening.statement ?? r.opening.books} />
        <Stat label={t('rec_stmt_closing', { d: fmtDate(r.statement_until, locale) })} v={r.closing.statement} />
        <Stat label={t('checks_books')} v={r.closing.books} />
        <div>
          <div className="text-xs text-slate-500 dark:text-slate-400">{t('difference')}</div>
          {diff == null ? <span className="text-slate-400">—</span> : <Money value={diff} className={cls('font-semibold', diff ? 'text-red-600' : 'text-emerald-700 dark:text-emerald-400')} />}
        </div>
        <div className="col-span-2 text-xs text-slate-500 dark:text-slate-400 md:col-span-4">
          {locked ? <><Lock className="inline h-3 w-3" /> {t('rec_month_locked')}</>
            : r.todo ? t('rec_todo', { n: r.todo }) : <span className="text-emerald-700 dark:text-emerald-400">{t('rec_month_ok')}</span>}
          {r.covered_until && r.statement_until && r.covered_until < r.statement_until && <> · <span className="text-red-600">{t('rec_month_partial', { d: fmtDate(r.covered_until, locale) })}</span></>}
          {!r.statement_until && <> · {t('rec_month_missing')}</>}
          {num(r.closing.in_transit) !== 0 && <> · {t('rec_in_transit_total', { v: money(r.closing.in_transit) })}</>}
          {Math.abs(carried) > 0.005 && <> · <span className="text-amber-700 dark:text-amber-400">{t('rec_carried', { v: money(carried) })}</span></>}
        </div>
      </div>

      {/* manual pairing bar */}
      {(selS || selB) && (
        <div className="card sticky top-2 z-10 flex flex-wrap items-center gap-2 p-3 text-sm ring-2 ring-brand-500">
          <span className="min-w-0 flex-1">
            {s ? <><b>{t('rec_statement')}</b> {fmtDate(s.date, locale)} <Money value={s.amount} /></> : t('rec_pick_statement')}
            {' ↔ '}
            {b ? <><b>{t('checks_books')}</b> {fmtDate(b.date, locale)} <Money value={b.amount} /></> : t('rec_pick_book')}
          </span>
          {s && b && !canPair && <span className="text-xs text-red-600">{t('rec_amounts_differ')}</span>}
          <button className="btn-primary px-3 py-1.5 text-xs" disabled={!canPair || busy} onClick={() => link.mutate({ entry: s!.entry_id, line: b!.line_id })}>{t('rec_match')}</button>
          <button className="btn-ghost px-2 py-1.5 text-xs" onClick={() => { setSelS(null); setSelB(null) }}>{t('cancel')}</button>
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        {/* statement side */}
        <section className="space-y-2">
          <h2 className="text-sm font-semibold">{t('rec_statement_side')} <span className="font-normal text-slate-500 dark:text-slate-400">({r.statement.length})</span></h2>
          {!unmatchedS.length ? <p className="card p-3 text-sm text-emerald-700 dark:text-emerald-400"><CheckCircle2 className="mr-1 inline h-4 w-4" />{t('rec_all_booked')}</p> : (
            <div className="space-y-2">
              {unmatchedS.map((x) => (
                <Row key={x.entry_id} selected={selS === x.entry_id} tone="red" onSelect={() => setSelS(selS === x.entry_id ? null : x.entry_id)}
                  date={x.date} title={x.description} sub={t('rec_not_booked')} amount={x.amount}>
                  {x.candidates.map((c) => (
                    <button key={c.line_id} className="btn-primary px-2.5 py-1 text-xs" disabled={busy || !!locked} onClick={() => link.mutate({ entry: x.entry_id, line: c.line_id })}>
                      <Link2 className="h-3.5 w-3.5" /> {t('rec_match_with', { d: fmtDate(c.date, locale), desc: c.description })}
                    </button>
                  ))}
                  <button className="btn-secondary px-2.5 py-1 text-xs" disabled={busy || !!locked} onClick={() => book.mutate(x.entry_id)} title={t('rec_book_help')}>{t('book')}</button>
                </Row>
              ))}
            </div>
          )}
          <button className="text-xs font-medium text-brand-700 hover:underline dark:text-brand-300" onClick={() => setShowMatched((v) => !v)}>
            {showMatched ? t('rec_hide_matched') : t('rec_show_matched', { n: matchedS.length })}
          </button>
          {showMatched && (
            <div className="card divide-y divide-slate-100 overflow-hidden dark:divide-slate-800">
              {matchedS.map((x) => (
                <div key={x.entry_id} className={cls('flex items-center gap-2 px-3 py-2 text-sm', selS === x.entry_id && 'bg-brand-50 dark:bg-brand-900/30')}>
                  <button className="flex min-w-0 flex-1 items-center gap-2 text-left" onClick={() => onOpen(x.transaction!.id)}>
                    <span className="w-12 shrink-0 text-xs text-slate-500 dark:text-slate-400">{fmtDate(x.date, locale).slice(0, 5)}</span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate">{x.description}</span>
                      <span className="block truncate text-xs text-slate-500 dark:text-slate-400">
                        → {x.transaction!.accounts.join(', ') || '—'}
                        {x.transaction!.state !== 'confirmed' && ` · ${t(`state_${x.transaction!.state}` as 'state_auto')}`}
                        {!x.standalone && ` · ${t('rec_matched_to', { id: x.transaction!.id })}`}
                      </span>
                    </span>
                    {x.transaction!.receipts > 0 && <Paperclip className="h-3 w-3 shrink-0 text-slate-400" />}
                    <Money value={x.amount} />
                  </button>
                  {!x.standalone && !locked && (
                    <button className="btn-ghost p-1.5 text-slate-400" title={t('rec_unmatch')} disabled={busy} onClick={() => confirm(t('rec_unmatch_confirm')) && unmatch.mutate(x.entry_id)}><Unlink className="h-4 w-4" /></button>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>

        {/* books side */}
        <section className="space-y-2">
          <h2 className="text-sm font-semibold">{t('rec_books_side')} <span className="font-normal text-slate-500 dark:text-slate-400">({openBooks.length})</span></h2>
          <p className="text-xs text-slate-500 dark:text-slate-400">{t('rec_books_help')}</p>
          {!openBooks.length ? <p className="card p-3 text-sm text-emerald-700 dark:text-emerald-400"><CheckCircle2 className="mr-1 inline h-4 w-4" />{t('rec_books_none')}</p> : (
            <div className="space-y-2">
              {openBooks.map((x) => {
                const future = r.statement_until && x.date > r.statement_until
                const waiting = future || x.in_transit
                return (
                  <Row key={x.line_id} selected={selB === x.line_id} tone={waiting ? 'gray' : 'red'} onSelect={() => setSelB(selB === x.line_id ? null : x.line_id)}
                    date={x.date} title={x.description} amount={x.amount} onOpen={() => onOpen(x.id)}
                    sub={`${t(`source_${x.source}` as 'source_bank')} · ${x.accounts.join(', ') || '—'}${future ? ` · ${t('rec_waiting')}` : x.in_transit ? ` · ${t('rec_in_transit')}` : ''}`}>
                    {x.candidates.map((c) => (
                      <button key={c.entry_id} className="btn-primary px-2.5 py-1 text-xs" disabled={busy || !!locked} title={c.booked_as ? t('checks_merge_help') : undefined}
                        onClick={() => link.mutate({ entry: c.entry_id, line: x.line_id })}>
                        <Link2 className="h-3.5 w-3.5" /> {t(c.booked_as ? 'rec_merge_with' : 'rec_match_with', { d: fmtDate(c.date, locale), desc: c.description })}
                      </button>
                    ))}
                    <button className="btn-ghost px-2.5 py-1 text-xs" disabled={busy || !!locked} onClick={() => off.mutate({ id: x.id, value: true })} title={t('checks_off_help')}>{t('checks_off')}</button>
                  </Row>
                )
              })}
            </div>
          )}
          {offBooks.length > 0 && (
            <details className="text-xs text-slate-500 dark:text-slate-400">
              <summary className="cursor-pointer">{t('rec_off_list', { n: offBooks.length })}</summary>
              {offBooks.map((x) => (
                <div key={x.line_id} className="flex items-center gap-2 py-1.5">
                  <button className="min-w-0 flex-1 truncate text-left" onClick={() => onOpen(x.id)}>{fmtDate(x.date, locale)} · {x.description}</button>
                  <Money value={x.amount} />
                  <button className="underline" disabled={busy || !!locked} onClick={() => off.mutate({ id: x.id, value: false })}>{t('rec_back_on')}</button>
                </div>
              ))}
            </details>
          )}
        </section>
      </div>
    </div>
  )
}

function Stat({ label, v }: { label: string; v: string | null | undefined }) {
  return <div><div className="text-xs text-slate-500 dark:text-slate-400">{label}</div>{v == null ? <span className="text-slate-400">—</span> : <Money value={v} className="font-semibold" />}</div>
}

function Row({ selected, tone, onSelect, onOpen, date, title, sub, amount, children }: {
  selected: boolean; tone: 'red' | 'gray'; onSelect: () => void; onOpen?: () => void; date: string; title: string; sub: string; amount: string; children?: ReactNode
}) {
  const { t, locale } = useI18n()
  return (
    <div className={cls('rounded-xl p-3 text-sm ring-1', selected ? 'bg-brand-50 ring-brand-500 dark:bg-brand-900/30' : tone === 'red' ? 'bg-red-50/60 ring-red-100 dark:bg-red-950/30 dark:ring-red-900/50' : 'bg-white ring-slate-200 dark:bg-slate-900 dark:ring-slate-800')}>
      <div className="flex items-center gap-2">
        <input type="checkbox" className="h-4 w-4 accent-brand-700" checked={selected} onChange={onSelect} aria-label={t('select')} />
        <button className="flex min-w-0 flex-1 items-center gap-2 text-left" onClick={onOpen ?? onSelect}>
          <span className="w-12 shrink-0 text-xs text-slate-500 dark:text-slate-400">{fmtDate(date, locale).slice(0, 5)}</span>
          <span className="min-w-0 flex-1">
            <span className="block truncate">{title}</span>
            <span className="block truncate text-xs text-slate-500 dark:text-slate-400">{sub}</span>
          </span>
          <Money value={amount} className="font-medium" />
        </button>
      </div>
      {children && <div className="mt-2 flex flex-wrap gap-2 pl-6">{children}</div>}
    </div>
  )
}

// ------------------------------------------------------------------ register
function RegisterView({ accountId, month, onOpen }: { accountId: number; month: string; onOpen: (id: number) => void }) {
  const { t, locale } = useI18n()
  const [y, m] = month.split('-').map(Number)
  const start = `${month}-01`
  const end = `${month}-${String(new Date(y, m, 0).getDate()).padStart(2, '0')}`
  const q = useQuery({ queryKey: ['reconciliation', 'register', accountId, month], queryFn: () => api.get<Register>(`/api/accounts/${accountId}/register${qs({ start, end })}`) })
  if (!q.data) return <Spinner />
  const r = q.data
  const days = new Map(r.days.map((d) => [d.date, d]))
  // the last row of each day carries that day's statement balance
  const lastOfDay = new Set<number>()
  r.rows.forEach((row, i) => { if (r.rows[i + 1]?.date !== row.date) lastOfDay.add(row.line_id) })
  return (
    <div className="space-y-3">
      {r.has_balance && num(r.opening_difference) !== 0 && (
        <p className="card flex items-center gap-2 p-3 text-sm text-amber-800 ring-1 ring-amber-200 dark:text-amber-300 dark:ring-amber-900"><AlertTriangle className="h-4 w-4" />{t('reg_carried', { v: money(r.opening_difference) })}</p>
      )}
      {r.has_balance && (r.first_difference
        ? <p className="card flex items-center gap-2 p-3 text-sm text-red-700 ring-1 ring-red-200 dark:text-red-400 dark:ring-red-900"><AlertTriangle className="h-4 w-4" />{t('reg_first_diff', { d: fmtDate(r.first_difference, locale) })}</p>
        : num(r.opening_difference) === 0 && <p className="card flex items-center gap-2 p-3 text-sm text-emerald-700 dark:text-emerald-400"><CheckCircle2 className="h-4 w-4" />{t('reg_all_agree')}</p>)}
      <p className="text-xs text-slate-500 dark:text-slate-400">{t('reg_help')}</p>
      <div className="card overflow-x-auto">
        <table className="w-full min-w-[640px] text-sm">
          <thead className="text-left text-xs text-slate-500 dark:text-slate-400">
            <tr className="border-b border-slate-100 dark:border-slate-800">
              <th className="px-3 py-2">{t('date')}</th><th className="px-3 py-2">{t('description')}</th>
              <th className="px-3 py-2 text-right">{t('amount')}</th><th className="px-3 py-2 text-right">{t('checks_books')}</th>
              {r.has_balance && <th className="px-3 py-2 text-right">{t('rec_statement')}</th>}
            </tr>
          </thead>
          <tbody>
            <tr className="text-xs text-slate-500 dark:text-slate-400"><td className="px-3 py-1.5" colSpan={3}>{t('rec_opening')}</td><td className="px-3 py-1.5 text-right"><Money value={r.opening} /></td>{r.has_balance && <td />}</tr>
            {r.rows.map((row) => {
              const day = lastOfDay.has(row.line_id) ? days.get(row.date) : undefined
              const bad = day && num(day.difference) !== 0
              return (
                <tr key={row.line_id} className={cls('border-t border-slate-50 hover:bg-slate-50 dark:border-slate-800/60 dark:hover:bg-slate-800/40', r.first_difference === row.date && 'bg-red-50 dark:bg-red-950/30')}>
                  <td className="whitespace-nowrap px-3 py-1.5 text-xs text-slate-500 dark:text-slate-400" title={row.entry_date !== row.date ? `${t('rec_entry_date')} ${fmtDate(row.entry_date, locale)}` : undefined}>{fmtDate(row.date, locale)}</td>
                  <td className="max-w-[18rem] px-3 py-1.5">
                    <button className="block w-full truncate text-left hover:underline" onClick={() => onOpen(row.transaction_id)}>{row.counterparty || row.description}</button>
                    <span className="flex items-center gap-1 truncate text-xs text-slate-500 dark:text-slate-400">
                      {row.on_statement ? <Link2 className="h-3 w-3 text-sky-600" /> : row.off_statement || row.in_transit ? <CircleDashed className="h-3 w-3" /> : row.source !== 'opening' ? <AlertTriangle className="h-3 w-3 text-red-500" /> : null}
                      {row.accounts.join(', ')}
                    </span>
                  </td>
                  <td className="whitespace-nowrap px-3 py-1.5 text-right"><Money value={row.amount} sign colored /></td>
                  <td className="whitespace-nowrap px-3 py-1.5 text-right font-medium"><Money value={row.balance} /></td>
                  {r.has_balance && <td className={cls('whitespace-nowrap px-3 py-1.5 text-right', bad ? 'font-semibold text-red-600' : 'text-slate-500 dark:text-slate-400')}>{day ? <Money value={day.statement} /> : ''}</td>}
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}
