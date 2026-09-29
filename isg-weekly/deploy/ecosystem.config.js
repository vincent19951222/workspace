// pm2 进程配置：pm2 start deploy/ecosystem.config.js
module.exports = {
  apps: [
    {
      name: 'isg-weekly',
      script: 'server.js',
      cwd: __dirname + '/..',
      instances: 1,
      autorestart: true,
      max_memory_restart: '300M',
      env: {
        NODE_ENV: 'production',
        TZ: 'Asia/Shanghai'
      },
      out_file: './data/logs/pm2-out.log',
      error_file: './data/logs/pm2-err.log',
      merge_logs: true,
      time: true
    }
  ]
};
