/**
 * PM2：backend（Go）、backtestapi、dailyapi。
 * 回测 / 每日 API 的监听端口统一在 backend/.env 的 BACKTESTAPI_PORT、DAILYAPI_PORT；
 * 主服务端口用同一文件中的 PORT（由 godotenv 加载，无需在此重复）。
 * dailyapi 进程注入 AI_DATA_DIR，与 Go 统一数据根一致。
 */
const fs = require('fs');
const path = require('path');

const root = __dirname;

/** 解析 KEY=VALUE（与 Node dotenv 子集兼容：忽略空行与 # 注释） */
function parseEnvFile(filePath) {
  const env = {};
  if (!fs.existsSync(filePath)) return env;
  for (const rawLine of fs.readFileSync(filePath, 'utf8').split('\n')) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#')) continue;
    const eq = line.indexOf('=');
    if (eq === -1) continue;
    const key = line.slice(0, eq).trim();
    let val = line.slice(eq + 1).trim();
    if (
      (val.startsWith('"') && val.endsWith('"')) ||
      (val.startsWith("'") && val.endsWith("'"))
    ) {
      val = val.slice(1, -1);
    }
    env[key] = val;
  }
  return env;
}

const be = parseEnvFile(path.join(root, 'backend', '.env'));
const backtestPort = be.BACKTESTAPI_PORT || '7210';
const dailyPort = be.DAILYAPI_PORT || '7220';

module.exports = {
  apps: [
    // {
    //   name: 'aistock-backend',
    //   cwd: path.join(root, 'backend'),
    //   script: 'go',
    //   args: 'run ./cmd/server',
    //   interpreter: 'none',
    //   instances: 1,
    //   autorestart: true,
    //   watch: false,
    //   max_memory_restart: '1G',
    //   error_file: path.join(root, 'logs', 'pm2-backend-error.log'),
    //   out_file: path.join(root, 'logs', 'pm2-backend-out.log'),
    //   merge_logs: true,
    //   time: true,
    // },
    {
      name: 'aistock-backtestapi',
      cwd: path.join(root, 'backtestapi'),
      script: path.join(root, 'backtestapi', '.venv', 'bin', 'uvicorn'),
      args: `api.main:app --host 0.0.0.0 --port ${backtestPort}`,
      interpreter: 'none',
      instances: 1,
      autorestart: true,
      watch: false,
      max_memory_restart: '2G',
      error_file: path.join(root, 'logs', 'pm2-backtestapi-error.log'),
      out_file: path.join(root, 'logs', 'pm2-backtestapi-out.log'),
      merge_logs: true,
      time: true,
    },
    {
      name: 'aistock-dailyapi',
      cwd: path.join(root, 'dailyapi'),
      script: path.join(root, 'dailyapi', '.venv', 'bin', 'uvicorn'),
      args: `web_server:app --host 0.0.0.0 --port ${dailyPort}`,
      interpreter: 'none',
      instances: 1,
      autorestart: true,
      watch: false,
      max_memory_restart: '2G',
      error_file: path.join(root, 'logs', 'pm2-dailyapi-error.log'),
      out_file: path.join(root, 'logs', 'pm2-dailyapi-out.log'),
      merge_logs: true,
      time: true,
      /** 与 Go 共用 AI_DATA_DIR（统一数据根，必填） */
      env: {
        ...(be.AI_DATA_DIR ? { AI_DATA_DIR: be.AI_DATA_DIR } : {}),
      },
    },
  ],
};
