import { createContext, useContext, useState } from 'react'
import {
  ReactFlow,
  Background,
  BackgroundVariant,
  Handle,
  Position,
  Panel,
  addEdge,
  applyEdgeChanges,
  applyNodeChanges,
  useReactFlow,
  useViewport,
  SelectionMode,
} from '@xyflow/react'
import type { NodeProps } from '@xyflow/react'
import {
  MousePointer2,
  Hand,
  Plus,
  Minus,
  Maximize,
  FileText,
  StickyNote,
  MessageSquare,
  SquareCheckBig,
  Play,
  X,
  Trash2,
  Paperclip,
  CornerDownRight,
  FolderPlus,
  FileOutput,
} from 'lucide-react'
import Markdown from 'react-markdown'
import { label, kinds, makeCard, statuses } from './types'
import type { Board, Card, Kind } from './types'

export type Actions = {
  update: (change: (b: Board) => Board) => void
  send: (text: string, task?: Card) => void
  files: () => void
  focusChat: () => void
  busy: boolean
  resume: (run: string) => void
  interrupt: (run: string) => void
}
const ActionsContext = createContext<Actions>(null!)
const symbols = {
  note: StickyNote,
  file: FileText,
  chat: MessageSquare,
  task: SquareCheckBig,
  result: FileOutput,
}
export function RichText({ text }: { text: string }) {
  return (
    <Markdown
      components={{
        img: ({ alt }) => <span>{alt}</span>,
        a: ({ children }) => <span className="link">{children}</span>,
      }}
    >
      {text}
    </Markdown>
  )
}

function Material({ id, data, selected }: NodeProps<Card>) {
  const { update, send, focusChat, busy, resume, interrupt } = useContext(ActionsContext)
  const { getNode } = useReactFlow<Card>()
  const { kind, text, run, status } = data
  const Icon = symbols[kind]
  const editable = kind === 'note' || (kind === 'task' && !run)
  function change(value: string) {
    update((b) => ({
      ...b,
      nodes: b.nodes.map((n) => (n.id === id ? { ...n, data: { ...n.data, text: value } } : n)),
    }))
  }
  function attach() {
    update((b) => ({ ...b, nodes: b.nodes.map((n) => (n.id === id ? { ...n, selected: true } : n)) }))
    focusChat()
  }
  return (
    <article className={'material ' + kind + (selected ? ' chosen' : '')}>
      <Handle type="target" position={Position.Left} />
      <header>
        <Icon size={16} />
        {kinds[kind]}
        {status && <span className="runState">{statuses[status]}</span>}
        <button className="nodrag" title="引用到对话" onClick={attach}>
          <Paperclip />
        </button>
      </header>
      {editable ? (
        <textarea
          className="nodrag nowheel"
          value={text}
          placeholder={kind === 'note' ? '写笔记…' : '输入任务…'}
          onChange={(e) => change(e.target.value)}
          onKeyDown={(e) => e.stopPropagation()}
        />
      ) : kind === 'file' ? (
        <div className="filename">
          <strong>{label(text)}</strong>
          <small>{text}</small>
        </div>
      ) : (
        <div className="cardBody nodrag nowheel">
          <RichText text={text} />
        </div>
      )}
      {kind === 'task' && !run && (
        <button
          className="run nodrag"
          disabled={!text.trim() || busy}
          onClick={() => send(text, getNode(id))}
        >
          <Play />
          执行
        </button>
      )}
      {run && status === 'interrupted' && (
        <button className="run nodrag" disabled={busy} onClick={() => resume(run)}>
          <Play />
          继续
        </button>
      )}
      {run && ['queued', 'running', 'approval'].includes(status || '') && (
        <button className="run nodrag" onClick={() => interrupt(run)}>
          中断
        </button>
      )}
      <Handle type="source" position={Position.Right} />
    </article>
  )
}
const nodeTypes = { card: Material }

