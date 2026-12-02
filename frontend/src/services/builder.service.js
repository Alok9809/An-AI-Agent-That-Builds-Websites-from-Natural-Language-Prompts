import { api } from '../lib/api'

export const builderService = {
  /**
   * Starts a new AI generation pipeline and returns a generation_id.
   */
  async startGeneration(payload) {
    return api.post('/api/generations', payload)
  },

  /**
   * Queries status of an active or completed generation.
   */
  async getStatus(generationId) {
    return api.get(`/api/generations/${generationId}`)
  },

  /**
   * Connects to Server-Sent Events (SSE) stream for real-time multi-stage updates.
   */
  streamGeneration(generationId, { onEvent, onError, onComplete }) {
    const url = `/api/generations/${generationId}/stream`
    const eventSource = new EventSource(url, { withCredentials: true })

    eventSource.onmessage = (e) => {
      try {
        const data = JSON.parse(e.data)
        if (onEvent) onEvent(data)

        if (data.stage === 'complete') {
          eventSource.close()
          if (onComplete) onComplete(data.data)
        } else if (data.stage === 'error' || data.stage === 'cancelled') {
          eventSource.close()
          if (onError) onError(new Error(data.message || 'Generation failed'))
        }
      } catch (err) {
        console.error('Failed to parse SSE payload:', err, e.data)
      }
    }

    eventSource.onerror = (err) => {
      console.warn('SSE Connection error:', err)
      eventSource.close()
      if (onError) onError(err)
    }

    return () => {
      eventSource.close()
    }
  },

  /**
   * Cancels an ongoing generation.
   */
  async cancelGeneration(generationId) {
    return api.post(`/api/generations/${generationId}/cancel`)
  },

  /**
   * Queries diagnostic info about backend AI engine (Groq/HuggingFace/Gemini/OpenAI/Fallback).
   */
  async getBuilderStatus() {
    return api.get('/api/builder/status')
  },

  /**
   * Context-aware AI file modification for active workspace files (before or without DB project save).
   */
  async editFiles(payload) {
    return api.post('/api/builder/edit', payload)
  },
}
