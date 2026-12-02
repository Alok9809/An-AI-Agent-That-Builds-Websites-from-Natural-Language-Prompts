import html as html_lib
import json
import logging
import re
from typing import Any, Callable, Coroutine, Dict, List, Optional

from app.services.ai_provider import BaseAIProvider, get_ai_provider, strip_code_fences
from app.services.architecture_planner import build_deterministic_architecture_plan
from app.services.code_validator import repair_project_files_async, validate_project_files

logger = logging.getLogger("forma.code_generator")

LAYER_ORDER = {
    "config": 0,
    "style": 1,
    "data": 2,
    "service": 3,
    "hook": 4,
    "component": 5,
    "page": 6,
    "entry": 7,
    "backend": 8,
    "docs": 9,
}

LLM_FILE_SYSTEM_PROMPT = """You are a Senior Full-Stack Architect and React 19 / FastAPI Engineer inside FORMA.
Write the COMPLETE source code for the requested file in the planned architecture.

CRITICAL RULES:
1. Follow the ProjectSpecification and ArchitecturePlan strictly. Build genuine domain functionality, workflows, forms with validation, search/filtering, and interactive state — NEVER stub actions with `alert()` or placeholder text.
2. For `.jsx` / `.js` files in `src/`:
   - Always include `import React ... from 'react';` in `.jsx` files for classic JSX runtime compatibility.
   - Use ONLY supported external packages (`react`, `react-dom`, `lucide-react`, `clsx`, `tailwind-merge`) or exact relative paths (`./...`, `../...`) to files present in the ArchitecturePlan.
   - Match exact default/named exports listed in the ArchitecturePlan and Dependency Exports Registry so every import resolves cleanly.
   - Never expose raw unescaped user HTML via dangerouslySetInnerHTML.
3. For `backend/*.py` files:
   - Use FastAPI + Pydantic v2 validation + explicit environment checks (`DATABASE_URL`, `JWT_SECRET`). If `DATABASE_URL` is unset, report `in_memory_demo` transparently in `/health` and responses rather than pretending a database is connected.
4. Return ONLY raw file contents. No markdown code fences (no ```), no commentary."""


def _pascal_case(name: str) -> str:
    parts = re.split(r"[^a-zA-Z0-9]+", name or "Module")
    cleaned = "".join(p[:1].upper() + p[1:] for p in parts if p)
    return cleaned or "Module"


def _camel_case(name: str) -> str:
    p = _pascal_case(name)
    return p[:1].lower() + p[1:] if p else "item"


def _entity_key(entity: Dict[str, Any]) -> str:
    return _camel_case(entity.get("plural_name") or entity.get("name") or "records")


def _extract_export_signature(path: str, code: str) -> Dict[str, Any]:
    has_default = bool(re.search(r"\bexport\s+default\b", code))
    named = re.findall(r"\bexport\s+(?:async\s+)?(?:function|const|let|var|class)\s+([A-Za-z0-9_$]+)", code)
    return {
        "path": path,
        "has_default": has_default,
        "named_exports": named[:12],
    }


# ==============================================================================
# Fallback Foundation, Shared UI, Purpose-Driven Pages & Backend Scaffolding
# ==============================================================================


