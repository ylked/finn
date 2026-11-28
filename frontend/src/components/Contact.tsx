import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Building2, ExternalLink, Link2, Mail, Pencil, Phone, RefreshCw, Send, Share2, Unlink, User } from 'lucide-react'
import { useEffect, useState } from 'react'
import { api, qs } from '../lib/api'
import { fmtDate } from '../lib/format'
import { useI18n } from '../lib/i18n'
import type { Contact, EmailDraft } from '../lib/types'
import { CopyButton } from './Copy'
import { Field, Segmented, Sheet, Spinner, useToast } from './ui'

export const useContacts = () => useQuery({ queryKey: ['contacts'], queryFn: () => api.get<Contact[]>('/api/contacts') })

export function useContactOf(accountId: number | null) {
  return useQuery({ queryKey: ['contacts', 'account', accountId], queryFn: () => api.get<Contact>(`/api/contacts/account/${accountId}`), enabled: accountId != null })
}

function useRefreshContacts() {
  const qc = useQueryClient()
  return () => { qc.invalidateQueries({ queryKey: ['contacts'] }); qc.invalidateQueries({ queryKey: ['open-items'] }); qc.invalidateQueries({ queryKey: ['accounts'] }) }
}

type Form = { name: string; kind: 'person' | 'organisation'; street: string; building: string; postcode: string; town: string; country: string; email: string; phone: string; iban: string; locale: string; notes: string }
const toForm = (c?: Contact | null): Form => ({
  name: c?.name ?? '', kind: c?.kind ?? 'person', street: c?.street ?? '', building: c?.building ?? '', postcode: c?.postcode ?? '', town: c?.town ?? '',
  country: c?.country ?? 'CH', email: c?.email ?? '', phone: c?.phone ?? '', iban: c?.iban ?? '', locale: c?.locale ?? '', notes: c?.notes ?? '',
})
const toBody = (f: Form) => ({ ...f, locale: f.locale || null })

