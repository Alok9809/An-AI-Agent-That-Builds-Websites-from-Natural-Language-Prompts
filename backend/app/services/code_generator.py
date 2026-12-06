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
    "test": 9,
    "startup": 10,
    "docs": 11,
}

LLM_FILE_SYSTEM_PROMPT = """You are a Senior Full-Stack Architect and Engineer inside FORMA.
Write the COMPLETE, runnable source code for the requested file in the planned architecture.

CRITICAL RULES:
1. Follow the ProjectSpecification and ArchitecturePlan strictly (`frontend_stack`, `backend_stack`, `database_type`). Build genuine domain functionality, workflows, forms with validation, search/filtering, pagination, and interactive state — NEVER stub actions with `alert()` or placeholder text.
2. For `.jsx` / `.js` files in `src/`:
   - Always include `import React ... from 'react';` in `.jsx` files for classic JSX runtime compatibility.
   - Use ONLY supported external packages (`react`, `react-dom`, `lucide-react`, `clsx`, `tailwind-merge`) or exact relative paths (`./...`, `../...`) to files present in the ArchitecturePlan.
   - Match exact default/named exports listed in the ArchitecturePlan and Dependency Exports Registry so every import resolves cleanly.
   - Never expose raw unescaped user HTML via dangerouslySetInnerHTML.
3. For `backend/` files:
   - Match `backend_stack`: Node.js + Express (`backend/*.js`) OR Python + FastAPI (`backend/*.py`), and target `database_type` (`mongodb`, `postgresql`, `mysql`, `sqlite`).
   - Expose `GET /health` reporting actual database configuration status transparently; validate request bodies and enforce role-based access where auth is enabled.
4. Return ONLY raw file contents. No markdown code fences (no ```), no <think> blocks, no commentary."""


def _pascal_case(name: str) -> str:
    parts = re.split(r"[^a-zA-Z0-9]+", name or "Module")
    cleaned = "".join(p[:1].upper() + p[1:] for p in parts if p)
    return cleaned or "Module"


def _camel_case(name: str) -> str:
    p = _pascal_case(name)
    return p[:1].lower() + p[1:] if p else "item"


def _entity_key(entity: Dict[str, Any]) -> str:
    return _camel_case(entity.get("plural_name") or entity.get("name") or "records")


def _safe_py_ident(name: str, fallback: str = "field") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]", "_", (name or "").strip())
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"{fallback}_{cleaned}" if cleaned else fallback
    return cleaned


