import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  // Allow public FRONTEND_API_URL alongside VITE_* without ever exposing backend secrets (OLLAMA_*, ADMIN_TOKEN)
  envPrefix: ['VITE_', 'FRONTEND_API_URL'],
  server: {
    port: 3000,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
});
