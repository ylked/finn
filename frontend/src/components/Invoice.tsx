import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Banknote, CalendarClock, CheckCircle2, Mail, Download, ExternalLink, FileText, Link2, RefreshCw, Trash2, Unlink, UserPlus } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, qs } from '../lib/api'
import { fmtDate, money, num, today } from '../lib/format'
import { useAccounts, useRefreshLedger } from '../lib/hooks'
import { useI18n } from '../lib/i18n'
import type { Account, DocKind, Invoice, OpenItems, QrBill, Transaction } from '../lib/types'
import { AccountPicker } from './AccountPicker'
import { EmailSheet, useContactOf } from './Contact'
import { AccountLink } from './Links'
import { DocList, isImage } from './Docs'
import { MerchantLogo } from './Merchant'
import { TxRow, TxSheet, txAmount } from './Tx'
import { Badge, Empty, Field, Money, SearchInput, Sheet, Spinner, useToast } from './ui'

export function useRefreshInvoices() {
  const qc = useQueryClient()
  const refresh = useRefreshLedger()
  return () => {
    qc.invalidateQueries({ queryKey: ['invoices'] })
    qc.invalidateQueries({ queryKey: ['dashboard'] })
    refresh()
  }
}

export function InvoiceStatus({ inv }: { inv: Pick<Invoice, 'status' | 'overdue' | 'reading' | 'days_left'> & { direction?: 'in' | 'out'; planned?: Invoice['planned'] } }) {
  const { t } = useI18n()
  if (inv.reading) return <Badge color="violet"><Spinner className="h-3 w-3 text-violet-500" /> {t('status_pending')}</Badge>
  if (inv.status === 'draft') return <Badge color="gray">{t('inv_draft')}</Badge>
  if (inv.status === 'paid') return <Badge color="green"><CheckCircle2 className="h-3 w-3" /> {t('inv_paid')}</Badge>
  if (inv.planned?.late) return <Badge color="amber"><AlertTriangle className="h-3 w-3" /> {t('inv_plan_late')}</Badge>
  if (inv.planned) return <Badge color="gray"><CalendarClock className="h-3 w-3" /> {t('inv_planned')}</Badge>
  if (inv.overdue) return <Badge color="red"><AlertTriangle className="h-3 w-3" /> {t('inv_overdue')}</Badge>
  if (inv.days_left != null && inv.days_left <= 7) return <Badge color="amber">{t('inv_due_soon')}</Badge>
  return <Badge color="blue">{t(inv.direction === 'out' ? 'inv_to_receive' : 'inv_open')}</Badge>
}

/** "due in 5 days", "3 days late", "due 30.04.2026" */
export function dueText(t: ReturnType<typeof useI18n>['t'], locale: string, inv: { status: string; due_date: string | null; days_left?: number | null; paid_date?: string | null; planned?: { date: string } | null }) {
  if (inv.status === 'paid') return inv.paid_date ? t('inv_paid_on', { d: fmtDate(inv.paid_date, locale) }) : t('inv_paid')
  if (inv.planned) return t('inv_planned_on', { d: fmtDate(inv.planned.date, locale) })
  if (!inv.due_date) return t('inv_no_due')
  const d = inv.days_left ?? Math.round((new Date(inv.due_date + 'T00:00').getTime() - new Date(today() + 'T00:00').getTime()) / 86400000)
  if (d < 0) return t('inv_late_n', { n: -d })
  if (d === 0) return t('inv_due_today')
  if (d <= 30) return t('inv_due_in_n', { n: d })
  return t('inv_due_on', { d: fmtDate(inv.due_date, locale) })
}

/** Who the invoice is from (a bill to pay) or for (an invoice sent). */
export const invoiceName = (inv: Pick<Invoice, 'direction' | 'issuer' | 'party'>) => (inv.direction === 'out' ? inv.party?.name : inv.issuer) ?? null

export function InvoiceRow({ inv, onClick }: { inv: Invoice; onClick: () => void }) {
  const { t, locale } = useI18n()
  return (
    <button className="flex w-full items-center gap-3 px-3 py-3 text-left hover:bg-slate-50 dark:hover:bg-slate-800/50 md:px-4" onClick={onClick}>
      {inv.merchant ? <MerchantLogo m={inv.merchant} /> : (
        <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-100 text-slate-500 dark:text-slate-400 dark:bg-slate-800"><FileText className="h-4 w-4" /></span>
      )}
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium">{invoiceName(inv) || inv.documents[0]?.filename || t('invoice')}{inv.number && <span className="font-normal text-slate-500 dark:text-slate-400"> · {inv.number}</span>}</div>
        <div className="flex items-center gap-1.5 truncate text-xs text-slate-500 dark:text-slate-400">
          <InvoiceStatus inv={inv} />
          <span className={inv.overdue ? 'truncate font-medium text-red-600 dark:text-red-400' : 'truncate'}>{inv.reading ? '' : dueText(t, locale, inv)}</span>
        </div>
      </div>
      <div className="text-right">
        {inv.amount ? <Money value={inv.status === 'open' ? inv.remaining : inv.amount} className="text-sm font-medium" /> : <span className="text-sm text-slate-400">—</span>}
        {inv.status === 'open' && inv.remaining && inv.amount && num(inv.remaining) !== num(inv.amount) && (
          <div className="text-xs text-slate-500 dark:text-slate-400">{t('inv_of_v', { v: money(inv.amount) })}</div>
        )}
      </div>
    </button>
  )
}