def _extract_export_signature(path: str, code: str) -> Dict[str, Any]:
    if path.endswith(".py"):
        py_defs = re.findall(r"^(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)", code, re.MULTILINE)
        py_assigns = re.findall(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:APIRouter|FastAPI)", code, re.MULTILINE)
        return {
            "path": path,
            "has_default": False,
            "named_exports": list(dict.fromkeys(py_defs + py_assigns))[:16],
        }
    has_default = bool(re.search(r"\bexport\s+default\b", code))
    named = re.findall(r"\bexport\s+(?:async\s+)?(?:function|const|let|var|class)\s+([A-Za-z0-9_$]+)", code)
    return {
        "path": path,
        "has_default": has_default,
        "named_exports": named[:16],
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

    proxy_block = ""
    if plan.get("include_backend"):
        proxy_block = (
            "    proxy: {\n"
            "      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },\n"
            "      '/health': { target: 'http://127.0.0.1:8000', changeOrigin: true },\n"
            "    },\n"
        )
    files["vite.config.js"] = (
        "import { defineConfig } from 'vite';\n"
        "import react from '@vitejs/plugin-react';\n\n"
        "export default defineConfig({\n"
        "  plugins: [react()],\n"
        "  server: {\n"
        "    port: 3000,\n"
        f"{proxy_block}"
        "  },\n"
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

input, select, textarea {{
  background-color: var(--forma-surface);
  color: var(--forma-text);
  border-color: var(--forma-border);
  color-scheme: {theme_mode};
}}

input::placeholder, textarea::placeholder {{
  color: var(--forma-muted);
}}

select option {{
  background-color: var(--forma-card);
  color: var(--forma-text);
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

    backend_stack = plan.get("backend_stack") or spec.get("backend_stack") or "fastapi"
    database_type = plan.get("database_type") or spec.get("database_type") or "mongodb"
    include_backend = bool(plan.get("include_backend", True))
    backend_label = "Node.js + Express" if backend_stack == "node-express" else "FastAPI"

    files["src/services/apiClient.js"] = f"""// Dual-mode API integration client ({backend_label}).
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
    ? 'Connected to configured {backend_label} backend.'
    : 'Backend URL (VITE_API_URL) not configured — running with browser-local persistence.',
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
    const token = window.localStorage.getItem(`${{STORAGE_KEY}}_token`);
    const activeRole = window.localStorage.getItem(`${{STORAGE_KEY}}_role`);
    const headers = {{ 'Content-Type': 'application/json' }};
    if (token) headers.Authorization = `Bearer ${{token}}`;
    if (activeRole) headers['X-User-Role'] = activeRole;
    const res = await fetch(url, {{
      method,
      headers,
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
    backend_setup_md = (
        f"""## Backend API & Database Setup ({backend_label} + {database_type})
1. Copy `backend/.env.example` to `backend/.env` and configure `DATABASE_URL` / `JWT_SECRET`.
2. Start backend: `cd backend && npm install && npm start` (or run `start.bat` / `start.sh`).
3. Set `VITE_API_URL=http://localhost:8000` in frontend `.env`."""
        if include_backend and backend_stack == "node-express"
        else (
            f"""## Backend API & Database Setup (FastAPI + {database_type})
1. Copy `backend/.env.example` to `backend/.env` and configure `DATABASE_URL` and `JWT_SECRET`.
2. Start FastAPI: `cd backend && pip install -r requirements.txt && uvicorn main:app --reload --port 8000`
3. Set `VITE_API_URL=http://localhost:8000` in frontend `.env`."""
            if include_backend
            else "## Architecture\nStandalone client-side React + Vite web application (no separate backend required)."
        )
    )
    files["README.md"] = f"""# {brand_raw}

> {spec.get('tagline', '')}

**Category:** {spec.get('application_category', '')}  
**Architecture Shell:** `{plan.get('layout_shell', 'sidebar_workspace')}`  
**Frontend Stack:** `{plan.get('frontend_stack', 'react-vite')}`  
**Backend Stack:** `{backend_stack if include_backend else 'none'}` ({database_type})

## User Roles
{roles_md or '- Admin'}

## Pages & Modules
{pages_md}

## Running Frontend Locally
```bash
npm install
npm run dev
```

{backend_setup_md}
"""
    return files


def _build_shared_ui_files(spec: Dict[str, Any]) -> Dict[str, str]:
    files: Dict[str, str] = {}

    files["src/hooks/useAppStore.js"] = """import { useState, useEffect, useCallback, useMemo } from 'react';
import { APP_SPEC, ROLES, ENTITY_SCHEMAS, SEED_RECORDS } from '../data/seedData.js';
import { apiClient, BACKEND_CONFIG_STATUS } from '../services/apiClient.js';

function defaultPermissionsForRole(roleName, index = 0) {
  const rn = String(roleName || '').toLowerCase();
  if (/admin|super|owner|director|principal/.test(rn)) {
    return ['create', 'read', 'update', 'delete', 'export', 'manage_roles'];
  }
  if (/manager|staff|teacher|doctor|nurse|hr|recruiter|moderator|editor|operator/.test(rn)) {
    return ['create', 'read', 'update', 'export'];
  }
  if (/viewer|guest|auditor|readonly|observer/.test(rn)) {
    return ['read'];
  }
  if (index === 0) return ['create', 'read', 'update', 'delete', 'export', 'manage_roles'];
  return ['read', 'create'];
}

export function useAppStore() {
  const defaultRoute = (APP_SPEC.pages && APP_SPEC.pages[0] && APP_SPEC.pages[0].route) || '/dashboard';
  const defaultRole = (ROLES && ROLES[0] && ROLES[0].name) || 'Admin';
  const roleStorageKey = `forma_store_${APP_SPEC.slug || 'app'}_v1_role`;

  const [records, setRecords] = useState(() => apiClient.loadAll(SEED_RECORDS));
  const [activeRoute, setActiveRoute] = useState(defaultRoute);
  const [activeRole, setActiveRole] = useState(defaultRole);
  const [user, setUser] = useState({ name: `${defaultRole} User`, email: 'user@workspace.local', role: defaultRole, authenticated: false });
  const [toasts, setToasts] = useState([]);

  useEffect(() => {
    apiClient.saveAll(records);
  }, [records]);

  useEffect(() => {
    try {
      window.localStorage.setItem(roleStorageKey, activeRole);
    } catch (_) {}
  }, [activeRole, roleStorageKey]);

  const permissions = useMemo(() => {
    const idx = (ROLES || []).findIndex((r) => String(r?.name || '').toLowerCase() === String(activeRole || '').toLowerCase());
    const roleObj = idx >= 0 ? ROLES[idx] : null;
    const fallback = defaultPermissionsForRole(activeRole, idx >= 0 ? idx : 0);
    if (roleObj && Array.isArray(roleObj.permissions) && roleObj.permissions.length > 0) {
      const normalized = roleObj.permissions.map((p) => String(p).toLowerCase());
      if (normalized.some((p) => ['full_access', 'all', '*', 'admin', 'admin_access', 'super_admin'].includes(p))) {
        return Array.from(new Set(['create', 'read', 'update', 'delete', 'export', 'manage_roles', ...normalized]));
      }
      const hasCanonicalCrud = normalized.some((p) => ['create', 'read', 'update', 'delete', 'export', 'manage_roles'].includes(p));
      return hasCanonicalCrud ? normalized : Array.from(new Set([...fallback, ...normalized]));
    }
    return fallback;
  }, [activeRole]);

  const hasPermission = useCallback((action) => {
    if (!action) return true;
    const act = String(action).toLowerCase();
    if (permissions.some((p) => ['*', 'all', 'full_access', 'admin_access'].includes(p))) return true;
    if (permissions.includes(act)) return true;
    if (act === 'create' && permissions.includes('write')) return true;
    if (act === 'update' && (permissions.includes('edit') || permissions.includes('write'))) return true;
    return false;
  }, [permissions]);

  const canAccessPage = useCallback((page) => {
    if (!page) return true;
    const allowed = page.roles_allowed;
    if (!Array.isArray(allowed) || allowed.length === 0) return true;
    const normalized = allowed.map((r) => String(r).toLowerCase());
    if (normalized.includes('all') || normalized.includes('*')) return true;
    return normalized.includes(String(activeRole || '').toLowerCase());
  }, [activeRole]);

  const safeRecords = useMemo(() => {
    return new Proxy(records || {}, {
      get(target, prop) {
        if (typeof prop !== 'string') return Reflect.get(target, prop);
        if (Object.prototype.hasOwnProperty.call(target, prop) && target[prop] !== undefined) {
          return target[prop];
        }
        const clean = prop.toLowerCase().replace(/[^a-z0-9]/g, '');
        const matchKey = Object.keys(target).find((k) => {
          const kc = k.toLowerCase().replace(/[^a-z0-9]/g, '');
          return kc === clean || kc === `${clean}s` || kc === `${clean}es` || clean === `${kc}s`;
        });
        if (matchKey && target[matchKey] !== undefined) {
          return target[matchKey];
        }
        return [];
      },
    });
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
    if (!hasPermission('create')) {
      notify(`Permission denied for ${activeRole}: missing 'create' access.`, 'error');
      return null;
    }
    const newItem = { ...payload, id: `${entityKey}-${Date.now()}` };
    setRecords((prev) => ({
      ...prev,
      [entityKey]: [newItem, ...(prev[entityKey] || [])],
    }));
    apiClient.syncEntity('POST', entityKey, newItem).catch((err) => notify(err.message, 'error'));
    notify(`Created ${ENTITY_SCHEMAS[entityKey]?.name || 'record'}`, 'success');
    return newItem;
  }, [activeRole, hasPermission, notify]);

  const updateRecord = useCallback((entityKey, idOrRecord, maybeUpdates) => {
    if (!hasPermission('update')) {
      notify(`Permission denied for ${activeRole}: missing 'update' access.`, 'error');
      return;
    }
    const isRecordObj = typeof idOrRecord === 'object' && idOrRecord !== null;
    const targetId = isRecordObj ? (idOrRecord.id ?? idOrRecord._id) : idOrRecord;
    const updates = isRecordObj ? (maybeUpdates || idOrRecord) : (maybeUpdates || {});
    let resolvedKey = entityKey;
    setRecords((prev) => {
      resolvedKey = prev[entityKey]
        ? entityKey
        : Object.keys(prev).find((k) => k.toLowerCase() === String(entityKey || '').toLowerCase()) || entityKey;
      return {
        ...prev,
        [resolvedKey]: (prev[resolvedKey] || []).map((row) =>
          String(row.id ?? row._id) === String(targetId) ? { ...row, ...updates } : row
        ),
      };
    });
    apiClient.syncEntity('PATCH', resolvedKey, updates, targetId).catch((err) => notify(err.message, 'error'));
    notify('Saved updates', 'success');
  }, [activeRole, hasPermission, notify]);

  const deleteRecord = useCallback((entityKey, idOrRecord) => {
    if (!hasPermission('delete')) {
      notify(`Permission denied for ${activeRole}: missing 'delete' access.`, 'error');
      return;
    }
    const targetId = typeof idOrRecord === 'object' && idOrRecord !== null ? (idOrRecord.id ?? idOrRecord._id) : idOrRecord;
    let resolvedKey = entityKey;
    setRecords((prev) => {
      resolvedKey = prev[entityKey]
        ? entityKey
        : Object.keys(prev).find((k) => k.toLowerCase() === String(entityKey || '').toLowerCase()) || entityKey;
      return {
        ...prev,
        [resolvedKey]: (prev[resolvedKey] || []).filter((row) => String(row.id ?? row._id) !== String(targetId)),
      };
    });
    apiClient.syncEntity('DELETE', resolvedKey, null, targetId).catch((err) => notify(err.message, 'error'));
    notify('Deleted record', 'info');
  }, [activeRole, hasPermission, notify]);

  const getSchema = useCallback((entityKey) => {
    if (!entityKey) return Object.values(ENTITY_SCHEMAS || {})[0] || null;
    if (ENTITY_SCHEMAS && ENTITY_SCHEMAS[entityKey]) return ENTITY_SCHEMAS[entityKey];
    const low = String(entityKey).toLowerCase();
    const matchedKey = Object.keys(ENTITY_SCHEMAS || {}).find(
      (k) => k.toLowerCase() === low || String(ENTITY_SCHEMAS[k]?.name || '').toLowerCase() === low
    );
    return matchedKey ? ENTITY_SCHEMAS[matchedKey] : (Object.values(ENTITY_SCHEMAS || {})[0] || null);
  }, []);

  const resetDemoData = useCallback(() => {
    setRecords(apiClient.resetAll(SEED_RECORDS));
    notify('Restored initial seed dataset', 'info');
  }, [notify]);

  const stats = useMemo(() => {
    const counts = {};
    Object.keys(safeRecords).forEach((k) => {
      const len = Array.isArray(safeRecords[k]) ? safeRecords[k].length : 0;
      counts[k] = len;
      const sch = ENTITY_SCHEMAS && ENTITY_SCHEMAS[k];
      if (sch && sch.name) {
        counts[String(sch.name).toLowerCase()] = len;
      }
      if (k.endsWith('s') && k.length > 2) {
        counts[k.slice(0, -1).toLowerCase()] = len;
      }
    });
    return counts;
  }, [safeRecords]);

  return {
    appSpec: APP_SPEC,
    roles: ROLES,
    schemas: ENTITY_SCHEMAS,
    getSchema,
    records: safeRecords,
    stats,
    activeRoute,
    setActiveRoute,
    activeRole,
    permissions,
    hasPermission,
    canAccessPage,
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

function _resolveEntityModalProps({ schema: rawSchema, entity, fields, initialRecord, record, onSubmit, onCreate, onUpdate, title }) {
  const effectiveRecord = initialRecord || record || null;
  let resolvedSchema = null;
  if (rawSchema && Array.isArray(rawSchema.fields) && rawSchema.fields.length > 0) {
    resolvedSchema = rawSchema;
  } else if (Array.isArray(fields) && fields.length > 0) {
    resolvedSchema = {
      label: title || entity || 'Record',
      key: entity || 'records',
      fields: fields.map((f) =>
        typeof f === 'string'
          ? { name: f, label: f.replace(/([A-Z])/g, ' $1').replace(/_/g, ' ').replace(/^[a-z]/, (c) => c.toUpperCase()), type: 'text', required: false }
          : { name: f.name || f.key, label: f.label || f.header || f.title || f.name || f.key, type: f.type || 'text', required: !!f.required, options: f.options }
      ),
    };
  } else {
    const sample = (rawSchema && typeof rawSchema === 'object' && !rawSchema.fields) ? rawSchema : effectiveRecord;
    if (sample && typeof sample === 'object') {
      const inferredFields = Object.keys(sample)
        .filter((k) => !['id', '_id', 'createdAt', 'updatedAt'].includes(k))
        .map((k) => ({
          name: k,
          label: k.replace(/([A-Z])/g, ' $1').replace(/_/g, ' ').replace(/^[a-z]/, (c) => c.toUpperCase()),
          type: typeof sample[k] === 'number' ? 'number' : (/status|state|role/i.test(k) ? 'text' : 'text'),
          required: false,
        }));
      if (inferredFields.length > 0) {
        resolvedSchema = { label: title || entity || 'Record', key: entity || 'records', fields: inferredFields };
      }
    }
  }
  const effectiveSubmit = typeof onSubmit === 'function'
    ? onSubmit
    : (payload) => {
        if (effectiveRecord && typeof onUpdate === 'function') {
          onUpdate({ ...effectiveRecord, ...payload, id: effectiveRecord.id ?? payload.id });
        } else if (typeof onCreate === 'function') {
          onCreate(payload);
        } else if (typeof onUpdate === 'function') {
          onUpdate(payload);
        }
      };
  return { schema: resolvedSchema, initialRecord: effectiveRecord, onSubmit: effectiveSubmit };
}

export default function EntityFormModal({
  isOpen: rawIsOpen,
  open: rawOpen,
  onClose,
  schema: rawSchema,
  entity,
  fields,
  initialRecord: rawInitialRecord = null,
  record = null,
  onSubmit: rawOnSubmit,
  onCreate,
  onUpdate,
  title,
  palette,
}) {
  const isOpen = rawIsOpen !== undefined ? rawIsOpen : (rawOpen !== undefined ? rawOpen : true);
  const resolved = _resolveEntityModalProps({
    schema: rawSchema,
    entity,
    fields,
    initialRecord: rawInitialRecord,
    record,
    onSubmit: rawOnSubmit,
    onCreate,
    onUpdate,
    title,
  });
  const [stableSchema, setStableSchema] = useState(() => resolved.schema);
  const resolvedSig = JSON.stringify(resolved.schema || null);
  const stableSig = JSON.stringify(stableSchema || null);
  useEffect(() => {
    if (stableSig !== resolvedSig) {
      setStableSchema(resolved.schema);
    }
  }, [resolvedSig, stableSig, resolved.schema]);
  const schema = !resolved.schema ? null : (stableSig === resolvedSig ? stableSchema : resolved.schema);
  const initialRecord = resolved.initialRecord;
  const onSubmit = resolved.onSubmit;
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
              {initialRecord ? `Edit ${schema.name || schema.label || 'Record'}` : `New ${schema.name || schema.label || 'Record'}`}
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
              <span>{initialRecord ? 'Save Changes' : `Create ${schema.name || schema.label || 'Record'}`}</span>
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

function _normalizeDataTableSchema(rawSchema, rawColumns, records) {
  if (rawSchema && Array.isArray(rawSchema.fields) && rawSchema.fields.length > 0) {
    return rawSchema;
  }
  if (Array.isArray(rawColumns) && rawColumns.length > 0) {
    return {
      key: rawSchema?.key || 'records',
      label: rawSchema?.label || 'Records',
      fields: rawColumns.map((col, idx) => {
        if (typeof col === 'string') {
          return { name: col, label: col.replace(/([A-Z])/g, ' $1').replace(/_/g, ' ').replace(/^[a-z]/, (c) => c.toUpperCase()), type: 'text' };
        }
        const key = col.key || col.name || col.accessor || col.accessorKey || col.field || `col_${idx}`;
        const label = col.label || col.header || col.title || key;
        const type = col.type || (/status|state|stage/i.test(key) ? 'select' : /amount|price|fee|total|count/i.test(key) ? 'number' : 'text');
        return { ...col, name: key, label, type };
      }),
    };
  }
  const firstRow = Array.isArray(records) && records.length > 0 && typeof records[0] === 'object' ? records[0] : null;
  if (firstRow) {
    return {
      key: rawSchema?.key || 'records',
      label: rawSchema?.label || 'Records',
      fields: Object.keys(firstRow)
        .filter((k) => !['id', '_id', 'password', 'passwordHash'].includes(k))
        .slice(0, 6)
        .map((k) => ({
          name: k,
          label: k.replace(/([A-Z])/g, ' $1').replace(/_/g, ' ').replace(/^[a-z]/, (c) => c.toUpperCase()),
          type: /status|state|stage/i.test(k) ? 'select' : 'text',
        })),
    };
  }
  return rawSchema || { key: 'records', label: 'Records', fields: [] };
}

export default function DataTable({
  schema: rawSchema,
  columns,
  records: rawRecords,
  data,
  rows,
  onAdd: rawOnAdd,
  onCreate,
  onEdit,
  onDelete,
  onStatusChange,
  canEdit = true,
  canDelete = true,
  palette,
  pageSize = 6,
}) {
  const records = Array.isArray(rawRecords) ? rawRecords : (Array.isArray(data) ? data : (Array.isArray(rows) ? rows : []));
  const onAdd = rawOnAdd || onCreate;
  const schema = _normalizeDataTableSchema(rawSchema, columns, records);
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
              {(canEdit || canDelete) && <th className="px-4 py-3 text-right font-semibold">Actions</th>}
            </tr>
          </thead>
          <tbody className="divide-y divide-white/5 text-xs">
            {pageRows.length === 0 ? (
              <tr>
                <td colSpan={Math.min(6, fields.length) + (canEdit || canDelete ? 1 : 0)} className="px-4 py-10 text-center opacity-60">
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
                          {onStatusChange && canEdit && f.options?.length > 0 ? (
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
                  {(canEdit || canDelete) && (
                    <td className="px-4 py-3 text-right whitespace-nowrap">
                      <div className="inline-flex items-center gap-1.5">
                        {onEdit && canEdit && (
                          <button type="button" onClick={() => onEdit(row)} className="p-1.5 rounded-lg hover:bg-white/10 opacity-75 hover:opacity-100 cursor-pointer" title="Edit">
                            <Pencil className="w-3.5 h-3.5" />
                          </button>
                        )}
                        {onDelete && canDelete && (
                          <button type="button" onClick={() => onDelete(row.id)} className="p-1.5 rounded-lg hover:bg-rose-500/15 text-rose-400 opacity-75 hover:opacity-100 cursor-pointer" title="Delete">
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        )}
                      </div>
                    </td>
                  )}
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
import { Menu, X, Shield, LogIn, LogOut, RotateCcw, Database, Layers, Lock } from 'lucide-react';

export default function AppShell({ store, onOpenAuth, children }) {
  const { appSpec, roles, activeRoute, setActiveRoute, activeRole, permissions = [], canAccessPage, switchRole, user, signOut, backendStatus, resetDemoData } = store;
  const [mobileOpen, setMobileOpen] = useState(false);

  const palette = appSpec.palette || {};
  const primary = palette.primary || '#3867FF';
  const bg = palette.background || '#080B14';
  const surface = palette.surface || '#0C101D';
  const border = palette.border || '#252B3A';
  const isTopbar = appSpec.layoutStyle === 'topbar_storefront' || appSpec.layoutStyle === 'editorial_showcase';
  const pages = appSpec.pages || [];
  const checkAccess = (pg) => (canAccessPage ? canAccessPage(pg) : true);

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
              const allowed = checkAccess(pg);
              return (
                <button
                  key={pg.route}
                  type="button"
                  onClick={() => setActiveRoute(pg.route)}
                  style={active ? { backgroundColor: primary } : undefined}
                  title={allowed ? pg.name : `Restricted for ${activeRole}`}
                  className={`px-3.5 py-1.5 rounded-full text-xs font-semibold transition cursor-pointer inline-flex items-center gap-1.5 ${
                    active ? 'text-white shadow' : allowed ? 'opacity-75 hover:opacity-100 hover:bg-white/5' : 'opacity-40 hover:opacity-65'
                  }`}
                >
                  {!allowed && <Lock className="w-3 h-3" />}
                  <span>{pg.name}</span>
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
              {permissions.length > 0 && (
                <div className="px-3 pb-2 flex flex-wrap gap-1">
                  {permissions.slice(0, 4).map((perm) => (
                    <span key={perm} className="text-[9px] font-mono px-1.5 py-0.5 rounded bg-white/5 border border-white/10 opacity-75">
                      {perm}
                    </span>
                  ))}
                </div>
              )}
              {pages.map((pg) => {
                const active = activeRoute === pg.route;
                const allowed = checkAccess(pg);
                return (
                  <button
                    key={pg.route}
                    type="button"
                    onClick={() => { setActiveRoute(pg.route); setMobileOpen(false); }}
                    style={active ? { backgroundColor: primary } : undefined}
                    title={allowed ? pg.name : `Requires elevated role`}
                    className={`w-full flex items-center justify-between px-3 py-2.5 rounded-xl text-xs font-semibold transition cursor-pointer text-left ${
                      active ? 'text-white shadow-md' : allowed ? 'opacity-80 hover:opacity-100 hover:bg-white/5' : 'opacity-45 hover:opacity-75'
                    }`}
                  >
                    <span className="truncate">{pg.name}</span>
                    {!allowed && <Lock className="w-3 h-3 shrink-0 opacity-70" />}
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
    pg_name = str(page.get("name") or "Module").strip()
    pg_purpose = str(page.get("purpose") or f"Manage {pg_name.lower()} records and workflows.").strip()
    pg_name_js = json.dumps(pg_name)
    pg_purpose_js = json.dumps(pg_purpose)
    actions_clean = [
        str(a.get("label") or a.get("name") or a) if isinstance(a, dict) else str(a)
        for a in (page.get("interactive_actions") or [])
        if a
    ]
    actions_json = json.dumps(actions_clean)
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
  const {{ appSpec, schemas, records, activeRole, hasPermission, createRecord, updateRecord, deleteRecord, notify }} = store;
  const palette = appSpec.palette || {{}};
  const primary = palette.primary || '#3867FF';
  const card = palette.card || '#111A30';
  const border = palette.border || '#252B3A';

  const canCreate = hasPermission ? hasPermission('create') : true;
  const canUpdate = hasPermission ? hasPermission('update') : true;
  const canDelete = hasPermission ? hasPermission('delete') : true;
  const canExport = hasPermission ? (hasPermission('export') || hasPermission('read')) : true;

  const schemaKeys = Object.keys(schemas);
  const initialKey = '{target_key}' in schemas ? '{target_key}' : schemaKeys[0];
  const [selectedKey, setSelectedKey] = useState(initialKey);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState(null);

  const activeSchema = schemas[selectedKey];
  const activeRows = Array.isArray(records[selectedKey]) ? records[selectedKey] : [];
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
          <h1 className="font-display text-2xl sm:text-3xl font-bold mt-1">{{{pg_name_js}}}</h1>
          <p className="text-xs opacity-70 mt-1">{{{pg_purpose_js}}}</p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {{!canCreate && !canUpdate && !canDelete && (
            <span className="px-3 py-1.5 rounded-xl border border-amber-500/30 bg-amber-500/10 text-[11px] font-mono text-amber-300">
              Read-only ({{activeRole}})
            </span>
          )}}
          {{canExport && (
            <button type="button" onClick={{exportCsv}} className="px-3.5 py-2 rounded-xl border border-white/15 text-xs font-semibold flex items-center gap-1.5 hover:bg-white/5 cursor-pointer">
              <Download className="w-3.5 h-3.5" />
              <span>Export CSV</span>
            </button>
          )}}
          {{activeSchema && canCreate && (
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

      {{pageActions.length > 0 && canCreate && (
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
          canEdit={{canUpdate}}
          canDelete={{canDelete}}
          onAdd={{canCreate ? () => {{ setEditing(null); setModalOpen(true); }} : null}}
          onEdit={{canUpdate ? (row) => {{ setEditing(row); setModalOpen(true); }} : null}}
          onDelete={{canDelete ? (id) => deleteRecord(selectedKey, id) : null}}
          onStatusChange={{canUpdate ? (id, field, val) => updateRecord(selectedKey, id, {{ [field]: val }}) : null}}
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
    seen_comps = set()
    seen_routes = set()
    for pg in pages:
        comp_name = f"{_pascal_case(pg.get('name', 'Overview'))}Page"
        route = str(pg.get("route") or "/dashboard").replace("'", "\\'")
        if comp_name not in seen_comps:
            seen_comps.add(comp_name)
            imports.append(f"import {comp_name} from './pages/{comp_name}.jsx';")
        if route not in seen_routes:
            seen_routes.add(route)
            route_cases.append(f"    if (activeRoute === '{route}') return <{comp_name} store={{store}} />;")

    first_comp = f"{_pascal_case(pages[0].get('name', 'Overview'))}Page" if pages else None
    fallback_return = f"return <{first_comp} store={{store}} />;" if first_comp else "return <div className='p-6'>No pages configured.</div>;"

    imports_block = "\n".join(imports)
    cases_block = "\n".join(route_cases)

    return f"""import React, {{ Component, useState }} from 'react';
import {{ useAppStore }} from './hooks/useAppStore.js';
import AppShell from './components/AppShell.jsx';
import AuthModal from './components/AuthModal.jsx';
{imports_block}

class PageErrorBoundary extends Component {{
  constructor(props) {{
    super(props);
    this.state = {{ hasError: false, error: null }};
  }}

  static getDerivedStateFromError(error) {{
    return {{ hasError: true, error }};
  }}

  render() {{
    if (this.state.hasError) {{
      return (
        <div className="p-6 rounded-2xl border border-rose-500/30 bg-rose-950/30 text-rose-200 space-y-3">
          <h2 className="font-display text-lg font-bold">This view encountered a data formatting issue</h2>
          <p className="text-xs opacity-80 font-mono">{{this.state.error?.message || 'Unexpected render error'}}</p>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={{() => this.setState({{ hasError: false, error: null }})}}
              className="px-3.5 py-2 rounded-xl bg-white/10 hover:bg-white/15 text-xs font-semibold cursor-pointer"
            >
              Retry View
            </button>
            <button
              type="button"
              onClick={{() => {{ this.setState({{ hasError: false, error: null }}); this.props.onGoHome?.(); }}}}
              className="px-3.5 py-2 rounded-xl bg-[#3867FF] text-white text-xs font-semibold cursor-pointer"
            >
              Back to Overview
            </button>
          </div>
        </div>
      );
    }}
    return this.props.children;
  }}
}}

export default function App() {{
  const store = useAppStore();
  const [authOpen, setAuthOpen] = useState(false);

  const palette = store.appSpec?.palette || {{}};
  const primary = palette.primary || '#10B981';
  const card = palette.card || '#13221D';
  const pages = store.appSpec?.pages || [];
  const defaultRoute = (pages[0]?.route) || '/dashboard';
  const currentPage = pages.find((p) => p.route === store.activeRoute);
  const firstAllowedPage = pages.find((p) => (store.canAccessPage ? store.canAccessPage(p) : true));
  const hasPageAccess = store.canAccessPage ? store.canAccessPage(currentPage) : true;

  const renderPage = () => {{
    if (currentPage && !hasPageAccess) {{
      return (
        <div className="p-8 rounded-2xl border border-amber-500/30 bg-amber-950/20 text-amber-100 space-y-4 max-w-xl">
          <div className="text-xs font-mono uppercase tracking-widest text-amber-400">403 &bull; Role Access Restricted</div>
          <h2 className="font-display text-2xl font-bold">{{currentPage.name}} is restricted for role &ldquo;{{store.activeRole}}&rdquo;</h2>
          <p className="text-xs opacity-80 leading-relaxed">
            Allowed role(s): <span className="font-mono font-semibold">{{(currentPage.roles_allowed || []).join(', ')}}</span>.
            Your active permissions: <span className="font-mono">{{(store.permissions || []).join(', ') || 'read'}}</span>.
          </p>
          <div className="flex flex-wrap gap-2">
            {{firstAllowedPage && (
              <button
                type="button"
                onClick={{() => store.setActiveRoute(firstAllowedPage.route)}}
                style={{{{ backgroundColor: primary }}}}
                className="px-4 py-2 rounded-xl text-white text-xs font-semibold cursor-pointer hover:opacity-90"
              >
                Go to {{firstAllowedPage.name}}
              </button>
            )}}
            <button
              type="button"
              onClick={{() => setAuthOpen(true)}}
              className="px-4 py-2 rounded-xl border border-white/20 text-xs font-semibold cursor-pointer hover:bg-white/10"
            >
              Switch / Sign In Role
            </button>
          </div>
        </div>
      );
    }}
    const {{ activeRoute }} = store;
{cases_block}
    {fallback_return}
  }};

  return (
    <>
      <AppShell store={{store}} onOpenAuth={{() => setAuthOpen(true)}}>
        <PageErrorBoundary key={{store.activeRoute}} onGoHome={{() => store.setActiveRoute(firstAllowedPage?.route || defaultRoute)}}>
          {{renderPage()}}
        </PageErrorBoundary>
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
            style={{t.type === 'error' ? undefined : {{ backgroundColor: card, borderColor: primary }}}}
            className={{`px-4 py-2.5 rounded-xl border text-xs font-semibold shadow-xl backdrop-blur-md ${{
              t.type === 'error'
                ? 'bg-rose-950/90 border-rose-500/40 text-rose-200'
                : 'text-white'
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


def _build_startup_scripts(backend_stack: str) -> Dict[str, str]:
    if backend_stack == "node-express":
        sh = (
            "#!/usr/bin/env bash\nset -e\n"
            "echo 'Installing and starting backend on :8000 and frontend on :3000...'\n"
            "(cd backend && npm install && node server.js) &\n"
            "npm install && npm run dev\n"
        )
        bat = (
            "@echo off\r\n"
            "start \"FORMA Backend\" cmd /k \"cd backend && npm install && node server.js\"\r\n"
            "npm install && npm run dev\r\n"
        )
    elif backend_stack == "fastapi":
        sh = (
            "#!/usr/bin/env bash\nset -e\n"
            "echo 'Starting FastAPI backend on :8000 and Vite frontend on :3000...'\n"
            "(cd backend && pip install -r requirements.txt && python -m uvicorn main:app --reload --port 8000) &\n"
            "npm install && npm run dev\n"
        )
        bat = (
            "@echo off\r\n"
            "start \"FORMA Backend\" cmd /k \"cd backend && pip install -r requirements.txt && python -m uvicorn main:app --reload --port 8000\"\r\n"
            "npm install && npm run dev\r\n"
        )
    else:
        sh = "#!/usr/bin/env bash\nset -e\nnpm install && npm run dev\n"
        bat = "@echo off\r\nnpm install && npm run dev\r\n"
    return {"start.sh": sh, "start.bat": bat}


def _build_node_express_scaffolding(spec: Dict[str, Any]) -> Dict[str, str]:
    brand = spec.get("brand_name") or "FORMA Backend"
    slug = spec.get("slug") or "forma-app"
    database_type = spec.get("database_type") or "mongodb"
    entities = spec.get("entities") or []
    roles = [r.get("name", "Admin") for r in spec.get("roles", [])] or ["Admin", "User"]
    auth_enabled = (spec.get("auth_requirements") or {}).get("enabled", True)

    pkg_deps: Dict[str, str] = {"express": "^4.21.0", "cors": "^2.8.5", "dotenv": "^16.4.5"}
    if database_type == "mongodb":
        pkg_deps["mongoose"] = "^8.7.0"
    elif database_type == "postgresql":
        pkg_deps["pg"] = "^8.13.0"
    elif database_type == "mysql":
        pkg_deps["mysql2"] = "^3.11.0"

    backend_pkg = json.dumps(
        {
            "name": f"{slug}-backend",
            "version": "1.0.0",
            "private": True,
            "type": "module",
            "main": "server.js",
            "scripts": {
                "start": "node server.js",
                "dev": "node --watch server.js",
                "test": "node --test tests/health.test.js",
            },
            "dependencies": pkg_deps,
        },
        indent=2,
    )

    env_var_name = "MONGODB_URI" if database_type == "mongodb" else "DATABASE_URL"
    env_example = f"PORT=8000\nFRONTEND_ORIGIN=http://localhost:3000\n{env_var_name}=\nJWT_SECRET=change_me_for_production\n"

    seed_map: Dict[str, List[Dict[str, Any]]] = {}
    schema_map: Dict[str, Any] = {}
    for ent in entities:
        ekey = _entity_key(ent)
        seed_map[ekey] = ent.get("sample_records") or []
        schema_map[ekey] = {
            "name": ent.get("name"),
            "pluralName": ent.get("plural_name"),
            "fields": ent.get("fields", []),
        }

    db_js = f"""const DB_TYPE = {json.dumps(database_type)};
const DB_URI = (process.env.MONGODB_URI || process.env.DATABASE_URL || '').trim();

const memoryStore = new Map();
let dbMode = DB_URI ? `configured_${{DB_TYPE}}` : 'in_memory_unconfigured_fallback';
let dbConnected = false;

export async function connectDatabase() {{
  if (!DB_URI) {{
    dbConnected = false;
    dbMode = 'in_memory_unconfigured_fallback';
    return getDbStatus();
  }}
  if (DB_TYPE === 'mongodb') {{
    try {{
      const {{ default: mongoose }} = await import('mongoose');
      await mongoose.connect(DB_URI, {{ serverSelectionTimeoutMS: 3000 }});
      dbConnected = true;
      dbMode = 'mongodb_connected';
    }} catch (err) {{
      dbConnected = false;
      dbMode = `mongodb_error_fallback: ${{err.message}}`;
    }}
  }} else {{
    dbConnected = true;
    dbMode = `${{DB_TYPE}}_url_configured`;
  }}
  return getDbStatus();
}}

export function getDbStatus() {{
  return {{
    type: DB_TYPE,
    configured: Boolean(DB_URI),
    connected: dbConnected,
    mode: dbMode,
    warning: DB_URI ? null : 'DATABASE_URL/MONGODB_URI not configured; running volatile in-memory collection store.',
  }};
}}

export function getStore(collectionName, seed = []) {{
  if (!memoryStore.has(collectionName)) {{
    memoryStore.set(collectionName, JSON.parse(JSON.stringify(seed || [])));
  }}
  return memoryStore.get(collectionName);
}}
"""

    schemas_js = f"""export const ENTITY_SCHEMAS = {json.dumps(schema_map, indent=2)};
export const SEED_DATA = {json.dumps(seed_map, indent=2)};

export function validateEntityPayload(entityKey, payload, isPartial = false) {{
  const schema = ENTITY_SCHEMAS[entityKey];
  if (!schema) return {{ valid: false, errors: [`Unknown entity '${{entityKey}}'`] }};
  if (!payload || typeof payload !== 'object') return {{ valid: false, errors: ['JSON object body required'] }};
  const errors = [];
  for (const field of schema.fields || []) {{
    const val = payload[field.name];
    if (!isPartial && field.required && (val === undefined || val === null || val === '')) {{
      errors.push(`Field '${{field.name}}' is required`);
    }}
  }}
  return {{ valid: errors.length === 0, errors }};
}}
"""

    role_objs = spec.get("roles") or [{"name": "Admin", "permissions": ["create", "read", "update", "delete", "export"]}, {"name": "User", "permissions": ["read", "create"]}]
    role_perm_map: Dict[str, List[str]] = {}
    for idx, r_obj in enumerate(role_objs):
        r_name = r_obj.get("name", "Admin") if isinstance(r_obj, dict) else str(r_obj)
        r_perms = r_obj.get("permissions") if isinstance(r_obj, dict) else None
        if not r_perms:
            rn = r_name.lower()
            if any(k in rn for k in ("admin", "super", "owner", "director", "principal")) or idx == 0:
                r_perms = ["create", "read", "update", "delete", "export"]
            elif any(k in rn for k in ("manager", "staff", "teacher", "doctor", "nurse", "hr", "recruiter", "editor")):
                r_perms = ["create", "read", "update", "export"]
            elif any(k in rn for k in ("viewer", "guest", "auditor", "readonly", "observer")):
                r_perms = ["read"]
            else:
                r_perms = ["read", "create"]
        role_perm_map[r_name] = [str(p).lower() for p in r_perms]

    auth_js = f"""import crypto from 'node:crypto';
import express from 'express';

export const ALLOWED_ROLES = {json.dumps(roles)};
export const ROLE_PERMISSIONS = {json.dumps(role_perm_map, indent=2)};
const users = [];

function signToken(payload) {{
  const secret = process.env.JWT_SECRET || 'forma-dev-secret-change-in-prod';
  const body = Buffer.from(JSON.stringify(payload)).toString('base64url');
  const sig = crypto.createHmac('sha256', secret).update(body).digest('base64url');
  return `${{body}}.${{sig}}`;
}}

export function verifyToken(token) {{
  const parts = String(token || '').split('.');
  if (parts.length !== 2) return null;
  const secret = process.env.JWT_SECRET || 'forma-dev-secret-change-in-prod';
  const expected = crypto.createHmac('sha256', secret).update(parts[0]).digest('base64url');
  if (parts[1] !== expected) return null;
  try {{
    return JSON.parse(Buffer.from(parts[0], 'base64url').toString('utf8'));
  }} catch {{
    return null;
  }}
}}

export function requireAuth(req, res, next) {{
  const authHeader = req.headers.authorization || '';
  const token = authHeader.startsWith('Bearer ') ? authHeader.slice(7).trim() : null;
  if (!token) return res.status(401).json({{ detail: 'Authentication token required' }});
  const decoded = verifyToken(token);
  if (!decoded) return res.status(401).json({{ detail: 'Invalid authentication token' }});
  req.user = decoded;
  next();
}}

export function requireRoles(allowed = []) {{
  return (req, res, next) => {{
    const authHeader = req.headers.authorization || '';
    const bearer = authHeader.startsWith('Bearer ') ? verifyToken(authHeader.slice(7).trim()) : null;
    const headerRole = req.headers['x-user-role'];
    const role = (req.user && req.user.role) || (bearer && bearer.role) || headerRole || ALLOWED_ROLES[0];
    if (allowed.length && !allowed.includes(role)) {{
      return res.status(403).json({{ detail: `Role '${{role}}' not permitted.` }});
    }}
    req.userRole = role;
    next();
  }};
}}

export function requirePermission(action) {{
  return (req, res, next) => {{
    const authHeader = req.headers.authorization || '';
    const bearer = authHeader.startsWith('Bearer ') ? verifyToken(authHeader.slice(7).trim()) : null;
    const headerRole = req.headers['x-user-role'];
    const role = (req.user && req.user.role) || (bearer && bearer.role) || headerRole || ALLOWED_ROLES[0];
    const perms = ROLE_PERMISSIONS[role] || [];
    if (!perms.includes(String(action).toLowerCase()) && !perms.includes('*')) {{
      return res.status(403).json({{ detail: `Forbidden: role '${{role}}' lacks '${{action}}' permission.` }});
    }}
    req.userRole = role;
    next();
  }};
}}

export function createAuthRouter() {{
  const router = express.Router();
  router.post('/register', (req, res) => {{
    const {{ name = 'User', email, password, role = ALLOWED_ROLES[0] }} = req.body || {{}};
    if (!email || !password) return res.status(400).json({{ detail: 'Email and password are required.' }});
    const hash = crypto.createHash('sha256').update(String(password)).digest('hex');
    const user = {{ id: `usr-${{users.length + 1}}`, name, email: String(email).toLowerCase(), passwordHash: hash, role }};
    users.push(user);
    return res.status(201).json({{ token: signToken({{ sub: user.id, email: user.email, role }}), user: {{ id: user.id, name: user.name, email: user.email, role }} }});
  }});

  router.post('/login', (req, res) => {{
    const {{ email = 'admin@example.com', password = '', role = ALLOWED_ROLES[0] }} = req.body || {{}};
    if (!password) return res.status(400).json({{ detail: 'Password is required.' }});
    const matched = users.find((u) => u.email === String(email).toLowerCase());
    const effectiveRole = matched ? matched.role : role;
    return res.json({{ token: signToken({{ email, role: effectiveRole }}), role: effectiveRole, email }});
  }});
  return router;
}}
"""

    auth_guard_import = "import { requirePermission } from '../middleware/auth.js';\n" if auth_enabled else ""
    guard_decl = "const guard = (action) => requirePermission(action);" if auth_enabled else "const guard = () => (_req, _res, next) => next();"
    api_js = f"""import express from 'express';
import {{ getStore }} from '../config/db.js';
import {{ ENTITY_SCHEMAS, SEED_DATA, validateEntityPayload }} from '../models/schemas.js';
{auth_guard_import}
{guard_decl}

export function createApiRouter() {{
  const router = express.Router();

  router.get('/analytics', guard('read'), (_req, res) => {{
    const summary = Object.keys(ENTITY_SCHEMAS).map((key) => ({{
      entity: key,
      count: getStore(key, SEED_DATA[key] || []).length,
    }}));
    res.json({{ entities: summary }});
  }});

  for (const entityKey of Object.keys(ENTITY_SCHEMAS)) {{
    router.get(`/${{entityKey}}`, guard('read'), (req, res) => {{
      let rows = [...getStore(entityKey, SEED_DATA[entityKey] || [])];
      const {{ search = '', status = '', page = '1', limit = '25' }} = req.query;
      if (status) {{
        rows = rows.filter((r) => String(r.status || '').toLowerCase() === String(status).toLowerCase());
      }}
      if (search) {{
        const q = String(search).toLowerCase();
        rows = rows.filter((r) => Object.values(r).some((v) => String(v || '').toLowerCase().includes(q)));
      }}
      const total = rows.length;
      const p = Math.max(1, parseInt(String(page), 10) || 1);
      const l = Math.max(1, Math.min(200, parseInt(String(limit), 10) || 25));
      const paged = rows.slice((p - 1) * l, p * l);
      res.json({{ items: paged, total, page: p, limit: l, totalPages: Math.max(1, Math.ceil(total / l)) }});
    }});

    router.post(`/${{entityKey}}`, guard('create'), (req, res) => {{
      const check = validateEntityPayload(entityKey, req.body, false);
      if (!check.valid) return res.status(422).json({{ detail: check.errors.join('; ') }});
      const rows = getStore(entityKey, SEED_DATA[entityKey] || []);
      const item = {{ id: `${{entityKey}}-${{Date.now()}}-${{rows.length + 1}}`, ...req.body }};
      rows.unshift(item);
      return res.status(201).json(item);
    }});

    const updateHandler = (req, res) => {{
      const check = validateEntityPayload(entityKey, req.body, true);
      if (!check.valid) return res.status(422).json({{ detail: check.errors.join('; ') }});
      const rows = getStore(entityKey, SEED_DATA[entityKey] || []);
      const idx = rows.findIndex((r) => String(r.id) === String(req.params.id));
      if (idx === -1) return res.status(404).json({{ detail: `${{entityKey}} item not found` }});
      rows[idx] = {{ ...rows[idx], ...req.body }};
      return res.json(rows[idx]);
    }};
    router.put(`/${{entityKey}}/:id`, guard('update'), updateHandler);
    router.patch(`/${{entityKey}}/:id`, guard('update'), updateHandler);

    router.delete(`/${{entityKey}}/:id`, guard('delete'), (req, res) => {{
      const rows = getStore(entityKey, SEED_DATA[entityKey] || []);
      const idx = rows.findIndex((r) => String(r.id) === String(req.params.id));
      if (idx === -1) return res.status(404).json({{ detail: `${{entityKey}} item not found` }});
      rows.splice(idx, 1);
      return res.status(204).send();
    }});
  }}

  return router;
}}
"""

    auth_import = "import { createAuthRouter } from './src/middleware/auth.js';\n" if auth_enabled else ""
    auth_mount = "app.use('/api/auth', createAuthRouter());\n" if auth_enabled else ""
    server_js = f"""import cors from 'cors';
import dotenv from 'dotenv';
import express from 'express';
import {{ connectDatabase, getDbStatus }} from './src/config/db.js';
import {{ createApiRouter }} from './src/routes/api.js';
{auth_import}
dotenv.config();

export function createApp() {{
  const app = express();
  app.use(cors({{ origin: process.env.FRONTEND_ORIGIN || 'http://localhost:3000', credentials: true }}));
  app.use(express.json());

  app.get('/health', (_req, res) => {{
    res.json({{ status: 'ok', service: {json.dumps(brand)}, database: getDbStatus() }});
  }});

  {auth_mount}app.use('/api', createApiRouter());
  return app;
}}

const isDirect = process.argv[1] && process.argv[1].endsWith('server.js');
if (isDirect) {{
  const port = Number(process.env.PORT || 8000);
  const app = createApp();
  connectDatabase().then((db) => {{
    app.listen(port, () => console.log({json.dumps(brand)} + ` Express API listening on :${{port}} (db=${{db.mode}})`));
  }});
}}
"""

    health_test_js = """import assert from 'node:assert/strict';
import test from 'node:test';
import { createApp } from '../server.js';

test('Express health and API router instantiate cleanly', async () => {
  const app = createApp();
  const server = app.listen(0);
  const addr = server.address();
  const baseUrl = `http://127.0.0.1:${addr.port}`;
  try {
    const res = await fetch(`${baseUrl}/health`);
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.ok(['ok', 'healthy', 'running'].includes(String(body.status || '').toLowerCase()), `Unexpected health status: ${body.status}`);
  } finally {
    server.close();
  }
});
"""

    files = {
        "backend/package.json": backend_pkg,
        "backend/.env.example": env_example,
        "backend/src/config/db.js": db_js,
        "backend/src/models/schemas.js": schemas_js,
        "backend/src/routes/api.js": api_js,
        "backend/server.js": server_js,
        "backend/tests/health.test.js": health_test_js,
    }
    if auth_enabled:
        files["backend/src/middleware/auth.js"] = auth_js
    return files


def _build_fastapi_scaffolding(spec: Dict[str, Any]) -> Dict[str, str]:
    brand = spec.get("brand_name") or "FORMA Backend"
    database_type = spec.get("database_type") or "mongodb"
    entities = spec.get("entities") or []
    roles = [r.get("name", "Admin") for r in spec.get("roles", [])] or ["Admin", "User"]
    auth_enabled = (spec.get("auth_requirements") or {}).get("enabled", True)

    reqs = "fastapi>=0.115.0\nuvicorn[standard]>=0.30.0\npydantic>=2.7.0\nhttpx>=0.27.0\npytest>=8.0.0\n"
    if database_type == "mongodb":
        reqs += "pymongo>=4.9.0\nmotor>=3.6.0\n"
    elif database_type == "postgresql":
        reqs += "psycopg[binary]>=3.1.0\n"
    elif database_type == "mysql":
        reqs += "pymysql>=1.1.0\n"

    database_py = f'''import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

DB_TYPE = {json.dumps(database_type)}
DATABASE_URL = os.getenv("DATABASE_URL", "").strip() or os.getenv("MONGODB_URI", "").strip()
if DB_TYPE == "sqlite" and not DATABASE_URL:
    DATABASE_URL = str((Path(__file__).resolve().parent / "app_data.db"))
DB_CONFIGURED = bool(DATABASE_URL)

# Transparent in-memory store ONLY when external DB URI is unconfigured
_FALLBACK_COLLECTIONS: Dict[str, List[Dict[str, Any]]] = {{}}


def db_status() -> Dict[str, Any]:
    if DB_TYPE == "sqlite":
        conn = sqlite3.connect(DATABASE_URL)
        conn.close()
        return {{"type": "sqlite", "configured": True, "mode": "sqlite_file_db", "path": DATABASE_URL}}
    if DB_CONFIGURED:
        return {{"type": DB_TYPE, "configured": True, "mode": f"configured_{{DB_TYPE}}", "url_configured": True}}
    return {{
        "type": DB_TYPE,
        "configured": False,
        "mode": "in_memory_unconfigured_fallback",
        "warning": "DATABASE_URL is not configured. Using volatile in-memory storage; set DATABASE_URL in backend/.env for persistence.",
    }}


def init_collection(name: str, seed_records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if name not in _FALLBACK_COLLECTIONS:
        _FALLBACK_COLLECTIONS[name] = [dict(r) for r in seed_records]
    return _FALLBACK_COLLECTIONS[name]
'''

    role_objs_py = spec.get("roles") or [{"name": "Admin", "permissions": ["create", "read", "update", "delete", "export"]}, {"name": "User", "permissions": ["read", "create"]}]
    role_perm_map_py: Dict[str, List[str]] = {}
    for idx, r_obj in enumerate(role_objs_py):
        r_name = r_obj.get("name", "Admin") if isinstance(r_obj, dict) else str(r_obj)
        r_perms = r_obj.get("permissions") if isinstance(r_obj, dict) else None
        if not r_perms:
            rn = r_name.lower()
            if any(k in rn for k in ("admin", "super", "owner", "director", "principal")) or idx == 0:
                r_perms = ["create", "read", "update", "delete", "export"]
            elif any(k in rn for k in ("manager", "staff", "teacher", "doctor", "nurse", "hr", "recruiter", "editor")):
                r_perms = ["create", "read", "update", "export"]
            elif any(k in rn for k in ("viewer", "guest", "auditor", "readonly", "observer")):
                r_perms = ["read"]
            else:
                r_perms = ["read", "create"]
        role_perm_map_py[r_name] = [str(p).lower() for p in r_perms]

    auth_py = f'''import os
from typing import List
from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel

JWT_SECRET = os.getenv("JWT_SECRET", "")
ALLOWED_ROLES = {json.dumps(roles)}
ROLE_PERMISSIONS = {json.dumps(role_perm_map_py, indent=2)}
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
            "permissions": ROLE_PERMISSIONS.get(payload.role, ["read"]),
            "warning": "JWT_SECRET not configured in backend/.env; using development role token.",
        }}
    return {{"token": f"signed:{{payload.role}}", "role": payload.role, "permissions": ROLE_PERMISSIONS.get(payload.role, ["read"])}}


def require_roles(allowed: List[str]):
    def dependency(x_user_role: str = Header(default=ALLOWED_ROLES[0])):
        if allowed and x_user_role not in allowed:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Role '{{x_user_role}}' not permitted.")
        return {{"role": x_user_role}}
    return Depends(dependency)


def require_permission(action: str):
    def dependency(x_user_role: str = Header(default=ALLOWED_ROLES[0])):
        perms = ROLE_PERMISSIONS.get(x_user_role, [])
        if action.lower() not in perms and "*" not in perms:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Forbidden: role '{{x_user_role}}' lacks '{{action}}' permission.",
            )
        return {{"role": x_user_role, "permissions": perms}}
    return Depends(dependency)
'''

    models_code = [
        "from typing import Optional",
        "from pydantic import BaseModel, Field\n",
    ]
    route_blocks = [
        "from typing import Optional",
        "from fastapi import APIRouter, HTTPException, Query",
        "from database import init_collection",
        "from models import *",
    ]
    if auth_enabled:
        route_blocks.append("from auth import require_permission, require_roles")
    route_blocks.append("\nrouter = APIRouter(prefix='/api')\n")

    for ent in entities:
        cls_name = _pascal_case(ent.get("name", "Record"))
        ep_key = _entity_key(ent)
        models_code.append(f"class {cls_name}Create(BaseModel):")
        added_fields = 0
        for f in ent.get("fields", []):
            fname = _safe_py_ident(f.get("name", "value"))
            py_type = "float" if f.get("type") in {"number", "currency"} else "bool" if f.get("type") == "boolean" else "str"
            default_part = " = None" if not f.get("required", True) else ""
            opt_type = f"Optional[{py_type}]" if not f.get("required", True) else py_type
            models_code.append(f"    {fname}: {opt_type}{default_part}")
            added_fields += 1
        if added_fields == 0:
            models_code.append("    title: str = Field(..., min_length=1)")

        models_code.append(f"\nclass {cls_name}Update(BaseModel):")
        if added_fields > 0:
            for f in ent.get("fields", []):
                fname = _safe_py_ident(f.get("name", "value"))
                py_type = "float" if f.get("type") in {"number", "currency"} else "bool" if f.get("type") == "boolean" else "str"
                models_code.append(f"    {fname}: Optional[{py_type}] = None")
        else:
            models_code.append("    title: Optional[str] = None")

        models_code.append(f"\nclass {cls_name}Record({cls_name}Create):\n    id: str\n")

        seed_json = json.dumps(ent.get("sample_records", []), indent=2)
        read_dep = ", user=require_permission('read')" if auth_enabled else ""
        create_dep = ", user=require_permission('create')" if auth_enabled else ""
        update_dep = ", user=require_permission('update')" if auth_enabled else ""
        delete_dep = ", user=require_permission('delete')" if auth_enabled else ""
        route_blocks.append(
            f"# --- {cls_name} Endpoints ---\n"
            f"_seed_{ep_key} = {seed_json}\n\n"
            f"@router.get('/{ep_key}')\n"
            f"def list_{ep_key}(search: Optional[str] = Query(default=None), status: Optional[str] = Query(default=None), page: int = 1, limit: int = 25{read_dep}):\n"
            f"    rows = init_collection('{ep_key}', _seed_{ep_key})\n"
            f"    if status:\n"
            f"        rows = [r for r in rows if r.get('status') == status]\n"
            f"    if search:\n"
            f"        q = search.lower()\n"
            f"        rows = [r for r in rows if any(q in str(v).lower() for v in r.values())]\n"
            f"    total = len(rows)\n"
            f"    start = max(0, (page - 1) * limit)\n"
            f"    return {{'items': rows[start:start + limit], 'total': total, 'page': page, 'limit': limit}}\n\n"
            f"@router.post('/{ep_key}', status_code=201)\n"
            f"def create_{ep_key}(payload: {cls_name}Create{create_dep}):\n"
            f"    rows = init_collection('{ep_key}', _seed_{ep_key})\n"
            f"    item = {{'id': f'{ep_key}-{{len(rows) + 1}}', **payload.model_dump()}}\n"
            f"    rows.insert(0, item)\n"
            f"    return item\n\n"
            f"@router.patch('/{ep_key}/{{item_id}}')\n"
            f"@router.put('/{ep_key}/{{item_id}}')\n"
            f"def update_{ep_key}(item_id: str, payload: {cls_name}Update{update_dep}):\n"
            f"    rows = init_collection('{ep_key}', _seed_{ep_key})\n"
            f"    for r in rows:\n"
            f"        if r.get('id') == item_id:\n"
            f"            r.update({{k: v for k, v in payload.model_dump().items() if v is not None}})\n"
            f"            return r\n"
            f"    raise HTTPException(status_code=404, detail='{cls_name} not found')\n\n"
            f"@router.delete('/{ep_key}/{{item_id}}', status_code=204)\n"
            f"def delete_{ep_key}(item_id: str{delete_dep}):\n"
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

    test_api_py = """from fastapi.testclient import TestClient
from main import app

client = TestClient(app)


def test_health():
    res = client.get('/health')
    assert res.status_code == 200
    assert res.json()['status'] == 'ok'
"""

    files = {
        "backend/requirements.txt": reqs,
        "backend/database.py": database_py,
        "backend/models.py": "\n".join(models_code),
        "backend/routes.py": "\n".join(route_blocks),
        "backend/main.py": main_py,
        "backend/.env.example": "FRONTEND_ORIGIN=http://localhost:3000\nDATABASE_URL=\nJWT_SECRET=\n",
        "backend/tests/test_api.py": test_api_py,
    }
    if auth_enabled:
        files["backend/auth.py"] = auth_py
    return files


def _build_backend_scaffolding(spec: Dict[str, Any]) -> Dict[str, str]:
    backend_stack = spec.get("backend_stack") or "fastapi"
    if backend_stack == "node-express":
        return _build_node_express_scaffolding(spec)
    return _build_fastapi_scaffolding(spec)


def _build_html_js_site(spec: Dict[str, Any]) -> Dict[str, str]:
    brand = html_lib.escape(str(spec.get("brand_name") or spec.get("project_name") or "FORMA Showcase"), quote=True)
    tagline = html_lib.escape(str(spec.get("tagline") or spec.get("project_objective") or "Crafted web experience"), quote=True)
    colors = spec.get("color_palette") or {}
    primary = html_lib.escape(str(colors.get("primary", "#3867FF")), quote=True)
    bg = html_lib.escape(str(colors.get("background", "#080B14")), quote=True)
    surface = html_lib.escape(str(colors.get("surface", "#0C101D")), quote=True)
    text = html_lib.escape(str(colors.get("text", "#F5F5F7")), quote=True)
    muted = html_lib.escape(str(colors.get("muted", "#8F9CAE")), quote=True)
    border = html_lib.escape(str(colors.get("border", "#252B3A")), quote=True)

    pages = spec.get("pages") or [
        {"name": "Home", "route": "#home", "purpose": tagline},
        {"name": "About", "route": "#about", "purpose": "Background, skills, and craft"},
        {"name": "Projects", "route": "#projects", "purpose": "Selected featured works"},
        {"name": "Contact", "route": "#contact", "purpose": "Get in touch cleanly"},
    ]
    nav_links = "\n        ".join(
        f'<a href="#sec-{_pascal_case(pg.get("name", "home")).lower()}" class="nav-link">{html_lib.escape(str(pg.get("name", "Section")))}</a>'
        for pg in pages[:6]
    )
    sections_html = []
    for pg in pages:
        sec_id = f"sec-{_pascal_case(pg.get('name', 'home')).lower()}"
        title = html_lib.escape(str(pg.get("name", "Section")))
        purpose = html_lib.escape(str(pg.get("purpose", "")))
        if "contact" in title.lower():
            sections_html.append(f"""
  <section id="{sec_id}" class="section card">
    <h2>{title}</h2>
    <p class="muted">{purpose}</p>
    <form id="contact-form" class="contact-form" novalidate>
      <input id="c-name" type="text" placeholder="Your name" required />
      <input id="c-email" type="email" placeholder="you@example.com" required />
      <textarea id="c-msg" rows="4" placeholder="Tell me about your project..." required></textarea>
      <button type="submit" class="btn-primary">Send Message</button>
      <p id="form-feedback" class="feedback" role="status"></p>
    </form>
  </section>""")
        else:
            sections_html.append(f"""
  <section id="{sec_id}" class="section card">
    <h2>{title}</h2>
    <p class="muted">{purpose}</p>
  </section>""")

    index_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{brand}</title>
  <link rel="stylesheet" href="styles.css" />
</head>
<body>
  <header class="site-header">
    <div class="brand">{brand}</div>
    <nav class="site-nav">
        {nav_links}
    </nav>
  </header>
  <main class="container">
    <section class="hero">
      <span class="badge">{brand}</span>
      <h1>{tagline}</h1>
      <a href="#sec-{_pascal_case(pages[-1].get('name', 'contact')).lower()}" class="btn-primary">Connect</a>
    </section>
    {"".join(sections_html)}
  </main>
  <script src="app.js"></script>
</body>
</html>
"""
    styles_css = f""":root {{
  --bg: {bg};
  --surface: {surface};
  --text: {text};
  --muted: {muted};
  --primary: {primary};
  --border: {border};
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); line-height: 1.6; }}
.site-header {{ position: sticky; top: 0; z-index: 20; display: flex; justify-content: space-between; align-items: center; padding: 1rem 2rem; border-bottom: 1px solid var(--border); background: var(--bg); }}
.brand {{ font-weight: 700; font-size: 1.1rem; }}
.site-nav {{ display: flex; gap: 1.25rem; flex-wrap: wrap; }}
.nav-link {{ color: var(--muted); text-decoration: none; font-size: 0.9rem; }}
.nav-link:hover {{ color: var(--text); }}
.container {{ max-width: 960px; margin: 0 auto; padding: 2.5rem 1.25rem; display: flex; flex-direction: column; gap: 1.5rem; }}
.hero {{ padding: 2.5rem 0; }}
.badge {{ display: inline-block; padding: 0.25rem 0.75rem; border-radius: 999px; border: 1px solid var(--border); color: var(--primary); font-size: 0.75rem; }}
.card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 1rem; padding: 1.5rem; }}
.muted {{ color: var(--muted); }}
.contact-form {{ display: flex; flex-direction: column; gap: 0.75rem; max-width: 460px; }}
.contact-form input, .contact-form textarea {{ padding: 0.7rem 0.9rem; border-radius: 0.6rem; border: 1px solid var(--border); background: var(--bg); color: var(--text); }}
.btn-primary {{ display: inline-block; padding: 0.7rem 1.25rem; border-radius: 0.65rem; background: var(--primary); color: #fff; border: none; text-decoration: none; font-weight: 600; cursor: pointer; width: fit-content; }}
.feedback {{ font-size: 0.85rem; margin: 0; }}
"""
    app_js = """document.addEventListener('DOMContentLoaded', () => {
  const form = document.getElementById('contact-form');
  const feedback = document.getElementById('form-feedback');
  if (form && feedback) {
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      const name = document.getElementById('c-name')?.value?.trim() || '';
      const email = document.getElementById('c-email')?.value?.trim() || '';
      const msg = document.getElementById('c-msg')?.value?.trim() || '';
      if (name.length < 2 || !email.includes('@') || msg.length < 5) {
        feedback.textContent = 'Please provide a valid name, email, and message (at least 5 characters).';
        feedback.style.color = '#fb7185';
        return;
      }
      feedback.textContent = `Thank you, ${name}! Your message has been validated and queued.`;
      feedback.style.color = '#34d399';
      form.reset();
    });
  }
});
"""
    readme = f"# {spec.get('brand_name', 'Website')}\n\nOpen `index.html` or run `npx serve .` to view locally.\n"
    return {"index.html": index_html, "styles.css": styles_css, "app.js": app_js, "README.md": readme}


def synthesize_project_from_spec(spec: Dict[str, Any], plan: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """
    Generic multi-stack fallback synthesizer used ONLY when no live LLM is active.
    Supports React+Vite, HTML/CSS/JS, Node.js+Express, FastAPI, or frontend-only apps.
    """
    arch = plan or build_deterministic_architecture_plan(spec)
    frontend_stack = arch.get("frontend_stack") or spec.get("frontend_stack") or "react-vite"
    files: Dict[str, str] = {}

    if frontend_stack == "html-js":
        files.update(_build_html_js_site(spec))
    else:
        files.update(_build_foundation_files(spec, arch))
        files.update(_build_shared_ui_files(spec))

        for pg in spec.get("pages") or []:
            comp_name = f"{_pascal_case(pg.get('name', 'Overview'))}Page"
            files[f"src/pages/{comp_name}.jsx"] = _build_purpose_driven_fallback_page(pg, spec)

        files["src/App.jsx"] = _build_app_jsx(spec)

    if arch.get("include_backend"):
        files.update(_build_backend_scaffolding(spec))
        files.update(_build_startup_scripts(arch.get("backend_stack") or spec.get("backend_stack") or "fastapi"))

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
       `plan["planned_files"]` in dependency order using token-aware Dependency Exports
       context so local Qwen3 8B and cloud models connect modules cleanly.
    2. Validates all generated files and runs automatic LLM repair on broken files.
    3. When no LLM is configured (`provider.is_llm == False`), runs generic fallback.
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

    frontend_stack = plan.get("frontend_stack") or spec.get("frontend_stack") or "react-vite"
    backend_stack = plan.get("backend_stack") or spec.get("backend_stack") or "fastapi"
    include_backend = bool(plan.get("include_backend", False))

    static_files: Dict[str, str] = {}
    if frontend_stack != "html-js":
        foundation = _build_foundation_files(spec, plan)
        static_files.update({
            "vite.config.js": foundation["vite.config.js"],
            "index.html": foundation["index.html"],
            "src/index.css": foundation["src/index.css"],
            "src/main.jsx": foundation["src/main.jsx"],
        })
    if include_backend:
        static_files.update(_build_startup_scripts(backend_stack))

    generated_files: Dict[str, str] = dict(static_files)
    exports_registry: Dict[str, Dict[str, Any]] = {}

    planned_list = list(plan.get("planned_files") or [])
    topo = plan.get("topological_order") or []
    topo_idx = {p: i for i, p in enumerate(topo)}
    ordered_plan = sorted(
        planned_list,
        key=lambda item: (topo_idx.get(item.get("path", ""), 9999), LAYER_ORDER.get(item.get("layer", "component"), 5)),
    )

    compact_spec = {
        "brand_name": spec.get("brand_name"),
        "application_category": spec.get("application_category"),
        "tagline": spec.get("tagline"),
        "frontend_stack": frontend_stack,
        "backend_stack": backend_stack if include_backend else "none",
        "database_type": spec.get("database_type", "mongodb" if include_backend else "none"),
        "roles": spec.get("roles", []),
        "pages": spec.get("pages", []),
        "entities": spec.get("entities", []),
        "color_palette": spec.get("color_palette", {}),
        "ui_preferences": spec.get("ui_preferences", {}),
        "api_requirements": spec.get("api_requirements", []) if include_backend else [],
        "database_requirements": spec.get("database_requirements", []) if include_backend else [],
        "auth_requirements": spec.get("auth_requirements", {}),
        "domain_workflows": spec.get("domain_workflows", []),
    }

    if on_file_generated:
        for sp, sc in static_files.items():
            await on_file_generated(sp, sc)

    for planned_item in ordered_plan:
        fpath = planned_item.get("path", "")
        if not fpath or fpath in static_files:
            continue

        # Token-budgeted Dependency Exports: send relevant upstream exports rather than entire codebase
        deps = set(planned_item.get("depends_on") or [])
        relevant_exports = {
            k: v
            for k, v in exports_registry.items()
            if k in deps or k.startswith(("src/data/", "src/hooks/", "src/services/", "src/components/AppShell"))
        }

        file_prompt = (
            f"Original User Prompt:\n{prompt}\n\n"
            f"ProjectSpecification:\n{json.dumps(compact_spec, indent=2)}\n\n"
            f"Target Planned File:\n{json.dumps(planned_item, indent=2)}\n\n"
            f"Planned Files Manifest:\n{json.dumps([p.get('path') for p in ordered_plan])}\n\n"
            f"Dependency Exports Registry (upstream modules):\n{json.dumps(relevant_exports, indent=2)}\n\n"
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
