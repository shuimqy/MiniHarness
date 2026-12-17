import { useEffect, useRef } from 'react'
import type { RefObject } from 'react'
import {
  ArrowUp,
  Check,
  ChevronRight,
  CircleAlert,
  FileText,
  LoaderCircle,
  MessageSquare,
  Paperclip,
  Pin,
  Play,
  ShieldCheck,
  Square,
  Terminal,
  X,
} from 'lucide-react'
import { RichText } from './Canvas'
import { active, kinds, label, pretty, statuses } from './types'
import type { Card, Message, Pending, Turn } from './types'

type Props = {
  turns: Turn[]
  pending?: Pending
  selection: Card[]
  draft: string
  busy: boolean
  model: string
  input: RefObject<HTMLTextAreaElement | null>
  more: boolean
  loadMore: () => void
  setDraft: (s: string) => void
  send: (s: string) => void
  resume: (id: string) => void
  interrupt: (id: string) => void
  decide: (turn: Turn, yes: boolean) => void
  detach: (id: string) => void
  pin: (text: string) => void
  close: () => void
}
function Tools({ message, messages }: { message: Message; messages: Message[] }) {
  return message.calls?.map((call) => {
    const result = messages.find((m) => m.tool_call_id === call.id)
    return (
      <details className="tool" key={call.id}>
        <summary>
          <ChevronRight />
          <Terminal />
          {call.name}
          {result ? result.success ? <Check className="ok" /> : <CircleAlert className="bad" /> : null}
        </summary>
        <pre>{pretty(call.arguments)}</pre>
        {result && <pre>{pretty(result.content || '')}</pre>}
      </details>
    )
  })
}
function Approval({
  turn,
  pending,
  onDecision,
}: {
  turn: Turn
  pending: Pending
  onDecision: Props['decide']
}) {
  const review = turn.status === 'uncertain'
  return (
    <section className="approval">
      <strong>
        <ShieldCheck />
        {review ? '核对执行结果' : '请求授权'} · {pending.tool}
      </strong>
      {pending.preview ? (
        <>
          <b>{pending.preview.path}</b>
          <pre>
            {pending.preview.diff.split('\n').map((line, i) => (
              <div key={i} className={line.startsWith('+') ? 'add' : line.startsWith('-') ? 'del' : ''}>
                {line}
              </div>
            ))}
          </pre>
        </>
      ) : (
        <pre>{pretty(pending.arguments)}</pre>
      )}
      <div>
        <button onClick={() => onDecision(turn, false)}>{review ? '未生效' : '拒绝'}</button>
        <button className="primary" onClick={() => onDecision(turn, true)}>
          {review ? '已生效' : '允许一次'}
        </button>
      </div>
    </section>
  )
}

export function Chat(p: Props) {
  const log = useRef<HTMLDivElement>(null)
  const latest = p.turns.at(-1)
  const current = p.turns.find((t) => active(t.status))
  const follow = useRef(true)
  useEffect(() => {
    const box = log.current
    if (box && (follow.current || p.pending)) box.scrollTop = box.scrollHeight
  }, [
    latest?.run_id,
    latest?.status,
    latest?.messages.length,
    current?.messages.length,
    p.pending?.binding,
  ])
  return (
    <aside className="chat">
      <div className="heading">
        <MessageSquare />
        对话
        <button title="关闭对话" onClick={p.close}>
          <X />
        </button>
      </div>
      <div
        className="log"
        ref={log}
        onScroll={(e) => {
          const el = e.currentTarget
          follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
        }}
      >
        {p.more && (
          <button className="earlier" onClick={p.loadMore}>
            更早的消息
          </button>
        )}
        {!p.turns.length && (
          <div className="suggestions">
            {['查看项目结构', '总结 README.md', '查找待办事项'].map((title) => (
              <button
                key={title}
                onClick={() => {
                  p.setDraft(title)
                  p.input.current?.focus()
                }}
              >
                {title}
                <ChevronRight />
              </button>
            ))}
          </div>
        )}
        {p.turns.map((turn) => (
          <section key={turn.run_id} className="turn">
            {turn.messages.map(
              (m, i) =>
                m.role && (
                  <div key={i}>
                    {m.text && (
                      <div className={'message ' + m.role}>
                        {m.role === 'user' ? (
                          <div className="bubble">
                            {m.text.split('\n\n【画布引用】')[0]}
                            {m.text.includes('\n\n【画布引用】') && (
                              <details>
                                <summary>画布引用</summary>
                                <pre>{m.text.slice(m.text.indexOf('【画布引用】'))}</pre>
                              </details>
                            )}
                          </div>
                        ) : (
                          <RichText text={m.text} />
                        )}
                        <button title="添加到画布" onClick={() => p.pin(m.text!)}>
                          <Pin />
                        </button>
                      </div>
                    )}
                    <Tools message={m} messages={turn.messages} />
                  </div>
                ),
            )}
            {turn.error && <div className="bad">{turn.error}</div>}
            {turn.status === 'interrupted' && (
              <button className="resume" disabled={p.busy} onClick={() => p.resume(turn.run_id)}>
                <Play />
                继续任务
              </button>
            )}
            {turn.status !== 'completed' && (
              <small className="progress">
                {['queued', 'running'].includes(turn.status) && <LoaderCircle className="spin" />}
                {statuses[turn.status]}
              </small>
            )}
          </section>
        ))}
      </div>
      {current && p.pending && <Approval turn={current} pending={p.pending} onDecision={p.decide} />}
      <div className="composer">
        {!!p.selection.length && (
          <div className="refs">
            {p.selection.map(({ id, data }) => (
              <button key={id} title="取消引用" onClick={() => p.detach(id)}>
                {data.kind === 'file' ? <FileText /> : <Paperclip />}
                <span>{label(data.text) || kinds[data.kind]}</span>
                <X />
              </button>
            ))}
          </div>
        )}
        <textarea
          ref={p.input}
          placeholder="输入消息…"
          value={p.draft}
          onChange={(e) => p.setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault()
              if (!p.busy && p.draft.trim()) {
                follow.current = true
                p.send(p.draft)
              }
            }
          }}
        />
        <footer>
          <span>{p.model}</span>
          {current && current.status !== 'uncertain' ? (
            <button className="primary" title="中断任务" onClick={() => p.interrupt(current.run_id)}>
              <Square fill="currentColor" />
            </button>
          ) : (
            <button
              className="primary"
              title="发送"
              disabled={!p.draft.trim() || p.busy}
              onClick={() => {
                follow.current = true
                p.send(p.draft)
              }}
            >
              <ArrowUp />
            </button>
          )}
        </footer>
      </div>
    </aside>
  )
}
