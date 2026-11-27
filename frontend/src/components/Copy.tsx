import { Check, Copy } from 'lucide-react'
import { useState } from 'react'
import { useI18n } from '../lib/i18n'

export function CopyButton({ text }: { text: string }) {
  const { t } = useI18n()
  const [done, setDone] = useState(false)
  return (
    <button
      type="button"
      className="btn-secondary shrink-0 px-2.5"
      onClick={() => navigator.clipboard?.writeText(text).then(() => { setDone(true); setTimeout(() => setDone(false), 1500) })}
      aria-label={t('token_copy')}
    >
      {done ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
    </button>
  )
}
