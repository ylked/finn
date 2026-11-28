import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, CheckCircle2, FilePlus2, FileText, Link2, List, Mail, Sparkles, Unlink, UserPlus } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { ContactCard, ContactSheet, useContacts } from '../components/Contact'
import { InvoiceStatus, NewSentInvoiceSheet } from '../components/Invoice'
import { TxSheet } from '../components/Tx'
import { Badge, Empty, Money, PageTitle, Spinner, useToast } from '../components/ui'
import { api } from '../lib/api'
import { cls, fmtDate, money, num } from '../lib/format'
import { useI18n } from '../lib/i18n'
import type { Contact, OpenItems, OpenItemsOverview, OpenLine, OpenMatch } from '../lib/types'

/** People (and organisations, suppliers): who owes what, item by item, and what settled each item. */
export function OpenItemsPage() {
  const { t } = useI18n()
  const [sp, setSp] = useSearchParams()
  const id = sp.get('account') ? Number(sp.get('account')) : null
  const q = useQuery({ queryKey: ['open-items'], queryFn: () => api.get<OpenItemsOverview>('/api/open-items') })
  const contacts = useContacts()
  const [creating, setCreating] = useState(false)
  const [showAll, setShowAll] = useState(false)
  const select = (v: number | null) => { const n = new URLSearchParams(sp); if (v == null) n.delete('account'); else n.set('account', String(v)); setSp(n) }

  if (id != null) return <AccountItems id={id} onBack={() => select(null)} />
  const open = new Map((q.data?.accounts ?? []).map((a) => [a.account_id, a]))
  // people first by what is at stake; without a balance, only the active ones (or all on demand)
  const rows = (kind: Contact['kind']) => (contacts.data ?? [])
    .filter((c) => c.kind === kind && (showAll || num(c.balance) !== 0 || (open.get(c.account.id)?.open_lines ?? 0) > 0 || c.account.is_active))
    .sort((a, b) => Math.abs(num(b.balance)) - Math.abs(num(a.balance)) || a.name.localeCompare(b.name))
  const people = rows('person')
  const orgs = rows('organisation')
  const suppliers = (q.data?.accounts ?? []).filter((a) => a.kind === 'payable')
  const row = (key: number, name: string, code: string, v: number, n: number, extra?: ReactNode) => (
    <button key={key} className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-slate-50 dark:hover:bg-slate-800/50" onClick={() => select(key)}>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1.5 truncate text-sm font-medium">{name} <span className="font-mono text-xs font-normal text-slate-400">{code}</span>{extra}</div>
        <div className="text-xs text-slate-500 dark:text-slate-400">
          {v > 0 ? t('oi_owes_me') : v < 0 ? t('oi_i_owe_them') : t('oi_settled_up')}
          {n > 0 && <> · {t('oi_n_open', { n })}</>}
        </div>
      </div>
      <Money value={Math.abs(v)} className={cls('text-sm font-medium', v > 0 ? 'text-emerald-700 dark:text-emerald-400' : v < 0 ? 'text-red-600 dark:text-red-400' : 'text-slate-400')} />
    </button>
  )
  const contactRow = (c: Contact) => row(c.account.id, c.name, c.account.code, num(c.balance), open.get(c.account.id)?.open_lines ?? 0,
    <>{c.email && <Mail className="h-3 w-3 text-slate-400" aria-label={c.email} />}{c.share_url && <Link2 className="h-3 w-3 text-slate-400" aria-label={t('ct_share_active')} />}</>)
  return (
    <div className="space-y-4">
      <PageTitle actions={<button className="btn-secondary" onClick={() => setCreating(true)}><UserPlus className="h-4 w-4" /> {t('ct_new')}</button>}>{t('nav_open_items')}</PageTitle>
      <p className="text-sm text-slate-500 dark:text-slate-400">{t('oi_help')}</p>
      {q.isLoading || !q.data || !contacts.data ? <Spinner /> : (
        <>
          <div className="grid grid-cols-2 gap-3">
            <div className="card p-3 md:p-4"><div className="text-xs text-slate-500 dark:text-slate-400">{t('oi_owed_to_me')}</div><Money value={q.data.owed_to_me} className="text-lg font-semibold text-emerald-700 dark:text-emerald-400 md:text-xl" /></div>
            <div className="card p-3 md:p-4"><div className="text-xs text-slate-500 dark:text-slate-400">{t('oi_i_owe')}</div><Money value={q.data.i_owe} className="text-lg font-semibold text-red-600 dark:text-red-400 md:text-xl" /></div>
          </div>
          <section className="space-y-2">
            <h2 className="text-sm font-semibold">{t('ct_people')} <span className="font-normal text-slate-500 dark:text-slate-400">({people.length})</span></h2>
            {!people.length ? <Empty>{t('oi_none')}</Empty> : <div className="card divide-y divide-slate-100 overflow-hidden dark:divide-slate-800">{people.map(contactRow)}</div>}
          </section>
          {orgs.length > 0 && (
            <section className="space-y-2">
              <h2 className="text-sm font-semibold">{t('ct_organisations')}</h2>
              <div className="card divide-y divide-slate-100 overflow-hidden dark:divide-slate-800">{orgs.map(contactRow)}</div>
            </section>
          )}
          {suppliers.length > 0 && (
            <section className="space-y-2">
              <h2 className="text-sm font-semibold">{t('ct_suppliers')}</h2>
              <div className="card divide-y divide-slate-100 overflow-hidden dark:divide-slate-800">{suppliers.map((a) => row(a.account_id, a.name, a.code, num(a.owed_to_me), a.open_lines))}</div>
            </section>
          )}
          {!showAll && (contacts.data ?? []).some((c) => !c.account.is_active) && <button className="btn-ghost text-sm" onClick={() => setShowAll(true)}>{t('ct_show_inactive')}</button>}
        </>
      )}
      <ContactSheet open={creating} onClose={() => setCreating(false)} onSaved={(c) => select(c.account.id)} />
    </div>
  )
}

