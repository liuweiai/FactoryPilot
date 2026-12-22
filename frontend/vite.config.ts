import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  optimizeDeps: {
    // Discover the lazy chart imports on the first dev-server scan, so the
    // first diagnosis does not trigger a full reload while waiting for review.
    include: ['echarts-for-react/lib/core', 'echarts/core', 'echarts/charts', 'echarts/components', 'echarts/renderers'],
  },
  build: {
    rollupOptions: {
      output: {
        // Keep the SVG renderer behind the lazy chart boundary. UI and
        // React libraries can stay cached when only business views change.
        manualChunks(id) {
          if (!id.includes('/node_modules/')) return
          if (id.includes('/node_modules/zrender/')) return 'chart-renderer'
          if (/\/node_modules\/(react|react-dom|scheduler)\//.test(id)) return 'react-runtime'
          if (id.includes('/node_modules/antd/')) return 'antd'
          if (/\/node_modules\/(rc-[^/]+|@rc-component|@ant-design)\//.test(id)) return 'ui-components'
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://localhost:8080',
      '/health': 'http://localhost:8000',
    },
  },
})
