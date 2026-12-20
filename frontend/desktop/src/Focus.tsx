import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { Maximize2, Minimize2, X, MessageSquare, StickyNote, FileText } from 'lucide-react'
import type { Card, Request } from './types'
import { label } from './types'
import { RichText } from './Canvas'

type Props = {
  card?: Card
  request: Request
  close: () => void
  edit: (value: string) => void
  children: ReactNode
  title: string
}
export function Focus({ card, request, close, edit, children, title }: Props) {
  const ref = useRef<HTMLDialogElement>(null)
  const [max, setMax] = useState(false)
  const [preview, setPreview] = useState<{ text?: string; image?: string; error?: string }>({})
  const file = card?.data.kind === 'file' ? card.data.text : null
  const note = card?.data.kind === 'note'
  const Icon = file ? FileText : note ? StickyNote : MessageSquare
  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    dialog.querySelector('textarea')?.focus()
    return () => dialog.close()
  }, [])
  useEffect(() => {
    if (!file) return
    let done = false
    request<{ text?: string; image?: string }>('workspace/preview', { path: file })
      .then((data) => {
        if (!done) setPreview(data)
      })
      .catch((err) => {
        if (!done) setPreview({ error: String(err).split('Error: ').at(-1) })
      })
    return () => {
      done = true
    }
  }, [file])
  return (
    <dialog
      ref={ref}
      aria-label={title}
      className={'focus ' + (max ? 'max' : '')}
      onCancel={(e) => {
        e.preventDefault()
        close()
      }}
      onClick={(e) => {
        if (e.target === ref.current) close()
      }}
    >
      <section>
        <header className="heading" onDoubleClick={() => setMax(!max)}>
          <Icon />
          <span>{file ? label(file) : note ? '笔记' : title}</span>
          <button title={max ? '还原' : '最大化'} onClick={() => setMax(!max)}>
            {max ? <Minimize2 /> : <Maximize2 />}
          </button>
          <button title="返回画布" onClick={close}>
            <X />
          </button>
        </header>
        {note ? (
          <textarea
            className="noteEditor"
            placeholder="写笔记…"
            value={card.data.text}
            onChange={(e) => edit(e.target.value)}
          />
        ) : file ? (
          <div className="preview">
            {preview.error ||
              (preview.image ? (
                <img src={preview.image} alt={file} />
              ) : preview.text !== undefined ? (
                /\.md$/i.test(file) ? (
                  <RichText text={preview.text} />
                ) : (
                  <pre>{preview.text}</pre>
                )
              ) : (
                '读取中…'
              ))}
          </div>
        ) : (
          children
        )}
      </section>
    </dialog>
  )
}