function AccountItems({ id, onBack }: { id: number; onBack: () => void }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['open-items', id], queryFn: () => api.get<OpenItems>(`/api/open-items/${id}`) })
  const [sel, setSel] = useState<Set<number>>(new Set())
  const [openTx, setOpenTx] = useState<number | null>(null)
  const [invoicing, setInvoicing] = useState<number[] | null>(null)
  const nav = useNavigate()
  const done = () => { setSel(new Set()); qc.invalidateQueries({ queryKey: ['open-items'] }); qc.invalidateQueries({ queryKey: ['transactions'] }) }
  const err = (e: unknown) => toast(String((e as Error).message), 'error')
  const match = useMutation({ mutationFn: (ids: number[]) => api.post('/api/open-items/match', { line_ids: ids }), onSuccess: () => { toast(t('oi_matched')); done() }, onError: err })
  const unmatch = useMutation({ mutationFn: (mid: number) => api.del(`/api/open-items/match/${mid}`), onSuccess: done, onError: err })
  if (!q.data) return <Spinner />
  const d = q.data
  const bal = num(d.balance)
  const lines = [...d.open, ...d.partial.flatMap((m) => m.lines)]
  const picked = lines.filter((l) => sel.has(l.line_id))
  const pickedSum = picked.reduce((s, l) => s + num(l.amount), 0)
  const canMatch = picked.some((l) => num(l.amount) > 0) && picked.some((l) => num(l.amount) < 0)
  // what they owe can be invoiced to them (not on a debt account, not lines already in a match)
  const owedSign = d.account.type === 'liability' ? -1 : 1
  const canInvoice = d.account.kind === 'receivable' && picked.length > 0 && picked.every((l) => num(l.amount) * owedSign > 0 && d.open.some((o) => o.line_id === l.line_id))
  const toggle = (lid: number) => setSel((s) => { const n = new Set(s); if (n.has(lid)) n.delete(lid); else n.add(lid); return n })
  const busy = match.isPending || unmatch.isPending

  return (
    <div className="space-y-4 pb-20">
      <button className="inline-flex items-center gap-1 text-sm text-slate-500 dark:text-slate-400" onClick={onBack}><ArrowLeft className="h-4 w-4" /> {t('nav_open_items')}</button>
      <PageTitle actions={<Link to={`/transactions?account_id=${d.account.id}`} className="btn-secondary text-sm"><List className="h-4 w-4" /> {t('transactions')}</Link>}>
        {d.account.name} <span className="font-mono text-sm font-normal text-slate-400">{d.account.code}</span>
      </PageTitle>
      <div className="card flex items-center gap-3 p-4">
        <div className="flex-1 text-sm text-slate-500 dark:text-slate-400">{bal > 0 ? t('oi_owes_me') : bal < 0 ? t('oi_i_owe_them') : t('oi_settled_up')}</div>
        <Money value={Math.abs(bal)} className={cls('text-xl font-semibold', bal > 0 ? 'text-emerald-700 dark:text-emerald-400' : bal < 0 ? 'text-red-600 dark:text-red-400' : '')} />
      </div>
      <p className="text-xs text-slate-500 dark:text-slate-400">{t('oi_sign_help')}</p>
      {d.account.kind === 'receivable' && <ContactCard accountId={d.account.id} />}

      {d.suggestions.length > 0 && (
        <section className="space-y-2">
          <h2 className="flex items-center gap-1.5 text-sm font-semibold"><Sparkles className="h-4 w-4 text-violet-500" /> {t('oi_suggestions')}</h2>
          {d.suggestions.map((s) => (
            <div key={s.line_ids.join('-')} className="card space-y-1 p-3">
              {s.lines.map((l) => <LineRow key={l.line_id} l={l} onOpen={setOpenTx} />)}
              <button className="btn-primary w-full text-sm" disabled={busy} onClick={() => match.mutate(s.line_ids)}><Link2 className="h-4 w-4" /> {t('oi_match')}</button>
            </div>
          ))}
        </section>
      )}

      <section className="space-y-2">
        <h2 className="text-sm font-semibold">{t('oi_open')} <span className="font-normal text-slate-500 dark:text-slate-400">({d.open.length})</span></h2>
        {!d.open.length ? <p className="card p-3 text-sm text-emerald-700 dark:text-emerald-400"><CheckCircle2 className="mr-1 inline h-4 w-4" />{t('oi_nothing_open')}</p> : (
          <div className="card divide-y divide-slate-100 overflow-hidden dark:divide-slate-800">
            {d.open.map((l) => <LineRow key={l.line_id} l={l} onOpen={setOpenTx} selected={sel.has(l.line_id)} onSelect={() => toggle(l.line_id)} />)}
          </div>
        )}
        {d.open.length > 0 && <p className="text-xs text-slate-500 dark:text-slate-400">{t('oi_select_help')}</p>}
      </section>

      {d.partial.length > 0 && (
        <section className="space-y-2">
          <h2 className="text-sm font-semibold">{t('oi_partial')}</h2>
          {d.partial.map((m) => <MatchCard key={m.match_id} m={m} onOpen={setOpenTx} busy={busy} onUnmatch={() => unmatch.mutate(m.match_id)}
            sel={sel} toggle={toggle} />)}
        </section>
      )}

      {d.invoices.length > 0 && (
        <section className="space-y-2">
          <h2 className="text-sm font-semibold">{t('nav_invoices')}</h2>
          <div className="card divide-y divide-slate-100 overflow-hidden dark:divide-slate-800">
            {d.invoices.map((i) => (
              <Link key={i.invoice_id} to={`/invoices?dir=${i.direction}&open=${i.invoice_id}`} className="flex items-center gap-3 px-3 py-2.5 text-sm hover:bg-slate-50 dark:hover:bg-slate-800/50">
                <FileText className="h-4 w-4 shrink-0 text-slate-400" />
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium">{t('invoice')} {i.number ?? ''} {i.name && <span className="font-normal text-slate-500 dark:text-slate-400">· {i.name}</span>}</div>
                  <div className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
                    <InvoiceStatus inv={{ status: i.status, overdue: i.overdue, reading: false, days_left: null, direction: i.direction }} />
                    {i.issue_date && fmtDate(i.issue_date, locale)} · {t('oi_n_payments', { n: Math.max(0, i.lines.length - 1) })}
                  </div>
                </div>
                <div className="text-right">
                  <Money value={i.amount} className="font-medium" />
                  {num(i.open) !== 0 && i.status !== 'draft' && <div className="text-xs text-slate-500 dark:text-slate-400">{t('inv_remaining')} {money(i.open)}</div>}
                </div>
              </Link>
            ))}
          </div>
        </section>
      )}

      {d.settled.length > 0 && (
        <details className="space-y-2">
          <summary className="cursor-pointer text-sm font-semibold">{t('oi_settled', { n: d.settled.length })}</summary>
          <div className="mt-2 space-y-2">
            {d.settled.map((m) => <MatchCard key={m.match_id} m={m} onOpen={setOpenTx} busy={busy} onUnmatch={() => confirm(t('oi_unmatch_confirm')) && unmatch.mutate(m.match_id)} />)}
          </div>
        </details>
      )}

      {picked.length > 0 && (
        <div className="card sticky bottom-20 z-10 flex flex-wrap items-center gap-2 p-3 text-sm ring-2 ring-brand-500 md:bottom-4">
          <span className="min-w-0 flex-1">{t('oi_selected', { n: picked.length })} · {t('oi_left')} <Money value={pickedSum} className="font-semibold" /></span>
          {canInvoice
            ? <button className="btn-primary px-3 py-1.5 text-xs" onClick={() => setInvoicing(picked.map((l) => l.line_id))}><FilePlus2 className="h-3.5 w-3.5" /> {t('oi_invoice')}</button>
            : <button className="btn-primary px-3 py-1.5 text-xs" disabled={!canMatch || busy} onClick={() => match.mutate(picked.map((l) => l.line_id))}><Link2 className="h-3.5 w-3.5" /> {t('oi_match')}</button>}
          <button className="btn-ghost px-2 py-1.5 text-xs" onClick={() => setSel(new Set())}>{t('cancel')}</button>
        </div>
      )}
      <TxSheet id={openTx} onClose={() => { setOpenTx(null); done() }} />
      <NewSentInvoiceSheet open={invoicing != null} initial={invoicing ? { party: id, lineIds: invoicing } : null}
        onClose={() => setInvoicing(null)} onCreated={(iid) => { setInvoicing(null); done(); nav(`/invoices?dir=out&open=${iid}`) }} />
    </div>
  )
}

