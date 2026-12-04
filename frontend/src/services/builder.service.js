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
          if (onError) {
            const errObj = new Error(data.message || 'Generation failed')
            errObj.data = data.data || null
            errObj.validationErrors = data.data?.validation_errors || []
            onError(errObj)
          }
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
   * Queries diagnostic info about backend AI engine (Local Ollama / Groq / HuggingFace / Gemini / OpenAI).
   */
  async getBuilderStatus(verifyInference = false) {
    const qs = verifyInference ? '?verify_inference=true' : ''
    return api.get(`/api/builder/status${qs}`)
  },

  /**
   * Runs a real inference probe against the active local Ollama or configured AI model.
   */
  async verifyActiveModel() {
    return api.post('/api/builder/verify-model', {})
  },

  /**
   * Executes real workspace build + autonomous repair in the isolated sandbox.
   */
  async buildWorkspace(projectId, { files = null, install_deps = true, auto_repair = true } = {}) {
    return api.post(`/api/workspaces/${projectId}/build`, {
      files,
      install_deps,
      auto_repair,
    })
  },

  /**
   * Starts isolated frontend/backend dev servers for live workspace preview.
   */
  async runWorkspace(projectId, files = null) {
    return api.post(`/api/workspaces/${projectId}/run`, files ? { files } : {})
  },

  async stopWorkspace(projectId) {
    return api.post(`/api/workspaces/${projectId}/stop`, {})
  },

  async getWorkspaceStatus(projectId) {
    return api.get(`/api/workspaces/${projectId}/status`)
  },

  async syncWorkspace(projectId, files) {
    return api.post(`/api/workspaces/${projectId}/sync`, { files })
  },

  /**
   * Context-aware AI file modification for active workspace files (before or without DB project save).
   */
  async editFiles(payload) {
    return api.post('/api/builder/edit', payload)
  },
}
