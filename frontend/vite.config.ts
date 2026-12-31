import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// 开发期前后端各自独立起进程：业务API及标准订阅/MCP代理到本机后端，避免跨域；
// 生产构建产物 dist/ 由 FastAPI 同源托管（见 app/main.py）。
//
// 后端端口固定 8730（与代码内置默认 MONITOR_PORT 保持一致，.env 未显式配置时即此值）；
// 若修改后端端口，需同步修改这里和启动脚本里的说明。
const BACKEND_ORIGIN = 'http://127.0.0.1:8730'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        // 拆分动画与国际化第三方依赖，控制主入口包体积在 500 kB 以内。
        manualChunks(id) {
          const normalized = id.replaceAll('\\', '/')
          if (!normalized.includes('/node_modules/')) return
          if (normalized.includes('/node_modules/gsap/')) return 'vendor-gsap'
          if (normalized.includes('/node_modules/motion') || normalized.includes('/node_modules/framer-motion/')) return 'vendor-motion'
          if (normalized.includes('/node_modules/i18next') || normalized.includes('/node_modules/react-i18next/')) return 'vendor-i18n'
        },
      },
    },
  },
  server: {
    proxy: {
      '/api': BACKEND_ORIGIN,
      '/healthz': BACKEND_ORIGIN,
      '/mcp': BACKEND_ORIGIN,
      '/calendar.ics': BACKEND_ORIGIN,
      '/feed.atom': BACKEND_ORIGIN,
      '/feed.rss': BACKEND_ORIGIN,
    },
  },
})
