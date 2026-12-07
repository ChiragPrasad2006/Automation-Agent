import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Tauri-ready: relative asset base so the bundle works from a file:// URL.
export default defineConfig({
  base: './',
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
  },
})