def _build_foundation_files(spec: Dict[str, Any], plan: Dict[str, Any]) -> Dict[str, str]:
    brand_raw = spec.get("brand_name") or spec.get("project_name") or "FORMA App"
    brand_esc = html_lib.escape(str(brand_raw), quote=True)
    cat_esc = html_lib.escape(str(spec.get("application_category", "Web Application")), quote=True)
    slug = spec.get("slug") or "forma-app"
    colors = spec.get("color_palette") or {}
    bg = html_lib.escape(str(colors.get("background", "#080B14")), quote=True)
    text = html_lib.escape(str(colors.get("text", "#F5F5F7")), quote=True)
    primary = html_lib.escape(str(colors.get("primary", "#3867FF")), quote=True)
    secondary = html_lib.escape(str(colors.get("secondary", "#06B6D4")), quote=True)
    surface = html_lib.escape(str(colors.get("surface", "#0C101D")), quote=True)
    card = html_lib.escape(str(colors.get("card", "#111A30")), quote=True)
    muted = html_lib.escape(str(colors.get("muted", "#8F9CAE")), quote=True)
    border = html_lib.escape(str(colors.get("border", "#252B3A")), quote=True)
    theme_mode = html_lib.escape(str((spec.get("ui_preferences") or {}).get("theme_mode", "dark")), quote=True)

    files: Dict[str, str] = {}

    files["package.json"] = json.dumps(
        {
            "name": slug,
            "private": True,
            "version": "1.0.0",
            "type": "module",
            "scripts": {"dev": "vite", "build": "vite build", "preview": "vite preview"},
            "dependencies": {
                "react": "^19.0.0",
                "react-dom": "^19.0.0",
                "lucide-react": "^0.469.0",
                "clsx": "^2.1.1",
                "tailwind-merge": "^2.6.0",
            },
            "devDependencies": {
                "@vitejs/plugin-react": "^4.3.4",
                "vite": "^6.0.0",
                "tailwindcss": "^4.0.0",
            },
        },
        indent=2,
    )

    files["vite.config.js"] = (
        "import { defineConfig } from 'vite';\n"
        "import react from '@vitejs/plugin-react';\n\n"
        "export default defineConfig({\n"
        "  plugins: [react()],\n"
        "  server: { port: 3000, open: true },\n"
        "});\n"
    )

    files["index.html"] = f"""<!DOCTYPE html>
<html lang="en" class="{theme_mode}">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>{brand_esc} — {cat_esc}</title>
    <link rel="preconnect" href="https://fonts.googleapis.com" />
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
    <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&family=Space+Grotesk:wght@500;600;700&display=swap" rel="stylesheet" />
    <script src="https://cdn.tailwindcss.com"></script>
  </head>
  <body style="background-color:{bg};color:{text};" class="min-h-screen antialiased">
    <div id="root"></div>
    <script type="module" src="/src/main.jsx"></script>
  </body>
</html>
"""

    files["src/index.css"] = f""":root {{
  --forma-primary: {primary};
  --forma-secondary: {secondary};
  --forma-bg: {bg};
  --forma-surface: {surface};
  --forma-card: {card};
  --forma-text: {text};
  --forma-muted: {muted};
  --forma-border: {border};
}}

body {{
  margin: 0;
  font-family: 'Plus Jakarta Sans', system-ui, sans-serif;
  background-color: var(--forma-bg);
  color: var(--forma-text);
  overflow-x: hidden;
}}

h1, h2, h3, .font-display {{
  font-family: 'Space Grotesk', system-ui, sans-serif;
}}
"""

    files["src/main.jsx"] = (
        "import React from 'react';\n"
        "import ReactDOM from 'react-dom/client';\n"
        "import App from './App.jsx';\n"
        "import './index.css';\n\n"
        "ReactDOM.createRoot(document.getElementById('root')).render(\n"
        "  <React.StrictMode>\n"
        "    <App />\n"
        "  </React.StrictMode>\n"
        ");\n"
    )

    entities = spec.get("entities") or []
    seed_records: Dict[str, List[Dict[str, Any]]] = {}
    entity_schemas: Dict[str, Dict[str, Any]] = {}
    for ent in entities:
        ekey = _entity_key(ent)
        seed_records[ekey] = ent.get("sample_records") or []
        entity_schemas[ekey] = {
            "key": ekey,
            "name": ent.get("name"),
            "pluralName": ent.get("plural_name"),
            "description": ent.get("description", ""),
            "fields": ent.get("fields", []),
            "operations": ent.get("operations", ["create", "read", "update", "delete"]),
        }

    app_spec_summary = {
        "brandName": brand_raw,
        "slug": slug,
        "tagline": spec.get("tagline", ""),
        "category": spec.get("application_category", ""),
        "layoutStyle": (spec.get("ui_preferences") or {}).get("layout_style", "sidebar_workspace"),
        "palette": colors,
        "roles": spec.get("roles", []),
        "pages": spec.get("pages", []),
        "workflows": spec.get("domain_workflows", []),
        "apiEndpoints": spec.get("api_requirements", []),
        "databaseCollections": spec.get("database_requirements", []),
        "analysisSource": spec.get("analysis_source", "llm"),
        "missingLlmWarning": spec.get("missing_llm_warning"),
    }

    files["src/data/seedData.js"] = (
        "// Generated specification & clearly separated initial seed dataset.\n"
        "// Connect VITE_API_URL to backend/main.py for persistent database storage.\n\n"
        f"export const APP_SPEC = {json.dumps(app_spec_summary, indent=2)};\n\n"
        f"export const ROLES = {json.dumps(spec.get('roles', []), indent=2)};\n\n"
        f"export const ENTITY_SCHEMAS = {json.dumps(entity_schemas, indent=2)};\n\n"
        f"export const SEED_RECORDS = {json.dumps(seed_records, indent=2)};\n"
    )

    files["src/services/apiClient.js"] = f"""// Dual-mode API integration client.
// Uses VITE_API_URL when configured; otherwise persists transparently in localStorage.

const STORAGE_KEY = 'forma_store_{slug}_v1';

const resolveApiBase = () => {{
  try {{
    if (typeof import.meta !== 'undefined' && import.meta.env && import.meta.env.VITE_API_URL) {{
      return String(import.meta.env.VITE_API_URL).replace(/\\/$/, '');
    }}
  }} catch (_) {{}}
  return '';
}};

export const API_BASE_URL = resolveApiBase();

export const BACKEND_CONFIG_STATUS = {{
  configured: Boolean(API_BASE_URL),
  apiUrl: API_BASE_URL || null,
  mode: API_BASE_URL ? 'remote_api' : 'local_persistence',
  message: API_BASE_URL
    ? 'Connected to configured FastAPI backend.'
    : 'Backend URL (VITE_API_URL) not configured — running with browser-local persistence (see backend/main.py).',
}};

export const apiClient = {{
  loadAll(seedRecords) {{
    try {{
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (raw) {{
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') return parsed;
      }}
    }} catch (_) {{}}
    return JSON.parse(JSON.stringify(seedRecords || {{}}));
  }},

  saveAll(records) {{
    try {{
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(records));
    }} catch (_) {{}}
  }},

  resetAll(seedRecords) {{
    try {{
      window.localStorage.removeItem(STORAGE_KEY);
    }} catch (_) {{}}
    return JSON.parse(JSON.stringify(seedRecords || {{}}));
  }},

  async syncEntity(method, entityKey, payload, id) {{
    if (!API_BASE_URL) {{
      return {{ synced: false, mode: 'local_persistence' }};
    }}
    const url = id ? `${{API_BASE_URL}}/api/${{entityKey}}/${{id}}` : `${{API_BASE_URL}}/api/${{entityKey}}`;
    const res = await fetch(url, {{
      method,
      headers: {{ 'Content-Type': 'application/json' }},
      body: payload ? JSON.stringify(payload) : undefined,
    }});
    if (!res.ok) {{
      throw new Error(`API ${{method}} ${{url}} failed (${{res.status}})`);
    }}
    return {{ synced: true, data: await res.json().catch(() => null) }};
  }},
}};
"""

    roles_md = "\n".join(f"- **{r.get('name')}**: {r.get('description', '')}" for r in spec.get("roles", []))
    pages_md = "\n".join(f"- `{pg.get('route')}` — **{pg.get('name')}**: {pg.get('purpose', '')}" for pg in spec.get("pages", []))
    files["README.md"] = f"""# {brand_raw}

> {spec.get('tagline', '')}

**Category:** {spec.get('application_category', '')}  
**Architecture Shell:** `{plan.get('layout_shell', 'sidebar_workspace')}`

## User Roles
{roles_md or '- Admin'}

## Pages & Modules
{pages_md}

## Running Locally
```bash
npm install
npm run dev
```

## Backend API & Database Setup
1. Copy `backend/.env.example` to `backend/.env` and configure `DATABASE_URL` and `JWT_SECRET`.
2. Start FastAPI: `cd backend && uvicorn main:app --reload --port 8000`
3. Set `VITE_API_URL=http://localhost:8000` in frontend `.env`.
"""
    return files


