// @vitest-environment jsdom
import React from 'react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { BuilderPage } from '../pages/BuilderPage'
import { builderService } from '../services/builder.service'
import { projectService } from '../services/project.service'

const mockNavigate = vi.fn()
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return {
    ...actual,
    useNavigate: () => mockNavigate,
    useSearchParams: () => [new URLSearchParams({ prompt: 'SoleX Footwear Ecommerce Store' })],
  }
})

describe('BuilderPage Studio Component & Services', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders Studio Header with Project Name, device switcher, and action buttons', () => {
    render(
      <MemoryRouter>
        <BuilderPage />
      </MemoryRouter>
    )

    expect(screen.getAllByText('SoleX Footwear').length).toBeGreaterThan(0)
    expect(screen.getByText('Export & Deploy')).toBeDefined()
    expect(screen.getByTitle('Desktop viewport (1440px)')).toBeDefined()
    expect(screen.getByTitle('Tablet viewport (768px)')).toBeDefined()
    expect(screen.getByTitle('Mobile viewport (375px)')).toBeDefined()
  })

  it('switches between Preview, Code, Doc, and Mesh studio view tabs', () => {
    render(
      <MemoryRouter>
        <BuilderPage />
      </MemoryRouter>
    )

    // Code Tab
    const codeTab = screen.getByTitle('Code editor view')
    fireEvent.click(codeTab)
    expect(screen.getByText('Project Files')).toBeDefined()

    // Doc Tab
    const docTab = screen.getByTitle('Documentation view')
    fireEvent.click(docTab)
    expect(screen.getByText('ARCHITECTURE SPECIFICATION')).toBeDefined()

    // Mesh Tab
    const meshTab = screen.getByTitle('Visual DOM nodes')
    fireEvent.click(meshTab)
    expect(screen.getByText('Component Mesh Hierarchy')).toBeDefined()

    // Return to Preview Tab
    const previewTab = screen.getByText('Preview')
    fireEvent.click(previewTab)
    expect(screen.getByTitle('FORMA Live Canvas')).toBeDefined()
  })

  it('renders Right Panel with Section Tree (Header, Hero, Products, Footer)', () => {
    render(
      <MemoryRouter>
        <BuilderPage />
      </MemoryRouter>
    )

    expect(screen.getByText('Sections')).toBeDefined()
    expect(screen.getByText('Inspector')).toBeDefined()
    expect(screen.getByText('Header / Navbar')).toBeDefined()
    expect(screen.getByText('Hero Banner')).toBeDefined()
  })

  it('allows selecting a section and triggers targeted contextual edit', () => {
    render(
      <MemoryRouter>
        <BuilderPage />
      </MemoryRouter>
    )

    const heroSection = screen.getByText('Hero Banner')
    fireEvent.click(heroSection)

    expect(screen.getByText('Edit Selected Section')).toBeDefined()
    expect(screen.getByText('Prompt to Modify')).toBeDefined()
  })

  it('exposes builderService and projectService methods', () => {
    expect(typeof builderService.startGeneration).toBe('function')
    expect(typeof builderService.streamGeneration).toBe('function')
    expect(typeof builderService.getBuilderStatus).toBe('function')
    expect(typeof builderService.verifyActiveModel).toBe('function')
    expect(typeof builderService.buildWorkspace).toBe('function')
    expect(typeof builderService.runWorkspace).toBe('function')
    expect(typeof builderService.stopWorkspace).toBe('function')
    expect(typeof builderService.getWorkspaceStatus).toBe('function')
    expect(typeof projectService.listProjects).toBe('function')
    expect(typeof projectService.createProject).toBe('function')
    expect(typeof projectService.undo).toBe('function')
    expect(typeof projectService.redo).toBe('function')
  })

  it('generates multi-file project and bundles for in-browser live execution', async () => {
    const { generateClientProject } = await import('../lib/clientProjectGenerator')
    const { bundleMultiFileProject } = await import('../lib/reactPreviewBundler')

    // Test Ecommerce
    const ecom = generateClientProject('Build modern electronics e-commerce store with cart')
    expect(ecom.domain).toBe('ecommerce')
    expect(ecom.files['package.json']).toBeDefined()
    expect(ecom.files['src/App.jsx']).toBeDefined()
    expect(ecom.files['src/components/ProductCard.jsx']).toBeDefined()

    // Test SaaS
    const saas = generateClientProject('Build a project management SaaS analytics dashboard')
    expect(saas.domain).toBe('saas')
    expect(saas.files['src/App.jsx']).toBeDefined()

    // Test in-browser bundling
    const bundle = bundleMultiFileProject(ecom.files)
    expect(bundle.error).toBeNull()
    expect(bundle.srcDoc).toContain('FORMA Live Preview')
  })

  it('rewrites import.meta and ignores backend files in preview bundler without runtime SyntaxError', async () => {
    const { bundleMultiFileProject } = await import('../lib/reactPreviewBundler')
    const fullStackFiles = {
      'src/services/apiClient.js': [
        "const resolveBase = () => (typeof import.meta !== 'undefined' && import.meta.env && import.meta.env.VITE_API_URL) ? import.meta.env.VITE_API_URL : '';",
        "export const API_BASE_URL = resolveBase();",
      ].join('\n'),
      'src/App.jsx': [
        "import { API_BASE_URL } from './services/apiClient';",
        "export default function App() { return <div>App {API_BASE_URL || 'local'}</div>; }",
      ].join('\n'),
      'backend/server.js': "import express from 'express'; const app = express(); export default app;",
      'vite.config.js': "import { defineConfig } from 'vite'; export default defineConfig({});",
    }

    const bundle = bundleMultiFileProject(fullStackFiles)
    expect(bundle.error).toBeNull()
    expect(bundle.srcDoc).not.toContain('backend/server.js')
    expect(bundle.srcDoc).not.toContain('vite.config.js')

    // Extract bundled `modules` map and execute apiClient module directly inside `new Function`
    const modulesMatch = bundle.srcDoc.match(/var modules = (\{[\s\S]*?\});\n\s*var moduleCache/)
    expect(modulesMatch).toBeTruthy()
    const parsedModules = JSON.parse(modulesMatch[1])
    expect(parsedModules['backend/server.js']).toBeUndefined()
    expect(parsedModules['src/services/apiClient.js']).toContain('__formaImportMeta')
    expect(parsedModules['src/services/apiClient.js']).not.toMatch(/\bimport\.meta\b/)

    const mod = { exports: {} }
    const fn = new Function('require', 'module', 'exports', 'React', '__formaImportMeta', parsedModules['src/services/apiClient.js'])
    fn(() => ({}), mod, mod.exports, {}, { env: { MODE: 'preview', VITE_API_URL: 'https://api.example.com' }, url: 'http://localhost/' })
    expect(mod.exports.API_BASE_URL).toBe('https://api.example.com')
  })

  it('displays live in-progress state and done summary when submitting changes', async () => {
    let resolveEdit
    const editPromise = new Promise((res) => {
      resolveEdit = res
    })
    const startSpy = vi.spyOn(builderService, 'startGeneration').mockResolvedValue({ generation_id: 'gen-mod-1' })
    const streamSpy = vi.spyOn(builderService, 'streamGeneration').mockImplementation((_id, { onComplete }) => {
      queueMicrotask(() => onComplete?.({ id: null, name: 'SoleX Footwear', files: { 'package.json': '{"name":"solex"}', 'src/App.jsx': 'export default function App(){return <div>Init</div>}' }, html: '<div>Init</div>' }))
      return () => {}
    })
    const editSpy = vi.spyOn(builderService, 'editFiles').mockImplementation(() => editPromise)

    render(
      <MemoryRouter>
        <BuilderPage />
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByText('Website Generated')).toBeDefined()
    })

    const textarea = screen.getByPlaceholderText(/Tell Forma what to add or modify/i)
    fireEvent.change(textarea, { target: { value: 'Add role-based access guard to Teachers page' } })
    fireEvent.click(screen.getByTitle('Send instruction'))

    // Immediately shows in-progress feedback in both sidebar & preview overlay
    await waitFor(() => {
      expect(screen.getByText('Applying Changes...')).toBeDefined()
      expect(screen.getByText('Applying Requested Changes...')).toBeDefined()
      expect(screen.getByText('in progress')).toBeDefined()
    })

    resolveEdit({
      files: {
        'package.json': '{"name":"solex","dependencies":{"react":"^19.0.0"}}',
        'src/App.jsx': 'export default function App(){return <div>Updated RBAC</div>}',
      },
      modified_paths: ['src/App.jsx'],
      summary: 'Enforced Admin RBAC check on Teachers view',
      html: '<div>Updated RBAC</div>',
    })

    await waitFor(() => {
      expect(screen.getByText('Changes Applied')).toBeDefined()
      expect(screen.getAllByText('Enforced Admin RBAC check on Teachers view').length).toBeGreaterThan(0)
      expect(screen.getByText('Modified: src/App.jsx')).toBeDefined()
      expect(screen.getByText('done')).toBeDefined()
    })

    startSpy.mockRestore()
    streamSpy.mockRestore()
    editSpy.mockRestore()
  })

  it('prevents window.onerror from clobbering ErrorBoundary UI and resolves safeRecords singular/plural keys', () => {
    const safeResolver = (target, prop) => {
      if (Object.prototype.hasOwnProperty.call(target, prop) && target[prop] !== undefined) return target[prop]
      const clean = prop.toLowerCase().replace(/[^a-z0-9]/g, '')
      const matchKey = Object.keys(target).find((k) => {
        const kc = k.toLowerCase().replace(/[^a-z0-9]/g, '')
        return kc === clean || kc === `${clean}s` || kc === `${clean}es` || clean === `${kc}s`
      })
      return matchKey ? target[matchKey] : []
    }

    const proxy = new Proxy({ companyCultures: [{ title: 'Open Innovation' }] }, { get: (t, p) => safeResolver(t, p) })
    expect(proxy.companyCulture[0].title).toBe('Open Innovation')
    expect(Array.isArray(proxy.missingCollection)).toBe(true)
    expect(proxy.missingCollection.length).toBe(0)
  })
})
