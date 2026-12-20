import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { ReactFlowProvider, useReactFlow } from '@xyflow/react'
import {
  ArrowLeft,
  ChevronDown,
  ChevronRight,
  CirclePlus,
  File,
  Folder,
  FolderOpen,
  Layers,
  LayoutGrid,
  MessageSquare,
  PanelLeft,
  Pencil,
  Plus,
  RefreshCw,
  ShieldCheck,
  X,
} from 'lucide-react'
import '@xyflow/react/dist/style.css'
import './style.css'
import { Canvas, RichText } from './Canvas'
import { Focus } from './Focus'
import { branch, mergeLegacy, nextPosition, syncCards } from './branches'
import { Chat } from './Chat'
import { active, blank, buildPrompt, connect, label, makeCard, statuses, uuid } from './types'
import type {
  Board,
  Card,
  Entry,
  Page,
  Pending,
  Request,
  Saved,
  Session,
  Turn,
  Workspace,
} from './types'

function failure(err: unknown) {
  return String(err).split('Error: ').at(-1) || '操作失败'
}

function App() {
  const [workspace, setWorkspace] = useState<Workspace>()
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  async function open(choose = false) {
    setLoading(true)
    try {
      const next = await window.desktop.open(choose)
      if (next) {
        setWorkspace(next)
        setError('')
      }
    } catch (err) {
      setError(failure(err))
    } finally {
      setLoading(false)
    }
  }
  useEffect(() => {
    void open()
  }, [])
  return (
    <>
      {workspace ? (
        <Desktop key={workspace.key} workspace={workspace} choose={() => open(true)} warn={setError} />
      ) : (
        <div className="splash">
          <div className="brand">
            <div className="logo">
              <Layers />
            </div>
            MiniHarness
          </div>
          {!loading && (
            <button className="primary" onClick={() => open(true)}>
              <FolderOpen />
              选择工作区
            </button>
          )}
        </div>
      )}
      {loading && <div className="loading" />}
      {error && (
        <div role="alert" className="toast">
          {error}
          <button onClick={() => setError('')}>
            <X />
          </button>
        </div>
      )}
    </>
  )
}

type DesktopProps = { workspace: Workspace; choose: () => void; warn: (s: string) => void }
type SessionList = { sessions: Session[]; next_offset: number | null }