function MatchCard({ m, onOpen, busy, onUnmatch, sel, toggle }: { m: OpenMatch; onOpen: (id: number) => void; busy: boolean; onUnmatch: () => void; sel?: Set<number>; toggle?: (id: number) => void }) {
  const { t, locale } = useI18n()
  return (
    <div className="card space-y-1 p-3">
      <div className="flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400">
        {m.closed ? <Badge color="green"><CheckCircle2 className="h-3 w-3" /> {t('oi_closed')}</Badge> : <Badge color="amber">{t('oi_left')} {money(m.open)}</Badge>}
        <span className="flex-1">{fmtDate(m.date, locale)}</span>
        <button className="btn-ghost p-1.5" title={t('oi_unmatch')} aria-label={t('oi_unmatch')} disabled={busy} onClick={onUnmatch}><Unlink className="h-4 w-4" /></button>
      </div>
      {m.lines.map((l) => <LineRow key={l.line_id} l={l} onOpen={onOpen} selected={sel?.has(l.line_id)} onSelect={toggle && !m.closed ? () => toggle(l.line_id) : undefined} />)}
      {!m.closed && toggle && <p className="text-xs text-slate-500 dark:text-slate-400">{t('oi_partial_help')}</p>}
    </div>
  )
}

function LineRow({ l, onOpen, selected, onSelect }: { l: OpenLine; onOpen: (id: number) => void; selected?: boolean; onSelect?: () => void }) {
  const { locale } = useI18n()
  return (
    <div className={cls('flex items-center gap-2 px-3 py-2 text-sm', selected && 'bg-brand-50 dark:bg-brand-950/40')}>
      {onSelect && <input type="checkbox" className="accent-brand-700" checked={!!selected} onChange={onSelect} aria-label={l.description} />}
      <button className="flex min-w-0 flex-1 items-center gap-2 text-left" onClick={() => onOpen(l.transaction_id)}>
        <span className="w-12 shrink-0 text-xs text-slate-500 dark:text-slate-400">{fmtDate(l.date, locale).slice(0, 5)}</span>
        <span className="min-w-0 flex-1 truncate">{l.description}{l.memo && <span className="text-slate-500 dark:text-slate-400"> · {l.memo}</span>}</span>
      </button>
      <Money value={l.amount} sign className="text-sm" />
    </div>
  )
}