def _build_shared_ui_files(spec: Dict[str, Any]) -> Dict[str, str]:
    files: Dict[str, str] = {}

    files["src/hooks/useAppStore.js"] = """import { useState, useEffect, useCallback } from 'react';
import { APP_SPEC, ROLES, ENTITY_SCHEMAS, SEED_RECORDS } from '../data/seedData.js';
import { apiClient, BACKEND_CONFIG_STATUS } from '../services/apiClient.js';

export function useAppStore() {
  const defaultRoute = (APP_SPEC.pages && APP_SPEC.pages[0] && APP_SPEC.pages[0].route) || '/dashboard';
  const defaultRole = (ROLES && ROLES[0] && ROLES[0].name) || 'Admin';

  const [records, setRecords] = useState(() => apiClient.loadAll(SEED_RECORDS));
  const [activeRoute, setActiveRoute] = useState(defaultRoute);
  const [activeRole, setActiveRole] = useState(defaultRole);
  const [user, setUser] = useState({ name: `${defaultRole} User`, email: 'user@workspace.local', role: defaultRole, authenticated: false });
  const [toasts, setToasts] = useState([]);

  useEffect(() => {
    apiClient.saveAll(records);
  }, [records]);

  const notify = useCallback((message, type = 'success') => {
    const id = Date.now() + Math.random();
    setToasts((prev) => [...prev, { id, message, type }]);
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 3200);
  }, []);

  const switchRole = useCallback((roleName) => {
    setActiveRole(roleName);
    setUser((prev) => ({ ...prev, name: `${roleName} User`, role: roleName }));
    notify(`Switched role perspective to ${roleName}`, 'info');
  }, [notify]);

  const signIn = useCallback(({ name, email, role }) => {
    const chosenRole = role || activeRole;
    setActiveRole(chosenRole);
    setUser({ name: name || email.split('@')[0], email, role: chosenRole, authenticated: true });
    notify(`Signed in as ${name || email} (${chosenRole})`, 'success');
  }, [activeRole, notify]);

  const signOut = useCallback(() => {
    setUser((prev) => ({ ...prev, authenticated: false }));
    notify('Signed out of session', 'info');
  }, [notify]);

  const createRecord = useCallback((entityKey, payload) => {
    const newItem = { ...payload, id: `${entityKey}-${Date.now()}` };
    setRecords((prev) => ({
      ...prev,
      [entityKey]: [newItem, ...(prev[entityKey] || [])],
    }));
    apiClient.syncEntity('POST', entityKey, newItem).catch((err) => notify(err.message, 'error'));
    notify(`Created ${ENTITY_SCHEMAS[entityKey]?.name || 'record'}`, 'success');
    return newItem;
  }, [notify]);

  const updateRecord = useCallback((entityKey, id, updates) => {
    setRecords((prev) => ({
      ...prev,
      [entityKey]: (prev[entityKey] || []).map((row) => (row.id === id ? { ...row, ...updates } : row)),
    }));
    apiClient.syncEntity('PATCH', entityKey, updates, id).catch((err) => notify(err.message, 'error'));
    notify('Saved updates', 'success');
  }, [notify]);

  const deleteRecord = useCallback((entityKey, id) => {
    setRecords((prev) => ({
      ...prev,
      [entityKey]: (prev[entityKey] || []).filter((row) => row.id !== id),
    }));
    apiClient.syncEntity('DELETE', entityKey, null, id).catch((err) => notify(err.message, 'error'));
    notify('Deleted record', 'info');
  }, [notify]);

  const resetDemoData = useCallback(() => {
    setRecords(apiClient.resetAll(SEED_RECORDS));
    notify('Restored initial seed dataset', 'info');
  }, [notify]);

  return {
    appSpec: APP_SPEC,
    roles: ROLES,
    schemas: ENTITY_SCHEMAS,
    records,
    activeRoute,
    setActiveRoute,
    activeRole,
    switchRole,
    user,
    signIn,
    signOut,
    createRecord,
    updateRecord,
    deleteRecord,
    toasts,
    notify,
    resetDemoData,
    backendStatus: BACKEND_CONFIG_STATUS,
  };
}
"""

    files["src/components/EntityFormModal.jsx"] = """import React, { useState, useEffect } from 'react';
import { X, Check, AlertCircle } from 'lucide-react';

export default function EntityFormModal({ isOpen, onClose, schema, initialRecord = null, onSubmit, palette }) {
  const [formState, setFormState] = useState({});
  const [errors, setErrors] = useState({});

  useEffect(() => {
    if (!schema) return;
    const next = {};
    (schema.fields || []).forEach((f) => {
      if (initialRecord && initialRecord[f.name] !== undefined) {
        next[f.name] = initialRecord[f.name];
      } else if (f.options && f.options.length > 0) {
        next[f.name] = f.options[0];
      } else {
        next[f.name] = '';
      }
    });
    setFormState(next);
    setErrors({});
  }, [schema, initialRecord, isOpen]);

  if (!isOpen || !schema) return null;

  const validate = () => {
    const nextErrors = {};
    (schema.fields || []).forEach((f) => {
      const val = formState[f.name];
      if (f.required && (val === undefined || val === null || String(val).trim() === '')) {
        nextErrors[f.name] = `${f.label || f.name} is required.`;
      } else if (f.type === 'email' && val && !/^[^\\s@]+@[^\\s@]+\\.[^\\s@]+$/.test(String(val))) {
        nextErrors[f.name] = 'Enter a valid email address.';
      } else if ((f.type === 'number' || f.type === 'currency') && val !== '' && Number.isNaN(Number(val))) {
        nextErrors[f.name] = 'Enter a valid numeric value.';
      }
    });
    setErrors(nextErrors);
    return Object.keys(nextErrors).length === 0;
  };

  const handleSubmit = (e) => {
    e.preventDefault();
    if (!validate()) return;
    const normalized = { ...formState };
    (schema.fields || []).forEach((f) => {
      if (f.type === 'number' || f.type === 'currency') {
        normalized[f.name] = Number(normalized[f.name] || 0);
      }
    });
    onSubmit(normalized);
    onClose();
  };

  const primary = palette?.primary || '#3867FF';
  const card = palette?.card || '#111A30';
  const border = palette?.border || '#252B3A';

  return (
    <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
      <div style={{ backgroundColor: card, borderColor: border }} className="w-full max-w-lg rounded-2xl border shadow-2xl overflow-hidden">
        <div style={{ borderColor: border }} className="px-5 py-4 border-b flex items-center justify-between">
          <div>
            <h3 className="font-display font-bold text-base">
              {initialRecord ? `Edit ${schema.name}` : `New ${schema.name}`}
            </h3>
            <p className="text-xs opacity-70">{schema.description}</p>
          </div>
          <button type="button" onClick={onClose} className="p-1.5 rounded-lg hover:bg-white/10 cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-5 space-y-4 max-h-[75vh] overflow-y-auto">
          {(schema.fields || []).map((field) => {
            const val = formState[field.name] ?? '';
            const err = errors[field.name];
            return (
              <div key={field.name} className="space-y-1">
                <label className="block text-xs font-semibold opacity-90">
                  {field.label || field.name} {field.required && <span className="text-rose-400">*</span>}
                </label>

                {field.type === 'select' || field.type === 'status' ? (
                  <select
                    value={val}
                    onChange={(e) => setFormState((prev) => ({ ...prev, [field.name]: e.target.value }))}
                    style={{ borderColor: err ? '#f43f5e' : border }}
                    className="w-full px-3 py-2 rounded-xl bg-black/25 border text-sm outline-none"
                  >
                    {(field.options || ['Active', 'Pending']).map((opt) => (
                      <option key={opt} value={opt} className="bg-[#0C101D] text-white">{opt}</option>
                    ))}
                  </select>
                ) : field.type === 'textarea' ? (
                  <textarea
                    rows={3}
                    value={val}
                    onChange={(e) => setFormState((prev) => ({ ...prev, [field.name]: e.target.value }))}
                    placeholder={field.example ? String(field.example) : ''}
                    style={{ borderColor: err ? '#f43f5e' : border }}
                    className="w-full px-3 py-2 rounded-xl bg-black/25 border text-sm outline-none"
                  />
                ) : (
                  <input
                    type={field.type === 'currency' ? 'number' : field.type === 'date' ? 'date' : field.type === 'email' ? 'email' : field.type === 'number' ? 'number' : 'text'}
                    step={field.type === 'number' || field.type === 'currency' ? 'any' : undefined}
                    value={val}
                    onChange={(e) => setFormState((prev) => ({ ...prev, [field.name]: e.target.value }))}
                    placeholder={field.example ? String(field.example) : ''}
                    style={{ borderColor: err ? '#f43f5e' : border }}
                    className="w-full px-3 py-2 rounded-xl bg-black/25 border text-sm outline-none"
                  />
                )}

                {err && (
                  <p className="text-[11px] text-rose-400 flex items-center gap-1">
                    <AlertCircle className="w-3 h-3" />
                    <span>{err}</span>
                  </p>
                )}
              </div>
            );
          })}

          <div style={{ borderColor: border }} className="pt-3 border-t flex items-center justify-end gap-2">
            <button type="button" onClick={onClose} className="px-4 py-2 rounded-xl text-xs font-semibold border border-white/10 hover:bg-white/5 cursor-pointer">
              Cancel
            </button>
            <button type="submit" style={{ backgroundColor: primary }} className="px-4 py-2 rounded-xl text-xs font-semibold text-white flex items-center gap-1.5 cursor-pointer hover:opacity-90">
              <Check className="w-3.5 h-3.5" />
              <span>{initialRecord ? 'Save Changes' : `Create ${schema.name}`}</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
"""

    files["src/components/DataTable.jsx"] = """import React, { useState, useMemo } from 'react';
import { Search, Plus, Pencil, Trash2, ChevronLeft, ChevronRight, ArrowUpDown } from 'lucide-react';

export default function DataTable({
  schema,
  records = [],
  onAdd,
  onEdit,
  onDelete,
  onStatusChange,
  palette,
  pageSize = 6,
}) {
  const [query, setQuery] = useState('');
  const [statusFilter, setStatusFilter] = useState('All');
  const [sortField, setSortField] = useState(null);
  const [sortAsc, setSortAsc] = useState(true);
  const [page, setPage] = useState(1);

  const fields = schema?.fields || [];
  const statusField = fields.find((f) => f.type === 'status');
  const statusOptions = statusField?.options || [];

  const filtered = useMemo(() => {
    let list = records.filter((row) => {
      const matchesStatus = statusFilter === 'All' || (statusField && row[statusField.name] === statusFilter);
      if (!matchesStatus) return false;
      if (!query.trim()) return true;
      const q = query.toLowerCase();
      return Object.values(row).some((val) => String(val ?? '').toLowerCase().includes(q));
    });

    if (sortField) {
      list = [...list].sort((a, b) => {
        const av = a[sortField] ?? '';
        const bv = b[sortField] ?? '';
        if (typeof av === 'number' && typeof bv === 'number') {
          return sortAsc ? av - bv : bv - av;
        }
        return sortAsc ? String(av).localeCompare(String(bv)) : String(bv).localeCompare(String(av));
      });
    }
    return list;
  }, [records, query, statusFilter, statusField, sortField, sortAsc]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const safePage = Math.min(page, totalPages);
  const pageRows = filtered.slice((safePage - 1) * pageSize, safePage * pageSize);

  const primary = palette?.primary || '#3867FF';
  const card = palette?.card || '#111A30';
  const border = palette?.border || '#252B3A';

  const handleSort = (fieldName) => {
    if (sortField === fieldName) setSortAsc(!sortAsc);
    else {
      setSortField(fieldName);
      setSortAsc(true);
    }
  };

  return (
    <div style={{ backgroundColor: card, borderColor: border }} className="rounded-2xl border overflow-hidden shadow-lg">
      <div style={{ borderColor: border }} className="p-4 border-b flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2 flex-1">
          <div className="relative flex-1 min-w-[200px] max-w-sm">
            <Search className="w-4 h-4 opacity-50 absolute left-3 top-2.5" />
            <input
              type="text"
              value={query}
              onChange={(e) => { setQuery(e.target.value); setPage(1); }}
              placeholder={`Search ${schema?.pluralName || 'records'}...`}
              style={{ borderColor: border }}
              className="w-full pl-9 pr-3 py-1.5 rounded-xl bg-black/20 border text-xs outline-none"
            />
          </div>

          {statusOptions.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {['All', ...statusOptions].map((st) => (
                <button
                  key={st}
                  type="button"
                  onClick={() => { setStatusFilter(st); setPage(1); }}
                  style={statusFilter === st ? { backgroundColor: primary } : { borderColor: border }}
                  className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold cursor-pointer transition ${
                    statusFilter === st ? 'text-white' : 'border opacity-75 hover:opacity-100'
                  }`}
                >
                  {st}
                </button>
              ))}
            </div>
          )}
        </div>

        {onAdd && (
          <button
            type="button"
            onClick={onAdd}
            style={{ backgroundColor: primary }}
            className="px-3.5 py-2 rounded-xl text-xs font-semibold text-white flex items-center gap-1.5 cursor-pointer hover:opacity-90 shrink-0"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>Add {schema?.name || 'Record'}</span>
          </button>
        )}
      </div>

      <div className="overflow-x-auto">
        <table className="w-full text-left border-collapse">
          <thead>
            <tr style={{ borderColor: border }} className="border-b bg-black/20 text-[11px] uppercase tracking-wider opacity-75">
              {fields.slice(0, 6).map((f) => (
                <th key={f.name} className="px-4 py-3 font-semibold">
                  <button type="button" onClick={() => handleSort(f.name)} className="inline-flex items-center gap-1 hover:opacity-100 cursor-pointer">
                    <span>{f.label || f.name}</span>
                    <ArrowUpDown className="w-3 h-3 opacity-60" />
                  </button>
                </th>
              ))}
              <th className="px-4 py-3 text-right font-semibold">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-white/5 text-xs">
            {pageRows.length === 0 ? (
              <tr>
                <td colSpan={Math.min(6, fields.length) + 1} className="px-4 py-10 text-center opacity-60">
                  No matching {schema?.pluralName?.toLowerCase() || 'records'} found.
                </td>
              </tr>
            ) : (
              pageRows.map((row) => (
                <tr key={row.id} className="hover:bg-white/[0.03] transition-colors">
                  {fields.slice(0, 6).map((f) => {
                    const val = row[f.name];
                    if (f.type === 'status') {
                      return (
                        <td key={f.name} className="px-4 py-3">
                          {onStatusChange && f.options?.length > 0 ? (
                            <select
                              value={val}
                              onChange={(e) => onStatusChange(row.id, f.name, e.target.value)}
                              className="px-2 py-0.5 rounded-full text-[11px] font-semibold border border-white/15 bg-black/30 outline-none cursor-pointer"
                            >
                              {f.options.map((opt) => (
                                <option key={opt} value={opt} className="bg-[#0C101D] text-white">{opt}</option>
                              ))}
                            </select>
                          ) : (
                            <span className="px-2.5 py-0.5 rounded-full text-[11px] font-semibold border border-white/15">{val}</span>
                          )}
                        </td>
                      );
                    }
                    if (f.type === 'currency') {
                      return <td key={f.name} className="px-4 py-3 font-mono font-semibold">${Number(val || 0).toLocaleString()}</td>;
                    }
                    return <td key={f.name} className="px-4 py-3 max-w-[220px] truncate">{String(val ?? '-')}</td>;
                  })}
                  <td className="px-4 py-3 text-right whitespace-nowrap">
                    <div className="inline-flex items-center gap-1.5">
                      {onEdit && (
                        <button type="button" onClick={() => onEdit(row)} className="p-1.5 rounded-lg hover:bg-white/10 opacity-75 hover:opacity-100 cursor-pointer" title="Edit">
                          <Pencil className="w-3.5 h-3.5" />
                        </button>
                      )}
                      {onDelete && (
                        <button type="button" onClick={() => onDelete(row.id)} className="p-1.5 rounded-lg hover:bg-rose-500/15 text-rose-400 opacity-75 hover:opacity-100 cursor-pointer" title="Delete">
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      <div style={{ borderColor: border }} className="px-4 py-3 border-t flex items-center justify-between text-xs opacity-75">
        <span>Showing {pageRows.length} of {filtered.length} records</span>
        <div className="flex items-center gap-2">
          <button type="button" disabled={safePage <= 1} onClick={() => setPage((p) => Math.max(1, p - 1))} className="p-1.5 rounded-lg border border-white/10 disabled:opacity-30 cursor-pointer">
            <ChevronLeft className="w-3.5 h-3.5" />
          </button>
          <span className="font-mono">{safePage} / {totalPages}</span>
          <button type="button" disabled={safePage >= totalPages} onClick={() => setPage((p) => Math.min(totalPages, p + 1))} className="p-1.5 rounded-lg border border-white/10 disabled:opacity-30 cursor-pointer">
            <ChevronRight className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>
    </div>
  );
}
"""

    files["src/components/AuthModal.jsx"] = """import React, { useState } from 'react';
import { X, Lock, Mail, User, Shield } from 'lucide-react';

export default function AuthModal({ isOpen, onClose, roles = [], activeRole, onSignIn, palette }) {
  const [mode, setMode] = useState('login');
  const [name, setName] = useState('');
  const [email, setEmail] = useState('admin@workspace.local');
  const [password, setPassword] = useState('DemoPass123!');
  const [role, setRole] = useState(activeRole || (roles[0]?.name || 'Admin'));
  const [error, setError] = useState('');

  if (!isOpen) return null;

  const handleSubmit = (e) => {
    e.preventDefault();
    if (!email.includes('@') || password.length < 6) {
      setError('Enter a valid email and password (6+ chars).');
      return;
    }
    onSignIn({ name: mode === 'register' ? name : email.split('@')[0], email, role });
    onClose();
  };

  const primary = palette?.primary || '#3867FF';
  const card = palette?.card || '#111A30';
  const border = palette?.border || '#252B3A';

  return (
    <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
      <div style={{ backgroundColor: card, borderColor: border }} className="w-full max-w-md rounded-2xl border shadow-2xl overflow-hidden">
        <div style={{ borderColor: border }} className="px-5 py-4 border-b flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Lock className="w-4 h-4" style={{ color: primary }} />
            <h3 className="font-display font-bold text-base">{mode === 'login' ? 'Sign In' : 'Create Account'}</h3>
          </div>
          <button type="button" onClick={onClose} className="p-1.5 rounded-lg hover:bg-white/10 cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-5 space-y-4">
          {mode === 'register' && (
            <div className="space-y-1">
              <label className="text-xs font-semibold">Full Name</label>
              <div className="relative">
                <User className="w-4 h-4 opacity-50 absolute left-3 top-2.5" />
                <input value={name} onChange={(e) => setName(e.target.value)} required placeholder="Full Name" style={{ borderColor: border }} className="w-full pl-9 pr-3 py-2 rounded-xl bg-black/25 border text-sm outline-none" />
              </div>
            </div>
          )}
          <div className="space-y-1">
            <label className="text-xs font-semibold">Email</label>
            <div className="relative">
              <Mail className="w-4 h-4 opacity-50 absolute left-3 top-2.5" />
              <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required style={{ borderColor: border }} className="w-full pl-9 pr-3 py-2 rounded-xl bg-black/25 border text-sm outline-none" />
            </div>
          </div>
          <div className="space-y-1">
            <label className="text-xs font-semibold">Password</label>
            <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required style={{ borderColor: border }} className="w-full px-3 py-2 rounded-xl bg-black/25 border text-sm outline-none" />
          </div>
          {roles.length > 0 && (
            <div className="space-y-1">
              <label className="text-xs font-semibold flex items-center gap-1.5"><Shield className="w-3.5 h-3.5" /> Role</label>
              <select value={role} onChange={(e) => setRole(e.target.value)} style={{ borderColor: border }} className="w-full px-3 py-2 rounded-xl bg-black/25 border text-sm outline-none">
                {roles.map((r) => (
                  <option key={r.name} value={r.name} className="bg-[#0C101D] text-white">{r.name}</option>
                ))}
              </select>
            </div>
          )}
          {error && <p className="text-xs text-rose-400">{error}</p>}
          <button type="submit" style={{ backgroundColor: primary }} className="w-full py-2.5 rounded-xl text-xs font-bold text-white cursor-pointer hover:opacity-90">
            {mode === 'login' ? 'Sign In' : 'Create Account'}
          </button>
          <div className="text-center text-xs opacity-75">
            {mode === 'login' ? 'Need an account? ' : 'Already have an account? '}
            <button type="button" onClick={() => setMode(mode === 'login' ? 'register' : 'login')} style={{ color: primary }} className="font-semibold underline cursor-pointer">
              {mode === 'login' ? 'Register' : 'Sign In'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
"""

    files["src/components/AppShell.jsx"] = """import React, { useState } from 'react';
import { Menu, X, Shield, LogIn, LogOut, RotateCcw, Database, Layers } from 'lucide-react';

export default function AppShell({ store, onOpenAuth, children }) {
  const { appSpec, roles, activeRoute, setActiveRoute, activeRole, switchRole, user, signOut, backendStatus, resetDemoData } = store;
  const [mobileOpen, setMobileOpen] = useState(false);

  const palette = appSpec.palette || {};
  const primary = palette.primary || '#3867FF';
  const bg = palette.background || '#080B14';
  const surface = palette.surface || '#0C101D';
  const border = palette.border || '#252B3A';
  const isTopbar = appSpec.layoutStyle === 'topbar_storefront' || appSpec.layoutStyle === 'editorial_showcase';
  const pages = appSpec.pages || [];

  return (
    <div style={{ backgroundColor: bg, color: palette.text || '#F5F5F7' }} className="min-h-screen flex flex-col">
      <header style={{ backgroundColor: surface, borderColor: border }} className="sticky top-0 z-40 border-b px-4 sm:px-6 h-16 flex items-center justify-between gap-4 backdrop-blur-xl">
        <div className="flex items-center gap-3">
          {!isTopbar && (
            <button type="button" onClick={() => setMobileOpen(!mobileOpen)} className="lg:hidden p-2 rounded-lg hover:bg-white/10 cursor-pointer">
              {mobileOpen ? <X className="w-4 h-4" /> : <Menu className="w-4 h-4" />}
            </button>
          )}
          <div className="flex items-center gap-2.5 cursor-pointer" onClick={() => setActiveRoute(pages[0]?.route || '/dashboard')}>
            <div style={{ backgroundColor: primary }} className="w-9 h-9 rounded-xl flex items-center justify-center text-white font-bold shadow-lg">
              <Layers className="w-4 h-4" />
            </div>
            <div>
              <div className="font-display font-bold text-base leading-tight">{appSpec.brandName}</div>
              <div className="text-[10px] opacity-65 hidden sm:block">{appSpec.category}</div>
            </div>
          </div>
        </div>

        {isTopbar && (
          <nav className="hidden md:flex items-center gap-1.5">
            {pages.map((pg) => {
              const active = activeRoute === pg.route;
              return (
                <button
                  key={pg.route}
                  type="button"
                  onClick={() => setActiveRoute(pg.route)}
                  style={active ? { backgroundColor: primary } : undefined}
                  className={`px-3.5 py-1.5 rounded-full text-xs font-semibold transition cursor-pointer ${
                    active ? 'text-white shadow' : 'opacity-75 hover:opacity-100 hover:bg-white/5'
                  }`}
                >
                  {pg.name}
                </button>
              );
            })}
          </nav>
        )}

        <div className="flex items-center gap-2">
          {roles.length > 1 && (
            <div style={{ borderColor: border }} className="hidden sm:flex items-center gap-1.5 px-2.5 py-1 rounded-xl border bg-black/20 text-xs">
              <Shield className="w-3.5 h-3.5" style={{ color: primary }} />
              <select aria-label="Active Role" value={activeRole} onChange={(e) => switchRole(e.target.value)} className="bg-transparent text-xs font-semibold outline-none cursor-pointer">
                {roles.map((r) => (
                  <option key={r.name} value={r.name} className="bg-[#0C101D] text-white">{r.name}</option>
                ))}
              </select>
            </div>
          )}
          {user.authenticated ? (
            <button type="button" onClick={signOut} style={{ borderColor: border }} className="px-3 py-1.5 rounded-xl border text-xs font-semibold flex items-center gap-1.5 hover:bg-white/5 cursor-pointer">
              <LogOut className="w-3.5 h-3.5" />
              <span className="hidden sm:inline">{user.name}</span>
            </button>
          ) : (
            <button type="button" onClick={onOpenAuth} style={{ borderColor: border }} className="px-3 py-1.5 rounded-xl border text-xs font-semibold flex items-center gap-1.5 hover:bg-white/5 cursor-pointer">
              <LogIn className="w-3.5 h-3.5" />
              <span>Sign In</span>
            </button>
          )}
        </div>
      </header>

      <div className="flex-1 flex">
        {!isTopbar && (
          <aside style={{ backgroundColor: surface, borderColor: border }} className={`${mobileOpen ? 'fixed inset-y-16 left-0 z-40 w-64' : 'hidden'} lg:flex lg:w-64 shrink-0 border-r flex-col justify-between p-3`}>
            <div className="space-y-1">
              <div className="px-3 py-2 text-[10px] font-mono uppercase tracking-widest opacity-55">
                Navigation ({activeRole})
              </div>
              {pages.map((pg) => {
                const active = activeRoute === pg.route;
                return (
                  <button
                    key={pg.route}
                    type="button"
                    onClick={() => { setActiveRoute(pg.route); setMobileOpen(false); }}
                    style={active ? { backgroundColor: primary } : undefined}
                    className={`w-full flex items-center justify-between px-3 py-2.5 rounded-xl text-xs font-semibold transition cursor-pointer text-left ${
                      active ? 'text-white shadow-md' : 'opacity-80 hover:opacity-100 hover:bg-white/5'
                    }`}
                  >
                    <span className="truncate">{pg.name}</span>
                  </button>
                );
              })}
            </div>

            <div style={{ borderColor: border }} className="p-3 rounded-xl border bg-black/20 space-y-2 text-[11px]">
              <div className="flex items-center gap-1.5 font-semibold">
                <Database className="w-3.5 h-3.5" style={{ color: primary }} />
                <span>{backendStatus.configured ? 'Live API Connected' : 'Local Persistence'}</span>
              </div>
              <p className="opacity-70 leading-relaxed">{backendStatus.message}</p>
              <button type="button" onClick={resetDemoData} className="w-full py-1.5 rounded-lg border border-white/10 hover:bg-white/5 flex items-center justify-center gap-1.5 font-semibold cursor-pointer">
                <RotateCcw className="w-3 h-3" />
                <span>Reset Seed Data</span>
              </button>
            </div>
          </aside>
        )}

        <main className="flex-1 p-4 sm:p-6 lg:p-8 max-w-7xl w-full mx-auto space-y-6">
          {children}
        </main>
      </div>
    </div>
  );
}
"""
    return files


