const { app, BrowserWindow, dialog, ipcMain, Menu } = require('electron')
const { createHash, randomUUID } = require('node:crypto')
const fs = require('node:fs')
const path = require('node:path')
const { launch } = require('./server.cjs')

const methods = new Set([
  'workspace/list',
  'workspace/preview',
  'permissions/list',
  'permissions/get',
  'permissions/set',
  'session/list',
  'session/turns',
  'turn/start',
  'turn/status',
  'turn/interrupt',
  'turn/continue',
  'turn/approve',
  'turn/resume',
])
let workspace,
  win,
  opening = false
const settings = path.join(app.getPath('userData'), 'last-workspace.json')

function read(file) {
  return fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : null
}
function write(file, data) {
  fs.writeFileSync(file + '.tmp', JSON.stringify(data), { mode: 0o600 })
  fs.renameSync(file + '.tmp', file)
}
function verify(key) {
  if (!workspace || workspace.key !== key) throw new Error('工作区已切换')
}

ipcMain.handle('workspace', async (_, choose) => {
  if (opening) return null
  opening = true
  try {
    let root
    if (choose) {
      const result = await dialog.showOpenDialog(win, {
        title: '选择工作区',
        defaultPath: workspace?.root || app.getPath('documents'),
        properties: ['openDirectory'],
      })
      if (result.canceled) return null
      root = result.filePaths[0]
    } else {
      // 旧版会自动保存仓库路径，只有新版通过文件夹选择器确认的目录才可自动打开。
      root = workspace?.root || read(settings)?.selectedFolder
      if (
        !root ||
        !path.isAbsolute(root) ||
        !fs.statSync(root, { throwIfNoEntry: false })?.isDirectory()
      ) {
        return null
      }
    }
    root = fs.realpathSync(root)
    const hash = createHash('sha256').update(root).digest('hex')
    const file = path.join(app.getPath('userData'), hash + '.json')
    const saved = read(file)
    // 首次合并旧任务与结果卡片前，留存原始布局。
    const backup = file + '.before-branches'
    if (
      saved &&
      !fs.existsSync(backup) &&
      Object.values(saved.boards).some((board) =>
        board.nodes.some((node) => node.data.kind === 'result'),
      )
    ) {
      fs.copyFileSync(file, backup, fs.constants.COPYFILE_EXCL)
    }
    if (workspace?.root !== root || !workspace.server.alive()) {
      const server = await launch(root)
      const previous = workspace
      workspace = { root, file, server, key: randomUUID() }
      if (previous) await previous.server.stop()
    }
    if (choose) write(settings, { selectedFolder: root })
    return {
      root,
      key: workspace.key,
      saved,
      model: process.env.DEEPSEEK_MODEL || 'deepseek-v4-flash',
    }
  } finally {
    opening = false
  }
})
ipcMain.handle('request', (_, key, method, params) => {
  verify(key)
  if (!methods.has(method)) throw new Error('无效操作')
  return workspace.server.query(method, params)
})
ipcMain.handle('save', (_, key, data) => {
  verify(key)
  write(workspace.file, data)
})

if (!app.requestSingleInstanceLock()) app.quit()
else
  app.whenReady().then(() => {
    Menu.setApplicationMenu(null)
    win = new BrowserWindow({
      width: 1480,
      height: 950,
      minWidth: 1040,
      minHeight: 660,
      show: false,
      backgroundColor: '#f8f9fb',
      titleBarStyle: 'hidden',
      titleBarOverlay: { color: '#ffffff', symbolColor: '#343843', height: 46 },
      webPreferences: {
        preload: path.join(__dirname, 'preload.cjs'),
        sandbox: true,
        contextIsolation: true,
        nodeIntegration: false,
      },
    })
    win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
    win.webContents.on('will-navigate', (event) => event.preventDefault())
    win.once('ready-to-show', () => win.show())
    win.loadFile(path.join(__dirname, '../dist/index.html'))
  })
app.on('second-instance', () => {
  win?.restore()
  win?.focus()
})
app.on('window-all-closed', async () => {
  await workspace?.server.stop()
  app.quit()
})
