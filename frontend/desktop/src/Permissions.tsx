import { useEffect, useRef, useState } from 'react'
import { Check, ChevronUp, ShieldCheck } from 'lucide-react'
import type { Request } from './types'

type Profile = { mode: string; label: string; description: string }
type Props = { session: string; request: Request; report: (error: unknown) => void }

export function Permissions({ session, request, report }: Props) {
  const [options, setOptions] = useState<Profile[]>([])
  const [mode, setMode] = useState('')
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const current = options.find((item) => item.mode === mode)

  useEffect(() => {
    let active = true
    const refresh = () => {
      request<{ mode: string }>('permissions/get', { session_id: session })
        .then((data) => { if (active) setMode(data.mode) })
        .catch((err) => { if (active) report(err) })
    }
    request<{ profiles: Profile[] }>('permissions/list')
      .then((data) => { if (active) setOptions(data.profiles) })
      .catch((err) => { if (active) report(err) })
    refresh()
    window.addEventListener('focus', refresh)
    return () => {
      active = false
      window.removeEventListener('focus', refresh)
    }
  }, [session])

  async function choose(next: string) {
    setOpen(false)
    if (next === mode || busy) return
    setBusy(true)
    try {
      const result = await request<{ mode: string }>('permissions/set', { session_id: session, mode: next })
      setMode(result.mode)
    } catch (err) {
      report(err)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div
      className="mode"
      onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false) }}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          setOpen(false)
          trigger.current?.focus()
        }
      }}
    >
      <button
        ref={trigger}
        className="modeTrigger"
        aria-label={'会话权限 · ' + (current?.label ?? '加载中')}
        aria-expanded={open}
        title={current?.description}
        disabled={busy || options.length < 2 || !current}
        onClick={() => setOpen(!open)}
      >
        <ShieldCheck />{current?.label ?? '读取权限中…'}{options.length > 1 && <ChevronUp />}
      </button>
      {open && (
        <div className="modeMenu" role="group" aria-label="会话权限">
          {options.map((item) => (
            <button key={item.mode} aria-pressed={item.mode === mode} onClick={() => choose(item.mode)}>
              <div>{item.label}<small>{item.description}</small></div>
              {item.mode === mode && <Check />}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