def _build_purpose_driven_fallback_page(page: Dict[str, Any], spec: Dict[str, Any]) -> str:
    """
    Universal fallback page builder parameterized strictly by the page's own
    purpose, entities_used, interactive_actions, and roles_allowed (no domain/page-name branches).
    """
    comp_name = f"{_pascal_case(page.get('name', 'Overview'))}Page"
    pg_name = page.get("name", "Module")
    pg_purpose = page.get("purpose") or f"Manage {pg_name.lower()} records and workflows."
    actions_json = json.dumps(page.get("interactive_actions") or [])
    entities = spec.get("entities") or []

    target_entity = None
    used_names = [u.lower() for u in (page.get("entities_used") or [])]
    for ent in entities:
        if ent.get("name", "").lower() in used_names or ent.get("plural_name", "").lower() in used_names:
            target_entity = ent
            break
    if target_entity is None and entities:
        target_entity = entities[0]
    target_key = _entity_key(target_entity) if target_entity else "items"
    is_overview = page.get("route") in {"/dashboard", "/"} or len(page.get("entities_used") or []) > 1

    return f"""import React, {{ useState }} from 'react';
import {{ BarChart3, Plus, Download, ArrowUpRight }} from 'lucide-react';
import DataTable from '../components/DataTable.jsx';
import EntityFormModal from '../components/EntityFormModal.jsx';

export default function {comp_name}({{ store }}) {{
  const {{ appSpec, schemas, records, activeRole, createRecord, updateRecord, deleteRecord, notify }} = store;
  const palette = appSpec.palette || {{}};
  const primary = palette.primary || '#3867FF';
  const card = palette.card || '#111A30';
  const border = palette.border || '#252B3A';

  const schemaKeys = Object.keys(schemas);
  const initialKey = '{target_key}' in schemas ? '{target_key}' : schemaKeys[0];
  const [selectedKey, setSelectedKey] = useState(initialKey);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState(null);

  const activeSchema = schemas[selectedKey];
  const activeRows = records[selectedKey] || [];
  const pageActions = {actions_json};
  const showOverviewGrid = {'true' if is_overview else 'false'};

  const exportCsv = () => {{
    if (!activeRows.length) return;
    const keys = Object.keys(activeRows[0]);
    const csv = [keys.join(','), ...activeRows.map((r) => keys.map((k) => JSON.stringify(r[k] ?? '')).join(','))].join('\\n');
    const blob = new Blob([csv], {{ type: 'text/csv' }});
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${{selectedKey}}.csv`;
    a.click();
    URL.revokeObjectURL(url);
    notify(`Exported ${{activeRows.length}} records to CSV`, 'info');
  }};

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <span style={{{{ color: primary }}}} className="text-[11px] font-mono uppercase tracking-widest font-bold">
            {{appSpec.category}} &bull; {{activeRole}}
          </span>
          <h1 className="font-display text-2xl sm:text-3xl font-bold mt-1">{pg_name}</h1>
          <p className="text-xs opacity-70 mt-1">{pg_purpose}</p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button type="button" onClick={{exportCsv}} className="px-3.5 py-2 rounded-xl border border-white/15 text-xs font-semibold flex items-center gap-1.5 hover:bg-white/5 cursor-pointer">
            <Download className="w-3.5 h-3.5" />
            <span>Export CSV</span>
          </button>
          {{activeSchema && (
            <button
              type="button"
              onClick={{() => {{ setEditing(null); setModalOpen(true); }}}}
              style={{{{ backgroundColor: primary }}}}
              className="px-4 py-2 rounded-xl text-xs font-semibold text-white flex items-center gap-1.5 cursor-pointer hover:opacity-90"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>New {{activeSchema.name}}</span>
            </button>
          )}}
        </div>
      </div>

      {{showOverviewGrid && schemaKeys.length > 0 && (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          {{schemaKeys.slice(0, 4).map((key) => {{
            const sch = schemas[key];
            const rows = records[key] || [];
            const currencyField = (sch.fields || []).find((f) => f.type === 'currency');
            const totalAmt = currencyField ? rows.reduce((s, r) => s + Number(r[currencyField.name] || 0), 0) : null;
            return (
              <div
                key={{key}}
                onClick={{() => setSelectedKey(key)}}
                style={{{{ backgroundColor: card, borderColor: selectedKey === key ? primary : border }}}}
                className="p-5 rounded-2xl border cursor-pointer transition hover:-translate-y-0.5"
              >
                <div className="flex items-center justify-between text-xs opacity-70">
                  <span>{{sch.pluralName}}</span>
                  <BarChart3 className="w-4 h-4" style={{{{ color: primary }}}} />
                </div>
                <div className="mt-2 flex items-baseline justify-between">
                  <span className="font-display text-2xl font-bold">{{rows.length}}</span>
                  {{totalAmt !== null && <span className="text-xs font-mono text-emerald-400 font-semibold">${{totalAmt.toLocaleString()}}</span>}}
                </div>
                <div className="mt-2 text-[11px] opacity-60 flex items-center gap-1">
                  <span>Inspect {{sch.pluralName}}</span>
                  <ArrowUpRight className="w-3 h-3" />
                </div>
              </div>
            );
          }})}}
        </div>
      )}}

      {{pageActions.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {{pageActions.map((act) => (
            <button
              key={{act}}
              type="button"
              onClick={{() => {{ setEditing(null); setModalOpen(true); }}}}
              style={{{{ borderColor: border }}}}
              className="px-3 py-1.5 rounded-xl border bg-black/20 text-xs font-semibold hover:bg-white/5 cursor-pointer"
            >
              {{act}}
            </button>
          ))}}
        </div>
      )}}

      {{activeSchema && (
        <DataTable
          schema={{activeSchema}}
          records={{activeRows}}
          palette={{palette}}
          onAdd={{() => {{ setEditing(null); setModalOpen(true); }}}}
          onEdit={{(row) => {{ setEditing(row); setModalOpen(true); }}}}
          onDelete={{(id) => deleteRecord(selectedKey, id)}}
          onStatusChange={{(id, field, val) => updateRecord(selectedKey, id, {{ [field]: val }})}}
        />
      )}}

      <EntityFormModal
        isOpen={{modalOpen}}
        onClose={{() => setModalOpen(false)}}
        schema={{activeSchema}}
        initialRecord={{editing}}
        palette={{palette}}
        onSubmit={{(payload) => {{
          if (editing) updateRecord(selectedKey, editing.id, payload);
          else createRecord(selectedKey, payload);
        }}}}
      />
    </div>
  );
}}
"""