/** Create or edit a person: name, person / organisation, address (printed on their QR-bill), e-mail, phone, their IBAN. */
export function ContactSheet({ contact, open, onClose, onSaved }: { contact?: Contact | null; open: boolean; onClose: () => void; onSaved?: (c: Contact) => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const refresh = useRefreshContacts()
  const [f, setF] = useState<Form>(toForm(contact))
  useEffect(() => { if (open) setF(toForm(contact)) }, [open, contact?.id]) // eslint-disable-line react-hooks/exhaustive-deps
  const set = (p: Partial<Form>) => setF((x) => ({ ...x, ...p }))
  const save = useMutation({
    mutationFn: () => contact ? api.patch<Contact>(`/api/contacts/${contact.id}`, toBody(f)) : api.post<Contact>('/api/contacts', toBody(f)),
    onSuccess: (c) => { toast(t('saved')); refresh(); onSaved?.(c); onClose() },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  return (
    <Sheet open={open} onClose={onClose} title={contact ? contact.name : t('ct_new')}>
      <div className="grid grid-cols-6 gap-3">
        <Field label={t('name')} className="col-span-6"><input className="input" maxLength={70} value={f.name} onChange={(e) => set({ name: e.target.value })} autoFocus={!contact} /></Field>
        <div className="col-span-6">
          <Segmented value={f.kind} onChange={(v) => set({ kind: v as Form['kind'] })} options={[{ value: 'person', label: t('ct_person') }, { value: 'organisation', label: t('ct_organisation') }]} />
        </div>
        <Field label={t('email')} className="col-span-6 md:col-span-4"><input type="email" className="input" value={f.email} onChange={(e) => set({ email: e.target.value })} /></Field>
        <Field label={t('ct_phone')} className="col-span-6 md:col-span-2"><input className="input" inputMode="tel" value={f.phone} onChange={(e) => set({ phone: e.target.value })} /></Field>
        <Field label={t('street')} className="col-span-4"><input className="input" maxLength={70} value={f.street} onChange={(e) => set({ street: e.target.value })} /></Field>
        <Field label={t('building_no')} className="col-span-2"><input className="input" maxLength={16} value={f.building} onChange={(e) => set({ building: e.target.value })} /></Field>
        <Field label={t('postcode')} className="col-span-2"><input className="input" maxLength={16} value={f.postcode} onChange={(e) => set({ postcode: e.target.value })} /></Field>
        <Field label={t('town')} className="col-span-4 sm:col-span-3"><input className="input" maxLength={35} value={f.town} onChange={(e) => set({ town: e.target.value })} /></Field>
        <Field label={t('country')} className="col-span-2 sm:col-span-1"><input className="input uppercase" maxLength={2} value={f.country} onChange={(e) => set({ country: e.target.value.toUpperCase() })} /></Field>
        <p className="col-span-6 -mt-1 text-xs text-slate-500 dark:text-slate-400">{t('ct_address_help')}</p>
        <Field label={t('ct_their_iban')} className="col-span-6 md:col-span-4" hint={t('ct_their_iban_help')}><input className="input font-mono" value={f.iban} onChange={(e) => set({ iban: e.target.value })} /></Field>
        <Field label={t('ct_language')} className="col-span-6 md:col-span-2">
          <select className="input" value={f.locale} onChange={(e) => set({ locale: e.target.value })}>
            <option value="">{t('ct_language_default')}</option><option value="fr">Français</option><option value="en">English</option>
          </select>
        </Field>
        <Field label={t('notes')} className="col-span-6"><textarea className="input min-h-[64px]" value={f.notes} onChange={(e) => set({ notes: e.target.value })} /></Field>
      </div>
      <button className="btn-primary mt-4 w-full" disabled={!f.name.trim() || save.isPending} onClick={() => save.mutate()}>{t('save')}</button>
    </Sheet>
  )
}

/** The link to their page: balance, invoices with QR-bill, how to pay, history. */
export function ShareSheet({ contact, open, onClose }: { contact: Contact; open: boolean; onClose: () => void }) {
  const { t, locale } = useI18n()
  const toast = useToast()
  const refresh = useRefreshContacts()
  const err = (e: unknown) => toast(String((e as Error).message), 'error')
  const make = useMutation({ mutationFn: () => api.post<Contact>(`/api/contacts/${contact.id}/share`), onSuccess: refresh, onError: err })
  const stop = useMutation({ mutationFn: () => api.del(`/api/contacts/${contact.id}/share`), onSuccess: refresh, onError: err })
  const url = contact.share_url
  return (
    <Sheet open={open} onClose={onClose} title={t('ct_share')}>
      <div className="space-y-3">
        <p className="text-sm text-slate-500 dark:text-slate-400">{t('ct_share_help')}</p>
        {url ? (
          <>
            <div className="flex gap-2">
              <input className="input min-w-0 flex-1 font-mono text-xs" readOnly value={url} onFocus={(e) => e.target.select()} />
              <CopyButton text={url} />
            </div>
            {contact.shared_at && <p className="text-xs text-slate-500 dark:text-slate-400">{t('ct_shared_on', { d: fmtDate(contact.shared_at.slice(0, 10), locale) })}</p>}
            <div className="flex flex-wrap gap-2">
              <a className="btn-secondary flex-1" href={url} target="_blank" rel="noreferrer"><ExternalLink className="h-4 w-4" /> {t('ct_share_open')}</a>
              {typeof navigator.share === 'function' && <button className="btn-secondary flex-1" onClick={() => navigator.share({ title: contact.name, url }).catch(() => {})}><Share2 className="h-4 w-4" /> {t('ct_share_send')}</button>}
            </div>
            <div className="flex flex-wrap gap-2 border-t border-slate-100 pt-3 dark:border-slate-800">
              <button className="btn-ghost text-sm" disabled={make.isPending} onClick={() => confirm(t('ct_share_renew_confirm')) && make.mutate()}><RefreshCw className="h-4 w-4" /> {t('ct_share_renew')}</button>
              <button className="btn-danger ml-auto text-sm" disabled={stop.isPending} onClick={() => stop.mutate()}><Unlink className="h-4 w-4" /> {t('ct_share_stop')}</button>
            </div>
          </>
        ) : (
          <button className="btn-primary w-full" disabled={make.isPending} onClick={() => make.mutate()}><Link2 className="h-4 w-4" /> {t('ct_share_create')}</button>
        )}
      </div>
    </Sheet>
  )
}

/** An e-mail to them: an invoice (with its PDF) or the balance between us. Drafted by the server, editable. */
export function EmailSheet({ contactId, invoiceId, open, onClose, onSent }: { contactId: number; invoiceId?: number | null; open: boolean; onClose: () => void; onSent?: () => void }) {
  const { t } = useI18n()
  const toast = useToast()
  const refresh = useRefreshContacts()
  const qc = useQueryClient()
  const d = useQuery({
    queryKey: ['contacts', contactId, 'email', invoiceId ?? null],
    queryFn: () => api.get<EmailDraft>(`/api/contacts/${contactId}/email${qs({ invoice_id: invoiceId ?? undefined })}`),
    enabled: open, gcTime: 0,
  })
  const [f, setF] = useState({ to: '', subject: '', body: '' })
  useEffect(() => { if (d.data) setF({ to: d.data.to, subject: d.data.subject, body: d.data.body }) }, [d.data])
  const share = useMutation({ mutationFn: () => api.post(`/api/contacts/${contactId}/share`), onSuccess: () => { refresh(); d.refetch() } })
  const send = useMutation({
    mutationFn: () => api.post(`/api/contacts/${contactId}/email`, { ...f, invoice_id: invoiceId ?? null }),
    onSuccess: () => { toast(t('ct_email_sent')); refresh(); qc.invalidateQueries({ queryKey: ['invoices'] }); onSent?.(); onClose() },
    onError: (e) => toast(String((e as Error).message), 'error'),
  })
  const hasLink = d.data?.body.includes('/s/')
  return (
    <Sheet open={open} onClose={onClose} title={t('ct_email')} tall>
      {!d.data ? (d.isError ? <p className="text-sm text-red-600">{String((d.error as Error).message)}</p> : <Spinner />) : (
        <div className="space-y-3">
          {!d.data.can_send && <p className="rounded-xl bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950/40 dark:text-amber-200">{t('ct_email_not_configured')}</p>}
          <Field label={t('ct_email_to')}><input type="email" className="input" value={f.to} onChange={(e) => setF((x) => ({ ...x, to: e.target.value }))} /></Field>
          <Field label={t('ct_email_subject')}><input className="input" value={f.subject} onChange={(e) => setF((x) => ({ ...x, subject: e.target.value }))} /></Field>
          <Field label={t('ct_email_body')}><textarea className="input min-h-[260px] font-mono text-xs leading-relaxed" value={f.body} onChange={(e) => setF((x) => ({ ...x, body: e.target.value }))} /></Field>
          {d.data.attach && <p className="text-xs text-slate-500 dark:text-slate-400">{t('ct_email_attach', { n: d.data.attach })}</p>}
          {!hasLink && <button className="btn-ghost text-sm" disabled={share.isPending} onClick={() => share.mutate()}><Link2 className="h-4 w-4" /> {t('ct_email_add_link')}</button>}
          <button className="btn-primary w-full" disabled={!d.data.can_send || !f.to.trim() || !f.subject.trim() || send.isPending} onClick={() => send.mutate()}>
            {send.isPending ? <Spinner className="h-4 w-4" /> : <Send className="h-4 w-4" />} {t('ct_email_send')}
          </button>
        </div>
      )}
    </Sheet>
  )
}

/** Their details at the top of their page, with what can be done: edit, share, e-mail. */
export function ContactCard({ accountId }: { accountId: number }) {
  const { t } = useI18n()
  const q = useContactOf(accountId)
  const [editing, setEditing] = useState(false)
  const [sharing, setSharing] = useState(false)
  const [mailing, setMailing] = useState(false)
  const c = q.data
  if (!c) return null
  const address = [[c.street, c.building].filter(Boolean).join(' '), [c.postcode, c.town].filter(Boolean).join(' ')].filter(Boolean).join(', ')
  return (
    <div className="card space-y-3 p-4">
      <div className="flex items-start gap-3">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-slate-100 text-slate-500 dark:text-slate-400 dark:bg-slate-800">
          {c.kind === 'organisation' ? <Building2 className="h-4 w-4" /> : <User className="h-4 w-4" />}
        </span>
        <div className="min-w-0 flex-1 space-y-0.5 text-sm">
          {c.email ? <a className="flex items-center gap-1.5 truncate underline-offset-2 hover:underline" href={`mailto:${c.email}`}><Mail className="h-3.5 w-3.5 shrink-0 text-slate-400" />{c.email}</a>
            : <div className="text-slate-400">{t('ct_no_email')}</div>}
          {c.phone && <a className="flex items-center gap-1.5" href={`tel:${c.phone.replace(/\s/g, '')}`}><Phone className="h-3.5 w-3.5 shrink-0 text-slate-400" />{c.phone}</a>}
          {address && <div className="text-slate-500 dark:text-slate-400">{address}</div>}
          {c.iban && <div className="font-mono text-xs text-slate-500 dark:text-slate-400">IBAN {c.iban.replace(/(.{4})/g, '$1 ').trim()}</div>}
          {c.notes && <div className="whitespace-pre-line text-xs text-slate-500 dark:text-slate-400">{c.notes}</div>}
        </div>
        <button className="btn-ghost p-1.5" title={t('edit')} aria-label={t('edit')} onClick={() => setEditing(true)}><Pencil className="h-4 w-4" /></button>
      </div>
      <div className="flex flex-wrap gap-2">
        <button className="btn-secondary flex-1" onClick={() => setSharing(true)}><Link2 className="h-4 w-4" /> {c.share_url ? t('ct_share_active') : t('ct_share')}</button>
        <button className="btn-secondary flex-1" onClick={() => setMailing(true)}><Mail className="h-4 w-4" /> {t('ct_email_balance')}</button>
      </div>
      <ContactSheet contact={c} open={editing} onClose={() => setEditing(false)} />
      <ShareSheet contact={c} open={sharing} onClose={() => setSharing(false)} />
      {mailing && <EmailSheet contactId={c.id} open onClose={() => setMailing(false)} />}
    </div>
  )
}
