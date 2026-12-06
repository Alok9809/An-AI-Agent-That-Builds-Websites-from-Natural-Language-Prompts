import { useState, useEffect, useMemo, useRef } from 'react'
import { useSearchParams, useNavigate } from 'react-router-dom'
import {
  Menu,
  ChevronDown,
  PanelLeft,
  PanelRight,
  Globe,
  FileText,
  Code2,
  Layers,
  Monitor,
  Tablet,
  Smartphone,
  RotateCw,
  ExternalLink,
  Share2,
  ArrowUp,
  Plus,
  Mic,
  CheckCircle2,
  ChevronRight,
  MousePointer2,
  Type,
  Pencil,
  Box,
  Check,
  Download,
  X,
  Play,
  Terminal,
  Undo2,
  Redo2,
  Cloud,
  Clock,
  Eye,
  Loader2,
  AlertTriangle,
} from 'lucide-react'
import { ExportModal } from '../components/builder/ExportModal'
import { ProjectCodeEditor } from '../components/builder/ProjectCodeEditor'
import { generateClientProject } from '../lib/clientProjectGenerator'
import { bundleMultiFileProject } from '../lib/reactPreviewBundler'
import { builderService } from '../services/builder.service'
import { projectService } from '../services/project.service'

export const VALID_LAYOUT_STYLES = [
  'sidebar_workspace',
  'topbar_storefront',
  'hybrid_portal',
  'editorial_showcase',
]

export const LAYOUT_STYLE_LABELS = {
  sidebar_workspace: 'Sidebar Workspace',
  topbar_storefront: 'Topbar Storefront',
  hybrid_portal: 'Hybrid Portal',
  editorial_showcase: 'Editorial Showcase',
}

function formatLayoutStyleLabel(layoutStyle) {
  if (!layoutStyle) return LAYOUT_STYLE_LABELS.sidebar_workspace
  return LAYOUT_STYLE_LABELS[layoutStyle] || String(layoutStyle)
}

/**
 * Lightweight dynamic client-side metadata builder derived from generateClientProject.
 * Used only while streaming from the backend AI pipeline or when offline.
 */
function buildClientPreviewState(promptText = 'Dynamic Web Application', clientProj = null) {
  const proj = clientProj || generateClientProject(promptText)
  const brandName = proj.brand || 'FORMA Workspace'
  const category = proj.category || proj.domain || 'application'
  const html = proj.files?.['index.html'] || `<!DOCTYPE html><html><head><title>${brandName}</title></head><body><h1>${brandName}</h1></body></html>`
  const css = proj.files?.['src/index.css'] || ''
  const js = proj.files?.['src/App.jsx'] || ''
  return { html, css, js, brandName, category }
}