def _build_app_jsx(spec: Dict[str, Any]) -> str:
    pages = spec.get("pages") or []
    imports = []
    route_cases = []
    for pg in pages:
        comp_name = f"{_pascal_case(pg.get('name', 'Overview'))}Page"
        route = pg.get("route", "/dashboard")
        imports.append(f"import {comp_name} from './pages/{comp_name}.jsx';")
        route_cases.append(f"    if (activeRoute === '{route}') return <{comp_name} store={{store}} />;")

    first_comp = f"{_pascal_case(pages[0].get('name', 'Overview'))}Page" if pages else None
    fallback_return = f"return <{first_comp} store={{store}} />;" if first_comp else "return <div className='p-6'>No pages configured.</div>;"

    imports_block = "\n".join(imports)
    cases_block = "\n".join(route_cases)

    return f"""import React, {{ useState }} from 'react';
import {{ useAppStore }} from './hooks/useAppStore.js';
import AppShell from './components/AppShell.jsx';
import AuthModal from './components/AuthModal.jsx';
{imports_block}

export default function App() {{
  const store = useAppStore();
  const [authOpen, setAuthOpen] = useState(false);

  const renderPage = () => {{
    const {{ activeRoute }} = store;
{cases_block}
    {fallback_return}
  }};

  return (
    <>
      <AppShell store={{store}} onOpenAuth={{() => setAuthOpen(true)}}>
        {{renderPage()}}
      </AppShell>

      <AuthModal
        isOpen={{authOpen}}
        onClose={{() => setAuthOpen(false)}}
        roles={{store.roles}}
        activeRole={{store.activeRole}}
        onSignIn={{store.signIn}}
        palette={{store.appSpec.palette}}
      />

      <div className="fixed bottom-4 right-4 z-50 space-y-2 max-w-sm">
        {{store.toasts.map((t) => (
          <div
            key={{t.id}}
            className={{`px-4 py-2.5 rounded-xl border text-xs font-semibold shadow-xl backdrop-blur-md ${{
              t.type === 'error'
                ? 'bg-rose-950/90 border-rose-500/40 text-rose-200'
                : 'bg-[#111A30]/95 border-[#3867FF]/50 text-white'
            }}`}}
          >
            {{t.message}}
          </div>
        ))}}
      </div>
    </>
  );
}}
"""


