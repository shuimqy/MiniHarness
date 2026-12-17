const { contextBridge, ipcRenderer } = require('electron')
contextBridge.exposeInMainWorld('desktop', {
  open: (choose) => ipcRenderer.invoke('workspace', choose),
  request: (key, method, params) => ipcRenderer.invoke('request', key, method, params),
  save: (key, data) => ipcRenderer.invoke('save', key, data),
})
