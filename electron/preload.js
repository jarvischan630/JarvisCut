'use strict';
const { contextBridge } = require('electron');

// 界面目前只走本机 HTTP；这里先留一个最小的桥，方便以后加"打开目录/拖拽导入"。
contextBridge.exposeInMainWorld('jarvisShell', {
  platform: process.platform,
  versions: {
    electron: process.versions.electron,
    chrome: process.versions.chrome,
    node: process.versions.node,
  },
});