def _build_backend_scaffolding(spec: Dict[str, Any]) -> Dict[str, str]:
    brand = spec.get("brand_name") or "FORMA Backend"
    entities = spec.get("entities") or []
    roles = [r.get("name", "Admin") for r in spec.get("roles", [])] or ["Admin", "User"]
    auth_enabled = (spec.get("auth_requirements") or {}).get("enabled", True)

    database_py = '''import os
from typing import Any, Dict, List

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DB_CONFIGURED = bool(DATABASE_URL)

# Transparent in-memory store ONLY when DATABASE_URL is unconfigured
_FALLBACK_COLLECTIONS: Dict[str, List[Dict[str, Any]]] = {}


def db_status() -> Dict[str, Any]:
    if DB_CONFIGURED:
        return {"configured": True, "mode": "external_database", "url_configured": True}
    return {
        "configured": False,
        "mode": "in_memory_unconfigured_fallback",
        "warning": "DATABASE_URL is not configured. Using volatile in-memory storage; set DATABASE_URL in backend/.env for persistence.",
    }


def init_collection(name: str, seed_records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if name not in _FALLBACK_COLLECTIONS:
        _FALLBACK_COLLECTIONS[name] = [dict(r) for r in seed_records]
    return _FALLBACK_COLLECTIONS[name]
'''

    auth_py = f'''import os
from typing import List
from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel

JWT_SECRET = os.getenv("JWT_SECRET", "")
ALLOWED_ROLES = {json.dumps(roles)}
auth_router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    email: str
    password: str
    role: str = ALLOWED_ROLES[0]


@auth_router.post("/login")
def login(payload: LoginRequest):
    if not JWT_SECRET:
        return {{
            "token": f"dev-role-token:{{payload.role}}",
            "role": payload.role,
            "warning": "JWT_SECRET not configured in backend/.env; using development role token.",
        }}
    return {{"token": f"signed:{{payload.role}}", "role": payload.role}}


def require_roles(allowed: List[str]):
    def dependency(x_user_role: str = Header(default=ALLOWED_ROLES[0])):
        if allowed and x_user_role not in allowed:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Role '{{x_user_role}}' not permitted.")
        return {{"role": x_user_role}}
    return Depends(dependency)
'''

    models_code = [
        "from typing import Optional",
        "from pydantic import BaseModel, Field\n",
    ]
    route_blocks = [
        "from fastapi import APIRouter, HTTPException, Query",
        "from database import init_collection",
        "from models import *",
    ]
    if auth_enabled:
        route_blocks.append("from auth import require_roles")
    route_blocks.append("\nrouter = APIRouter(prefix='/api')\n")

    for ent in entities:
        cls_name = _pascal_case(ent.get("name", "Record"))
        ep_key = _entity_key(ent)
        models_code.append(f"class {cls_name}Create(BaseModel):")
        for f in ent.get("fields", []):
            py_type = "float" if f.get("type") in {"number", "currency"} else "bool" if f.get("type") == "boolean" else "str"
            default_part = " = None" if not f.get("required", True) else ""
            opt_type = f"Optional[{py_type}]" if not f.get("required", True) else py_type
            models_code.append(f"    {f['name']}: {opt_type}{default_part}")
        if not ent.get("fields"):
            models_code.append("    title: str = Field(..., min_length=1)")

        models_code.append(f"\nclass {cls_name}Update(BaseModel):")
        for f in ent.get("fields", []):
            py_type = "float" if f.get("type") in {"number", "currency"} else "bool" if f.get("type") == "boolean" else "str"
            models_code.append(f"    {f['name']}: Optional[{py_type}] = None")
        if not ent.get("fields"):
            models_code.append("    title: Optional[str] = None")

        models_code.append(f"\nclass {cls_name}Record({cls_name}Create):\n    id: str\n")

        seed_json = json.dumps(ent.get("sample_records", []), indent=2)
        auth_dep = f", user=require_roles({json.dumps(roles[:1])})" if auth_enabled else ""
        route_blocks.append(
            f"# --- {cls_name} Endpoints ---\n"
            f"_seed_{ep_key} = {seed_json}\n\n"
            f"@router.get('/{ep_key}')\n"
            f"def list_{ep_key}(search: Optional[str] = Query(default=None), status: Optional[str] = Query(default=None)):\n"
            f"    rows = init_collection('{ep_key}', _seed_{ep_key})\n"
            f"    if status:\n"
            f"        rows = [r for r in rows if r.get('status') == status]\n"
            f"    if search:\n"
            f"        q = search.lower()\n"
            f"        rows = [r for r in rows if any(q in str(v).lower() for v in r.values())]\n"
            f"    return {{'items': rows, 'total': len(rows)}}\n\n"
            f"@router.post('/{ep_key}', status_code=201)\n"
            f"def create_{ep_key}(payload: {cls_name}Create{auth_dep}):\n"
            f"    rows = init_collection('{ep_key}', _seed_{ep_key})\n"
            f"    item = {{'id': f'{ep_key}-{{len(rows) + 1}}', **payload.model_dump()}}\n"
            f"    rows.insert(0, item)\n"
            f"    return item\n\n"
            f"@router.patch('/{ep_key}/{{item_id}}')\n"
            f"def update_{ep_key}(item_id: str, payload: {cls_name}Update{auth_dep}):\n"
            f"    rows = init_collection('{ep_key}', _seed_{ep_key})\n"
            f"    for r in rows:\n"
            f"        if r.get('id') == item_id:\n"
            f"            r.update({{k: v for k, v in payload.model_dump().items() if v is not None}})\n"
            f"            return r\n"
            f"    raise HTTPException(status_code=404, detail='{cls_name} not found')\n\n"
            f"@router.delete('/{ep_key}/{{item_id}}', status_code=204)\n"
            f"def delete_{ep_key}(item_id: str{auth_dep}):\n"
            f"    rows = init_collection('{ep_key}', _seed_{ep_key})\n"
            f"    idx = next((i for i, r in enumerate(rows) if r.get('id') == item_id), None)\n"
            f"    if idx is None:\n"
            f"        raise HTTPException(status_code=404, detail='{cls_name} not found')\n"
            f"    rows.pop(idx)\n"
        )

    auth_import = "from auth import auth_router\n" if auth_enabled else ""
    auth_mount = "app.include_router(auth_router)\n" if auth_enabled else ""
    main_py = f"""import os
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from database import db_status
from routes import router as domain_router
{auth_import}
app = FastAPI(title="{brand} API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.getenv("FRONTEND_ORIGIN", "http://localhost:3000")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(domain_router)
{auth_mount}
@app.get("/health")
def health():
    return {{"status": "ok", "service": "{brand}", "database": db_status()}}
"""

    files = {
        "backend/database.py": database_py,
        "backend/models.py": "\n".join(models_code),
        "backend/routes.py": "\n".join(route_blocks),
        "backend/main.py": main_py,
        "backend/.env.example": "FRONTEND_ORIGIN=http://localhost:3000\nDATABASE_URL=\nJWT_SECRET=\n",
    }
    if auth_enabled:
        files["backend/auth.py"] = auth_py
    return files


