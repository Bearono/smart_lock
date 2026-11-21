import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

const backend = `http://127.0.0.1:${Number(process.env.SMARTLOCK_BROWSER_FIXTURE_PORT || 8000)}`

export default defineConfig({
  plugins: [vue()],
  server: { proxy: { '/api': backend, '/health': backend } }
})