export function Canvas({ board, actions }: { board: Board; actions: Actions }) {
  const { update, files } = actions
  const flow = useReactFlow<Card>()
  const { zoom } = useViewport()
  const [pan, setPan] = useState(false)
  function create(kind: Kind, point?: { x: number; y: number }, text = '') {
    const bounds = document.querySelector('.react-flow')!.getBoundingClientRect()
    const center =
      point ||
      flow.screenToFlowPosition({ x: bounds.left + bounds.width / 2, y: bounds.top + bounds.height / 2 })
    const node = makeCard(kind, text, Math.round(center.x - 130), Math.round(center.y - 80))
    update((b) => {
      while (
        b.nodes.some(
          (n) =>
            Math.abs(n.position.x - node.position.x) < 28 &&
            Math.abs(n.position.y - node.position.y) < 28,
        )
      ) {
        node.position.x += 32
        node.position.y += 32
      }
      return {
        ...b,
        nodes: [...b.nodes.map((n) => ({ ...n, selected: false })), { ...node, selected: true }],
      }
    })
  }
  function remove() {
    const ids = new Set(board.nodes.filter((n) => n.selected).map((n) => n.id))
    update((b) => ({
      ...b,
      nodes: b.nodes.filter((n) => !ids.has(n.id)),
      edges: b.edges.filter((e) => !e.selected && !ids.has(e.source) && !ids.has(e.target)),
    }))
  }
  return (
    <ActionsContext.Provider value={actions}>
      <ReactFlow<Card>
        nodes={board.nodes}
        edges={board.edges}
        nodeTypes={nodeTypes}
        defaultViewport={board.viewport}
        minZoom={0.22}
        maxZoom={2.5}
        proOptions={{ hideAttribution: true }}
        onNodesChange={(changes) => update((b) => ({ ...b, nodes: applyNodeChanges(changes, b.nodes) }))}
        onEdgesChange={(changes) => update((b) => ({ ...b, edges: applyEdgeChanges(changes, b.edges) }))}
        onConnect={(connection) => update((b) => ({ ...b, edges: addEdge(connection, b.edges) }))}
        onMoveEnd={(_, viewport) => update((b) => ({ ...b, viewport }))}
        onDragOver={(e) => {
          e.preventDefault()
          e.dataTransfer.dropEffect = 'copy'
        }}
        onDrop={(e) => {
          e.preventDefault()
          const path = e.dataTransfer.getData('application/miniharness-file')
          if (path) create('file', flow.screenToFlowPosition({ x: e.clientX, y: e.clientY }), path)
        }}
        multiSelectionKeyCode={['Control', 'Meta', 'Shift']}
        selectionMode={SelectionMode.Partial}
        selectionOnDrag={!pan}
        panOnDrag={pan || [1, 2]}
        deleteKeyCode={['Delete', 'Backspace']}
      >
        <Background variant={BackgroundVariant.Dots} color="#c9cbd4" gap={20} size={1.25} />
        {!board.nodes.length && (
          <div className="starter">
            <button className="startFile" onClick={files}>
              <FolderPlus />
              <span>添加文件</span>
            </button>
            <button className="startNote" onClick={() => create('note')}>
              <StickyNote />
              <span>新建笔记</span>
            </button>
            <button className="startTask" onClick={() => create('task')}>
              <SquareCheckBig />
              <span>创建任务</span>
            </button>
          </div>
        )}
        <Panel position="bottom-center" className="toolbar">
          <button title="选择" className={!pan ? 'pressed' : ''} onClick={() => setPan(false)}>
            <MousePointer2 />
          </button>
          <button title="平移" className={pan ? 'pressed' : ''} onClick={() => setPan(true)}>
            <Hand />
          </button>
          <i />
          <button title="新建笔记" onClick={() => create('note')}>
            <StickyNote />
          </button>
          <button title="添加文件" onClick={files}>
            <FileText />
          </button>
          <button title="创建任务" onClick={() => create('task')}>
            <SquareCheckBig />
          </button>
          {board.nodes.some((n) => n.selected) && (
            <button title="引用选中节点" onClick={actions.focusChat}>
              <CornerDownRight />
            </button>
          )}
          {(board.nodes.some((n) => n.selected) || board.edges.some((e) => e.selected)) && (
            <button title="删除所选" onClick={remove}>
              <Trash2 />
            </button>
          )}
        </Panel>
        <Panel position="bottom-left" className="zoom">
          <button title="缩小" onClick={() => flow.zoomOut()}>
            <Minus />
          </button>
          <button title="恢复原始比例" onClick={() => flow.zoomTo(1)}>
            {Math.round(zoom * 100)}%
          </button>
          <button title="放大" onClick={() => flow.zoomIn()}>
            <Plus />
          </button>
          <button
            title="适应画布"
            onClick={() =>
              board.nodes.length
                ? flow.fitView({ padding: 0.16, maxZoom: 1 })
                : flow.setViewport({ x: 0, y: 0, zoom: 1 })
            }
          >
            <Maximize />
          </button>
        </Panel>
      </ReactFlow>
    </ActionsContext.Provider>
  )
}
