/**
 * Environment-aware Backend API Configuration.
 *
 * - Local development: leaves base URL empty (`''`) so Vite proxies `/api/*` to FastAPI `:8000`.
 * - Unified Vercel Services: leaves base URL empty (`''`) so Vercel rewrites `/api/*` to FastAPI.
 * - Split production (Vercel frontend + persistent FastAPI backend on Render/Railway/Fly/VM):
 *   set `FRONTEND_API_URL` or `VITE_FRONTEND_API_URL` (e.g. `https://api.healthvault.example.com`).
 *
 * Never stores or accesses Ollama URLs or backend secrets directly from the browser.
 */

interface ViteImportMetaEnv {
  readonly FRONTEND_API_URL?: string;
  readonly VITE_FRONTEND_API_URL?: string;
  readonly VITE_API_BASE_URL?: string;
}

const env: ViteImportMetaEnv =
  (typeof import.meta !== 'undefined' && (import.meta as unknown as { env?: ViteImportMetaEnv }).env) || {};

const rawApiBase =
  env.FRONTEND_API_URL || env.VITE_FRONTEND_API_URL || env.VITE_API_BASE_URL || '';

export const API_BASE_URL = rawApiBase.trim().replace(/\/+$/, '');

export function apiUrl(path: string): string {
  const normalizedPath = path.startsWith('/') ? path : `/${path}`;
  return API_BASE_URL ? `${API_BASE_URL}${normalizedPath}` : normalizedPath;
}
