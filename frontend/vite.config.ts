import { fileURLToPath, URL } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

export default defineConfig(({ command, mode }) => {
  const target = loadEnv(mode, process.cwd(), 'VITE_').VITE_API_BASE_URL
  const proxyEnabled = command === 'serve' && /^https?:\/\//.test(target ?? '')
  return {
    plugins: [react(), tailwindcss()],
    resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
    define: proxyEnabled ? { 'import.meta.env.VITE_API_BASE_URL': JSON.stringify('/api') } : {},
    server: {
      proxy: proxyEnabled ? {
        '^/api/': { target, changeOrigin: true, rewrite: path => path.slice(4) },
      } : undefined,
    },
  }
})