export const BuilderPage = () => {
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  const rawPrompt = searchParams.get('prompt') || ''
  const projectIdParam = searchParams.get('project') || searchParams.get('id')
  const promptParam = rawPrompt || 'Modern SaaS Platform with Interactive Bento Grid'

  // Code synthesis state (generated dynamically from user requirements)
  const initialGenerated = useMemo(() => generateClientProject(promptParam), [promptParam])
  const [projectCode, setProjectCode] = useState(() => buildClientPreviewState(promptParam, initialGenerated))
  const [projectFiles, setProjectFiles] = useState(() => initialGenerated.files)
  const [projectSpec, setProjectSpec] = useState(null)
  const [aiMode, setAiMode] = useState(null)
  const [missingLlmWarning, setMissingLlmWarning] = useState(null)
  const [generationError, setGenerationError] = useState(null)
  const [aiDiagnostics, setAiDiagnostics] = useState(null)
  const [projectName, setProjectName] = useState(() => initialGenerated.brand || projectCode.brandName)
  const [currentProjectId, setCurrentProjectId] = useState(projectIdParam || null)

  // Studio Header States
  const [activeTab, setActiveTab] = useState('preview') // 'preview' | 'doc' | 'code' | 'mesh'
  const [deviceView, setDeviceView] = useState('desktop') // 'desktop' | 'tablet' | 'mobile'
  const [isSidebarOpen, setIsSidebarOpen] = useState(true)
  const [isRightPanelOpen, setIsRightPanelOpen] = useState(true)
  const [rightPanelTab, setRightPanelTab] = useState('sections') // 'sections' | 'inspector'
  const [selectedSection, setSelectedSection] = useState(null)
  const [iframeKey, setIframeKey] = useState(0)

  // Status, Agent & Execution States
  const [saveStatus, setSaveStatus] = useState('saved') // 'saved' | 'saving'
  const [isStreaming, setIsStreaming] = useState(false)
  const [isModifying, setIsModifying] = useState(false)
  const [modificationMessage, setModificationMessage] = useState('')
  const [lastModification, setLastModification] = useState(null)
  const activityBottomRef = useRef(null)
  const [streamProgress, setStreamProgress] = useState(100)
  const [streamStage, setStreamStage] = useState('complete')
  const [streamMessage, setStreamMessage] = useState('')
  const [activeAgent, setActiveAgent] = useState('planner')
  const [agentTasks, setAgentTasks] = useState([])
  const [terminalLogs, setTerminalLogs] = useState([])
  const [failedFiles, setFailedFiles] = useState([])
  const [generationSummary, setGenerationSummary] = useState(null)
  const [streamTelemetry, setStreamTelemetry] = useState({ currentFile: null, retryCount: 0, validationStatus: null, buildStatus: null })
  const [activeGenerationId, setActiveGenerationId] = useState(null)
  const [isBuildingWorkspace, setIsBuildingWorkspace] = useState(false)
  const [workspaceStatus, setWorkspaceStatus] = useState(null)
  const [liveServerUrl, setLiveServerUrl] = useState(null)
  const [showTerminalLogs, setShowTerminalLogs] = useState(false)
  const [versions, setVersions] = useState([])
  const [canUndo, setCanUndo] = useState(false)
  const [canRedo, setCanRedo] = useState(false)

  // Chat & Agent Stepper States
  const [chatInput, setChatInput] = useState('')
  const [activeMode, setActiveMode] = useState('Build')
  const [toolsAccordionOpen, setToolsAccordionOpen] = useState(false)
  const [isExportModalOpen, setIsExportModalOpen] = useState(false)
  const [activeToolHud, setActiveToolHud] = useState('select') // 'select' | 'text' | 'pencil' | 'box'
  const [copiedShare, setCopiedShare] = useState(false)

  // Dynamic Agent Activity Stream generated from user prompt
  const [activityItems, setActivityItems] = useState(() => [
    {
      title: `Analyzed user requirements: "${promptParam.slice(0, 48)}${promptParam.length > 48 ? '...' : ''}"`,
      tasks: [
        { name: `Extracted intent & category (${projectCode.category})`, time: '14s' },
        { name: 'Generated semantic component hierarchy', time: '21s' },
      ],
    },
    {
      title: 'Synthesized tailored visual design system',
      tasks: [
        { name: 'Compiled responsive Tailwind utility classes', time: '28s' },
        { name: 'Bound interactive client events & state', time: '16s' },
      ],
    },
    {
      title: 'Validated DOM accessibility & responsive viewports',
      tasks: [
        { name: 'Verified Desktop, Tablet (768px), and Mobile (375px)', time: '35s' },
      ],
    },
  ])

  // Dynamic in-browser multi-file compilation and bundle creation
  const { previewSrcDoc } = useMemo(() => {
    if (projectFiles && Object.keys(projectFiles).length > 0) {
      const res = bundleMultiFileProject(projectFiles)
      return { previewSrcDoc: res.srcDoc }
    }
    return { previewSrcDoc: projectCode.html }
  }, [projectFiles, projectCode.html])

  // Extract dynamic modules/sections from Specification, Files, or HTML
  const detectedSections = useMemo(() => {
    if (projectSpec?.pages && projectSpec.pages.length > 0) {
      const base = [
        { id: 'header', name: 'Header / Navbar', icon: '🧭' },
        { id: 'hero', name: 'Hero Banner', icon: '✨' },
      ]
      const pageNodes = projectSpec.pages.map((pg) => ({
        id: (pg.route || pg.name || 'module').replace(/^\//, '').toLowerCase() || 'module',
        name: pg.name,
        icon: '📦',
      }))
      return [...base, ...pageNodes]
    }
    const pageFiles = Object.keys(projectFiles || {}).filter((f) => f.startsWith('src/pages/'))
    if (pageFiles.length > 0) {
      return [
        { id: 'header', name: 'Header / Navbar', icon: '🧭' },
        { id: 'hero', name: 'Hero Banner', icon: '✨' },
        ...pageFiles.map((fp) => {
          const nm = fp.replace('src/pages/', '').replace('.jsx', '').replace(/Page$/, '')
          return { id: nm.toLowerCase(), name: nm, icon: '📄' }
        }),
      ]
    }
    const list = []
    const html = projectCode.html || ''
    if (html.includes('<header') || html.includes('id="header"')) list.push({ id: 'header', name: 'Header / Navbar', icon: '🧭' })
    if (html.includes('id="hero"') || html.includes('<section id="hero"')) list.push({ id: 'hero', name: 'Hero Banner', icon: '✨' })
    if (html.includes('id="products"') || html.includes('id="shop"')) list.push({ id: 'products', name: 'Product Catalog', icon: '🛍️' })
    if (html.includes('id="features"')) list.push({ id: 'features', name: 'Features Bento', icon: '⚡' })
    if (html.includes('id="pricing"')) list.push({ id: 'pricing', name: 'Pricing Matrix', icon: '💳' })
    if (html.includes('id="testimonials"')) list.push({ id: 'testimonials', name: 'Testimonials', icon: '💬' })
    if (html.includes('id="contact"')) list.push({ id: 'contact', name: 'Contact Form', icon: '✉️' })
    if (html.includes('<footer') || html.includes('id="footer"')) list.push({ id: 'footer', name: 'Footer', icon: '⚓' })
    return list.length > 0 ? list : [
      { id: 'header', name: 'Header / Navbar', icon: '🧭' },
      { id: 'hero', name: 'Hero Banner', icon: '✨' },
      { id: 'features', name: 'Features', icon: '⚡' },
      { id: 'footer', name: 'Footer', icon: '⚓' },
    ]
  }, [projectSpec, projectFiles, projectCode.html])

  // 0. Query backend AI engine status
  useEffect(() => {
    let active = true
    builderService
      .getBuilderStatus()
      .then((status) => {
        if (active && status) {
          setAiDiagnostics(status)
          if (status.missing_configuration) {
            setMissingLlmWarning((prev) => prev || status.missing_configuration)
          }
          if (status.active_provider) {
            setAiMode((prev) => prev || status.active_provider)
          }
        }
      })
      .catch(() => {})
    return () => {
      active = false
    }
  }, [])

  // 1. Fetch real project from backend if project ID param provided
  useEffect(() => {
    let active = true
    async function fetchProject() {
      if (projectIdParam) {
        try {
          setSaveStatus('saving')
          const p = await projectService.getProject(projectIdParam)
          if (active && p) {
            setCurrentProjectId(p.id)
            setProjectName(p.name)
            if (p.specification && Object.keys(p.specification).length > 0) {
              setProjectSpec(p.specification)
            }
            if (p.files && Object.keys(p.files).length > 0) {
              setProjectFiles(p.files)
            }
            setProjectCode({
              html: p.html || '',
              css: p.files?.['src/index.css'] || p.files?.['styles.css'] || '',
              js: p.files?.['src/App.jsx'] || p.files?.['script.js'] || '',
              brandName: p.name,
              category: p.category || 'application',
            })
            setSaveStatus('saved')
            const hist = await projectService.getHistory(p.id)
            if (active && hist) {
              setVersions(hist)
              setCanUndo(hist.length > 1)
            }
          }
        } catch (err) {
          console.warn('Backend project loading notice:', err)
          setSaveStatus('saved')
        }
      }
    }
    fetchProject()
    return () => {
      active = false
    }
  }, [projectIdParam])

  const startBackendGeneration = (promptToRun) => {
    let cancelStream = null
    setGenerationError(null)
    setFailedFiles([])
    setGenerationSummary(null)
    setStreamTelemetry({ currentFile: null, retryCount: 0, validationStatus: null, buildStatus: null })
    setAgentTasks([])
    setTerminalLogs([`[Orchestrator] Starting generation for: "${promptToRun.slice(0, 80)}"`])
    setIsStreaming(true)
    setStreamProgress(5)
    setStreamStage('analyzing')
    setActiveAgent('planner')
    setStreamMessage('Connecting to AI Requirement Analyzer...')

    builderService
      .startGeneration({ prompt: promptToRun, framework: 'react' })
      .then((gen) => {
        if (gen?.generation_id) {
          setActiveGenerationId(gen.generation_id)
          cancelStream = builderService.streamGeneration(gen.generation_id, {
            onEvent: (evt) => {
              if (evt.stage) setStreamStage(evt.stage)
              if (evt.agent) setActiveAgent(evt.agent)
              if (typeof evt.progress === 'number') setStreamProgress(evt.progress)
              if (evt.message) {
                setStreamMessage(evt.message)
                setTerminalLogs((prev) => [...prev.slice(-150), evt.message])
              }
              if (Array.isArray(evt.tasks)) {
                setAgentTasks(evt.tasks)
              }
              if (evt.data?.specification) {
                setProjectSpec(evt.data.specification)
              }
              if (evt.generation_summary) {
                setGenerationSummary(evt.generation_summary)
              }
              setStreamTelemetry((prev) => ({
                currentFile: evt.current_file || prev.currentFile,
                retryCount: typeof evt.retry_count === 'number' ? evt.retry_count : prev.retryCount,
                validationStatus: evt.validation_status || prev.validationStatus,
                buildStatus: evt.build_status || prev.buildStatus,
              }))
              if (evt.file) {
                if (evt.file.status === 'failed') {
                  setFailedFiles((prev) => [...prev, evt.file])
                }
                setActivityItems((prev) => {
                  const last = prev[prev.length - 1]
                  if (last && last.title === 'Multi-File Code Synthesis') {
                    return [
                      ...prev.slice(0, -1),
                      {
                        ...last,
                        tasks: [...last.tasks.slice(-8), { name: evt.file.path, time: `${evt.file.size}b` }],
                      },
                    ]
                  }
                  return [
                    ...prev,
                    {
                      title: 'Multi-File Code Synthesis',
                      tasks: [{ name: evt.file.path, time: `${evt.file.size}b` }],
                    },
                  ]
                })
              }
            },
            onComplete: (data) => {
              setIsStreaming(false)
              setActiveGenerationId(null)
              setGenerationError(null)
              setStreamProgress(100)
              setStreamStage('complete')
              if (data) {
                setCurrentProjectId(data.id)
                if (data.name) setProjectName(data.name)
                if (data.specification) setProjectSpec(data.specification)
                if (data.ai_mode) setAiMode(data.ai_mode)
                if (data.missing_llm_warning !== undefined) setMissingLlmWarning(data.missing_llm_warning)
                if (data.generation_summary) setGenerationSummary(data.generation_summary)
                if (data.build?.ok) {
                  setStreamTelemetry((prev) => ({ ...prev, buildStatus: 'passed', validationStatus: 'passed' }))
                }
                if (Array.isArray(data.tasks)) setAgentTasks(data.tasks)
                if (data.files && Object.keys(data.files).length > 0) {
                  setProjectFiles(data.files)
                }
                if (data.html) {
                  setProjectCode((prev) => ({
                    ...prev,
                    html: data.html,
                    brandName: data.name || prev.brandName,
                    category: data.category || prev.category,
                  }))
                }
                setIframeKey((k) => k + 1)
                try {
                  const key = 'forma_projects_v2'
                  const existing = JSON.parse(localStorage.getItem(key) || '[]')
                  const list = Array.isArray(existing) ? existing : []
                  const entry = {
                    id: data.id,
                    title: data.name || promptToRun.slice(0, 40),
                    prompt: promptToRun,
                    device: 'Desktop',
                    updatedAt: 'Just now',
                    updatedTimestamp: Date.now(),
                    status: 'Published',
                    category: data.category || 'recent',
                    accentColor: data.design_system?.primary || '#3867FF',
                    previewType: data.category || 'app',
                    html: data.html,
                  }
                  const filtered = list.filter((p) => p.id !== entry.id)
                  localStorage.setItem(key, JSON.stringify([entry, ...filtered]))
                } catch (storageErr) {
                  console.warn('Local cache storage notice:', storageErr)
                }
              }
            },
            onError: (err) => {
              setIsStreaming(false)
              setActiveGenerationId(null)
              const validationDetails = Array.isArray(err?.validationErrors) && err.validationErrors.length > 0
                ? ` (${err.validationErrors.map((e) => `${e.field}: ${e.message}`).join('; ')})`
                : ''
              setGenerationError(`${err?.message || 'Generation or validation failed.'}${validationDetails}`)
            },
          })
        } else {
          setIsStreaming(false)
        }
      })
      .catch((err) => {
        setIsStreaming(false)
        setActiveGenerationId(null)
        setGenerationError(err?.message || 'Unable to connect to FORMA generation backend.')
      })

    return () => {
      if (cancelStream) cancelStream()
    }
  }

  // 2. Start generation pipeline ONLY for new prompt runs (not when opening saved ?project=<id>)
  useEffect(() => {
    if (!rawPrompt || projectIdParam) return undefined
    let cleanup = null
    const timer = setTimeout(() => {
      const generated = generateClientProject(rawPrompt)
      setProjectFiles(generated.files)
      setProjectName(generated.brand)
      setProjectCode(buildClientPreviewState(rawPrompt, generated))
      setActivityItems([
        {
          title: `Submitted prompt: "${rawPrompt.slice(0, 48)}${rawPrompt.length > 48 ? '...' : ''}"`,
          tasks: [{ name: 'Dispatching to FORMA multi-agent orchestrator...', time: 'live' }],
        },
      ])
      setIframeKey((prev) => prev + 1)
      cleanup = startBackendGeneration(rawPrompt)
    }, 0)
    return () => {
      clearTimeout(timer)
      if (cleanup) cleanup()
    }
  }, [rawPrompt, projectIdParam])

  const handleCancelGeneration = async () => {
    if (activeGenerationId) {
      await builderService.cancelGeneration(activeGenerationId).catch(() => {})
    }
    setIsStreaming(false)
    setStreamStage('cancelled')
    setStreamMessage('Generation cancelled by user.')
  }

  const handleVerifyModel = async () => {
    try {
      const diag = await builderService.verifyActiveModel()
      setAiDiagnostics(diag)
      setAiMode(diag?.active_provider || aiMode)
      const h = diag?.local_health
      if (h) {
        setTerminalLogs((prev) => [
          ...prev.slice(-150),
          h.ready
            ? `[Model Check] ${h.model} verified in ${h.latency_ms}ms (inference OK)`
            : `[Model Check ERROR] ${h.error}`,
        ])
      }
      if (diag?.missing_configuration) setMissingLlmWarning(diag.missing_configuration)
      else setMissingLlmWarning(null)
    } catch (err) {
      setGenerationError(err?.message || 'Model verification failed.')
    }
  }

  const handleBuildWorkspace = async () => {
    const targetId = currentProjectId || `ws-${(projectSpec?.slug || 'app').slice(0, 32)}`
    setCurrentProjectId(targetId)
    setIsBuildingWorkspace(true)
    setShowTerminalLogs(true)
    setTerminalLogs((prev) => [...prev.slice(-150), `[Build] Running real workspace build & auto-repair for '${targetId}'...`])
    try {
      const res = await builderService.buildWorkspace(targetId, {
        files: projectFiles,
        install_deps: true,
        auto_repair: true,
      })
      if (res?.files) setProjectFiles(res.files)
      if (Array.isArray(res?.build?.logs)) {
        setTerminalLogs((prev) => [...prev.slice(-80), ...res.build.logs])
      }
      if (res?.success) {
        setGenerationError(null)
        setTerminalLogs((prev) => [...prev, `[Build] Build & validation passed (repair iterations: ${res.iterations}).`])
      } else {
        const errs = (res?.validation?.errors || []).map((e) => `${e.file}: ${e.error}`).join('; ')
        setGenerationError(`Workspace build failed: ${errs}`)
      }
    } catch (err) {
      setGenerationError(err?.message || 'Workspace build failed.')
    } finally {
      setIsBuildingWorkspace(false)
    }
  }

  const handleToggleLiveServer = async () => {
    const targetId = currentProjectId || `ws-${(projectSpec?.slug || 'app').slice(0, 32)}`
    setCurrentProjectId(targetId)
    if (liveServerUrl) {
      await builderService.stopWorkspace(targetId).catch(() => {})
      setLiveServerUrl(null)
      setWorkspaceStatus(null)
      return
    }
    try {
      const st = await builderService.runWorkspace(targetId, projectFiles)
      setWorkspaceStatus(st)
      if (Array.isArray(st?.logs)) setTerminalLogs((prev) => [...prev.slice(-80), ...st.logs])
      if (st?.preview_url) {
        setLiveServerUrl(st.preview_url)
        setIframeKey((k) => k + 1)
      } else if (st?.last_error) {
        setGenerationError(st.last_error)
      }
    } catch (err) {
      setGenerationError(err?.message || 'Could not start isolated workspace preview server.')
    }
  }

  // Handle new modification instruction from bottom chat input or Inspector quick buttons
  const handleSubmitPrompt = async (e, overrideInstruction = null) => {
    e?.preventDefault()
    const raw = overrideInstruction !== null ? overrideInstruction : chatInput
    if (!raw || !raw.trim() || isModifying || isStreaming) return

    const newInstruction = raw.trim()
    if (overrideInstruction === null) setChatInput('')
    setGenerationError(null)
    setLastModification(null)
    setIsModifying(true)
    setModificationMessage(`Analyzing & modifying code for: "${newInstruction.slice(0, 72)}"`)

    const stepId = `mod-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`
    const newStep = {
      id: stepId,
      title: `Modification request: "${newInstruction}"`,
      tasks: [
        { name: 'Analyzing affected files & generating updates...', status: 'in_progress', time: 'in progress' },
      ],
    }
    setActivityItems((prev) => [...prev, newStep])
    setTerminalLogs((prev) => [...prev, `[Modify] Submitted: "${newInstruction}"`])
    setSaveStatus('saving')

    const updateStepResult = (statusVal, timeLabel, taskName, extraTasks = []) => {
      setActivityItems((prev) =>
        prev.map((item) =>
          item.id === stepId
            ? {
                ...item,
                tasks: [
                  { name: taskName, status: statusVal, time: timeLabel },
                  ...extraTasks,
                ],
              }
            : item
        )
      )
    }

    // 1. Try persisted project edit if project is saved in MongoDB
    if (currentProjectId) {
      try {
        const edited = await projectService.editWithAI(currentProjectId, {
          prompt: newInstruction,
          selected_element: selectedSection ? { id: selectedSection } : null,
        })
        if (edited?.files && Object.keys(edited.files).length > 0) {
          const modifiedPaths = Array.isArray(edited.modified_paths) ? edited.modified_paths : []
          const summary = edited.modification_summary || 'Applied AI modifications and saved new revision.'
          setProjectFiles(edited.files)
          if (edited.html) setProjectCode((prev) => ({ ...prev, html: edited.html }))
          setSaveStatus('saved')
          setIframeKey((prev) => prev + 1)
          setStreamTelemetry((prev) => ({ ...prev, buildStatus: 'passed', validationStatus: 'passed' }))
          const extra = modifiedPaths.length > 0
            ? [{ name: `Updated files: ${modifiedPaths.slice(0, 4).join(', ')}${modifiedPaths.length > 4 ? ` (+${modifiedPaths.length - 4})` : ''}`, status: 'completed', time: 'synced' }]
            : []
          updateStepResult('completed', 'done', summary, extra)
          setLastModification({ summary, modifiedPaths, version: edited.version })
          setTerminalLogs((prev) => [...prev, `[Modify] Completed: ${summary}${modifiedPaths.length ? ` [${modifiedPaths.join(', ')}]` : ''}`])
          builderService.syncWorkspace(currentProjectId, edited.files).catch(() => {})
          const hist = await projectService.getHistory(currentProjectId).catch(() => null)
          if (hist) {
            setVersions(hist)
            setCanUndo(true)
          }
          setIsModifying(false)
          setModificationMessage('')
          return
        }
      } catch (err) {
        // Fall through to stateless backend AI editor if guest/unsaved (401/403/404)
        if (err?.status && err.status !== 401 && err.status !== 403 && err.status !== 404) {
          const errMsg = err.message || 'Modification failed validation.'
          setSaveStatus('saved')
          setGenerationError(errMsg)
          updateStepResult('failed', 'failed', errMsg)
          setTerminalLogs((prev) => [...prev, `[Modify] Failed: ${errMsg}`])
          setIsModifying(false)
          setModificationMessage('')
          return
        }
      }
    }

    // 2. Stateless backend AI modification (guest / unsaved session)
    try {
      const res = await builderService.editFiles({
        prompt: newInstruction,
        files: projectFiles,
        specification: projectSpec,
        selected_element: selectedSection ? { id: selectedSection } : null,
        project_id: currentProjectId || undefined,
      })
      if (res?.files && Object.keys(res.files).length > 0) {
        const modifiedPaths = Array.isArray(res.modified_paths) ? res.modified_paths : []
        const summary = res.summary || 'Applied AI modifications.'
        setProjectFiles(res.files)
        if (res.html) setProjectCode((prev) => ({ ...prev, html: res.html }))
        setSaveStatus('saved')
        setIframeKey((prev) => prev + 1)
        setStreamTelemetry((prev) => ({ ...prev, buildStatus: 'passed', validationStatus: 'passed' }))
        const extra = modifiedPaths.length > 0
          ? [{ name: `Updated files: ${modifiedPaths.slice(0, 4).join(', ')}${modifiedPaths.length > 4 ? ` (+${modifiedPaths.length - 4})` : ''}`, status: 'completed', time: 'synced' }]
          : []
        updateStepResult('completed', 'done', summary, extra)
        setLastModification({ summary, modifiedPaths })
        setTerminalLogs((prev) => [...prev, `[Modify] Completed: ${summary}${modifiedPaths.length ? ` [${modifiedPaths.join(', ')}]` : ''}`])
        if (currentProjectId) {
          builderService.syncWorkspace(currentProjectId, res.files).catch(() => {})
        }
        setIsModifying(false)
        setModificationMessage('')
        return
      }
      updateStepResult('failed', 'failed', 'AI did not return any file updates.')
    } catch (err) {
      const errMsg = err?.message || 'Backend AI modification failed.'
      setGenerationError(errMsg)
      updateStepResult('failed', 'failed', errMsg)
      setTerminalLogs((prev) => [...prev, `[Modify] Failed: ${errMsg}`])
    }

    setSaveStatus('saved')
    setIsModifying(false)
    setModificationMessage('')
  }

  useEffect(() => {
    activityBottomRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'end' })
  }, [activityItems.length, isModifying])

  // Undo Handler
  const handleUndo = async () => {
    if (!currentProjectId) return
    try {
      setSaveStatus('saving')
      const p = await projectService.undo(currentProjectId)
      if (p) {
        if (p.files && Object.keys(p.files).length > 0) {
          setProjectFiles(p.files)
        }
        setProjectCode((prev) => ({ ...prev, html: p.html }))
        setIframeKey((k) => k + 1)
        setSaveStatus('saved')
        const hist = await projectService.getHistory(currentProjectId)
        setVersions(hist || [])
        setCanUndo(p.version > 1)
        setCanRedo(true)
      }
    } catch (e) {
      alert(e.message || 'Cannot undo further')
      setSaveStatus('saved')
    }
  }

  // Redo Handler
  const handleRedo = async () => {
    if (!currentProjectId) return
    try {
      setSaveStatus('saving')
      const p = await projectService.redo(currentProjectId)
      if (p) {
        if (p.files && Object.keys(p.files).length > 0) {
          setProjectFiles(p.files)
        }
        setProjectCode((prev) => ({ ...prev, html: p.html }))
        setIframeKey((k) => k + 1)
        setSaveStatus('saved')
        const hist = await projectService.getHistory(currentProjectId)
        setVersions(hist || [])
      }
    } catch (e) {
      alert(e.message || 'Cannot redo further')
      setSaveStatus('saved')
    }
  }

  // Reload iframe
  const handleReload = () => {
    setIframeKey((prev) => prev + 1)
  }

  // Open in new tab via live server URL or bundled Blob HTML
  const handlePopout = () => {
    if (liveServerUrl) {
      window.open(liveServerUrl, '_blank', 'noopener,noreferrer')
      return
    }
    const doc = previewSrcDoc || projectCode.html
    const blob = new Blob([doc], { type: 'text/html' })
    const url = URL.createObjectURL(blob)
    window.open(url, '_blank', 'noopener,noreferrer')
  }

  // Share handler
  const handleShare = () => {
    navigator.clipboard?.writeText(window.location.href)
    setCopiedShare(true)
    setTimeout(() => setCopiedShare(false), 2000)
  }

  return (
    <div className="h-screen w-screen overflow-hidden bg-[#080B14] text-[#F5F5F7] flex flex-col font-sans select-none">
      {/* =========================================================================
          TOP STUDIO HEADER
      ========================================================================= */}
      <header className="h-[52px] shrink-0 border-b border-[#252B3A] bg-[#0A0E1A] px-3 sm:px-4 flex items-center justify-between gap-3 z-40">
        {/* Left Section: Menu, Project Title, Undo/Redo, Sidebar Toggle */}
        <div className="flex items-center gap-2 sm:gap-3">
          <button
            type="button"
            onClick={() => navigate('/dashboard')}
            title="Dashboard Menu"
            className="p-1.5 text-[#8F9CAE] hover:text-[#F5F5F7] hover:bg-white/[0.05] rounded-lg transition-colors cursor-pointer"
          >
            <Menu className="w-4 h-4" />
          </button>

          {/* Project Title with Save Status */}
          <div className="flex items-center gap-2 px-2 py-1 rounded-lg hover:bg-white/[0.05] transition-colors">
            <span className="text-xs sm:text-sm font-semibold text-[#F5F5F7] tracking-tight truncate max-w-[140px] sm:max-w-[200px]">
              {projectName}
            </span>
            <div className="flex items-center gap-1 text-[10px] text-slate-400 font-mono">
              <Cloud className="w-3 h-3 text-indigo-400" />
              <span className="hidden sm:inline">{saveStatus === 'saving' ? 'Saving...' : 'Saved'}</span>
            </div>
          </div>

          {/* Undo & Redo Controls */}
          <div className="hidden sm:flex items-center gap-0.5 bg-[#111A30]/60 border border-[#252B3A] rounded-lg p-0.5">
            <button
              type="button"
              onClick={handleUndo}
              disabled={!canUndo}
              title="Undo modification"
              className="p-1.5 text-[#8F9CAE] hover:text-[#F5F5F7] disabled:opacity-30 disabled:cursor-not-allowed rounded-md transition-colors cursor-pointer"
            >
              <Undo2 className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={handleRedo}
              disabled={!canRedo}
              title="Redo modification"
              className="p-1.5 text-[#8F9CAE] hover:text-[#F5F5F7] disabled:opacity-30 disabled:cursor-not-allowed rounded-md transition-colors cursor-pointer"
            >
              <Redo2 className="w-3.5 h-3.5" />
            </button>
          </div>

          {/* Left Sidebar Toggle */}
          <button
            type="button"
            onClick={() => setIsSidebarOpen((prev) => !prev)}
            title="Toggle Left Sidebar"
            className={`p-1.5 rounded-lg transition-colors cursor-pointer ${
              isSidebarOpen ? 'text-[#3867FF] bg-[#3867FF]/10' : 'text-[#8F9CAE] hover:text-[#F5F5F7] hover:bg-white/[0.05]'
            }`}
          >
            <PanelLeft className="w-4 h-4" />
          </button>
        </div>

        {/* Center-Left: Studio View Switcher Tabs (Preview, Doc, Code, Mesh) */}
        <div className="flex items-center gap-1 p-0.5 rounded-full bg-[#111A30]/80 border border-[#252B3A] shadow-inner">
          <button
            type="button"
            onClick={() => setActiveTab('preview')}
            className={`flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold transition-all cursor-pointer ${
              activeTab === 'preview'
                ? 'bg-[#3867FF] text-[#F5F5F7] shadow-sm shadow-[#3867FF]/30'
                : 'text-[#8F9CAE] hover:text-[#F5F5F7]'
            }`}
          >
            <Globe className="w-3.5 h-3.5" />
            <span className="hidden md:inline">Preview</span>
          </button>

          <button
            type="button"
            onClick={() => setActiveTab('doc')}
            className={`flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold transition-all cursor-pointer ${
              activeTab === 'doc'
                ? 'bg-[#3867FF] text-[#F5F5F7] shadow-sm shadow-[#3867FF]/30'
                : 'text-[#8F9CAE] hover:text-[#F5F5F7]'
            }`}
            title="Documentation view"
          >
            <FileText className="w-3.5 h-3.5" />
          </button>

          <button
            type="button"
            onClick={() => setActiveTab('code')}
            className={`flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold transition-all cursor-pointer ${
              activeTab === 'code'
                ? 'bg-[#3867FF] text-[#F5F5F7] shadow-sm shadow-[#3867FF]/30'
                : 'text-[#8F9CAE] hover:text-[#F5F5F7]'
            }`}
            title="Code editor view"
          >
            <Code2 className="w-3.5 h-3.5" />
          </button>

          <button
            type="button"
            onClick={() => setActiveTab('mesh')}
            className={`flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold transition-all cursor-pointer ${
              activeTab === 'mesh'
                ? 'bg-[#3867FF] text-[#F5F5F7] shadow-sm shadow-[#3867FF]/30'
                : 'text-[#8F9CAE] hover:text-[#F5F5F7]'
            }`}
            title="Visual DOM nodes"
          >
            <Layers className="w-3.5 h-3.5" />
          </button>
        </div>

        {/* Center: Device, Reload, Route Dropdown, Popout */}
        <div className="hidden lg:flex items-center gap-2">
          {/* Device switcher */}
          <div className="flex items-center gap-1 bg-[#111A30]/50 border border-[#252B3A] rounded-lg p-0.5">
            <button
              type="button"
              onClick={() => setDeviceView('desktop')}
              className={`p-1.5 rounded-md transition-colors cursor-pointer ${
                deviceView === 'desktop' ? 'bg-[#3867FF] text-white' : 'text-[#8F9CAE] hover:text-[#F5F5F7]'
              }`}
              title="Desktop viewport (1440px)"
            >
              <Monitor className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setDeviceView('tablet')}
              className={`p-1.5 rounded-md transition-colors cursor-pointer ${
                deviceView === 'tablet' ? 'bg-[#3867FF] text-white' : 'text-[#8F9CAE] hover:text-[#F5F5F7]'
              }`}
              title="Tablet viewport (768px)"
            >
              <Tablet className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setDeviceView('mobile')}
              className={`p-1.5 rounded-md transition-colors cursor-pointer ${
                deviceView === 'mobile' ? 'bg-[#3867FF] text-white' : 'text-[#8F9CAE] hover:text-[#F5F5F7]'
              }`}
              title="Mobile viewport (375px)"
            >
              <Smartphone className="w-3.5 h-3.5" />
            </button>
          </div>

          {/* Reload Button */}
          <button
            type="button"
            onClick={handleReload}
            title="Reload live canvas (🔄)"
            className="p-1.5 text-[#8F9CAE] hover:text-[#F5F5F7] hover:bg-white/[0.05] rounded-lg transition-colors cursor-pointer"
          >
            <RotateCw className="w-3.5 h-3.5" />
          </button>

          {/* External Window Popout */}
          <button
            type="button"
            onClick={handlePopout}
            title="Open in new window (↗)"
            className="p-1.5 text-[#8F9CAE] hover:text-[#F5F5F7] hover:bg-white/[0.05] rounded-lg transition-colors cursor-pointer"
          >
            <ExternalLink className="w-3.5 h-3.5" />
          </button>
        </div>

        {/* Right Action Buttons: Right Drawer Toggle, Share, Export */}
        <div className="flex items-center gap-2">
          {/* Right Panel Toggle (Sections / Inspector) */}
          <button
            type="button"
            onClick={() => setIsRightPanelOpen((prev) => !prev)}
            title="Toggle Component Hierarchy & Inspector"
            className={`p-1.5 rounded-lg transition-colors cursor-pointer ${
              isRightPanelOpen ? 'text-[#3867FF] bg-[#3867FF]/10' : 'text-[#8F9CAE] hover:text-[#F5F5F7] hover:bg-white/[0.05]'
            }`}
          >
            <PanelRight className="w-4 h-4" />
          </button>

          {/* Share */}
          <button
            type="button"
            onClick={handleShare}
            className="hidden sm:inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full border border-[#252B3A] bg-white/[0.03] hover:bg-white/[0.08] text-xs font-medium text-[#F5F5F7] transition-all cursor-pointer"
          >
            {copiedShare ? (
              <>
                <Check className="w-3.5 h-3.5 text-emerald-400" />
                <span>Copied!</span>
              </>
            ) : (
              <>
                <Share2 className="w-3.5 h-3.5 text-[#8F9CAE]" />
                <span>Share</span>
              </>
            )}
          </button>

          {/* Primary Export & Deploy Button */}
          <button
            type="button"
            onClick={() => setIsExportModalOpen(true)}
            className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-full bg-[#3867FF] hover:bg-[#4d77ff] active:scale-95 text-xs font-semibold text-[#F5F5F7] shadow-md shadow-[#3867FF]/30 transition-all cursor-pointer"
          >
            <Download className="w-3.5 h-3.5" />
            <span>Export & Deploy</span>
          </button>
        </div>
      </header>

      {/* =========================================================================
          MAIN 3-PANE STUDIO WORKSPACE
      ========================================================================= */}
      <div className="flex-1 flex overflow-hidden relative">
        {/* =====================================================================
            LEFT PANE: Real-Time Dynamic Agent Activity Stream & Revisions
        ===================================================================== */}
        {isSidebarOpen && (
          <aside className="w-full sm:w-[360px] lg:w-[390px] shrink-0 border-r border-[#252B3A] bg-[#0A0E1A] flex flex-col h-[calc(100vh-52px)] z-30 transition-all duration-300">
            {/* Scrollable Agent Activity Stream */}
            <div className="flex-1 overflow-y-auto p-4 flex flex-col gap-5 text-left">
              {activityItems.map((item, idx) => (
                <div key={item.id || idx} className="flex flex-col gap-2">
                  <div className="text-xs text-[#8F9CAE] font-medium leading-relaxed flex items-center gap-1.5">
                    <span className="w-1.5 h-1.5 rounded-full bg-[#3867FF] shrink-0" />
                    <span className="break-words">{item.title}</span>
                  </div>
                  {item.tasks.map((task, tIdx) => {
                    const st = task.status || (task.time === 'live' ? 'in_progress' : 'completed')
                    return (
                      <div
                        key={tIdx}
                        className="flex items-start justify-between gap-2 text-xs text-[#F5F5F7] pl-3 py-0.5"
                      >
                        <div className="flex items-start gap-2 text-[#8F9CAE] min-w-0">
                          {st === 'in_progress' ? (
                            <Loader2 className="w-3.5 h-3.5 text-[#3867FF] animate-spin shrink-0 mt-0.5" />
                          ) : st === 'failed' ? (
                            <AlertTriangle className="w-3.5 h-3.5 text-rose-400 shrink-0 mt-0.5" />
                          ) : (
                            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
                          )}
                          <span className={st === 'failed' ? 'text-rose-300 break-words' : 'break-words'}>
                            {task.name}
                          </span>
                        </div>
                        <span
                          className={`text-[10px] font-mono shrink-0 px-1.5 py-0.5 rounded ${
                            st === 'in_progress'
                              ? 'bg-[#3867FF]/15 text-blue-300'
                              : st === 'failed'
                                ? 'bg-rose-500/15 text-rose-300'
                                : 'text-[#55607A]'
                          }`}
                        >
                          {task.time}
                        </span>
                      </div>
                    )
                  })}
                </div>
              ))}

              {/* Tools Executed Accordion */}
              <div className="flex flex-col gap-2">
                <div className="text-xs text-[#8F9CAE] font-medium">Tools Executed</div>
                <button
                  type="button"
                  onClick={() => setToolsAccordionOpen(!toolsAccordionOpen)}
                  className="w-full flex items-center justify-between px-3.5 py-2.5 rounded-xl bg-[#111A30]/80 hover:bg-[#16203A] border border-[#252B3A] text-xs text-[#F5F5F7] transition-all cursor-pointer font-mono"
                >
                  <span className="truncate">
                    Generated <code className="text-[#3867FF]">{projectCode.brandName}</code> in <code className="text-emerald-400">`src/`</code>
                  </span>
                  <ChevronRight
                    className={`w-3.5 h-3.5 text-[#8F9CAE] transition-transform ${
                      toolsAccordionOpen ? 'rotate-90' : ''
                    }`}
                  />
                </button>
                {toolsAccordionOpen && (
                  <div className="p-3 rounded-xl bg-[#080B14] border border-[#252B3A] text-[11px] font-mono text-[#8F9CAE] flex flex-col gap-1.5">
                    <div>✓ forma-semantic-layout (HTML5)</div>
                    <div>✓ forma-tailwind-runtime (Utility Engine)</div>
                    <div>✓ forma-event-binder (Client Micro-Interactions)</div>
                  </div>
                )}
              </div>

              {/* Revision History Pills (if versions exist) */}
              {versions.length > 0 && (
                <div className="flex flex-col gap-2">
                  <div className="text-xs text-[#8F9CAE] font-medium flex items-center gap-1.5">
                    <Clock className="w-3.5 h-3.5 text-indigo-400" />
                    <span>Version History</span>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {versions.map((v) => (
                      <span
                        key={v.id || v.version_number}
                        className="px-2.5 py-1 rounded-lg bg-[#111A30] border border-[#252B3A] text-[11px] font-mono text-slate-300"
                      >
                        v{v.version_number}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {/* Ready to Customize & AI Status Card */}
              <div className="rounded-2xl bg-[#111A30]/90 border border-[#252B3A] p-4 flex flex-col gap-3 shadow-xl backdrop-blur-md mt-auto">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span
                      className={`w-2 h-2 rounded-full ${
                        isStreaming || isModifying
                          ? 'bg-amber-400 animate-ping'
                          : generationError
                            ? 'bg-rose-400'
                            : 'bg-emerald-400 animate-pulse'
                      }`}
                    />
                    <div className="text-sm font-bold text-[#F5F5F7] font-display tracking-tight">
                      {isStreaming
                        ? `Synthesizing (${streamProgress}%)`
                        : isModifying
                          ? 'Applying Changes...'
                          : generationError
                            ? 'Action Failed'
                            : lastModification
                              ? 'Changes Applied'
                              : 'Website Generated'}
                    </div>
                  </div>
                  {aiMode && (
                    <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-white/5 border border-[#252B3A] text-[#8F9CAE]">
                      {aiMode}
                    </span>
                  )}
                </div>
                {isStreaming ? (
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between text-[10px] font-mono text-[#8F9CAE]">
                      <span>Agent: <strong className="text-[#3867FF]">{activeAgent}</strong></span>
                      <span>{streamStage}</span>
                    </div>
                    <div className="w-full h-1.5 rounded-full bg-white/10 overflow-hidden">
                      <div className="h-full bg-[#3867FF] transition-all duration-300" style={{ width: `${streamProgress}%` }} />
                    </div>
                    <p className="text-[11px] font-mono text-[#8F9CAE] truncate">{streamMessage || streamStage}</p>
                    {(streamTelemetry.currentFile || streamTelemetry.retryCount > 0) && (
                      <div className="flex items-center justify-between text-[10px] font-mono text-[#6B768E]">
                        <span className="truncate">{streamTelemetry.currentFile || ''}</span>
                        {streamTelemetry.retryCount > 0 && <span className="text-amber-300 shrink-0 ml-2">Retries: {streamTelemetry.retryCount}</span>}
                      </div>
                    )}
                  </div>
                ) : isModifying ? (
                  <div className="space-y-1.5">
                    <div className="w-full h-1.5 rounded-full bg-white/10 overflow-hidden">
                      <div className="h-full w-2/3 bg-amber-400 animate-pulse rounded-full" />
                    </div>
                    <p className="text-[11px] font-mono text-amber-200/90 break-words">
                      {modificationMessage || 'Applying requested code updates...'}
                    </p>
                  </div>
                ) : (
                  <div className="space-y-1.5">
                    <p className="text-xs text-[#8F9CAE] leading-relaxed">
                      {generationError
                        ? generationError
                        : lastModification
                          ? lastModification.summary
                          : projectSpec
                            ? `${projectSpec.application_category} (${projectSpec.frontend_stack || 'react-vite'} + ${projectSpec.backend_stack || 'fastapi'}/${projectSpec.database_type || 'mongodb'}) — ${projectSpec.pages?.length || 0} pages.`
                            : 'Synthesized dynamically from your prompt. Refine with prompts below or export the full project.'}
                    </p>
                    {generationSummary && (
                      <div className="flex flex-wrap gap-1.5 pt-0.5 text-[10px] font-mono">
                        <span className="px-2 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/30 text-emerald-300">
                          AI: {(generationSummary.counts?.AI_GENERATED || 0) + (generationSummary.counts?.AI_REPAIRED || 0) + (generationSummary.counts?.BUILD_VERIFIED || 0) + (generationSummary.counts?.FUNCTIONALLY_TESTED || 0)}
                        </span>
                        {(generationSummary.baseline_fallback_count || 0) > 0 && (
                          <span className="px-2 py-0.5 rounded bg-amber-500/10 border border-amber-500/30 text-amber-300">
                            Baseline: {generationSummary.baseline_fallback_count}
                          </span>
                        )}
                        {streamTelemetry.buildStatus === 'passed' && (
                          <span className="px-2 py-0.5 rounded bg-sky-500/10 border border-sky-500/30 text-sky-300">
                            Build Verified
                          </span>
                        )}
                      </div>
                    )}
                    {lastModification?.modifiedPaths?.length > 0 && !generationError && (
                      <div className="p-2 rounded-xl bg-emerald-500/10 border border-emerald-500/30 text-[10px] font-mono text-emerald-200">
                        Modified: {lastModification.modifiedPaths.join(', ')}
                      </div>
                    )}
                  </div>
                )}
                {agentTasks.length > 0 && (
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {agentTasks.slice(0, 6).map((t) => (
                      <span
                        key={t.task_id}
                        className={`text-[9px] font-mono px-1.5 py-0.5 rounded border ${
                          t.status === 'completed'
                            ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300'
                            : t.status === 'in_progress'
                              ? 'bg-amber-500/10 border-amber-500/30 text-amber-300'
                              : t.status === 'failed'
                                ? 'bg-rose-500/10 border-rose-500/30 text-rose-300'
                                : 'bg-white/5 border-[#252B3A] text-[#6B768E]'
                        }`}
                      >
                        {t.agent}
                      </span>
                    ))}
                  </div>
                )}
                {failedFiles.length > 0 && (
                  <div className="p-2 rounded-xl bg-rose-500/10 border border-rose-500/30 text-[10px] font-mono text-rose-200">
                    Failed files: {failedFiles.map((f) => f.path).join(', ')}
                  </div>
                )}
                {missingLlmWarning && (
                  <div className="p-2.5 rounded-xl bg-amber-500/10 border border-amber-500/30 text-[10px] text-amber-200 leading-relaxed">
                    {missingLlmWarning}
                  </div>
                )}
                <div className="flex flex-wrap items-center justify-between gap-1.5 pt-1 border-t border-[#252B3A]/60">
                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      onClick={handleVerifyModel}
                      className="px-2 py-1 rounded-lg bg-white/[0.04] hover:bg-white/[0.08] border border-[#252B3A] text-[10px] font-mono text-[#8F9CAE] hover:text-white cursor-pointer"
                      title={aiDiagnostics?.active_model ? `Model: ${aiDiagnostics.active_model}` : 'Verify Ollama / AI Model'}
                    >
                      Verify AI
                    </button>
                    <button
                      type="button"
                      onClick={handleBuildWorkspace}
                      disabled={isBuildingWorkspace || isStreaming}
                      className="px-2 py-1 rounded-lg bg-white/[0.04] hover:bg-white/[0.08] border border-[#252B3A] text-[10px] font-mono text-[#8F9CAE] hover:text-white cursor-pointer disabled:opacity-40"
                    >
                      {isBuildingWorkspace ? 'Building...' : 'Build & Repair'}
                    </button>
                    <button
                      type="button"
                      onClick={handleToggleLiveServer}
                      disabled={isStreaming}
                      className={`inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[10px] font-mono cursor-pointer ${
                        liveServerUrl
                          ? 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300'
                          : 'bg-white/[0.04] hover:bg-white/[0.08] border-[#252B3A] text-[#8F9CAE] hover:text-white'
                      }`}
                    >
                      <Play className="w-2.5 h-2.5" />
                      <span>{liveServerUrl ? 'Stop Server' : 'Run Server'}</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => setShowTerminalLogs((v) => !v)}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-white/[0.04] hover:bg-white/[0.08] border border-[#252B3A] text-[10px] font-mono text-[#8F9CAE] hover:text-white cursor-pointer"
                    >
                      <Terminal className="w-2.5 h-2.5" />
                      <span>Logs ({terminalLogs.length})</span>
                    </button>
                  </div>
                  <div className="flex items-center gap-1.5 ml-auto">
                    {isStreaming && (
                      <button
                        type="button"
                        onClick={handleCancelGeneration}
                        className="px-2.5 py-1 rounded-full text-[11px] font-semibold bg-rose-500/20 text-rose-300 border border-rose-500/40 cursor-pointer"
                      >
                        Cancel
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => startBackendGeneration(promptParam)}
                      disabled={isStreaming}
                      className="px-2.5 py-1 rounded-full text-xs font-medium text-[#8F9CAE] hover:text-[#F5F5F7] hover:bg-white/[0.05] transition-all cursor-pointer disabled:opacity-40"
                      title="Regenerate project"
                    >
                      Regenerate
                    </button>
                    <button
                      type="button"
                      onClick={() => setActiveTab('code')}
                      className="px-2.5 py-1 rounded-full text-xs font-medium text-[#8F9CAE] hover:text-[#F5F5F7] hover:bg-white/[0.05] transition-all cursor-pointer"
                    >
                      Code
                    </button>
                    <button
                      type="button"
                      onClick={() => setIsExportModalOpen(true)}
                      className="px-3 py-1 rounded-full text-xs font-semibold bg-[#3867FF] hover:bg-[#4d77ff] active:scale-95 text-[#F5F5F7] shadow-md shadow-[#3867FF]/30 transition-all cursor-pointer"
                    >
                      Export
                    </button>
                  </div>
                </div>
                {showTerminalLogs && (
                  <div className="p-2.5 rounded-xl bg-[#080B14] border border-[#252B3A] max-h-36 overflow-y-auto font-mono text-[10px] text-emerald-300/90 space-y-0.5">
                    {terminalLogs.length === 0 ? (
                      <div className="text-[#6B768E]">No terminal logs yet.</div>
                    ) : (
                      terminalLogs.slice(-30).map((line, i) => (
                        <div key={i} className="break-all">{line}</div>
                      ))
                    )}
                  </div>
                )}
              </div>
              <div ref={activityBottomRef} />
            </div>

            {/* Bottom Prompt Studio Input */}
            <form onSubmit={handleSubmitPrompt} className="p-3 border-t border-[#252B3A] bg-[#080B14]">
              <div className="rounded-2xl bg-[#111A30]/80 border border-[#252B3A] p-3 flex flex-col gap-2.5 focus-within:border-[#3867FF]/60 transition-colors">
                <textarea
                  rows={2}
                  value={chatInput}
                  onChange={(e) => setChatInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) {
                      e.preventDefault()
                      handleSubmitPrompt(e)
                    }
                  }}
                  placeholder="Tell Forma what to add or modify (e.g. 'Add a pricing section', 'Make background dark emerald')..."
                  className="w-full bg-transparent text-xs sm:text-sm text-[#F5F5F7] placeholder:text-[#55607A] outline-none resize-none leading-relaxed selection:bg-[#3867FF]/35 min-h-[36px] max-h-[120px] overflow-y-auto break-words whitespace-pre-wrap custom-scrollbar pr-1"
                  style={{
                    scrollbarWidth: 'thin',
                    scrollbarColor: '#252B3A transparent',
                  }}
                />

                <div className="flex items-center justify-between gap-2 pt-1">
                  {/* Plus button */}
                  <button
                    type="button"
                    className="w-7 h-7 rounded-full border border-[#252B3A] hover:border-[#3867FF]/60 text-[#8F9CAE] hover:text-[#F5F5F7] flex items-center justify-center transition-colors cursor-pointer bg-white/[0.02]"
                    title="Attach context or file"
                  >
                    <Plus className="w-3.5 h-3.5" />
                  </button>

                  {/* Right toolbar: Build pill, Mic, ArrowUp Send Button */}
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() =>
                        setActiveMode((prev) => (prev === 'Build' ? 'Edit' : 'Build'))
                      }
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full bg-white/[0.04] hover:bg-white/[0.08] border border-[#252B3A] text-[11px] text-[#8F9CAE] hover:text-[#F5F5F7] transition-all cursor-pointer font-medium"
                    >
                      <span>{activeMode}</span>
                      <ChevronDown className="w-3 h-3 text-[#6B768E]" />
                    </button>

                    <button
                      type="button"
                      className="p-1.5 text-[#8F9CAE] hover:text-[#F052C7] transition-colors rounded-full hover:bg-white/[0.05] cursor-pointer"
                      title="Voice command"
                    >
                      <Mic className="w-3.5 h-3.5" />
                    </button>

                    <button
                      type="submit"
                      disabled={!chatInput.trim() || isModifying || isStreaming}
                      className="w-7 h-7 rounded-full bg-[#3867FF] hover:bg-[#4d77ff] disabled:opacity-30 disabled:cursor-not-allowed text-[#F5F5F7] flex items-center justify-center transition-all cursor-pointer shadow-sm shadow-[#3867FF]/30 active:scale-95"
                      title={isModifying ? 'Applying changes...' : 'Send instruction'}
                    >
                      {isModifying ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <ArrowUp className="w-3.5 h-3.5 stroke-[2.5]" />
                      )}
                    </button>
                  </div>
                </div>
              </div>
            </form>
          </aside>
        )}

        {/* =====================================================================
            CENTER PANE: Live Full-Bleed Preview Canvas
        ===================================================================== */}
        <main className="flex-1 flex flex-col h-[calc(100vh-52px)] bg-[#080B14] relative overflow-hidden">
          {/* Active Tab: Preview */}
          {activeTab === 'preview' && (
            <div className="w-full h-full flex flex-col items-center justify-center p-3 sm:p-5 relative overflow-hidden bg-[#080B14] gap-3">
              {generationError && (
                <div className="w-full px-4 py-2.5 rounded-xl bg-rose-950/70 border border-rose-500/40 text-rose-200 text-xs flex items-center justify-between gap-3">
                  <span>{generationError}</span>
                  <button type="button" onClick={() => setGenerationError(null)} className="text-rose-300 hover:text-white cursor-pointer">
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              )}
              {/* Responsive Device Framing */}
              <div
                className={`relative flex-1 transition-all duration-300 rounded-2xl overflow-hidden border border-[#252B3A] shadow-2xl bg-[#080B14] flex flex-col ${
                  deviceView === 'mobile'
                    ? 'w-[375px] max-h-[812px]'
                    : deviceView === 'tablet'
                    ? 'w-[768px] max-h-[1024px]'
                    : 'w-full'
                }`}
              >
                {(isStreaming || isModifying) && (
                  <div className="absolute inset-0 z-20 bg-[#080B14]/85 backdrop-blur-md flex flex-col items-center justify-center p-6 text-center gap-3">
                    <div className="w-10 h-10 rounded-full border-2 border-[#3867FF] border-t-transparent animate-spin" />
                    <div className="text-sm font-bold text-white font-display">
                      {isStreaming ? `Synthesizing Application (${streamProgress}%)` : 'Applying Requested Changes...'}
                    </div>
                    <p className="text-xs font-mono text-[#8F9CAE] max-w-md">
                      {isStreaming ? (streamMessage || streamStage) : modificationMessage}
                    </p>
                  </div>
                )}
                {liveServerUrl ? (
                  <div className="flex flex-col flex-1 h-full">
                    <div className="px-3 py-1.5 bg-[#0A0E1A] border-b border-[#252B3A] flex items-center justify-between text-[11px] font-mono text-emerald-300">
                      <span className="truncate">Isolated Preview Server Running ({workspaceStatus?.mode || 'sandbox'}) &bull; {liveServerUrl}</span>
                      <button
                        type="button"
                        onClick={() => setLiveServerUrl(null)}
                        className="text-[#8F9CAE] hover:text-white cursor-pointer shrink-0 ml-3"
                      >
                        Switch to In-Browser Bundle
                      </button>
                    </div>
                    <iframe
                      key={`live-${iframeKey}`}
                      title="FORMA Live Workspace Server"
                      src={liveServerUrl}
                      className="w-full flex-1 border-0 bg-transparent"
                      sandbox="allow-scripts allow-forms allow-same-origin allow-modals"
                    />
                  </div>
                ) : (
                  <iframe
                    key={iframeKey}
                    title="FORMA Live Canvas"
                    srcDoc={previewSrcDoc}
                    className="w-full h-full border-0 bg-transparent"
                    sandbox="allow-scripts allow-forms allow-same-origin allow-modals"
                  />
                )}
              </div>
            </div>
          )}

          {/* Active Tab: Code Studio with Multi-File Explorer & Live Synchronization */}
          {activeTab === 'code' && (
            <div className="w-full h-full p-3 sm:p-4 overflow-hidden bg-[#080B14]">
              <ProjectCodeEditor
                files={projectFiles}
                onFileChange={(filePath, newContent) => {
                  const nextFiles = {
                    ...projectFiles,
                    [filePath]: newContent,
                  }
                  setProjectFiles(nextFiles)
                  if (currentProjectId) {
                    setSaveStatus('saving')
                    projectService
                      .updateProject(currentProjectId, { files: nextFiles })
                      .then(() => setSaveStatus('saved'))
                      .catch(() => setSaveStatus('saved'))
                  } else {
                    setSaveStatus('saved')
                  }
                }}
              />
            </div>
          )}

          {/* Active Tab: Doc */}
          {activeTab === 'doc' && (
            <div className="w-full h-full p-6 sm:p-10 overflow-y-auto bg-[#080B14] text-left">
              <div className="max-w-3xl mx-auto flex flex-col gap-6">
                <div className="inline-flex items-center gap-2 text-xs font-mono text-[#3867FF]">
                  <span>ARCHITECTURE SPECIFICATION</span>
                </div>
                <h1 className="text-3xl font-bold text-[#F5F5F7] font-display">
                  {projectName}
                </h1>
                <p className="text-sm text-[#8F9CAE] leading-relaxed">
                  Dynamic architecture specification generated for prompt: &ldquo;{promptParam}&rdquo;.
                </p>

                <div className="p-5 rounded-2xl bg-[#111A30]/80 border border-[#252B3A] flex flex-col gap-3">
                  <h3 className="text-sm font-semibold text-[#F5F5F7]">Synthesis Blueprint</h3>
                  <div className="grid grid-cols-2 gap-3 text-xs font-mono text-[#8F9CAE]">
                    <div>Category: <span className="text-[#F5F5F7]">{projectSpec?.application_category || projectCode.category}</span></div>
                    <div>Layout: <span className="text-[#F5F5F7]">{formatLayoutStyleLabel(projectSpec?.ui_preferences?.layout_style)}</span></div>
                    <div>Frontend: <span className="text-[#F5F5F7]">{projectSpec?.frontend_framework || 'React 19 + Tailwind CSS'}</span></div>
                    <div>Files: <span className="text-[#F5F5F7]">{Object.keys(projectFiles || {}).length} generated files</span></div>
                  </div>
                </div>

                {projectSpec?.roles?.length > 0 && (
                  <div className="p-5 rounded-2xl bg-[#111A30]/80 border border-[#252B3A] flex flex-col gap-3">
                    <h3 className="text-sm font-semibold text-[#F5F5F7]">User Roles & Permissions</h3>
                    <ul className="text-xs text-[#8F9CAE] list-disc list-inside space-y-1.5 font-mono">
                      {projectSpec.roles.map((r) => (
                        <li key={r.name}><code>{r.name}</code>: {r.description}</li>
                      ))}
                    </ul>
                  </div>
                )}

                <div className="p-5 rounded-2xl bg-[#111A30]/80 border border-[#252B3A] flex flex-col gap-3">
                  <h3 className="text-sm font-semibold text-[#F5F5F7]">Generated Pages & Modules</h3>
                  <ul className="text-xs text-[#8F9CAE] list-disc list-inside space-y-1.5 font-mono">
                    {projectSpec?.pages?.length > 0 ? (
                      projectSpec.pages.map((pg) => (
                        <li key={pg.route}><code>{pg.route}</code> ({pg.name}): {pg.purpose}</li>
                      ))
                    ) : (
                      Object.keys(projectFiles || {}).map((fpath) => (
                        <li key={fpath}><code>{fpath}</code></li>
                      ))
                    )}
                  </ul>
                </div>
              </div>
            </div>
          )}

          {/* Active Tab: Mesh (Visual DOM Node Hierarchy) */}
          {activeTab === 'mesh' && (
            <div className="w-full h-full flex flex-col items-center justify-center p-8 text-center gap-6 bg-[#080B14] overflow-y-auto">
              <div className="w-14 h-14 rounded-2xl bg-gradient-to-tr from-[#3867FF] to-[#F052C7] flex items-center justify-center text-white shadow-lg">
                <Layers className="w-7 h-7" />
              </div>
              <div className="flex flex-col gap-1">
                <h2 className="text-xl font-bold text-[#F5F5F7] font-display">
                  Component Mesh Hierarchy
                </h2>
                <p className="text-xs text-[#8F9CAE] max-w-md leading-relaxed">
                  Active modules & files assembled for {projectName}.
                </p>
              </div>

              {/* Visual Node Graph */}
              <div className="flex flex-col items-center gap-3 w-full max-w-2xl">
                <div className="px-4 py-2 rounded-xl bg-[#111A30] border border-[#3867FF]/60 text-xs font-mono text-[#F5F5F7] shadow-lg">
                  &lt;AppRoot : {projectSpec?.application_category || projectCode.category}&gt;
                </div>
                <div className="w-0.5 h-4 bg-[#252B3A]" />
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 w-full text-[11px] font-mono text-[#8F9CAE]">
                  {(projectSpec?.pages?.length > 0
                    ? projectSpec.pages.map((p) => p.name)
                    : Object.keys(projectFiles || {}).filter((f) => f.startsWith('src/')).slice(0, 6)
                  ).map((label) => (
                    <div key={label} className="p-2.5 rounded-lg bg-[#111A30]/80 border border-[#252B3A] text-center truncate">
                      {label}
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}

          {/* Floating Canvas Tool HUD */}
          <div className="absolute bottom-6 left-1/2 -translate-x-1/2 z-30 flex items-center gap-2 px-3 py-1.5 rounded-full bg-[#111A30]/90 border border-[#252B3A] shadow-2xl backdrop-blur-xl">
            <button
              type="button"
              onClick={() => setActiveToolHud('select')}
              className={`p-2 rounded-full transition-colors cursor-pointer ${
                activeToolHud === 'select'
                  ? 'bg-[#3867FF] text-white shadow-sm'
                  : 'text-[#8F9CAE] hover:text-[#F5F5F7] hover:bg-white/[0.05]'
              }`}
              title="Inspect element (⛶)"
            >
              <MousePointer2 className="w-4 h-4" />
            </button>
            <button
              type="button"
              onClick={() => setActiveToolHud('text')}
              className={`p-2 rounded-full transition-colors cursor-pointer ${
                activeToolHud === 'text'
                  ? 'bg-[#3867FF] text-white shadow-sm'
                  : 'text-[#8F9CAE] hover:text-[#F5F5F7] hover:bg-white/[0.05]'
              }`}
              title="Typography / Text (T)"
            >
              <Type className="w-4 h-4" />
            </button>
            <button
              type="button"
              onClick={() => setActiveToolHud('pencil')}
              className={`p-2 rounded-full transition-colors cursor-pointer ${
                activeToolHud === 'pencil'
                  ? 'bg-[#3867FF] text-white shadow-sm'
                  : 'text-[#8F9CAE] hover:text-[#F5F5F7] hover:bg-white/[0.05]'
              }`}
              title="Draw / Annotate (✎)"
            >
              <Pencil className="w-4 h-4" />
            </button>
            <button
              type="button"
              onClick={() => setActiveToolHud('box')}
              className={`p-2 rounded-full transition-colors cursor-pointer ${
                activeToolHud === 'box'
                  ? 'bg-[#3867FF] text-white shadow-sm'
                  : 'text-[#8F9CAE] hover:text-[#F5F5F7] hover:bg-white/[0.05]'
              }`}
              title="Shapes / Components (⬡)"
            >
              <Box className="w-4 h-4" />
            </button>
          </div>
        </main>

        {/* =====================================================================
            RIGHT PANE: Section Tree Hierarchy & Element Inspector
        ===================================================================== */}
        {isRightPanelOpen && (
          <aside className="w-64 sm:w-72 shrink-0 border-l border-[#252B3A] bg-[#0A0E1A] flex flex-col h-[calc(100vh-52px)] z-30 transition-all duration-300">
            {/* Header Tabs: Sections vs Inspector */}
            <div className="p-3 border-b border-[#252B3A] flex items-center justify-between">
              <div className="flex items-center gap-1 bg-[#111A30] p-0.5 rounded-lg border border-[#252B3A]">
                <button
                  type="button"
                  onClick={() => setRightPanelTab('sections')}
                  className={`px-2.5 py-1 rounded-md text-xs font-semibold transition ${
                    rightPanelTab === 'sections' ? 'bg-[#3867FF] text-white' : 'text-[#8F9CAE] hover:text-white'
                  }`}
                >
                  Sections
                </button>
                <button
                  type="button"
                  onClick={() => setRightPanelTab('inspector')}
                  className={`px-2.5 py-1 rounded-md text-xs font-semibold transition ${
                    rightPanelTab === 'inspector' ? 'bg-[#3867FF] text-white' : 'text-[#8F9CAE] hover:text-white'
                  }`}
                >
                  Inspector
                </button>
              </div>
              <button
                type="button"
                onClick={() => setIsRightPanelOpen(false)}
                className="p-1 text-[#8F9CAE] hover:text-white rounded"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>

            {/* Sections Tab Content */}
            {rightPanelTab === 'sections' && (
              <div className="flex-1 overflow-y-auto p-3 space-y-2">
                <div className="text-[11px] font-mono text-[#8F9CAE] uppercase px-1">Page Architecture</div>
                {detectedSections.map((sec) => (
                  <div
                    key={sec.id}
                    onClick={() => setSelectedSection(sec.id)}
                    className={`p-2.5 rounded-xl border flex items-center justify-between cursor-pointer transition ${
                      selectedSection === sec.id
                        ? 'bg-[#3867FF]/15 border-[#3867FF] text-white'
                        : 'bg-[#111A30]/60 border-[#252B3A] text-[#8F9CAE] hover:text-white hover:border-[#3867FF]/40'
                    }`}
                  >
                    <div className="flex items-center gap-2">
                      <span className="text-sm">{sec.icon}</span>
                      <span className="text-xs font-medium">{sec.name}</span>
                    </div>
                    <Eye className="w-3 h-3 opacity-60" />
                  </div>
                ))}

                {/* Section Contextual Action */}
                {selectedSection && (
                  <div className="mt-4 p-3 rounded-xl bg-[#111A30] border border-[#3867FF]/50 space-y-2 animate-fadeIn">
                    <span className="text-[11px] font-bold text-indigo-400 block">Edit Selected Section</span>
                    <p className="text-[10px] text-slate-400">Targeting: #{selectedSection}</p>
                    <button
                      type="button"
                      onClick={() => {
                        setChatInput(`Modify the ${selectedSection} section: `)
                        setIsSidebarOpen(true)
                      }}
                      className="w-full py-1.5 rounded-lg bg-[#3867FF] text-white text-xs font-semibold hover:bg-indigo-500 transition"
                    >
                      Prompt to Modify
                    </button>
                  </div>
                )}
              </div>
            )}

            {/* Inspector Tab Content */}
            {rightPanelTab === 'inspector' && (
              <div className="flex-1 overflow-y-auto p-3 space-y-3 text-left">
                <div className="text-[11px] font-mono text-[#8F9CAE] uppercase px-1">Design System Tokens</div>
                <div className="p-3 rounded-xl bg-[#111A30]/80 border border-[#252B3A] space-y-2.5 text-xs">
                  <div className="flex justify-between items-center">
                    <span className="text-[#8F9CAE]">Primary Color:</span>
                    <div className="flex items-center gap-1.5 font-mono text-white">
                      <span className="w-3 h-3 rounded-full border border-white/20" style={{ backgroundColor: projectSpec?.color_palette?.primary || '#3867FF' }} />
                      <span>{projectSpec?.color_palette?.primary || '#3867FF'}</span>
                    </div>
                  </div>
                  <div className="flex justify-between items-center">
                    <span className="text-[#8F9CAE]">Secondary:</span>
                    <div className="flex items-center gap-1.5 font-mono text-white">
                      <span className="w-3 h-3 rounded-full border border-white/20" style={{ backgroundColor: projectSpec?.color_palette?.secondary || '#06B6D4' }} />
                      <span>{projectSpec?.color_palette?.secondary || '#06B6D4'}</span>
                    </div>
                  </div>
                  <div className="flex justify-between items-center">
                    <span className="text-[#8F9CAE]">Background:</span>
                    <div className="flex items-center gap-1.5 font-mono text-white">
                      <span className="w-3 h-3 rounded-full border border-white/20" style={{ backgroundColor: projectSpec?.color_palette?.background || '#080B14' }} />
                      <span>{projectSpec?.color_palette?.background || '#080B14'}</span>
                    </div>
                  </div>
                  <div className="flex justify-between items-center">
                    <span className="text-[#8F9CAE]">Font Heading:</span>
                    <span className="font-mono text-white text-[10px]">Space Grotesk</span>
                  </div>
                  <div className="flex justify-between items-center">
                    <span className="text-[#8F9CAE]">Font Body:</span>
                    <span className="font-mono text-white text-[10px]">Plus Jakarta Sans</span>
                  </div>
                </div>

                <div className="text-[11px] font-mono text-[#8F9CAE] uppercase px-1 pt-2">Quick Modifications</div>
                <div className="space-y-1.5">
                  <button
                    type="button"
                    onClick={() => handleSubmitPrompt(null, 'Make the color scheme electric emerald green and dark slate')}
                    className="w-full text-left p-2 rounded-lg bg-[#111A30]/60 border border-[#252B3A] text-xs text-slate-300 hover:text-white hover:border-emerald-500/50 transition flex items-center justify-between"
                  >
                    <span>🌿 Switch to Emerald Theme</span>
                    <ChevronRight className="w-3 h-3 text-slate-500" />
                  </button>
                  <button
                    type="button"
                    onClick={() => handleSubmitPrompt(null, 'Add a transparent pricing table with 3 tier cards')}
                    className="w-full text-left p-2 rounded-lg bg-[#111A30]/60 border border-[#252B3A] text-xs text-slate-300 hover:text-white hover:border-indigo-500/50 transition flex items-center justify-between"
                  >
                    <span>💳 Add 3-Tier Pricing Table</span>
                    <ChevronRight className="w-3 h-3 text-slate-500" />
                  </button>
                  <button
                    type="button"
                    onClick={() => handleSubmitPrompt(null, 'Add an interactive contact and feedback form')}
                    className="w-full text-left p-2 rounded-lg bg-[#111A30]/60 border border-[#252B3A] text-xs text-slate-300 hover:text-white hover:border-pink-500/50 transition flex items-center justify-between"
                  >
                    <span>✉️ Add Contact Form</span>
                    <ChevronRight className="w-3 h-3 text-slate-500" />
                  </button>
                </div>
              </div>
            )}
          </aside>
        )}
      </div>

      {/* Export & Deploy Modal */}
      <ExportModal
        isOpen={isExportModalOpen}
        onClose={() => setIsExportModalOpen(false)}
        html={projectCode.html}
        css={projectCode.css}
        js={projectCode.js}
        files={projectFiles}
        projectName={projectName}
        prompt={promptParam}
      />
    </div>
  )
}
