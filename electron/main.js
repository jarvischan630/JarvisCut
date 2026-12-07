'use strict';
/**
 * Jarvis 工作台外壳：拉起本机 Python 服务，装进一个窗口。
 * 后端只有一个进程、一个端口；窗口关掉就整体退出。
 */
const { app, BrowserWindow, Menu, dialog, shell } = require('electron');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const net = require('node:net');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const LOG_DIR = path.join(ROOT, 'logs');
const LOG_FILE = path.join(LOG_DIR, 'backend.log');
const PYTHON = process.env.JARVIS_PYTHON || 'C:\\Users\\Jarvis\\AppData\\Local\\Programs\\Python\\Python312\\python.exe';
const HOST = '127.0.0.1';

let backend = null;
let window = null;
let url = null;

function log(line) {
  try {
    fs.mkdirSync(LOG_DIR, { recursive: true });
    fs.appendFileSync(LOG_FILE, `[${new Date().toISOString()}] ${line}\n`, 'utf8');
  } catch { /* 日志失败不影响启动 */ }
}

function freePort(start = 8790) {
  return new Promise((resolve) => {
    const tryPort = (port, attempt) => {
      if (attempt > 30) return resolve(start);
      const server = net.createServer();
      server.once('error', () => { server.close(); tryPort(port + 1, attempt + 1); });
      server.once('listening', () => server.close(() => resolve(port)));
      server.listen(port, HOST);
    };
    tryPort(start, 0);
  });
}

async function waitForHealth(base, timeoutMs = 120000) {
  const started = Date.now();
  let lastReport = 0;
  let lastError = 'no attempt yet';
  // base 带结尾斜杠，直接拼 /api/health 会得到 //api/health，Starlette 会返回 404。
  const health = new URL('/api/health', base).toString();
  while (Date.now() - started < timeoutMs) {
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 4000);
      const response = await fetch(health, { signal: controller.signal });
      clearTimeout(timer);
      if (response.ok) {
        const data = await response.json();
        if (data.application === 'jarvis-workbench') return true;
        lastError = 'health returned ' + JSON.stringify(data).slice(0, 120);
      } else {
        lastError = 'HTTP ' + response.status;
      }
    } catch (error) {
      lastError = String((error && error.message) || error);
    }
    const elapsed = Date.now() - started;
    if (elapsed - lastReport > 15000) {
      lastReport = elapsed;
      log(`waiting for backend (${Math.round(elapsed / 1000)}s): ${lastError}`);
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  log('backend health timeout, last error: ' + lastError);
  return false;
}

async function startBackend() {
  const port = await freePort(8790);
  url = `http://${HOST}:${port}/`;
  log(`starting backend on ${url} (python=${PYTHON})`);
  backend = spawn(PYTHON, ['-X', 'utf8', '-m', 'uvicorn', 'app.api:app',
    '--host', HOST, '--port', String(port), '--no-access-log', '--log-level', 'warning'], {
    cwd: ROOT,
    env: { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' },
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  backend.stdout.on('data', (chunk) => log('[out] ' + chunk.toString().trimEnd()));
  backend.stderr.on('data', (chunk) => log('[err] ' + chunk.toString().trimEnd()));
  backend.on('exit', (code) => log(`backend exited ${code}`));
  const healthy = await waitForHealth(url);
  if (!healthy) {
    try { backend.kill(); } catch { /* ignore */ }
    throw new Error(`后端没有就绪，启动日志：${LOG_FILE}`);
  }
  return url;
}

function createWindow() {
  window = new BrowserWindow({
    width: 1500,
    height: 940,
    minWidth: 1080,
    minHeight: 700,
    backgroundColor: '#0b0f16',
    title: 'Jarvis 工作台',
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  window.loadURL(url);
  window.webContents.on('did-finish-load', () => log('window loaded ' + url));
  window.webContents.on('did-fail-load', (_e, code, desc, target) => log(`window load failed ${code} ${desc} ${target}`));
  window.on('ready-to-show', () => { log('window ready-to-show'); window.show(); });
  window.on('closed', () => { window = null; });
  window.webContents.setWindowOpenHandler(({ url: target }) => {
    if (target.startsWith('http://' + HOST)) return { action: 'allow' };
    shell.openExternal(target);
    return { action: 'deny' };
  });
}

function buildMenu() {
  const template = [
    ...(process.platform === 'darwin' ? [{ role: 'appMenu' }] : []),
    {
      label: '工作台',
      submenu: [
        { label: '刷新', accelerator: 'F5', click: () => window && window.reload() },
        { label: '开发者工具', accelerator: 'F12', click: () => window && window.webContents.toggleDevTools() },
        { type: 'separator' },
        { label: '打开日志目录', click: () => shell.openPath(LOG_DIR) },
        { label: '打开款库目录', click: () => shell.openPath(process.env.JARVIS_LIBRARY || 'D:\\JarvisLibrary') },
        { type: 'separator' },
        { role: 'quit', label: '退出' },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (window) { if (window.isMinimized()) window.restore(); window.focus(); }
  });

  app.whenReady().then(async () => {
    try {
      await startBackend();
      buildMenu();
      createWindow();
    } catch (error) {
      log('startup failed: ' + (error && error.stack || error));
      dialog.showErrorBox('Jarvis 工作台启动失败', `${error.message}\n\n日志：${LOG_FILE}`);
      app.quit();
    }
  });

  app.on('window-all-closed', () => app.quit());
  app.on('before-quit', () => {
    if (backend && backend.exitCode === null) {
      log('stopping backend');
      try { backend.kill(); } catch { /* ignore */ }
    }
  });
}
