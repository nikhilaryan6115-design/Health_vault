/**
 * Chatbot & Medical Knowledge Base API Client
 * Routes all Ollama health checks and chat requests strictly through FastAPI (`/api/*`).
 * Never contacts `http://localhost:11434` directly from the browser.
 */

import { apiUrl } from './apiConfig';

export interface MedicalCitation {
  title: string;
  publisher: string;
  url?: string;
  page?: number;
  section?: string;
  doc_type?: string;
  publication_date?: string;
}

export interface RelevantHistoryItem {
  category: string;
  summary: string;
  source: string;
  recordedDate: string;
  verificationStatus: string;
  whyRelevant: string;
  score: number;
}

export interface PersonalHistoryPayload {
  userId: string;
  conditions: any[];
  surgeries: any[];
  medications: any[];
  allergies: any[];
  familyHistory: any[];
  reports: any[];
  vitals: {
    bloodPressure: any[];
    glucose: any[];
    heartRate: any[];
    activity: any[];
  };
}

export interface ChatApiResponse {
  success: boolean;
  reply: string;
  isEmergency: boolean;
  emergencyDetails?: {
    is_emergency: boolean;
    category: string;
    warning_title: string;
    explanation: string;
    recommendation: string;
    primary_action: string;
    emergency_contacts: Record<string, string>;
  };
  citations: MedicalCitation[];
  followUpQuestions: string[];
  relevantHistoryUsed?: RelevantHistoryItem[];
  clinicalWarnings?: string[];
  missingInfo?: string[];
  contradictions?: string[];
  historyConsentActive?: boolean;
  modelUsed: string;
  kbStatus: string;
  error?: string | null;
}

export interface ChatbotStatusResponse {
  ollama: {
    status?: 'online' | 'offline';
    provider?: string;
    is_running: boolean;
    configured_model: string;
    model_available?: boolean;
    available_models: string[];
    model_installed?: boolean;
    reason?: string | null;
    error?: string | null;
  };
  knowledge_base: {
    status: string;
    total_documents: number;
    total_chunks: number;
    embedding_model: string;
  };
}

export type OllamaConnectionState = 'CONNECTING' | 'ONLINE' | 'OFFLINE' | 'ERROR';

export interface OllamaHealthCheckResult {
  state: OllamaConnectionState;
  status: 'online' | 'offline' | 'error';
  provider: string;
  model: string | null;
  model_available: boolean;
  reason?: string;
  message?: string;
}

async function fetchWithTimeout(
  url: string,
  init: RequestInit = {},
  timeoutMs: number = 5000
): Promise<Response> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...init, signal: controller.signal });
  } finally {
    window.clearTimeout(timer);
  }
}

/**
 * Checks Ollama availability exclusively via FastAPI `GET /api/health/ollama`.
 * Retries transient network errors/timeouts before reporting OFFLINE or ERROR.
 * Only reports ONLINE when both Ollama is reachable AND the configured model is available.
 */
export async function fetchOllamaHealth(
  retries: number = 2,
  timeoutMs: number = 5000
): Promise<OllamaHealthCheckResult> {
  let lastErrorMsg = 'Health check failed unexpectedly';

  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      const res = await fetchWithTimeout(
        apiUrl('/api/health/ollama'),
        { cache: 'no-store' },
        timeoutMs
      );
      const data = await res.json().catch(() => null);

      if (res.ok && data && data.status === 'online' && data.model_available === true) {
        return {
          state: 'ONLINE',
          status: 'online',
          provider: data.provider || 'ollama',
          model: data.model || null,
          model_available: true,
        };
      }

      if (res.status === 503 && data && data.status === 'offline') {
        return {
          state: 'OFFLINE',
          status: 'offline',
          provider: data.provider || 'ollama',
          model: data.model || null,
          model_available: Boolean(data.model_available),
          reason: data.reason || 'offline',
          message: data.message || 'AI service temporarily unavailable',
        };
      }

      // Unexpected HTTP status (e.g. 500/502/404) — retry if attempts remain
      lastErrorMsg = (data && (data.message || data.detail)) || `Health check HTTP ${res.status}`;
    } catch (err: any) {
      lastErrorMsg =
        err?.name === 'AbortError'
          ? 'Health check timed out'
          : err?.message || 'Unable to reach HealthVault backend';
    }

    if (attempt < retries) {
      await new Promise(resolve => window.setTimeout(resolve, 400 * (attempt + 1)));
    }
  }

  return {
    state: 'ERROR',
    status: 'error',
    provider: 'ollama',
    model: null,
    model_available: false,
    reason: 'health_check_error',
    message: lastErrorMsg,
  };
}

export async function sendChatMessage(
  message: string,
  history?: { sender: 'bot' | 'user'; text: string }[],
  options?: {
    requestId?: string;
    userId?: string;
    historyConsentGranted?: boolean;
    personalHistory?: PersonalHistoryPayload;
  }
): Promise<ChatApiResponse> {
  try {
    const consentGranted = Boolean(options?.historyConsentGranted);
    const res = await fetchWithTimeout(
      apiUrl('/api/chat'),
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          message,
          requestId: options?.requestId,
          userId: options?.userId,
          conversationHistory: history,
          historyConsentGranted: consentGranted,
          personalHistory: consentGranted ? options?.personalHistory : undefined,
        }),
      },
      60000
    );

    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      return {
        success: false,
        reply: '',
        isEmergency: false,
        citations: [],
        followUpQuestions: [],
        modelUsed: 'unknown',
        kbStatus: 'offline',
        error: errData.detail || errData.message || `Server returned HTTP ${res.status}`,
      };
    }

    return await res.json();
  } catch (err: any) {
    const msg =
      err?.name === 'AbortError'
        ? 'AI request timed out while waiting for the backend response.'
        : `Network connection to backend failed: ${err?.message || 'Unknown error'}`;
    return {
      success: false,
      reply: '',
      isEmergency: false,
      citations: [],
      followUpQuestions: [],
      modelUsed: 'offline',
      kbStatus: 'offline',
      error: msg,
    };
  }
}

export async function fetchChatbotStatus(): Promise<ChatbotStatusResponse | null> {
  try {
    const res = await fetchWithTimeout(
      apiUrl('/api/chat/status'),
      { cache: 'no-store' },
      5000
    );
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}
