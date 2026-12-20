import { connect, makeCard } from './types'
import type { Board, Card, Turn } from './types'

// 旧版为同一 run 创建任务和结果两张卡，合并时将所有外部连线转到保留的卡上。
export function mergeLegacy(board: Board): Board {
  const pairs = new Map<string, Card>()
  for (const node of board.nodes) {
    if (node.data.kind === 'task' && node.data.run) pairs.set(node.data.run, node)
  }
  const alias = new Map<string, string>()
  const answers = new Map<string, string>()
  for (const node of board.nodes) {
    if (node.data.kind !== 'result' || !node.data.run) continue
    const task = pairs.get(node.data.run)
    if (task) {
      alias.set(node.id, task.id)
      answers.set(task.id, node.data.text)
    }
  }
  const nodes = board.nodes
    .filter((n) => !alias.has(n.id))
    .map((n) => {
      if (!n.data.run || !['task', 'result'].includes(n.data.kind)) return n
      const result = n.data.kind === 'result'
      return {
        ...n,
        data: {
          ...n.data,
          kind: 'chat' as const,
          text: result ? '' : n.data.text,
          answer: result ? n.data.text : answers.get(n.id) || n.data.answer,
        },
      }
    })
  const edges = board.edges
    .map((e) => ({
      ...e,
      source: alias.get(e.source) || e.source,
      target: alias.get(e.target) || e.target,
    }))
    .filter((e) => e.source !== e.target)
  return { ...board, nodes, edges }
}

export function branch(turns: Turn[], run?: string) {
  const chain: Turn[] = []
  const byId = new Map(turns.map((t) => [t.run_id, t]))
  let turn = run ? byId.get(run) : undefined
  while (turn) {
    chain.unshift(turn)
    if (turn.parent == null) {
      const end = turn.archive_end || 0
      const earlier = turns.filter((t) => t.archive_end && t.archive_end < end)
      return [...earlier.sort((a, b) => a.archive_end! - b.archive_end!), ...chain]
    }
    turn = byId.get(turn.parent)
  }
  return chain
}

export function nextPosition(nodes: Card[], parent?: Card) {
  const x = parent ? parent.position.x + 390 : 50
  let y = parent ? parent.position.y : 90
  while (nodes.some((n) => Math.abs(n.position.x - x) < 340 && Math.abs(n.position.y - y) < 290))
    y += 302
  return { x, y }
}

export function syncCards(board: Board, turns: Turn[]): Board {
  const nodes = [...board.nodes]
  const edges = [...board.edges]
  const hidden = new Set(board.hiddenRuns)
  const byRun = new Map(nodes.filter((n) => n.data.run).map((n) => [n.data.run, n]))
  for (const turn of turns) {
    if (hidden.has(turn.run_id)) continue
    const prompt = turn.messages.find((m) => m.role === 'user')?.text?.split('\n\n【画布引用】')[0] || ''
    let card = byRun.get(turn.run_id)
    if (!card) {
      const parent = turn.parent ? byRun.get(turn.parent) : undefined
      const { x, y } = nextPosition(nodes, parent)
      card = makeCard('chat', prompt, x, y, turn.run_id)
      if (parent) edges.push(connect(parent.id, card.id))
      nodes.push(card)
      byRun.set(turn.run_id, card)
    }
    const answer = turn.status === 'completed' ? turn.messages.at(-1)?.text : undefined
    const calls = turn.messages.reduce((sum, m) => sum + (m.calls?.length || 0), 0)
    nodes[nodes.indexOf(card)] = {
      ...card,
      data: { ...card.data, kind: 'chat', text: prompt, status: turn.status, answer, calls },
    }
  }
  return { ...board, nodes, edges }
}