def synthesize_project_from_spec(spec: Dict[str, Any], plan: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """
    Generic fallback project synthesizer used ONLY when no external LLM is configured.
    Constructs connected multi-file React + FastAPI code from ProjectSpecification & ArchitecturePlan.
    """
    arch = plan or build_deterministic_architecture_plan(spec)
    files: Dict[str, str] = {}
    files.update(_build_foundation_files(spec, arch))
    files.update(_build_shared_ui_files(spec))

    for pg in spec.get("pages") or []:
        comp_name = f"{_pascal_case(pg.get('name', 'Overview'))}Page"
        files[f"src/pages/{comp_name}.jsx"] = _build_purpose_driven_fallback_page(pg, spec)

    files["src/App.jsx"] = _build_app_jsx(spec)

    if arch.get("include_backend"):
        files.update(_build_backend_scaffolding(spec))

    validation = validate_project_files(files)
    return validation["files"]


# ==============================================================================
# Planned-File-Driven LLM Multi-Stage Code Generator
# ==============================================================================


async def generate_project_staged_async(
    prompt: str,
    spec: Dict[str, Any],
    plan: Dict[str, Any],
    provider: Optional[BaseAIProvider] = None,
    on_file_generated: Optional[Callable[[str, str], Coroutine[Any, Any, None]]] = None,
) -> Dict[str, Any]:
    """
    Architecture-Plan-Driven Staged Code Generator:
    1. When an LLM provider is configured (`provider.is_llm == True`), iterates through
       `plan["planned_files"]` in dependency order (data -> service -> hook -> components ->
       pages -> App.jsx -> backend -> docs), generating every file dynamically via the LLM
       with the Dependency Exports Registry so imports/exports connect cleanly.
    2. Validates all generated files (JSON, relative imports, matching exports, dependencies,
       syntax balance, HTML safety). Runs automatic LLM repair on broken files and re-validates.
       NEVER silently overwrites failed LLM output or reports `valid=True` on failure.
    3. When no LLM is configured (`provider.is_llm == False`), executes the generic fallback
       synthesizer and clearly reports `generation_mode="generic_fallback"`.
    """
    active_provider = provider or get_ai_provider()

    if not active_provider.is_llm:
        fallback_files = synthesize_project_from_spec(spec, plan)
        if on_file_generated:
            for fpath, content in fallback_files.items():
                await on_file_generated(fpath, content)
        validation = validate_project_files(fallback_files)
        return {
            "files": validation["files"],
            "validation": {k: v for k, v in validation.items() if k != "files"},
            "generation_mode": "generic_fallback",
        }

    # Static Vite/CSS boilerplate that stays deterministic
    foundation = _build_foundation_files(spec, plan)
    static_files = {
        "vite.config.js": foundation["vite.config.js"],
        "index.html": foundation["index.html"],
        "src/index.css": foundation["src/index.css"],
        "src/main.jsx": foundation["src/main.jsx"],
    }

    generated_files: Dict[str, str] = dict(static_files)
    exports_registry: Dict[str, Dict[str, Any]] = {}

    planned_list = list(plan.get("planned_files") or [])
    ordered_plan = sorted(planned_list, key=lambda item: LAYER_ORDER.get(item.get("layer", "component"), 5))

    compact_spec = {
        "brand_name": spec.get("brand_name"),
        "application_category": spec.get("application_category"),
        "tagline": spec.get("tagline"),
        "roles": spec.get("roles", []),
        "pages": spec.get("pages", []),
        "entities": spec.get("entities", []),
        "color_palette": spec.get("color_palette", {}),
        "ui_preferences": spec.get("ui_preferences", {}),
        "api_requirements": spec.get("api_requirements", []),
        "database_requirements": spec.get("database_requirements", []),
        "auth_requirements": spec.get("auth_requirements", {}),
        "domain_workflows": spec.get("domain_workflows", []),
    }

    # Emit static config/styles first
    if on_file_generated:
        for sp, sc in static_files.items():
            await on_file_generated(sp, sc)

    for planned_item in ordered_plan:
        fpath = planned_item.get("path", "")
        if not fpath or fpath in static_files:
            continue

        file_prompt = (
            f"Original User Prompt:\n{prompt}\n\n"
            f"ProjectSpecification:\n{json.dumps(compact_spec, indent=2)}\n\n"
            f"Target Planned File:\n{json.dumps(planned_item, indent=2)}\n\n"
            f"Planned Files Manifest:\n{json.dumps([p.get('path') for p in ordered_plan])}\n\n"
            f"Dependency Exports Registry (already generated modules):\n{json.dumps(exports_registry, indent=2)}\n\n"
            f"Write the complete, connected source code for `{fpath}`."
        )

        raw = await active_provider.generate(
            prompt=file_prompt,
            system_prompt=LLM_FILE_SYSTEM_PROMPT,
            temperature=0.25,
        )
        cleaned = strip_code_fences(raw)
        generated_files[fpath] = cleaned

        if fpath.endswith((".js", ".jsx", ".ts", ".tsx")):
            exports_registry[fpath] = _extract_export_signature(fpath, cleaned)

        if on_file_generated:
            await on_file_generated(fpath, cleaned)

    # Validation & up to 2 auto-repair passes
    validation = validate_project_files(generated_files)
    repairs: List[str] = []
    if not validation["valid"]:
        repaired_files, notes = await repair_project_files_async(
            validation["files"], validation, provider=active_provider
        )
        repairs.extend(notes)
        validation = validate_project_files(repaired_files)

    return {
        "files": validation["files"],
        "validation": {
            "valid": validation["valid"],
            "errors": validation["errors"],
            "warnings": validation["warnings"],
            "repairs": repairs,
        },
        "generation_mode": f"llm:{active_provider.provider_name}",
    }
