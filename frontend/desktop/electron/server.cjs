const { spawn } = require('node:child_process')
const { randomBytes } = require('node:crypto')
const { createConnection } = require('node:net')
const path = require('node:path')
const { once } = require('node:events')
const { createInterface } = require('node:readline')

const project = path.resolve(__dirname, '../../..')
const python = path.join(
  project,
  '.venv',
  process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python',
)

function request(port, token, method, params) {
  return new Promise((resolve, reject) => {
    const line = JSON.stringify({ token, method, params }) + '\n'
    if (Buffer.byteLength(line) > 128 * 1024) return reject(new Error('请求过大'))
    const socket = createConnection(port, '127.0.0.1', () => socket.write(line))
    socket.setEncoding('utf8')
    socket.setTimeout(15000, () => socket.destroy(new Error('本地服务超时')))
    let data = ''
    socket.on('error', reject)
    socket.on('close', () => reject(new Error('本地服务已断开')))
    socket.on('data', (part) => {
      data += part
      if (data.length > 8 * 1024 * 1024) return socket.destroy(new Error('响应过大'))
      if (!data.endsWith('\n')) return
      try {
        const response = JSON.parse(data)
        if (response.error) reject(new Error(response.error.message))
        else resolve(response.result)
      } catch (err) {
        reject(err)
      } finally {
        socket.destroy()
      }
    })
  })
}

async function launch(root) {
  if (!process.env.DEEPSEEK_API_KEY) throw new Error('请设置 DEEPSEEK_API_KEY 并重启桌面端')
  const token = randomBytes(32).toString('hex')
  const child = spawn(python, ['-m', 'interfaces.server', '--port', '0', '--child', '--pause-on-exit'], {
    cwd: project,
    windowsHide: true,
    env: {
      ...process.env,
      PYTHONUTF8: '1',
      HARNESS_WORKSPACE: root,
      HARNESS_DB: path.join(root, '.miniharness', 'runs.sqlite3'),
      HARNESS_LOCAL_TOKEN: token,
    },
  })
  let error = ''
  child.stderr.on('data', (chunk) => {
    error = (error + chunk).slice(-2048)
  })
  child.stdin.on('error', () => {})
  const exited = new Promise((resolve) => child.once('close', resolve))
  const lines = createInterface({ input: child.stdout })
  const timer = setTimeout(() => child.kill(), 20000)
  try {
    const [value] = await Promise.race([
      once(lines, 'line'),
      once(child, 'error').then(() => []),
      exited.then(() => []),
    ])
    const port = Number(value)
    if (!Number.isInteger(port) || port < 1) {
      if (error.includes('已有 Worker')) throw new Error('工作区已有执行进程，请先退出对应 CLI')
      throw new Error('本地服务启动失败，请检查工作区写权限和 uv 环境')
    }
    return {
      alive: () => child.exitCode === null && child.signalCode === null,
      query: (method, params) => request(port, token, method, params),
      async stop() {
        child.stdin.end()
        const kill = setTimeout(() => child.kill(), 5000)
        await exited
        clearTimeout(kill)
      },
    }
  } catch (err) {
    child.stdin.end()
    throw err
  } finally {
    clearTimeout(timer)
    lines.close()
  }
}
module.exports = { launch }
