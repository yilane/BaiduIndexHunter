import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import path from 'path'

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const apiTarget = env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:5001'
  return {
    plugins: [
      vue({
        template: {
          compilerOptions: {
            isCustomElement: (tag) => false,
            whitespace: 'preserve'
          }
        },
        script: {
          defineModel: true,
          propsDestructure: true
        }
      })
    ],
    optimizeDeps: {
      // 启动时一次性预构建全部视图依赖，避免访问页面时按需发现新依赖
      // 触发重新预构建，导致浏览器 504 (Outdated Optimize Dep)
      include: [
        'vue',
        'vue-router',
        'vue-i18n',
        'pinia',
        'axios',
        'echarts',
        'element-plus',
        '@element-plus/icons-vue',
        '@vueuse/core',
        'socket.io-client',
        'file-saver',
        'xlsx',
      ],
    },
    resolve: {
      alias: {
        '@': path.resolve(__dirname, 'src')
      },
      extensions: ['.js', '.ts', '.vue', '.json']
    },
    server: {
      host: true,
      port: Number(env.FRONTEND_PORT) || 5174,
      strictPort: true,
      open: false,
      cors: true,
      proxy: {
        '/api': {
          target: apiTarget,
          changeOrigin: true,
          rewrite: path => path.replace(/^\/api/, '/api')
        }
      }
    }
  }
})