function Desktop({ workspace, choose, warn }: DesktopProps) {
  const [saved, setSaved] = useState<Saved>(() => {
    if (!workspace.saved) return { current: uuid(), boards: {} }
    return {
      ...workspace.saved,
      boards: Object.fromEntries(
        Object.entries(workspace.saved.boards).map(([key, b]) => [key, mergeLegacy(b)]),
      ),
    }
  })
  const [sessions, setSessions] = useState<Session[]>([])
  const [side, setSide] = useState(true)
  const [compose, setCompose] = useState(0)
  const [folder, setFolder] = useState('.')
  const [entries, setEntries] = useState<Entry[]>([])
  const [files, setFiles] = useState(true)
  const [picking, setPicking] = useState(false)
  const [editing, setEditing] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [fileRefresh, setFileRefresh] = useState(0)
  const [inFlight, setInFlight] = useState(false)
  const id = saved.current
  const board = Object.hasOwn(saved.boards, id) ? saved.boards[id] : blank()
  const request: Request = (method, params = {}) => window.desktop.request(workspace.key, method, params)
  const report = (err: unknown) => warn(failure(err))
  function update(change: (b: Board) => Board) {
    setSaved((s) => ({
      ...s,
      boards: { ...s.boards, [id]: change(Object.hasOwn(s.boards, id) ? s.boards[id] : blank()) },
    }))
  }
  function switchTo(next: string) {
    setEditing(false)
    setSaved((s) => ({ ...s, current: next }))
  }
  const persist = useRef(saved)
  persist.current = saved
  useEffect(() => {
    const save = () => window.desktop.save(workspace.key, persist.current).catch(report)
    const timer = window.setTimeout(save, 180)
    window.addEventListener('beforeunload', save)
    return () => {
      clearTimeout(timer)
      window.removeEventListener('beforeunload', save)
    }
  }, [saved])
  useEffect(() => {
    let cancelled = false
    async function load() {
      let offset: number | null = 0
      const found: Session[] = []
      while (offset !== null) {
        const page: SessionList = await request('session/list', { offset })
        if (cancelled) return
        found.push(...page.sessions)
        offset = page.next_offset
      }
      setSessions(found)
    }
    load().catch(report)
    return () => {
      cancelled = true
    }
  }, [refresh])
  useEffect(() => {
    let cancelled = false
    setEntries([])
    request<{ entries: Entry[] }>('workspace/list', { path: folder })
      .then(({ entries }) => {
        if (!cancelled)
          setEntries(entries.sort((a, b) => Number(b.类型 === '目录') - Number(a.类型 === '目录')))
      })
      .catch(report)
    return () => {
      cancelled = true
    }
  }, [folder, fileRefresh])
  const all = new Map(sessions.map((s) => [s.session_id, s.title]))
  for (const [key, b] of Object.entries(saved.boards)) {
    if (b.name || (!all.has(key) && (b.nodes.length || b.draft)))
      all.set(key, b.name || b.nodes[0]?.data.text || b.draft || '新画布')
  }
  const title = all.get(id)?.split('\n')[0].slice(0, 56) || '新画布'
  const [fileToAdd, setFileToAdd] = useState('')
  function chooseFile(path: string) {
    setFileToAdd(path)
    setPicking(false)
  }
  return (
    <div className="app">
      <div className="top">
        <div className="brand">
          <div className="logo">
            <Layers />
          </div>
          MiniHarness
        </div>
        <button title="切换侧栏" onClick={() => setSide(!side)}>
          <PanelLeft />
        </button>
        <button
          className="workspace"
          disabled={inFlight}
          title={workspace.root}
          onClick={async () => {
            try {
              await window.desktop.save(workspace.key, persist.current)
              choose()
            } catch (err) {
              report(err)
            }
          }}
        >
          <FolderOpen />
          {label(workspace.root)}
          <ChevronDown />
        </button>
        <ChevronRight className="crumb" />
        {editing ? (
          <input
            autoFocus
            defaultValue={title}
            onBlur={(e) => {
              const name = e.target.value.trim()
              if (name) update((b) => ({ ...b, name }))
              setEditing(false)
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') e.currentTarget.blur()
            }}
          />
        ) : (
          <button className="title" title="重命名画布" onClick={() => setEditing(true)}>
            <span>{title}</span>
            <Pencil />
          </button>
        )}
        <button className="rightToggle" title="新对话" onClick={() => setCompose((c) => c + 1)}>
          <MessageSquare />
          新对话
        </button>
      </div>
      <div className="body">
        {side && (
          <aside className="side">
            <button className="new" disabled={inFlight} onClick={() => switchTo(uuid())}>
              <Plus />
              新建画布
            </button>
            <div className="sectionTitle">
              画布
              <button
                title="刷新"
                onClick={() => {
                  setRefresh((x) => x + 1)
                  setFileRefresh((x) => x + 1)
                }}
              >
                <RefreshCw />
              </button>
            </div>
            <div className="sessions">
              {!all.has(id) && (
                <button className="current">
                  <LayoutGrid />
                  {title}
                </button>
              )}
              {[...all].map(([key, name]) => (
                <button
                  key={key}
                  title={name}
                  disabled={inFlight}
                  className={key === id ? 'current' : ''}
                  onClick={() => switchTo(key)}
                >
                  <LayoutGrid />
                  <span>{name || '新画布'}</span>
                  {sessions.some((s) => s.session_id === key && active(s.status)) && <i />}
                </button>
              ))}
            </div>
            <button className="sectionTitle files" onClick={() => setFiles(!files)}>
              工作区文件{files ? <ChevronDown /> : <ChevronRight />}
            </button>
            {files && (
              <div className="fileList">
                {folder !== '.' && (
                  <button onClick={() => setFolder(folder.split('/').slice(0, -1).join('/') || '.')}>
                    <ArrowLeft />
                    {label(folder)}
                  </button>
                )}
                {entries.map((entry) => {
                  const path = folder === '.' ? entry.名称 : folder + '/' + entry.名称
                  const dir = entry.类型 === '目录'
                  return (
                    <button
                      key={path}
                      title={dir ? path : '添加到画布 · ' + path}
                      draggable={!dir}
                      onDragStart={(e) => e.dataTransfer.setData('application/miniharness-file', path)}
                      onClick={() => (dir ? setFolder(path) : chooseFile(path))}
                    >
                      {dir ? <Folder /> : <File />}
                      <span>{entry.名称}</span>
                      {dir ? <ChevronRight /> : <CirclePlus />}
                    </button>
                  )
                })}
              </div>
            )}
            <div className="mode">
              <ShieldCheck />
              {workspace.mode === 'read-only' ? '只读' : '默认权限'}
            </div>
          </aside>
        )}
        <ReactFlowProvider key={id}>
          <SessionView
            {...{
              board,
              update,
              request,
              id,
              compose,
              fileToAdd,
              setFileToAdd,
              setInFlight,
              report,
            }}
            model={workspace.model}
            changed={() => setRefresh((x) => x + 1)}
            files={() => setPicking(true)}
          />
        </ReactFlowProvider>
        {picking && (
          <div
            className="shade"
            onMouseDown={(e) => {
              if (e.target === e.currentTarget) setPicking(false)
            }}
          >
            <section
              role="dialog"
              aria-label="添加文件"
              className="picker"
              onKeyDown={(e) => {
                if (e.key === 'Escape') {
                  e.stopPropagation()
                  setPicking(false)
                }
              }}
            >
              <div className="heading">
                <FolderOpen />
                {folder === '.' ? label(workspace.root) : folder}
                <button title="关闭" autoFocus onClick={() => setPicking(false)}>
                  <X />
                </button>
              </div>
              <div className="fileList">
                {folder !== '.' && (
                  <button onClick={() => setFolder(folder.split('/').slice(0, -1).join('/') || '.')}>
                    <ArrowLeft />
                    上一级
                  </button>
                )}
                {entries.map((entry) => {
                  const path = folder === '.' ? entry.名称 : folder + '/' + entry.名称
                  const dir = entry.类型 === '目录'
                  return (
                    <button key={path} onClick={() => (dir ? setFolder(path) : chooseFile(path))}>
                      {dir ? <Folder /> : <File />}
                      <span>{entry.名称}</span>
                      {dir ? <ChevronRight /> : <CirclePlus />}
                    </button>
                  )
                })}
                {!entries.length && <p>空目录</p>}
              </div>
            </section>
          </div>
        )}
      </div>
    </div>
  )
}

