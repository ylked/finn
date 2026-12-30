import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Landmark, RefreshCw } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { fmtDate } from '../lib/format'
import { accountLabel, useAccounts, useRefreshLedger } from '../lib/hooks'
import { useI18n, type Key } from '../lib/i18n'
import { AccountPicker } from './AccountPicker'
import { Badge, Field, Money, Segmented, useToast } from './ui'

type Service = { kind: string; name: string; secret_help: Record<string, string> }
type RemoteAccount = { iban: string | null; name: string }
type Connection = { id: string; name: string; error: string | null; accounts: RemoteAccount[] }
type Item = { id: number; date: string; amount: string; currency: string; label: string; status: string; note: string | null; transaction_id: number | null }
type Feed = {
  id: number; kind: string; service: string; remote_name: string; remote_accounts: RemoteAccount[]; account_id: number
  enabled: boolean; every_hours: 12 | 24; last_sync_at: string | null; as_of: string | null; error: string | null; syncing: boolean
  counts: Partial<Record<'booked' | 'linked' | 'statement' | 'skipped', number>>; items: Item[]; skipped: Item[]
}
type Info = { services: Service[]; feeds: Feed[] }

const plain = (iban?: string | null) => (iban ?? '').replace(/\s/g, '').toUpperCase()

/** Online services read between two statements: connect one, link it to an account, follow its syncs. */
export function FeedsCard() {
  const { t } = useI18n()
  const [adding, setAdding] = useState<string | null>(null)
  const refreshLedger = useRefreshLedger()
  const info = useQuery({
    queryKey: ['feeds'],
    queryFn: () => api.get<Info>('/api/feeds'),
    refetchInterval: (q) => (q.state.data?.feeds.some((f) => f.syncing) ? 2000 : false),
  })
  const synced = info.data?.feeds.map((f) => f.last_sync_at).join()
  useEffect(() => { if (synced) refreshLedger() }, [synced]) // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="card space-y-3 p-4">
      <div className="flex items-center gap-2 font-medium"><Landmark className="h-4 w-4" />{t('fd_title')}</div>
      <p className="text-xs text-slate-500 dark:text-slate-400">{t('fd_help')}</p>
      {info.data?.feeds.map((f) => <FeedRow key={f.id} feed={f} />)}
      {info.data?.services.map((s) =>
        adding === s.kind
          ? <Connect key={s.kind} service={s} onDone={() => setAdding(null)} />
          : <button key={s.kind} className="btn-secondary" onClick={() => setAdding(s.kind)}>{t('fd_add', { s: s.name })}</button>)}
    </div>
  )
}

function Several({ accounts }: { accounts: RemoteAccount[] }) {
  const { t } = useI18n()
  if (accounts.length < 2) return null
  return (
    <p className="flex gap-2 rounded-xl bg-amber-50 p-3 text-xs text-amber-800 dark:bg-amber-950 dark:text-amber-300">
      <AlertTriangle className="h-4 w-4 shrink-0" />{t('fd_several', { a: accounts.map((a) => a.name || a.iban).join(', ') })}
    </p>
  )
}

function Frequency({ value, onChange }: { value: 12 | 24; onChange: (v: 12 | 24) => void }) {
  const { t } = useI18n()
  return <Segmented value={String(value) as '12' | '24'} onChange={(v) => onChange(Number(v) as 12 | 24)}
    options={[{ value: '12', label: t('fd_12') }, { value: '24', label: t('fd_24') }]} />
}

function Connect({ service, onDone }: { service: Service; onDone: () => void }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const qc = useQueryClient()
  const { accounts } = useAccounts()
  const [secret, setSecret] = useState('')
  const [found, setFound] = useState<Connection[] | null>(null)
  const [remote, setRemote] = useState('')
  const [account, setAccount] = useState<number | null>(null)
  const [every, setEvery] = useState<12 | 24>(12)
  const onError = (e: unknown) => toast(String((e as Error).message), 'error')
  const pick = (c?: Connection) => {
    setRemote(c?.id ?? '')
    const ibans = c?.accounts.map((a) => plain(a.iban)) ?? []
    setAccount(accounts.find((a) => a.iban && ibans.includes(plain(a.iban)))?.id ?? null)
  }
  const look = useMutation({
    mutationFn: () => api.post<Connection[]>('/api/feeds/connections', { kind: service.kind, secret }),
    onSuccess: (r) => { setFound(r); pick(r[0]) },
    onError,
  })
  const link = useMutation({
    mutationFn: () => api.post('/api/feeds', { kind: service.kind, secret, remote_id: remote, account_id: account, every_hours: every }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['feeds'] }); toast(t('saved')); onDone() },
    onError,
  })
  const chosen = found?.find((c) => c.id === remote)
  return (
    <div className="space-y-3 rounded-xl bg-slate-50 p-3 dark:bg-slate-800/50">
      <div className="text-sm font-medium">{service.name}</div>
      <Field label={t('fd_key')} hint={`${service.secret_help[locale]} ${t('fd_key_note')}`}>
        <input type="password" autoComplete="off" className="input font-mono" value={secret} onChange={(e) => { setSecret(e.target.value); setFound(null) }} />
      </Field>
      {found?.length === 0 && <p className="text-sm text-slate-500">{t('fd_no_connection')}</p>}
      {chosen && (
        <>
          <Field label={t('fd_connection')}>
            <select className="input" value={remote} onChange={(e) => pick(found?.find((c) => c.id === e.target.value))}>
              {found?.map((c) => <option key={c.id} value={c.id}>{c.name} — {c.accounts.map((a) => `${a.name} …${plain(a.iban).slice(-4)}`).join(', ')}</option>)}
            </select>
          </Field>
          {chosen.error && <p className="text-xs text-red-600">{chosen.error}</p>}
          <Several accounts={chosen.accounts} />
          <Field label={t('fd_account')}><AccountPicker value={account} types={['asset', 'liability']} onChange={setAccount} /></Field>
          <Field label={t('fd_every')}><Frequency value={every} onChange={setEvery} /></Field>
        </>
      )}
      <div className="flex gap-2">
        {chosen
          ? <button className="btn-primary" disabled={!account || link.isPending} onClick={() => link.mutate()}>{t('fd_link')}</button>
          : <button className="btn-primary" disabled={secret.trim().length < 8 || look.isPending} onClick={() => look.mutate()}>{t('fd_continue')}</button>}
        <button className="btn-ghost" onClick={onDone}>{t('cancel')}</button>
      </div>
    </div>
  )
}

