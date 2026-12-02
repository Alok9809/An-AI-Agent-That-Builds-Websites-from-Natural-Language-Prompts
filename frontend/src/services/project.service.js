import { api } from '../lib/api'

export const projectService = {
  /**
   * Retrieves all projects owned by the authenticated user from the backend.
   */
  async listProjects(params = {}) {
    const query = new URLSearchParams()
    if (params.limit) query.set('limit', params.limit)
    if (params.skip) query.set('skip', params.skip)
    const qs = query.toString() ? `?${query.toString()}` : ''
    return api.get(`/api/projects${qs}`)
  },

  /**
   * Retrieves a single project by ID with ownership verification.
   */
  async getProject(projectId) {
    return api.get(`/api/projects/${projectId}`)
  },

  /**
   * Creates a new project in the persistent MongoDB database.
   */
  async createProject(data) {
    return api.post('/api/projects', data)
  },

  /**
   * Updates an existing project's metadata or files.
   */
  async updateProject(projectId, updateData) {
    return api.patch(`/api/projects/${projectId}`, updateData)
  },

  /**
   * Permanently deletes a project from MongoDB.
   */
  async deleteProject(projectId) {
    return api.delete(`/api/projects/${projectId}`)
  },

  /**
   * Duplicates an existing project.
   */
  async duplicateProject(projectId) {
    return api.post(`/api/projects/${projectId}/duplicate`)
  },

  /**
   * Fetches version history for undo/redo and audit timeline.
   */
  async getHistory(projectId) {
    return api.get(`/api/projects/${projectId}/history`)
  },

  /**
   * Reverts to previous version.
   */
  async undo(projectId) {
    return api.post(`/api/projects/${projectId}/undo`)
  },

  /**
   * Advances to next version.
   */
  async redo(projectId) {
    return api.post(`/api/projects/${projectId}/redo`)
  },

  /**
   * Applies iterative natural-language AI modifications.
   */
  async editWithAI(projectId, { prompt, selected_element }) {
    return api.post(`/api/projects/${projectId}/edit`, {
      prompt,
      selected_element,
    })
  },

  /**
   * Download URLs
   */
  getHtmlExportUrl(projectId) {
    return `/api/projects/${projectId}/export/html`
  },

  getZipExportUrl(projectId) {
    return `/api/projects/${projectId}/export/zip`
  },
}
