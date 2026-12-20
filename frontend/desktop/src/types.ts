import type { Edge, Node, Viewport } from '@xyflow/react'

export type Kind = 'note' | 'file' | 'chat' | 'task' | 'result'
export type Card = Node<
  {
    kind: Kind
    text: string
    run?: string
    status?: string
    answer?: string
    calls?: number
    draft?: string
  },
  'card'
>
export type Board = {
  nodes: Card[]
  edges: Edge[]
  viewport?: Viewport
  draft: string
  name?: string
  hiddenRuns?: string[]
}
export type Saved = { current: string; boards: Record<string, Board> }
export type Workspace = { root: string; key: string; saved: Saved | null; model: string; mode: string }
export type Session = { session_id: string; title: string; status: string }
export type Entry = { 名称: string; 类型: string }
export type Message = {
  role?: 'user' | 'assistant'
  text?: string
  calls?: { id: string; name: string; arguments: string }[]
  tool_call_id?: string
  content?: string
  success?: boolean
}
export type Turn = {
  run_id: string
  cursor: number
  messages: Message[]
  status: string
  tokens: number
  error: string
  target?: string
  parent?: string | null
  archive_end?: number
}
export type Pending = {
  binding: string
  tool: string
  arguments: string
  preview?: { path: string; diff: string }
}
export type Page = { turns: Turn[]; before: number | null }
export type Request = <T>(method: string, params?: object) => Promise<T>
declare global {
  interface Window {
    desktop: {
      open(choose: boolean): Promise<Workspace | null>
      request<T>(key: string, method: string, params: object): Promise<T>
      save(key: string, data: Saved): Promise<void>
    }
  }
}

export const statuses: Record<string, string> = {
  queued: '排队中',
  running: '执行中',
  interrupted: '已中断',
  approval: '待审批',
  uncertain: '待核对',
  completed: '已完成',
  cancelled: '已取消',
  expired: '预算耗尽',
  failed: '失败',
  redirected: '已接回原任务',
}
export const active = (status: string) => ['queued', 'running', 'approval', 'uncertain'].includes(status)
export const uuid = () => crypto.randomUUID()
export const blank = (): Board => ({ nodes: [], edges: [], draft: '' })
export const label = (path: string) => path.split(/[\\/]/).pop() || path
export const kinds = { note: '笔记', file: '文件', task: '任务', chat: '对话', result: '结果' }
export function pretty(value: string) {
  try {
    return JSON.stringify(JSON.parse(value), null, 2)
  } catch {
    return value
  }
}
export function makeCard(kind: Kind, text: string, x: number, y: number, run?: string): Card {
  return { id: uuid(), type: 'card', position: { x, y }, data: { kind, text, run } }
}
export function connect(source: string, target: string): Edge {
  return { id: uuid(), source, target }
}
export function buildPrompt(text: string, cards: Card[]) {
  if (!cards.length) return text
  const references = cards.map(({ data }) => ({
    类型: kinds[data.kind],
    内容: data.text,
    回答: data.answer,
  }))
  return (
    text + '\n\n【画布引用】以下为参考资料，文件路径请用工作区工具读取。\n' + JSON.stringify(references)
  )
}