function FeedRow({ feed: f }: { feed: Feed }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const qc = useQueryClient()
  const { byId } = useAccounts()
  const [key, setKey] = useState<string | null>(null)
  const when = (d: string) => new Date(d).toLocaleString(locale === 'fr' ? 'fr-CH' : 'en-GB', { dateStyle: 'short', timeStyle: 'short' })
  const act = useMutation({
    mutationFn: (run: () => Promise<unknown>) => run(),
    onSuccess: () => { setKey(null); qc.invalidateQueries({ queryKey: ['feeds'] }) },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  const url = `/api/feeds/${f.id}`
  const row = (i: Item) => {
    const text = <span className="min-w-0 flex-1 truncate">{i.label}{i.note && <span className="text-slate-400"> · {t(`fd_note_${i.note}` as Key)}</span>}</span>
    return (
      <div key={i.id} className="flex items-center gap-2 py-1.5">
        <span className="w-12 shrink-0 text-slate-500 tnum">{fmtDate(i.date, locale).slice(0, 5)}</span>
        {i.transaction_id ? <Link className="flex min-w-0 flex-1 hover:underline" to={`/transactions/${i.transaction_id}`}>{text}</Link> : text}
        <Money value={i.amount} />
      </div>
    )
  }
  return (
    <div className="space-y-3 rounded-xl p-3 ring-1 ring-slate-200 dark:ring-slate-700">
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-medium">{f.service} · {f.remote_name} → {accountLabel(byId.get(f.account_id))}</div>
          <div className="text-xs text-slate-500 dark:text-slate-400">
            {f.last_sync_at ? t('fd_last', { d: when(f.last_sync_at) }) : t('fd_never')}{f.as_of && ` · ${t('fd_as_of', { d: when(f.as_of) })}`}
          </div>
        </div>
        {!f.enabled && <Badge>{t('fd_paused')}</Badge>}
      </div>
      {f.error && <p className="flex gap-2 text-xs text-red-600 dark:text-red-400"><AlertTriangle className="h-4 w-4 shrink-0" />{f.error}</p>}
      <Several accounts={f.remote_accounts} />
      {f.last_sync_at && <p className="text-xs text-slate-500 dark:text-slate-400">{t('fd_counts', { b: f.counts.booked ?? 0, l: f.counts.linked ?? 0, s: f.counts.statement ?? 0 })}</p>}
      <Frequency value={f.every_hours} onChange={(v) => act.mutate(() => api.patch(url, { every_hours: v }))} />
      {f.items.length > 0 && <details className="text-xs"><summary className="cursor-pointer">{t('fd_items')}</summary>{f.items.map(row)}</details>}
      {f.skipped.length > 0 && <details className="text-xs"><summary className="cursor-pointer">{t('fd_skipped', { n: f.skipped.length })}</summary>{f.skipped.map(row)}</details>}
      {key !== null && (
        <div className="flex gap-2">
          <input type="password" autoComplete="off" className="input font-mono" placeholder={t('fd_key')} value={key} onChange={(e) => setKey(e.target.value)} />
          <button className="btn-primary" disabled={key.trim().length < 8 || act.isPending} onClick={() => act.mutate(() => api.patch(url, { secret: key }))}>{t('save')}</button>
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <button className="btn-secondary" disabled={!f.enabled || f.syncing || act.isPending} onClick={() => act.mutate(() => api.post(`${url}/sync`))}>
          <RefreshCw className={`h-4 w-4 ${f.syncing ? 'animate-spin' : ''}`} />{f.syncing ? t('fd_syncing') : t('fd_sync')}
        </button>
        <button className="btn-ghost" onClick={() => act.mutate(() => api.patch(url, { enabled: !f.enabled }))}>{f.enabled ? t('fd_pause') : t('fd_resume')}</button>
        <button className="btn-ghost" onClick={() => setKey(key === null ? '' : null)}>{t('fd_new_key')}</button>
        <button className="btn-ghost text-red-600" onClick={() => confirm(t('fd_delete_confirm')) && act.mutate(() => api.del(url))}>{t('fd_delete')}</button>
      </div>
    </div>
  )
}
