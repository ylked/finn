import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Mail, RefreshCw } from 'lucide-react'
import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { fmtDate } from '../lib/format'
import { useMe } from '../lib/hooks'
import { useI18n } from '../lib/i18n'
import { AccountPicker } from './AccountPicker'
import { CopyButton } from './Copy'
import { Badge, Field, useToast } from './ui'

type Email = {
  id: number; received_at: string; sender: string; subject: string; body: string | null
  status: 'pending' | 'booked' | 'ignored' | 'failed'; error: string | null; transaction_id: number | null
}
type MailInfo = { enabled: boolean; webhook_url: string; emails: Email[] }
type Conf = { address: string; account_id: number | null }

const COLORS = { pending: 'gray', booked: 'green', ignored: 'gray', failed: 'red' } as const

/** Card payments announced by e-mail: the address they arrive on, the card they are booked on, the last ones. */
export function CardMailCard() {
  const { t, locale } = useI18n()
  const toast = useToast()
  const qc = useQueryClient()
  const me = useMe()
  const saved = ((me.data?.ledger.settings ?? {}) as { card_mail?: Conf | null }).card_mail
  const [address, setAddress] = useState('')
  const [account, setAccount] = useState<number | null>(null)
  useEffect(() => { setAddress(saved?.address ?? ''); setAccount(saved?.account_id ?? null) }, [saved?.address, saved?.account_id])
  const info = useQuery({ queryKey: ['mail'], queryFn: () => api.get<MailInfo>('/api/mail') })
  const onError = (e: unknown) => toast(String((e as Error).message), 'error')
  const save = useMutation({
    mutationFn: () => api.patch('/api/ledger', { settings: { card_mail: { address, account_id: account } } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['me'] }); toast(t('saved')) },
    onError,
  })
  const retry = useMutation({
    mutationFn: (id: number) => api.post(`/api/mail/${id}/retry`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['mail'] }),
    onError,
  })
  const changed = address !== (saved?.address ?? '') || account !== (saved?.account_id ?? null)
  return (
    <div className="card space-y-3 p-4">
      <div className="flex items-center gap-2 font-medium"><Mail className="h-4 w-4" />{t('cm_title')}</div>
      <p className="text-xs text-slate-500 dark:text-slate-400">{t('cm_help')}</p>
      {info.data && !info.data.enabled ? <p className="text-sm text-slate-500">{t('cm_disabled')}</p> : (
        <>
          <Field label={t('cm_webhook')} hint={t('cm_webhook_help')}>
            <div className="flex gap-2">
              <input className="input font-mono text-xs" readOnly value={info.data?.webhook_url ?? ''} onFocus={(e) => e.target.select()} />
              <CopyButton text={info.data?.webhook_url ?? ''} />
            </div>
          </Field>
          <Field label={t('cm_address')} hint={t('cm_address_help')}>
            <input type="email" className="input" value={address} onChange={(e) => setAddress(e.target.value)} />
          </Field>
          <Field label={t('cm_account')}>
            <AccountPicker value={account} types={['asset', 'liability']} onChange={setAccount} />
          </Field>
          <button className="btn-primary" disabled={!changed || save.isPending || (!!address && !account)} onClick={() => save.mutate()}>{t('save')}</button>
          <div>
            <div className="flex items-center justify-between text-sm font-medium">
              {t('cm_last')}
              <button className="btn-ghost p-1.5" aria-label={t('cm_refresh')} onClick={() => info.refetch()}><RefreshCw className="h-4 w-4" /></button>
            </div>
            <div className="divide-y divide-slate-100 dark:divide-slate-800">
              {info.data?.emails.map((m) => (
                <details key={m.id} className="py-2 text-sm">
                  <summary className="flex cursor-pointer items-center gap-2">
                    <span className="min-w-0 flex-1 truncate">{m.subject || m.sender}</span>
                    <span className="shrink-0 text-xs text-slate-500">{fmtDate(m.received_at.slice(0, 10), locale)}</span>
                    <Badge color={COLORS[m.status]}>{t(`cm_${m.status}`)}</Badge>
                  </summary>
                  <div className="mt-2 space-y-2 text-xs text-slate-600 dark:text-slate-400">
                    {m.error && <p className="text-amber-700 dark:text-amber-400">{m.error}</p>}
                    {m.body && <pre className="max-h-60 overflow-auto whitespace-pre-wrap break-words rounded-xl bg-slate-50 p-3 font-sans dark:bg-slate-800/50">{m.body}</pre>}
                    {m.transaction_id && <a className="btn-secondary" href={`/transactions/${m.transaction_id}`}>{t('cm_entry')}</a>}
                    {(m.status === 'failed' || m.status === 'ignored') && (
                      <button className="btn-secondary" disabled={retry.isPending} onClick={() => retry.mutate(m.id)}>{t('cm_retry')}</button>
                    )}
                  </div>
                </details>
              ))}
              {!info.data?.emails.length && <div className="py-2 text-sm text-slate-400">{t('cm_none')}</div>}
            </div>
          </div>
        </>
      )}
    </div>
  )
}