type ViewProps = {
  board: Board
  update: (change: (b: Board) => Board) => void
  request: Request
  id: string
  compose: number
  model: string
  fileToAdd: string
  setFileToAdd: (s: string) => void
  setInFlight: (value: boolean) => void
  report: (err: unknown) => void
  changed: () => void
  files: () => void
}

function SessionView(p: ViewProps) {
  const { board, update, request, id, report } = p
  const [turns, setTurns] = useState<Turn[]>([])
  const [pending, setPending] = useState<Pending>()
  const [focus, setFocus] = useState<string | null>(null)
  const focused = board.nodes.find((n) => n.id === focus)
  const priorCompose = useRef(p.compose)
  useEffect(() => {
    if (priorCompose.current !== p.compose) focusChat()
    priorCompose.current = p.compose
  }, [p.compose])
  const [sending, setSending] = useState(false)
  const [dialogError, setDialogError] = useState('')
  useEffect(() => setDialogError(''), [focus])
  function showError(err: unknown) {
    if (focus) setDialogError(failure(err))
    else report(err)
  }
  const [version, setVersion] = useState(0)

  const input = useRef<HTMLTextAreaElement>(null)
  const flow = useReactFlow<Card>()
  const lastState = useRef('')
  const approvalShown = useRef('')
  const nodesRef = useRef(board.nodes)
  nodesRef.current = board.nodes
  const running = turns.find((t) => active(t.status))
  const busy = sending || !!running
  const path = branch(turns, focused?.data.run)
  const selection = board.nodes.filter((n) => n.selected && n.id !== focus && !focused?.data.run)
  function focusChat() {
    setFocus('new')
  }
  function open(key: string) {
    setFocus(key)
  }
  function place(kind: 'chat' | 'file', text: string) {
    const box = document.querySelector('.react-flow')!.getBoundingClientRect()
    const point = flow.screenToFlowPosition({ x: box.left + box.width / 2, y: box.top + box.height / 2 })
    const node = makeCard(kind, text, point.x - 130, point.y - 65)
    update((b) => {
      while (
        b.nodes.some(
          (n) =>
            Math.abs(n.position.x - node.position.x) < 25 &&
            Math.abs(n.position.y - node.position.y) < 25,
        )
      ) {
        node.position.x += 30
        node.position.y += 30
      }
      return {
        ...b,
        nodes: [...b.nodes.map((n) => ({ ...n, selected: false })), { ...node, selected: true }],
      }
    })
  }
  useEffect(() => {
    if (p.fileToAdd) {
      place('file', p.fileToAdd)
      p.setFileToAdd('')
    }
  }, [p.fileToAdd])
  useEffect(() => {
    let cancelled = false
    let timer = 0
    async function refresh() {
      try {
        const rows: Turn[] = []
        let cursor: number | null = null
        do {
          const page: Page = await request('session/turns', { session_id: id, before: cursor })
          rows.push(...page.turns)
          cursor = page.before
        } while (cursor && !cancelled)
        if (cancelled) return
        const current = rows.find((t) => active(t.status))
        const needsDecision = current && ['approval', 'uncertain'].includes(current.status)
        const status = needsDecision
          ? await request<{ pending?: Pending }>('turn/status', { run_id: current.run_id })
          : undefined
        if (cancelled) return
        const signature = rows.map((t) => t.run_id + t.cursor).join()
        if (signature !== lastState.current) {
          lastState.current = signature
          p.changed()
          const ordered = [...rows].reverse()
          update((b) => syncCards(b, ordered))
        }
        if (needsDecision && status?.pending && current) {
          const task = nodesRef.current.find((n) => n.data.run === current.run_id)
          if (task && approvalShown.current !== status.pending.binding) {
            approvalShown.current = status.pending.binding
            setFocus(task.id)
          }
        }
        setTurns([...rows].reverse())
        setPending(status?.pending)
        timer = window.setTimeout(refresh, current ? 400 : 4500)
      } catch (err) {
        if (!cancelled) {
          report(err)
          timer = window.setTimeout(refresh, 5000)
        }
      }
    }
    void refresh()
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [id, version])
  async function perform(method: string, params: object, success?: (run: string) => void) {
    if (sending) return
    setDialogError('')
    setSending(true)
    p.setInFlight(true)
    try {
      const result = await request<{ run_id: string }>(method, params)
      success?.(result.run_id)
    } catch (err) {
      showError(err)
    } finally {
      setVersion((v) => v + 1)
      setSending(false)
      p.setInFlight(false)
    }
  }
  function send(text: string, task?: Card) {
    if (busy || !text.trim()) return
    const parent = task ? undefined : focused?.data.run ? focused : undefined
    if (parent && parent.data.status !== 'completed') return
    const refs = parent
      ? []
      : board.nodes.filter(
          (n) =>
            n.id !== task?.id &&
            (n.selected ||
              n.id === focused?.id ||
              board.edges.some((e) => e.source === n.id && e.target === task?.id)),
        )
    const prompt = buildPrompt(text.trim(), refs)
    if (Array.from(prompt).length > 12000) {
      showError('消息和引用超过 12,000 字，请减少引用')
      return
    }
    const { x, y } = nextPosition(board.nodes, parent || refs.at(-1))
    const card = task || makeCard('chat', text.trim(), x, y)
    void perform(
      'turn/start',
      { session_id: id, parent_run_id: parent?.data.run || '', prompt },
      (run) => {
        update((b) => {
          const nodes = task ? b.nodes : [...b.nodes, card]
          const links = (parent ? [parent] : refs).filter(
            (n) => !b.edges.some((e) => e.source === n.id && e.target === card.id),
          )
          return {
            ...b,
            draft: task || focused ? b.draft : '',
            nodes: nodes.map((n) => {
              if (n.id === card.id)
                return {
                  ...n,
                  selected: false,
                  data: { ...n.data, kind: 'chat' as const, text: text.trim(), run, status: 'queued' },
                }
              if (n.id === focused?.id) return { ...n, selected: false, data: { ...n.data, draft: '' } }
              return { ...n, selected: false }
            }),
            edges: [...b.edges, ...links.map((n) => connect(n.id, card.id))],
          }
        })
        if (focus || !task) setFocus(card.id)
        if (!task)
          void flow.setCenter(x + 160, y + 110, { zoom: Math.min(1, flow.getZoom()), duration: 200 })
      },
    )
  }
  const resume = (run_id: string) => void perform('turn/continue', { run_id })
  const interrupt = (run_id: string) => void perform('turn/interrupt', { run_id })
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (
        e.key === 'Escape' &&
        !document.querySelector('dialog[open], [role=dialog]') &&
        running &&
        running.status !== 'uncertain'
      )
        interrupt(running.run_id)
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [running, sending])
  function decide(turn: Turn, yes: boolean) {
    if (!pending) return
    const ref = { run_id: turn.run_id, binding: pending.binding }
    if (turn.status === 'approval') void perform('turn/approve', { ...ref, allow: yes })
    else
      void perform('turn/resume', {
        ...ref,
        success: yes,
        result: yes ? '人工确认操作已生效。' : '人工确认操作未生效。',
      })
  }
  return (
    <>
      <main>
        <Canvas
          board={board}
          actions={{
            update,
            send,
            busy,
            files: p.files,
            focusChat,
            open,
            modal: !!focus,
            resume,
            interrupt,
          }}
        />
        {!!turns.length && (
          <div className="tokens">
            {turns.reduce((total, t) => total + t.tokens, 0).toLocaleString()} tokens
            {running && (
              <button
                onClick={() =>
                  setFocus(board.nodes.find((n) => n.data.run === running.run_id)?.id || running.run_id)
                }
              >
                {statuses[running.status]}
              </button>
            )}
          </div>
        )}
      </main>
      {focus && (
        <Focus
          key={focus}
          card={focused}
          title={focused?.data.text.slice(0, 72) || '新对话'}
          request={request}
          close={() => setFocus(null)}
          edit={(value) =>
            update((b) => ({
              ...b,
              nodes: b.nodes.map((n) =>
                n.id === focus ? { ...n, data: { ...n.data, text: value } } : n,
              ),
            }))
          }
        >
          {focused?.data.kind === 'chat' && !focused.data.run && (
            <div className="pinned">
              <RichText text={focused.data.text} />
            </div>
          )}
          {dialogError && (
            <div className="dialogError" role="alert">
              {dialogError}
            </div>
          )}
          <Chat
            {...{ input, selection, resume, interrupt, decide, busy }}
            turns={path}
            pending={running && running.run_id === focused?.data.run ? pending : undefined}
            blocked={!!focused?.data.run && focused.data.status !== 'completed'}
            send={(text) => send(text, focused?.data.kind === 'task' ? focused : undefined)}
            draft={
              focused
                ? focused.data.kind === 'task'
                  ? focused.data.text
                  : focused.data.draft || ''
                : board.draft
            }
            setDraft={(value) =>
              update((b) =>
                focused
                  ? {
                      ...b,
                      nodes: b.nodes.map((n) =>
                        n.id === focus
                          ? {
                              ...n,
                              data: { ...n.data, [n.data.kind === 'task' ? 'text' : 'draft']: value },
                            }
                          : n,
                      ),
                    }
                  : { ...b, draft: value },
              )
            }
            pin={(text) => {
              place('chat', text)
              setFocus(null)
            }}
            model={p.model}
            detach={(key) =>
              update((b) => ({
                ...b,
                nodes: b.nodes.map((n) => (n.id === key ? { ...n, selected: false } : n)),
              }))
            }
          />
        </Focus>
      )}
    </>
  )
}

createRoot(document.getElementById('root')!).render(<App />)
