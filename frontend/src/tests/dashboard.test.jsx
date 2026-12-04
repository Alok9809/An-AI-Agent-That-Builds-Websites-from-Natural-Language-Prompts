// @vitest-environment jsdom
import React from 'react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { DashboardPage } from '../pages/DashboardPage'
import { AuthContext } from '../context/AuthContext'

const mockNavigate = vi.fn()
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  }
})

const SAMPLE_PROJECTS = [
  {
    id: 'user-proj-1',
    title: 'CampusOS - Student Portal',
    prompt: 'Build a complete Student Management System with Admin, Teacher and Student roles.',
    device: 'Desktop',
    updatedAt: '10 mins ago',
    updatedTimestamp: Date.now() - 10 * 60 * 1000,
    status: 'Published',
    category: 'recent',
    accentColor: '#3867FF',
  },
  {
    id: 'user-proj-2',
    title: 'MedCore - Hospital Desk',
    prompt: 'Build a Hospital Management System with patients, doctors and billing.',
    device: 'Desktop',
    updatedAt: '1 hour ago',
    updatedTimestamp: Date.now() - 60 * 60 * 1000,
    status: 'Draft',
    category: 'drafts',
    accentColor: '#06B6D4',
  },
]

describe('DashboardPage Component', () => {
  const mockUser = {
    id: 'user-123',
    name: 'Ada Lovelace',
    email: 'ada@forma.ai',
  }

  const mockLogout = vi.fn().mockResolvedValue({})

  const renderDashboard = (user = mockUser) => {
    return render(
      <MemoryRouter>
        <AuthContext.Provider
          value={{
            user,
            isAuthenticated: true,
            isLoading: false,
            logout: mockLogout,
          }}
        >
          <DashboardPage />
        </AuthContext.Provider>
      </MemoryRouter>
    )
  }

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })

  it('renders top navigation with Forma brand logo, user initials and status indicator', () => {
    renderDashboard()
    expect(screen.getByText('FORMA')).toBeDefined()
    expect(screen.getByText('AGENT ENGINE ACTIVE')).toBeDefined()
    expect(screen.getByText('AL')).toBeDefined()
    expect(screen.getByText('ada@forma.ai')).toBeDefined()
  })

  it('renders Hero Section with "Create New Website" heading and prompt input bar', () => {
    renderDashboard()
    expect(screen.getByText('Create New Website')).toBeDefined()
    const promptInput = screen.getByPlaceholderText(/Describe the website you want to build/i)
    expect(promptInput).toBeDefined()
    expect(screen.getByRole('button', { name: /^Build$/i })).toBeDefined()
  })

  it('starts with zero dummy projects when no projects exist', () => {
    renderDashboard()
    expect(screen.getByText('No projects yet')).toBeDefined()
    expect(screen.queryByText('NeuralSync - AI Workflow Engine')).toBeNull()
    expect(screen.queryByText('Aura Studio - Architecture')).toBeNull()
  })

  it('submits hero prompt and navigates to /builder?prompt=...', () => {
    renderDashboard()
    const promptInput = screen.getByPlaceholderText(/Describe the website you want to build/i)
    fireEvent.change(promptInput, { target: { value: 'Sleek luxury ecommerce store' } })

    const submitBtn = screen.getByRole('button', { name: /^Build$/i })
    fireEvent.click(submitBtn)

    expect(mockNavigate).toHaveBeenCalledWith('/builder?prompt=Sleek%20luxury%20ecommerce%20store')
  })

  it('populates prompt input when suggestion pill is clicked', () => {
    renderDashboard()
    const suggestionBtn = screen.getByText(/AI SaaS Landing Page with pricing calculator/i)
    fireEvent.click(suggestionBtn)

    const promptInput = screen.getByPlaceholderText(/Describe the website you want to build/i)
    expect(promptInput.value).toBe('AI SaaS Landing Page with pricing calculator and testimonials')
  })

  it('renders Quick Filter Tabs: "All Projects", "Recent", "Drafts"', () => {
    renderDashboard()
    expect(screen.getByText('All Projects')).toBeDefined()
    expect(screen.getByText('Recent')).toBeDefined()
    expect(screen.getByText('Drafts')).toBeDefined()
  })

  it('filters user projects when clicking "Drafts" and "Recent" tabs', () => {
    localStorage.setItem('forma_projects_v2', JSON.stringify(SAMPLE_PROJECTS))
    renderDashboard()

    const draftsTab = screen.getByText('Drafts')
    fireEvent.click(draftsTab)
    expect(screen.getAllByText('MedCore - Hospital Desk').length).toBeGreaterThan(0)
    expect(screen.queryByText('CampusOS - Student Portal')).toBeNull()

    const recentTab = screen.getByText('Recent')
    fireEvent.click(recentTab)
    expect(screen.getAllByText('CampusOS - Student Portal').length).toBeGreaterThan(0)
  })

  it('filters project cards in real-time when searching', () => {
    localStorage.setItem('forma_projects_v2', JSON.stringify(SAMPLE_PROJECTS))
    renderDashboard()
    const searchInput = screen.getByPlaceholderText('Search projects...')
    fireEvent.change(searchInput, { target: { value: 'Hospital' } })

    expect(screen.getAllByText('MedCore - Hospital Desk').length).toBeGreaterThan(0)
    expect(screen.queryByText('CampusOS - Student Portal')).toBeNull()
  })

  it('renders the "+ Blank Project" empty state card and smooth-scrolls to top hero without navigating', () => {
    const scrollToSpy = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
    renderDashboard()
    const blankCard = screen.getByText('+ Blank Project')
    expect(blankCard).toBeDefined()

    fireEvent.click(blankCard)
    expect(mockNavigate).not.toHaveBeenCalled()
    expect(scrollToSpy).toHaveBeenCalledWith({ top: 0, behavior: 'smooth' })
    scrollToSpy.mockRestore()
  })

  it('opens action menu and handles project rename flow', async () => {
    localStorage.setItem('forma_projects_v2', JSON.stringify(SAMPLE_PROJECTS))
    renderDashboard()
    const actionButtons = screen.getAllByLabelText('Project actions')
    fireEvent.click(actionButtons[0])

    const renameBtn = screen.getByText('Rename')
    fireEvent.click(renameBtn)

    expect(screen.getByText('Rename Project')).toBeDefined()
    const renameInput = screen.getByDisplayValue('CampusOS - Student Portal')
    fireEvent.change(renameInput, { target: { value: 'QuantumFlow Studio' } })

    const saveBtn = screen.getByText('Save Changes')
    fireEvent.click(saveBtn)

    expect(screen.getAllByText('QuantumFlow Studio').length).toBeGreaterThan(0)
  })

  it('opens action menu and handles project delete flow', async () => {
    localStorage.setItem('forma_projects_v2', JSON.stringify(SAMPLE_PROJECTS))
    renderDashboard()
    const targetProjectTitle = 'CampusOS - Student Portal'
    expect(screen.getAllByText(targetProjectTitle).length).toBeGreaterThan(0)

    const actionButtons = screen.getAllByLabelText('Project actions')
    fireEvent.click(actionButtons[0])

    const deleteMenuItem = screen.getByText('Delete')
    fireEvent.click(deleteMenuItem)

    expect(screen.getByRole('button', { name: 'Delete Project' })).toBeDefined()
    const confirmDeleteBtn = screen.getByRole('button', { name: 'Delete Project' })
    fireEvent.click(confirmDeleteBtn)

    expect(screen.queryByText(targetProjectTitle)).toBeNull()
  })

  it('handles user sign out', async () => {
    renderDashboard()
    const signOutBtn = screen.getByText('Sign out')
    fireEvent.click(signOutBtn)

    expect(mockLogout).toHaveBeenCalled()
  })
})
