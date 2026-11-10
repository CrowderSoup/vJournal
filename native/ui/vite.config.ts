import adapter from '@sveltejs/adapter-static';
import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vite';
export default defineConfig({
  plugins: [
    sveltekit({
      adapter: adapter({ fallback: 'index.html' }),
      compilerOptions: { runes: true },
      version: { pollInterval: 0 },
    }),
  ],
  server: { host: '127.0.0.1', port: 5173, strictPort: true },
});
