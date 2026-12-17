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
  PanelRight,
  Pencil,
  Plus,
  RefreshCw,
  ShieldCheck,
  X,
} from 'lucide-react'
import '@xyflow/react/dist/style.css'
import './style.css'
import { Canvas } from './Canvas'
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
          <div className="brand"><div className="logo"><Layers /></div>MiniHarness</div>
          {!loading && (
            <button className="primary" onClick={() => open(true)}><FolderOpen />选择工作区</button>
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
  const [saved, setSaved] = useState<Saved>(() => workspace.saved || { current: uuid(), boards: {} })
  const [sessions, setSessions] = useState<Session[]>([])
  const [side, setSide] = useState(true)
  const [chat, setChat] = useState(true)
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
        <button className="rightToggle" title="切换对话" onClick={() => setChat(!chat)}>
          <PanelRight />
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
              会话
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
              chat,
              setChat,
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
  chat: boolean
  setChat: (b: boolean) => void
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
  const [before, setBefore] = useState<number | null>(null)
  const [sending, setSending] = useState(false)
  const [version, setVersion] = useState(0)
  const [count, setCount] = useState(1)
  const input = useRef<HTMLTextAreaElement>(null)
  const flow = useReactFlow<Card>()
  const lastState = useRef('')
  const results = board.nodes.filter((n) => n.data.kind === 'result').length
  const previousResults = useRef(results)
  useEffect(() => {
    const added = results > previousResults.current
    previousResults.current = results
    if (!added) return
    const timer = setTimeout(() => flow.fitView({ padding: 0.1, maxZoom: 1, duration: 200 }), 80)
    return () => clearTimeout(timer)
  }, [results])
  const selection = board.nodes.filter((n) => n.selected)
  const running = turns.find((t) => active(t.status))
  const busy = sending || !!running
  function focusChat() {
    p.setChat(true)
    requestAnimationFrame(() => input.current?.focus())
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
        for (let i = 0; i < count; i++) {
          const page: Page = await request('session/turns', { session_id: id, before: cursor })
          rows.push(...page.turns)
          cursor = page.before
          if (!cursor) break
        }
        if (cancelled) return
        const current = rows.find((t) => active(t.status))
        const needsDecision = current && ['approval', 'uncertain'].includes(current.status)
        const status = needsDecision
          ? await request<{ pending?: Pending }>('turn/status', { run_id: current.run_id })
          : undefined
        if (cancelled) return
        const signature = rows.map((t) => t.run_id + t.status).join()
        if (signature !== lastState.current) {
          lastState.current = signature
          p.changed()
          if (needsDecision) p.setChat(true)
          update((b) => syncCards(b, rows))
        }
        setBefore(cursor)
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
  }, [id, version, count])
  async function perform(method: string, params: object, success?: (run: string) => void) {
    if (sending) return
    setSending(true)
    p.setInFlight(true)
    try {
      const result = await request<{ run_id: string }>(method, params)
      success?.(result.run_id)
    } catch (err) {
      report(err)
    } finally {
      setVersion((v) => v + 1)
      setSending(false)
      p.setInFlight(false)
    }
  }
  function send(text: string, task?: Card) {
    if (busy || !text.trim()) return
    const refs = board.nodes.filter(
      (n) =>
        n.id !== task?.id &&
        (n.selected || board.edges.some((e) => e.source === n.id && e.target === task?.id)),
    )
    const prompt = buildPrompt(text.trim(), refs)
    if (Array.from(prompt).length > 12000) {
      report('消息和引用超过 12,000 字，请减少引用')
      return
    }
    const bounds = document.querySelector('.react-flow')!.getBoundingClientRect()
    const point = flow.screenToFlowPosition({ x: bounds.left + 32, y: bounds.top + 60 })
    const position = refs.length
      ? { x: Math.max(...refs.map((n) => n.position.x)) + 325, y: refs[0].position.y }
      : point
    const card = task || makeCard('task', text.trim(), position.x, position.y)
    if (!task)
      while (
        board.nodes.some(
          (n) =>
            Math.abs(n.position.x - card.position.x) < 260 &&
            Math.abs(n.position.y - card.position.y) < 175,
        )
      )
        card.position.y += 200
    void perform('turn/start', { session_id: id, prompt }, (run) => {
      update((b) => {
        const nodes = task ? b.nodes : [...b.nodes, card]
        const links = refs.filter((n) => !b.edges.some((e) => e.source === n.id && e.target === card.id))
        return {
          ...b,
          draft: task ? b.draft : '',
          nodes: nodes.map((n) =>
            n.id === card.id
              ? { ...n, selected: false, data: { ...n.data, run, status: 'queued' } }
              : { ...n, selected: false },
          ),
          edges: [...b.edges, ...links.map((n) => connect(n.id, card.id))],
        }
      })
      focusChat()
      setTimeout(() => flow.fitView({ padding: 0.12, maxZoom: 1, duration: 200 }), 120)
    })
  }
  const resume = (run_id: string) => void perform('turn/continue', { run_id })
  const interrupt = (run_id: string) => void perform('turn/interrupt', { run_id })
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (
        e.key === 'Escape' &&
        !document.querySelector('[role=dialog]') &&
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
          actions={{ update, send, busy, files: p.files, focusChat, resume, interrupt }}
        />
        {!!turns.length && (
          <div className="tokens">
            {turns.reduce((total, t) => total + t.tokens, 0).toLocaleString()} tokens
            {running && <button onClick={focusChat}>{statuses[running.status]}</button>}
          </div>
        )}
      </main>
      {p.chat && (
        <Chat
          {...{ input, turns, pending, selection, send, resume, interrupt, decide, busy }}
          draft={board.draft}
          setDraft={(draft) => update((b) => ({ ...b, draft }))}
          close={() => p.setChat(false)}
          pin={(text) => place('chat', text)}
          more={!!before}
          loadMore={() => setCount((c) => c + 1)}
          model={p.model}
          detach={(key) =>
            update((b) => ({
              ...b,
              nodes: b.nodes.map((n) => (n.id === key ? { ...n, selected: false } : n)),
            }))
          }
        />
      )}
    </>
  )
}

function syncCards(board: Board, turns: Turn[]): Board {
  const nodes = [...board.nodes]
  const edges = [...board.edges]
  for (const [i, node] of board.nodes.entries()) {
    if (node.data.kind !== 'task' || !node.data.run) continue
    const turn = turns.find((t) => t.run_id === node.data.run)
    if (!turn) continue
    nodes[i] = { ...node, data: { ...node.data, status: turn.status } }
    if (turn.status !== 'completed' || node.data.status === 'completed') continue
    const answer = turn.messages.at(-1)?.text
    if (!answer) continue
    const result = makeCard('result', answer, node.position.x + 335, node.position.y, turn.run_id)
    while (
      nodes.some(
        (n) =>
          Math.abs(n.position.x - result.position.x) < 275 &&
          Math.abs(n.position.y - result.position.y) < 190,
      )
    )
      result.position.y += 220
    nodes.push(result)
    edges.push(connect(node.id, result.id))
  }
  return { ...board, nodes, edges }
}

createRoot(document.getElementById('root')!).render(<App />)
