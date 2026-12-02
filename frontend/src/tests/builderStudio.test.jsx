// @vitest-environment jsdom
import React from 'react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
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
})