type Form = { issuer: string; number: string; amount: string; currency: string; issue_date: string; due_date: string; account_id: number | null; reference: string; iban: string; description: string }

function toForm(inv?: Invoice | null): Form {
  return {
    issuer: inv?.issuer ?? '', number: inv?.number ?? '', amount: inv?.amount != null ? num(inv.amount).toFixed(2) : '', currency: inv?.currency ?? 'CHF',
    issue_date: inv?.issue_date ?? '', due_date: inv?.due_date ?? '', account_id: inv?.account_id ?? null,
    reference: inv?.reference ?? '', iban: inv?.iban ?? '', description: inv?.description ?? '',
  }
}

function payload(f: Form) {
  return {
    issuer: f.issuer || null, number: f.number || null, amount: f.amount ? f.amount.replace(',', '.').replace(/[' ]/g, '') : null,
    currency: f.currency || null, issue_date: f.issue_date || null, due_date: f.due_date || null, account_id: f.account_id,
    reference: f.reference || null, iban: f.iban || null, description: f.description || null,
  }
}

function InvoiceFields({ f, set, split = false }: { f: Form; set: (p: Partial<Form>) => void; split?: boolean }) {
  const { t } = useI18n()
  const { accounts, byId } = useAccounts()
  // a category (new expense), or a debt already in the books whose bill this is (credit card, loan)
  const payable = accounts.filter((a) => a.kind === 'payable').map((a) => a.id)
  const settles = f.account_id != null && byId.get(f.account_id)?.type === 'liability'
  return (
    <div className="grid grid-cols-2 gap-3">
      <Field label={t('inv_issuer')} className="col-span-2"><input className="input" value={f.issuer} onChange={(e) => set({ issuer: e.target.value })} /></Field>
      <Field label={t('amount')}>
        <div className="flex gap-1">
          <input inputMode="decimal" className="input min-w-0 flex-1 text-right tnum" value={f.amount} onChange={(e) => set({ amount: e.target.value })} />
          <input className="input w-14 shrink-0 px-2 text-center uppercase" maxLength={3} value={f.currency} onChange={(e) => set({ currency: e.target.value.toUpperCase() })} aria-label={t('currency')} />
        </div>
      </Field>
      <Field label={t('inv_number')}><input className="input" value={f.number} onChange={(e) => set({ number: e.target.value })} /></Field>
      <Field label={t('inv_issue_date')}><input type="date" className="input" value={f.issue_date} onChange={(e) => set({ issue_date: e.target.value })} /></Field>
      <Field label={t('inv_due_date')}><input type="date" className="input" value={f.due_date} onChange={(e) => set({ due_date: e.target.value })} /></Field>
      {split ? (
        <Field label={t('category')} className="col-span-2"><div className="rounded-xl bg-slate-50 px-3 py-2 text-sm text-slate-600 dark:bg-slate-800/50 dark:text-slate-300">{t('inv_split')}</div></Field>
      ) : (
        <Field label={t('inv_account')} className="col-span-2">
          <AccountPicker value={f.account_id} onChange={(id) => set({ account_id: id })} types={['expense', 'liability']} exclude={payable} />
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">{settles ? t('inv_settles_help') : t('inv_account_help')}</p>
        </Field>
      )}
      <Field label={t('inv_description')} className="col-span-2"><input className="input" value={f.description} onChange={(e) => set({ description: e.target.value })} /></Field>
      <Field label={t('inv_reference')} className="col-span-2 md:col-span-1"><input className="input font-mono text-xs" value={f.reference} onChange={(e) => set({ reference: e.target.value })} /></Field>
      <Field label="IBAN" className="col-span-2 md:col-span-1"><input className="input font-mono text-xs" value={f.iban} onChange={(e) => set({ iban: e.target.value })} /></Field>
    </div>
  )
}

/** Enter an invoice by hand (no document). */
export function NewInvoiceSheet({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (id: number) => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const refresh = useRefreshInvoices()
  const [f, setF] = useState<Form>(() => ({ ...toForm(), issue_date: today() }))
  useEffect(() => { if (open) setF({ ...toForm(), issue_date: today() }) }, [open])
  const create = useMutation({
    mutationFn: () => api.post<Invoice>('/api/invoices', payload(f)),
    onSuccess: (inv) => { refresh(); onCreated(inv.id) },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  return (
    <Sheet open={open} onClose={onClose} title={t('inv_new')}>
      <div className="space-y-4">
        <InvoiceFields f={f} set={(p) => setF((x) => ({ ...x, ...p }))} />
        <p className="text-xs text-slate-500 dark:text-slate-400">{t('inv_booking_help')}</p>
        <button className="btn-primary w-full" disabled={!f.issuer && !f.amount} onClick={() => create.mutate()}>{t('save')}</button>
      </div>
    </Sheet>
  )
}

type SentForm = { description: string; issue_date: string; due_date: string }

const toSent = (inv?: Invoice | null): SentForm => ({ description: inv?.description ?? '', issue_date: inv?.issue_date ?? today(), due_date: inv?.due_date ?? '' })
const sentPayload = (f: SentForm) => ({ description: f.description || null, issue_date: f.issue_date || null, due_date: f.due_date || null })

function SentFields({ f, set }: { f: SentForm; set: (p: Partial<SentForm>) => void }) {
  const { t } = useI18n()
  return (
    <div className="grid grid-cols-2 gap-3">
      <Field label={t('inv_subject')} className="col-span-2"><input className="input" placeholder={t('inv_subject_hint')} value={f.description} onChange={(e) => set({ description: e.target.value })} /></Field>
      <Field label={t('inv_issue_date')}><input type="date" className="input" value={f.issue_date} onChange={(e) => set({ issue_date: e.target.value })} /></Field>
      <Field label={t('inv_due_date')}><input type="date" className="input" value={f.due_date} onChange={(e) => set({ due_date: e.target.value })} /></Field>
    </div>
  )
}

/** The entries an invoice sent asks to be paid for. */
function SentItems({ items }: { items: NonNullable<Invoice['items']> }) {
  const { locale } = useI18n()
  return (
    <div className="divide-y divide-slate-100 overflow-hidden rounded-xl ring-1 ring-slate-200 dark:divide-slate-800 dark:ring-slate-800">
      {items.map((i) => (
        <div key={i.line_id} className="flex items-center gap-2 px-3 py-2 text-sm">
          <span className="w-12 shrink-0 text-xs text-slate-500 dark:text-slate-400">{fmtDate(i.date, locale).slice(0, 5)}</span>
          <span className="min-w-0 flex-1 truncate">{i.description}{i.memo && <span className="text-slate-500 dark:text-slate-400"> · {i.memo}</span>}</span>
          <Money value={i.amount} />
        </div>
      ))}
    </div>
  )
}

/** An invoice asking a person for entries already on their account (advances made for them). */
export function NewSentInvoiceSheet({ open, onClose, onCreated, initial }: {
  open: boolean; onClose: () => void; onCreated: (id: number) => void; initial?: { party: number; lineIds: number[] } | null
}) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const refresh = useRefreshInvoices()
  const refreshLedger = useRefreshLedger()
  const [party, setParty] = useState<number | null>(null)
  const [picked, setPicked] = useState<Set<number>>(new Set())
  const [f, setF] = useState<SentForm>(toSent())
  const [adding, setAdding] = useState<string | null>(null)
  useEffect(() => {
    if (open) { setParty(initial?.party ?? null); setPicked(new Set(initial?.lineIds ?? [])); setF(toSent()); setAdding(null) }
  }, [open]) // eslint-disable-line react-hooks/exhaustive-deps
  const items = useQuery({ queryKey: ['open-items', party], queryFn: () => api.get<OpenItems>(`/api/open-items/${party}`), enabled: open && party != null })
  // what they owe and is not invoiced or settled yet
  // (on a liability account, what they owe me shows negative)
  const sign = items.data?.account.type === 'liability' ? -1 : 1
  const owed = (items.data?.open ?? []).filter((l) => num(l.amount) * sign > 0)
  useEffect(() => {
    if (!initial && items.data) setPicked(new Set(owed.map((l) => l.line_id)))
  }, [items.data]) // eslint-disable-line react-hooks/exhaustive-deps
  const total = owed.filter((l) => picked.has(l.line_id)).reduce((s, l) => s + Math.abs(num(l.amount)), 0)
  const add = useMutation({
    mutationFn: (name: string) => api.post<Account>('/api/accounts/persons', { name }),
    onSuccess: (a) => { refreshLedger(); setParty(a.id); setAdding(null) },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  const create = useMutation({
    mutationFn: () => api.post<Invoice>('/api/invoices', { direction: 'out', party_account_id: party, line_ids: [...picked], ...sentPayload(f) }),
    onSuccess: (inv) => { refresh(); onCreated(inv.id) },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  const toggle = (id: number) => setPicked((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n })
  return (
    <Sheet open={open} onClose={onClose} title={t('inv_new_sent')}>
      <div className="space-y-4">
        <Field label={t('inv_client')}>
          {adding == null ? (
            <div className="flex gap-2">
              <AccountPicker className="min-w-0 flex-1" value={party} onChange={(id) => { setParty(id); setPicked(new Set()) }} kinds={['receivable']} />
              <button className="btn-secondary px-3" title={t('inv_client_new')} aria-label={t('inv_client_new')} onClick={() => setAdding('')}><UserPlus className="h-4 w-4" /></button>
            </div>
          ) : (
            <div className="flex gap-2">
              <input className="input min-w-0 flex-1" autoFocus placeholder={t('inv_client_name')} value={adding} onChange={(e) => setAdding(e.target.value)} />
              <button className="btn-primary px-3" disabled={!adding.trim() || add.isPending} onClick={() => add.mutate(adding.trim())}>{t('add')}</button>
              <button className="btn-ghost px-2" onClick={() => setAdding(null)}>{t('cancel')}</button>
            </div>
          )}
        </Field>
        {party != null && (
          <div className="space-y-2">
            <div className="label mb-0">{t('inv_items')}</div>
            {items.isLoading ? <Spinner /> : !owed.length ? <p className="text-sm text-slate-500 dark:text-slate-400">{t('inv_items_none')}</p> : (
              <div className="divide-y divide-slate-100 overflow-hidden rounded-xl ring-1 ring-slate-200 dark:divide-slate-800 dark:ring-slate-800">
                {owed.map((l) => (
                  <label key={l.line_id} className="flex cursor-pointer items-center gap-2 px-3 py-2 text-sm">
                    <input type="checkbox" className="accent-brand-700" checked={picked.has(l.line_id)} onChange={() => toggle(l.line_id)} />
                    <span className="w-12 shrink-0 text-xs text-slate-500 dark:text-slate-400">{fmtDate(l.date, locale).slice(0, 5)}</span>
                    <span className="min-w-0 flex-1 truncate">{l.description}{l.memo && <span className="text-slate-500 dark:text-slate-400"> · {l.memo}</span>}</span>
                    <Money value={l.amount} />
                  </label>
                ))}
              </div>
            )}
            <p className="text-xs text-slate-500 dark:text-slate-400">{t('inv_items_help')}</p>
          </div>
        )}
        <SentFields f={f} set={(p) => setF((x) => ({ ...x, ...p }))} />
        <p className="text-xs text-slate-500 dark:text-slate-400">{t('inv_sent_help')} <Link to="/settings" className="underline">{t('inv_settings_link')}</Link></p>
        <button className="btn-primary w-full" disabled={party == null || !picked.size || create.isPending} onClick={() => create.mutate()}>
          {t('inv_create_sent')}{picked.size > 0 && <> · {money(total)}</>}
        </button>
      </div>
    </Sheet>
  )
}

/** The payment part of an invoice sent: the Swiss QR code and the data printed next to it. */
export function QrBillView({ inv }: { inv: Invoice }) {
  const { t } = useI18n()
  const q = useQuery({ queryKey: ['invoices', inv.id, 'qr', inv.remaining], queryFn: () => api.get<QrBill>(`/api/invoices/${inv.id}/qr`), retry: false })
  if (q.isLoading) return <Spinner />
  if (q.error) return <div className="rounded-xl bg-amber-50 p-3 text-sm text-amber-800 dark:bg-amber-950/40 dark:text-amber-300">{String((q.error as Error).message)} <Link to="/settings" className="underline">{t('inv_settings_link')}</Link></div>
  const b = q.data!
  const h = 'text-[11px] font-bold text-slate-900 dark:text-slate-100'
  return (
    <div className="space-y-3">
      <div className="rounded-xl bg-white p-4 text-slate-900 ring-1 ring-slate-200 dark:ring-slate-700">
        <div className="mb-2 text-sm font-bold">{t('qr_payment_part')}</div>
        <div className="flex flex-wrap gap-4">
          <div className="w-40 shrink-0">
            <div className="aspect-square w-40 [&>svg]:h-full [&>svg]:w-full" dangerouslySetInnerHTML={{ __html: b.svg }} />
            <div className="mt-2 flex gap-4 text-xs">
              <div><div className={h}>{t('currency')}</div>{b.currency}</div>
              <div><div className={h}>{t('amount')}</div>{b.amount ? money(b.amount) : '—'}</div>
            </div>
          </div>
          <div className="min-w-0 flex-1 space-y-2 text-xs leading-snug">
            <div><div className={h}>{t('qr_account')}</div><span className="font-mono">{b.iban}</span><br />{b.creditor.name}<br />{b.creditor.street} {b.creditor.building}<br />{b.creditor.postcode} {b.creditor.town}</div>
            <div><div className={h}>{t('inv_reference')} <span className="font-normal text-slate-500 dark:text-slate-400">({b.reference_type === 'QRR' ? t('qr_ref_qrr') : t('qr_ref_scor')})</span></div><span className="font-mono">{b.reference}</span></div>
            {b.message && <div><div className={h}>{t('qr_additional')}</div>{b.message}</div>}
            {b.debtor && <div><div className={h}>{t('qr_payable_by')}</div>{b.debtor}</div>}
          </div>
        </div>
      </div>
      <a className="btn-secondary w-full" href={`/api/invoices/${inv.id}/pdf`} target="_blank" rel="noreferrer"><Download className="h-4 w-4" /> {t('inv_pdf')}</a>
    </div>
  )
}

export function InvoiceSheet({ id, onClose }: { id: number | null; onClose: () => void }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const refresh = useRefreshInvoices()
  const q = useQuery({
    queryKey: ['invoices', id],
    queryFn: () => api.get<Invoice>(`/api/invoices/${id}`),
    enabled: id != null,
    refetchInterval: (q) => (q.state.data?.reading ? 3000 : false),
  })
  const inv = q.data
  const [f, setF] = useState<Form>(toForm())
  const [sf, setSf] = useState<SentForm>(toSent())
  const sent = inv?.direction === 'out'
  const [linking, setLinking] = useState(false)
  const [paying, setPaying] = useState(false)
  const [planning, setPlanning] = useState(false)
  const [openTx, setOpenTx] = useState<number | null>(null)
  useEffect(() => { if (inv) { setF(toForm(inv)); setSf(toSent(inv)) } }, [inv?.id, inv?.reading, inv?.status, inv?.amount]) // eslint-disable-line react-hooks/exhaustive-deps
  const done = () => { refresh(); q.refetch() }
  const err = (e: unknown) => toast(String((e as Error).message), 'error')
  const save = useMutation({ mutationFn: () => api.patch<Invoice>(`/api/invoices/${id}`, sent ? sentPayload(sf) : payload(f)), onSuccess: () => { toast(t('saved')); done() }, onError: err })
  const unplan = useMutation({ mutationFn: () => api.del(`/api/invoices/${id}/plan`), onSuccess: done, onError: err })
  const unlink = useMutation({ mutationFn: (txId: number) => api.del(`/api/invoices/${id}/payments/${txId}`), onSuccess: done, onError: err })
  const reread = useMutation({ mutationFn: () => api.post(`/api/invoices/${id}/read`), onSuccess: done, onError: err })
  const del = useMutation({ mutationFn: () => api.del(`/api/invoices/${id}`), onSuccess: () => { refresh(); onClose() }, onError: err })
  const changed = inv && (sent ? JSON.stringify(sentPayload(sf)) !== JSON.stringify(sentPayload(toSent(inv)))
    : JSON.stringify(payload(f)) !== JSON.stringify(payload(toForm(inv))))
  const main = inv?.documents.find((d) => d.kind === 'invoice') ?? inv?.documents[0]

  return (
    <Sheet open={id != null} onClose={onClose} title={inv ? (invoiceName(inv) || t('invoice')) + (inv.number ? ` · ${inv.number}` : '') : t('invoice')} wide>
      {!inv ? <Spinner /> : (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-[2fr_3fr]">
          <div className="min-w-0 space-y-3">
            {sent && <QrBillView inv={inv} />}
            {main && (isImage(main.mime_type) ? (
              <a href={`/api/receipts/${main.id}/file`} target="_blank" rel="noreferrer"><img src={`/api/receipts/${main.id}/file`} className="max-h-[45vh] w-full rounded-xl bg-slate-50 object-contain dark:bg-slate-800" alt="" /></a>
            ) : main.mime_type === 'application/pdf' ? (
              <div className="space-y-2">
                <object data={`/api/receipts/${main.id}/file#toolbar=0&view=FitH`} type="application/pdf" className="hidden h-[45vh] w-full rounded-xl md:block" aria-label={main.filename} />
                <a className="btn-secondary w-full" href={`/api/receipts/${main.id}/file`} target="_blank" rel="noreferrer"><ExternalLink className="h-4 w-4" /> {main.filename}</a>
              </div>
            ) : null)}
            <div>
              <div className="label">{t('documents')}</div>
              <DocList
                docs={inv.documents}
                kinds={['payment', 'invoice', 'other']}
                upload={(files: File[], kind: DocKind) => { const fd = new FormData(); files.forEach((x) => fd.append('files', x)); fd.append('kind', kind); return api.post(`/api/invoices/${inv.id}/documents`, fd) }}
                onChanged={done}
              />
            </div>
          </div>

          <div className="min-w-0 space-y-4">
            <div className="flex flex-wrap items-center gap-2">
              <InvoiceStatus inv={inv} />
              {!inv.reading && <span className={inv.overdue ? 'text-sm font-medium text-red-600 dark:text-red-400' : 'text-sm text-slate-500 dark:text-slate-400'}>{dueText(t, locale, inv)}</span>}
              {!sent && inv.merchant && <Link to={`/insights/merchants/${inv.merchant.id}`} className="ml-auto text-sm text-slate-500 dark:text-slate-400 hover:underline">{inv.merchant.name} ›</Link>}
            </div>
            {inv.error && <div className="rounded-xl bg-red-50 p-3 text-sm text-red-700 dark:bg-red-950/40 dark:text-red-300">{inv.error}</div>}
            {inv.reading && <p className="text-sm text-violet-600">{t('inv_reading')}</p>}

            {inv.status !== 'draft' && inv.amount && (
              <div className="grid grid-cols-2 gap-3 rounded-xl bg-slate-50 p-3 dark:bg-slate-800/50">
                <div><div className="text-xs text-slate-500 dark:text-slate-400">{t('amount')}</div><Money value={inv.amount} className="text-lg font-semibold" /></div>
                <div><div className="text-xs text-slate-500 dark:text-slate-400">{t(sent ? 'inv_remaining_sent' : 'inv_remaining')}</div><Money value={inv.remaining} className={num(inv.remaining) > 0 ? 'text-lg font-semibold' : 'text-lg font-semibold text-emerald-700 dark:text-emerald-400'} /></div>
              </div>
            )}

            {sent ? (
              <>
                <div className="grid grid-cols-2 gap-3 text-sm">
                  <div><div className="text-xs text-slate-500 dark:text-slate-400">{t('inv_number')}</div><span className="font-mono">{inv.number}</span></div>
                  <div><div className="text-xs text-slate-500 dark:text-slate-400">{t('inv_reference')}</div><span className="break-all font-mono text-xs">{inv.reference}</span></div>
                </div>
                <div className="text-sm">{t('inv_client')} : <Link className="font-medium hover:underline" to={`/open-items?account=${inv.party?.id}`}>{inv.party?.name}</Link></div>
                {inv.status !== 'draft' && inv.party && <SendInvoice inv={inv} onSent={done} />}
                {inv.items && <SentItems items={inv.items} />}
                <SentFields f={sf} set={(p) => setSf((x) => ({ ...x, ...p }))} />
              </>
            ) : <InvoiceFields f={f} split={inv.split} set={(p) => setF((x) => ({ ...x, ...p }))} />}
            <div className="flex flex-wrap gap-2">
              <button className="btn-primary flex-1" disabled={!changed || save.isPending} onClick={() => save.mutate()}>
                {inv.status === 'draft' ? t('inv_save_book') : t('save')}
              </button>
              {inv.transaction_id && <button className="btn-secondary" onClick={() => setOpenTx(inv.transaction_id)}>{t('inv_booking')}</button>}
            </div>
            {inv.status === 'draft' && <p className="text-xs text-slate-500 dark:text-slate-400">{t('inv_booking_help')}</p>}

            {/* booked: its own entry, or the bill of a debt already in the books (a card's) */}
            {inv.status !== 'draft' && (
              <div className="space-y-2 border-t border-slate-100 pt-3 dark:border-slate-800">
                <div className="label mb-0">{t('inv_payments')}</div>
                {inv.payments?.length ? (
                  <div className="divide-y divide-slate-100 overflow-hidden rounded-xl ring-1 ring-slate-200 dark:divide-slate-800 dark:ring-slate-800">
                    {inv.payments.map((p) => (
                      <div key={p.transaction.id} className="flex items-center">
                        <div className="min-w-0 flex-1"><TxRow tx={p.transaction} raw onClick={() => setOpenTx(p.transaction.id)} /></div>
                        <button className="btn-ghost mr-2 p-1.5" title={t('unlink')} aria-label={t('unlink')} onClick={() => confirm(t('inv_unlink_confirm')) && unlink.mutate(p.transaction.id)}><Unlink className="h-4 w-4" /></button>
                      </div>
                    ))}
                  </div>
                ) : <p className="text-sm text-slate-500 dark:text-slate-400">{t('inv_no_payment')}</p>}
                {inv.planned && (
                  <div className={inv.planned.late ? 'space-y-2 rounded-xl bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950/40 dark:text-amber-200' : 'space-y-2 rounded-xl bg-slate-50 p-3 text-sm dark:bg-slate-800/50'}>
                    <div className="flex items-start gap-2">
                      <CalendarClock className="mt-0.5 h-4 w-4 shrink-0" />
                      <div>
                        <div className="font-medium">{t('inv_planned_title', { d: fmtDate(inv.planned.date, locale) })}{inv.planned.account && <span className="font-normal"> · <AccountLink account={inv.planned.account}>{inv.planned.account.code} {inv.planned.account.name}</AccountLink></span>}</div>
                        <div className="text-xs opacity-80">{t(inv.planned.late ? 'inv_plan_late_help' : 'inv_plan_help_short')}</div>
                      </div>
                    </div>
                    <div className="flex gap-2">
                      <button className="btn-ghost px-2 py-1 text-xs" onClick={() => setPlanning(true)}>{t('edit')}</button>
                      <button className="btn-ghost px-2 py-1 text-xs" disabled={unplan.isPending} onClick={() => unplan.mutate()}>{t('inv_plan_cancel')}</button>
                    </div>
                  </div>
                )}
                {num(inv.remaining) > 0 && (
                  <div className="flex flex-wrap gap-2">
                    {!sent && !inv.planned && <button className="btn-secondary flex-1" onClick={() => setPlanning(true)}><CalendarClock className="h-4 w-4" /> {t('inv_plan')}</button>}
                    <button className="btn-secondary flex-1" onClick={() => setLinking(true)}><Link2 className="h-4 w-4" /> {t('inv_link_payment')}</button>
                    <button className="btn-secondary flex-1" onClick={() => setPaying(true)}><Banknote className="h-4 w-4" /> {t(sent ? 'inv_mark_received' : 'inv_mark_paid')}</button>
                  </div>
                )}
              </div>
            )}

            <div className="flex flex-wrap gap-2 border-t border-slate-100 pt-3 dark:border-slate-800">
              {main && !inv.reading && <button className="btn-ghost text-sm" onClick={() => reread.mutate()}><RefreshCw className="h-4 w-4" /> {t('inv_read_again')}</button>}
              <button className="btn-danger ml-auto text-sm" onClick={() => confirm(t('inv_delete_confirm')) && del.mutate()}><Trash2 className="h-4 w-4" /> {t('delete')}</button>
            </div>
          </div>
        </div>
      )}
      {inv && linking && <LinkPaymentSheet inv={inv} onClose={() => setLinking(false)} onDone={() => { setLinking(false); done() }} />}
      {inv && paying && <PaySheet inv={inv} onClose={() => setPaying(false)} onDone={() => { setPaying(false); done() }} />}
      {inv && planning && <PlanSheet inv={inv} onClose={() => setPlanning(false)} onDone={() => { setPlanning(false); done() }} />}
      <TxSheet id={openTx} onClose={() => { setOpenTx(null); done() }} />
    </Sheet>
  )
}

/** E-mail an invoice sent (with its PDF) to the person. */
function SendInvoice({ inv, onSent }: { inv: Invoice; onSent: () => void }) {
  const { t, locale } = useI18n()
  const c = useContactOf(inv.party?.id ?? null)
  const [open, setOpen] = useState(false)
  return (
    <div className="flex flex-wrap items-center gap-2">
      <button className="btn-secondary" disabled={!c.data} onClick={() => setOpen(true)}><Mail className="h-4 w-4" /> {t('ct_email_invoice')}</button>
      <span className="text-xs text-slate-500 dark:text-slate-400">{inv.sent_at ? t('ct_sent_on', { d: fmtDate(inv.sent_at.slice(0, 10), locale) }) : t('ct_not_sent')}</span>
      {c.data && open && <EmailSheet contactId={c.data.id} invoiceId={inv.id} open onClose={() => setOpen(false)} onSent={onSent} />}
    </div>
  )
}

function LinkPaymentSheet({ inv, onClose, onDone }: { inv: Invoice; onClose: () => void; onDone: () => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const [q, setQ] = useState('')
  const cands = useQuery({ queryKey: ['invoices', inv.id, 'cands'], queryFn: () => api.get<Transaction[]>(`/api/invoices/${inv.id}/candidates`) })
  const search = useQuery({
    queryKey: ['transactions', 'inv-search', q],
    queryFn: () => api.get<{ items: Transaction[] }>(`/api/transactions${qs({ q, limit: 20 })}`),
    enabled: q.trim().length >= 2,
  })
  const link = useMutation({
    mutationFn: (txId: number) => api.post(`/api/invoices/${inv.id}/payments`, { transaction_id: txId }),
    onSuccess: () => { toast(t('inv_linked')); onDone() },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  const sign = inv.direction === 'out' ? 1 : -1  // money in for an invoice sent
  const list = q.trim().length >= 2 ? (search.data?.items ?? []).filter((x) => txAmount(x) * sign > 0 && !x.invoice) : cands.data ?? []
  return (
    <Sheet open onClose={onClose} title={t('inv_link_payment')} tall>
      <div className="sticky -top-4 z-10 -mx-4 -mt-4 mb-3 space-y-2 bg-white px-4 pb-3 pt-4 dark:bg-slate-900">
        <p className="text-sm text-slate-500 dark:text-slate-400">{t('inv_link_help', { v: money(inv.remaining) })}</p>
        <SearchInput placeholder={t('search')} value={q} onChange={setQ} />
      </div>
      {(cands.isLoading || search.isFetching) && <Spinner />}
      {!list.length && !cands.isLoading ? <Empty>{t('no_candidates')}</Empty> : (
        <div className="divide-y divide-slate-100 overflow-hidden rounded-xl ring-1 ring-slate-200 dark:divide-slate-800 dark:ring-slate-800">
          {list.map((tx) => (
            <div key={tx.id} className="flex items-center">
              <div className="min-w-0 flex-1"><TxRow tx={tx} raw /></div>
              <button className="btn-primary mr-2 px-2 py-1 text-xs" disabled={link.isPending} onClick={() => link.mutate(tx.id)}>{t('link')}</button>
            </div>
          ))}
        </div>
      )}
    </Sheet>
  )
}

/** Accounts a bill cannot be paid from: the card it is the bill of. */
const payingAccounts = (inv: Invoice) => (inv.settles && inv.account_id ? [inv.account_id] : [])

function PaySheet({ inv, onClose, onDone }: { inv: Invoice; onClose: () => void; onDone: () => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const [account, setAccount] = useState<number | null>(inv.planned?.account?.id ?? null)
  const [date, setDate] = useState(inv.planned?.date ?? today())
  const pay = useMutation({
    mutationFn: () => api.post(`/api/invoices/${inv.id}/pay`, { account_id: account, date }),
    onSuccess: () => { toast(t('saved')); onDone() },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  return (
    <Sheet open onClose={onClose} title={t(inv.direction === 'out' ? 'inv_mark_received' : 'inv_mark_paid')}>
      <div className="space-y-3">
        <p className="text-sm text-slate-500 dark:text-slate-400">{t(inv.direction === 'out' ? 'inv_received_help' : 'inv_pay_help', { v: money(inv.remaining) })}</p>
        <Field label={t(inv.direction === 'out' ? 'received_on' : 'paid_from')}><AccountPicker value={account} onChange={setAccount} kinds={['bank', 'credit_card', 'cash']} exclude={payingAccounts(inv)} /></Field>
        <Field label={t('date')}><input type="date" className="input" value={date} onChange={(e) => setDate(e.target.value)} /></Field>
        <button className="btn-primary w-full" disabled={!account || pay.isPending} onClick={() => pay.mutate()}>{t(inv.direction === 'out' ? 'inv_mark_received' : 'inv_mark_paid')}</button>
      </div>
    </Sheet>
  )
}

/** Note a payment ordered in e-banking: books nothing, the import recognises it by account, date and amount. */
function PlanSheet({ inv, onClose, onDone }: { inv: Invoice; onClose: () => void; onDone: () => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const { accounts } = useAccounts()
  // the account of the last plan, else the bank account statements come to (it has an IBAN)
  const usable = accounts.filter((a) => ['bank', 'credit_card', 'cash'].includes(a.kind) && !a.is_group && a.is_active && !payingAccounts(inv).includes(a.id))
  const last = Number((() => { try { return localStorage.getItem('finn.plan_account') } catch { return null } })())
  const banks = usable.filter((a) => a.kind === 'bank')
  const firstBank = (usable.find((a) => a.id === last) ?? banks.find((a) => a.iban) ?? banks[0])?.id ?? null
  const [account, setAccount] = useState<number | null>(inv.planned?.account?.id ?? null)
  const due = inv.due_date && inv.due_date >= today() ? inv.due_date : today()
  const [date, setDate] = useState(inv.planned?.date ?? due)
  const chosen = account ?? firstBank
  const plan = useMutation({
    mutationFn: () => api.put<Invoice>(`/api/invoices/${inv.id}/plan`, { account_id: chosen, date }),
    onSuccess: (r) => {
      try { localStorage.setItem('finn.plan_account', String(chosen)) } catch { /* private mode */ }
      toast(t(r.status === 'paid' ? 'inv_plan_found' : 'inv_plan_saved'))
      onDone()
    },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  return (
    <Sheet open onClose={onClose} title={t('inv_plan')}>
      <div className="space-y-3">
        <p className="text-sm text-slate-500 dark:text-slate-400">{t('inv_plan_help', { v: money(inv.remaining) })}</p>
        <Field label={t('paid_from')}><AccountPicker value={chosen} onChange={setAccount} kinds={['bank', 'credit_card', 'cash']} exclude={payingAccounts(inv)} /></Field>
        <Field label={t('inv_plan_date')}><input type="date" className="input" value={date} onChange={(e) => setDate(e.target.value)} /></Field>
        <button className="btn-primary w-full" disabled={!chosen || !date || plan.isPending} onClick={() => plan.mutate()}>{t('inv_plan')}</button>
      </div>
    </Sheet>
  )
}

/** In the entry editor: the invoice this entry records or pays, or a way to link a payment to one. */
export function TxInvoice({ tx, onChanged }: { tx: Transaction; onChanged: () => void }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const refresh = useRefreshInvoices()
  const [pick, setPick] = useState(false)
  const amt = txAmount(tx)
  // money out pays a bill; money in pays an invoice sent
  const direction = amt < 0 ? 'in' : 'out'
  const canPay = !tx.invoice && tx.source !== 'invoice' && tx.source !== 'opening' && amt !== 0 && tx.lines.some((l) => ['bank', 'credit_card', 'cash'].includes(l.account_kind ?? ''))
  const open = useQuery({ queryKey: ['invoices', 'list', 'open', direction], queryFn: () => api.get<Invoice[]>(`/api/invoices?status=open&direction=${direction}`), enabled: pick })
  const link = useMutation({
    mutationFn: (iid: number) => api.post(`/api/invoices/${iid}/payments`, { transaction_id: tx.id }),
    onSuccess: () => { toast(t('inv_linked')); setPick(false); refresh(); onChanged() },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  if (tx.invoice) {
    const i = tx.invoice
    return (
      <Link to={`/invoices?open=${i.id}`} className="flex items-center gap-3 rounded-xl bg-sky-50 p-3 text-sm text-sky-900 dark:bg-sky-950/40 dark:text-sky-200">
        <FileText className="h-4 w-4 shrink-0" />
        <span className="min-w-0 flex-1">
          {i.role === 'booking' ? t(i.direction === 'out' ? 'inv_tx_booking_sent' : 'inv_tx_booking') : t('inv_tx_payment')}{' '}
          <b>{i.issuer || t('invoice')}{i.number && ` · ${i.number}`}</b>
          <span className="block text-xs opacity-80">{dueText(t, locale, { status: i.status, due_date: i.due_date })}</span>
        </span>
        <ExternalLink className="h-4 w-4 shrink-0 opacity-60" />
      </Link>
    )
  }
  const payableCredit = tx.lines.find((l) => l.account_kind === 'payable' && num(l.amount) < 0 && !l.invoice_id)
  if (payableCredit) return <AdoptButton tx={tx} onChanged={onChanged} />
  if (!canPay) return null
  const sorted = [...(open.data ?? [])].sort((a, b) => Math.abs(num(a.remaining) - Math.abs(amt)) - Math.abs(num(b.remaining) - Math.abs(amt)))
  return (
    <>
      <button className="btn-ghost text-sm" onClick={() => setPick(true)}><FileText className="h-4 w-4" /> {t(direction === 'out' ? 'inv_pays_sent' : 'inv_pays_invoice')}</button>
      <Sheet open={pick} onClose={() => setPick(false)} title={t('inv_pays_invoice')} tall>
        {open.isLoading ? <Spinner /> : !sorted.length ? <Empty>{t('inv_none_open')}</Empty> : (
          <div className="divide-y divide-slate-100 overflow-hidden rounded-xl ring-1 ring-slate-200 dark:divide-slate-800 dark:ring-slate-800">
            {sorted.map((inv) => (
              <div key={inv.id} className="flex items-center">
                <div className="min-w-0 flex-1"><InvoiceRow inv={inv} onClick={() => link.mutate(inv.id)} /></div>
                {Math.abs(num(inv.remaining) - Math.abs(amt)) < 0.005 && <Badge color="green" className="mr-3">=</Badge>}
              </div>
            ))}
          </div>
        )}
      </Sheet>
    </>
  )
}

/** An entry booked by hand as expense / bills payable: start tracking it as an invoice. */
function AdoptButton({ tx, onChanged }: { tx: Transaction; onChanged: () => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const refresh = useRefreshInvoices()
  const adopt = useMutation({
    mutationFn: () => api.post<Invoice>('/api/invoices', { transaction_id: tx.id }),
    onSuccess: (inv) => { toast(t('inv_adopted')); refresh(); onChanged(); window.location.assign(`/invoices?open=${inv.id}`) },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  return (
    <button className="btn-secondary text-sm" onClick={() => adopt.mutate()} disabled={adopt.isPending}>
      <FileText className="h-4 w-4" /> {t('inv_adopt')}
    </button>
  )
}
