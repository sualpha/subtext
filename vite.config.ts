import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [vue(), {
    name: 'subtext-companion-assets',
    generateBundle(_, bundle) {
      const assets = Object.keys(bundle).filter(name => name.endsWith('.js') || name.endsWith('.css'))
      this.emitFile({
        type: 'asset',
        fileName: 'companion-assets.json',
        source: JSON.stringify(assets.map(name => `/${name}`)),
      })
    },
  }],
  clearScreen: false,
  server: {
    host: 'localhost',
    port: 1420,
    strictPort: true,
    watch: { ignored: ['**/src-tauri/**', '**/backend/**'] },
  },
})
