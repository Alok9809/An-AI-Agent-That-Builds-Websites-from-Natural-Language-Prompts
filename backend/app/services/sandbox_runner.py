import asyncio
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

import httpx

from app.core.config import settings
from app.services.workspace_manager import validate_relative_path, workspace_manager

logger = logging.getLogger("forma.sandbox_runner")

_ERROR_FILE_HINT_RE = re.compile(
    r"(src/[A-Za-z0-9_./-]+\.(?:jsx|js|tsx|ts|css)|backend/[A-Za-z0-9_./-]+\.(?:py|js|json)|package\.json|index\.html|vite\.config\.[jt]s)"
)

_FRONTEND_RUNTIME_PROBE_JS = r"""
const fs = require('fs');
const path = require('path');

const nm = process.env.FORMA_TOOL_NODE_MODULES || '';
let Babel, React, ReactDOMServer;
try {
  Babel = require(path.join(nm, '@babel/standalone'));
  React = require(path.join(nm, 'react'));
  ReactDOMServer = require(path.join(nm, 'react-dom/server'));
} catch (loadErr) {
  console.log(JSON.stringify({ skipped: true, reason: loadErr.message, errors: [] }));
  process.exit(0);
}

const root = process.cwd();
const files = {};
function walk(dir) {
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    if (['.git', 'node_modules', 'dist', 'backend', '.forma', 'tests'].includes(ent.name)) continue;
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) walk(full);
    else files[path.relative(root, full).replace(/\\/g, '/')] = fs.readFileSync(full, 'utf8');
  }
}
walk(root);

const babelPluginImportMeta = ({ types: t }) => ({
  visitor: {
    MetaProperty(p) {
      if (p.node.meta && p.node.meta.name === 'import' && p.node.property && p.node.property.name === 'meta') {
        p.replaceWith(t.identifier('__formaImportMeta'));
      }
    },
  },
});

const modules = {};
const errors = [];
for (const [fp, content] of Object.entries(files)) {
  if (!fp.startsWith('src/') || !/\.(jsx?|tsx?)$/.test(fp)) continue;
  try {
    const prep = /\.(jsx|tsx)$/.test(fp) && !/import\s+React[\s,{*]/.test(content)
      ? `import React from 'react';\n${content}`
      : content;
    const out = Babel.transform(prep, {
      presets: [['env', { modules: 'commonjs' }], ['react', { runtime: 'classic' }]],
      plugins: [babelPluginImportMeta],
      filename: fp,
    });
    modules[fp] = out.code;
  } catch (err) {
    errors.push({ file: fp, error: `JSX/JS Syntax Error: ${err.message.split('\n')[0]}` });
  }
}

if (errors.length > 0) {
  console.log(JSON.stringify({ skipped: false, babel_ok: false, runtime_ok: false, errors }));
  process.exit(2);
}

const memStorage = {
  _d: {},
  getItem(k) { return Object.prototype.hasOwnProperty.call(this._d, k) ? this._d[k] : null; },
  setItem(k, v) { this._d[k] = String(v); },
  removeItem(k) { delete this._d[k]; },
};
const winStub = {
  localStorage: memStorage,
  sessionStorage: memStorage,
  location: { href: 'http://127.0.0.1/', pathname: '/' },
  addEventListener: () => {},
  removeEventListener: () => {},
  open: () => null,
};
const docStub = {
  getElementById: () => null,
  querySelector: () => null,
  addEventListener: () => {},
  removeEventListener: () => {},
};

const cache = {};
const icons = new Proxy({}, {
  get: (_, prop) => {
    if (prop === '__esModule') return true;
    return function MockIcon(props) {
      return React.createElement('svg', { 'data-lucide': String(prop), ...(props || {}) });
    };
  },
});
const ext = {
  react: React,
  'react/jsx-runtime': { jsx: React.createElement, jsxs: React.createElement, Fragment: React.Fragment },
  'react-dom': { createRoot: () => ({ render: () => {} }) },
  'react-dom/client': { createRoot: () => ({ render: () => {} }) },
  'react-router-dom': {
    BrowserRouter: (p) => React.createElement(React.Fragment, null, p.children),
    HashRouter: (p) => React.createElement(React.Fragment, null, p.children),
    Routes: (p) => React.createElement(React.Fragment, null, p.children),
    Route: (p) => p.element || null,
    Link: (p) => React.createElement('a', { href: p.to || '#', className: p.className }, p.children),
    useNavigate: () => () => {},
    useLocation: () => ({ pathname: '/' }),
  },
  'lucide-react': icons,
  clsx: (...a) => a.filter(Boolean).join(' '),
  'tailwind-merge': { twMerge: (s) => s },
};

function findMod(p) {
  if (modules[p]) return p;
  if (files[p] && (p.endsWith('.json') || p.endsWith('.css'))) return p;
  for (const e of ['.jsx', '.js', '.tsx', '.ts', '.json', '.css']) {
    if (modules[p + e]) return p + e;
    if (files[p + e] && (e === '.json' || e === '.css')) return p + e;
    if (modules[`${p}/index${e}`]) return `${p}/index${e}`;
  }
  return null;
}

function req(from, id) {
  if (ext[id]) return ext[id];
  if (!id.startsWith('.')) return {};
  const parts = from.split('/').slice(0, -1);
  for (const seg of id.split('/')) {
    if (seg === '.') continue;
    if (seg === '..') parts.pop();
    else parts.push(seg);
  }
  const resolved = findMod(parts.join('/'));
  if (!resolved) {
    throw new Error(`Module '${id}' referenced from '${from}' could not be resolved`);
  }
  if (resolved.endsWith('.css')) return {};
  if (resolved.endsWith('.json')) return JSON.parse(files[resolved]);
  if (cache[resolved]) return cache[resolved].exports;
  const m = { exports: {} };
  cache[resolved] = m;
  const fn = new Function(
    'require', 'module', 'exports', 'React', '__formaImportMeta', 'window', 'document', 'localStorage', 'sessionStorage',
    modules[resolved]
  );
  fn(
    (r) => req(resolved, r),
    m,
    m.exports,
    React,
    { env: { MODE: 'preview', DEV: true, PROD: false } },
    winStub,
    docStub,
    memStorage,
    memStorage
  );
  return m.exports;
}

if (modules['src/App.jsx']) {
  try {
    const appMod = req('index.html', './src/App.jsx');
    const App = appMod.default || appMod;
    if (typeof App !== 'function') {
      errors.push({ file: 'src/App.jsx', error: 'src/App.jsx default export is not a React component' });
    } else {
      const html = ReactDOMServer.renderToString(React.createElement(App));
      if (html.includes('This view encountered a data formatting issue')) {
        errors.push({ file: 'src/App.jsx', error: 'App rendered PageErrorBoundary fallback on startup' });
      }
    }
  } catch (e) {
    errors.push({ file: 'src/App.jsx', error: `Runtime error rendering App: ${e.message}` });
  }
}

let seedMod = {};
try {
  if (modules['src/data/seedData.js']) seedMod = req('index.html', './src/data/seedData.js');
} catch (seedErr) {
  errors.push({ file: 'src/data/seedData.js', error: `Runtime error loading seedData: ${seedErr.message}` });
}

const schemas = seedMod.ENTITY_SCHEMAS || {};
const records = seedMod.SEED_RECORDS || {};
const roles = seedMod.ROLES || [{ name: 'Admin', permissions: ['create', 'read', 'update', 'delete'] }];
const mockStore = {
  appSpec: seedMod.APP_SPEC || {},
  roles,
  schemas,
  getSchema: (k) => {
    if (!k) return Object.values(schemas)[0] || null;
    if (schemas[k]) return schemas[k];
    const low = String(k).toLowerCase();
    const hit = Object.keys(schemas).find((key) => key.toLowerCase() === low || String(schemas[key]?.name || '').toLowerCase() === low);
    return hit ? schemas[hit] : (Object.values(schemas)[0] || null);
  },
  records: new Proxy(records, {
    get: (target, prop) => {
      if (typeof prop === 'string' && !(prop in target)) {
        const hit = Object.keys(target).find((k) => k.toLowerCase() === prop.toLowerCase());
        return hit ? target[hit] : [];
      }
      return target[prop] ?? [];
    },
  }),
  activeRoute: seedMod.APP_SPEC?.pages?.[0]?.route || '/dashboard',
  setActiveRoute: () => {},
  activeRole: roles[0]?.name || 'Admin',
  permissions: roles[0]?.permissions || ['read'],
  hasPermission: () => true,
  canAccessPage: () => true,
  switchRole: () => {},
  user: { name: roles[0]?.name || 'Admin', role: roles[0]?.name || 'Admin' },
  signIn: () => {},
  signOut: () => {},
  createRecord: () => ({ id: 'tmp-1' }),
  updateRecord: () => {},
  deleteRecord: () => {},
  resetDemoData: () => {},
  toasts: [],
  notify: () => {},
  palette: seedMod.APP_SPEC?.palette || {},
};

for (const pf of Object.keys(modules).filter((k) => k.startsWith('src/pages/'))) {
  try {
    const pm = req('index.html', './' + pf);
    const Pg = pm.default || pm;
    if (typeof Pg !== 'function') {
      errors.push({ file: pf, error: `${pf} must export a valid React function component` });
      continue;
    }
    const pageHtml = ReactDOMServer.renderToString(React.createElement(Pg, { store: mockStore }));
    if (pageHtml.includes('This view encountered a data formatting issue')) {
      errors.push({ file: pf, error: `${pf} triggered PageErrorBoundary during render` });
    }
  } catch (perr) {
    errors.push({ file: pf, error: `Runtime error rendering ${pf}: ${perr.message}` });
  }
}

console.log(JSON.stringify({ skipped: false, babel_ok: true, runtime_ok: errors.length === 0, errors }));
process.exit(errors.length === 0 ? 0 : 3);
"""

ALLOWED_EXECUTABLES = {"npm", "npm.cmd", "node", "node.exe", "python", "python3", "uvicorn", "docker"}

SAFE_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "HOME",
    "APPDATA",
    "LOCALAPPDATA",
    "NODE_ENV",
    "PYTHONIOENCODING",
)


def build_sanitized_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """
    Constructs a minimal process environment for generated projects.
    Never exposes FORMA's secrets (MONGODB_URI, SESSION_SECRET, cloud API keys, SMTP credentials).
    """
    env = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
    env["CI"] = "true"
    env["BROWSER"] = "none"
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class ManagedRuntime:
    project_id: str
    mode: str = "local_restricted"
    frontend_proc: Optional[subprocess.Popen] = None
    backend_proc: Optional[subprocess.Popen] = None
    frontend_port: Optional[int] = None
    backend_port: Optional[int] = None
    status: str = "stopped"
    last_error: Optional[str] = None
    logs: Deque[str] = field(default_factory=lambda: deque(maxlen=400))

    def append_log(self, line: str) -> None:
        cleaned = (line or "").rstrip()
        if cleaned:
            self.logs.append(cleaned)


class SandboxRunner:
    """
    Isolated per-project build & runtime execution manager.
    Uses Docker if configured and available, otherwise executes allowlisted commands
    inside `workspaces/<project_id>` under a stripped environment and strict timeouts.
    """

    def __init__(self):
        self._runtimes: Dict[str, ManagedRuntime] = {}

    def get_mode(self) -> str:
        if settings.SANDBOX_MODE == "docker" and shutil.which("docker"):
            return "docker"
        if settings.SANDBOX_MODE == "auto" and shutil.which("docker"):
            return "docker"
        return "local_restricted"

    def get_isolation_metadata(self, mode: str) -> Dict[str, Any]:
        if mode == "docker":
            return {
                "isolation_level": "container_docker",
                "notice": "Executed inside ephemeral Docker container with memory/CPU caps.",
            }
        return {
            "isolation_level": "local_restricted_subprocess",
            "notice": (
                "Executed as restricted local subprocess (sanitized env, path validation, allowlisted executables, timeout). "
                "Local subprocesses do not provide kernel/namespace isolation equivalent to Docker."
            ),
        }

    @staticmethod
    def _validate_command_and_cwd(cmd: List[str], root: Path, cwd: Path) -> None:
        if not cmd:
            raise ValueError("Empty sandbox command is rejected.")
        exe_name = Path(cmd[0]).name.lower()
        if exe_name not in ALLOWED_EXECUTABLES and str(cmd[0]) != str(sys.executable):
            raise ValueError(f"Sandbox executable '{exe_name}' is not in the allowlist.")
        resolved_root = root.resolve()
        resolved_cwd = cwd.resolve()
        if resolved_root != resolved_cwd and resolved_root not in resolved_cwd.parents:
            raise ValueError(f"Working directory '{cwd}' escapes sandbox workspace '{root}'.")

    @staticmethod
    def _terminate_process_tree(proc: Optional[subprocess.Popen]) -> None:
        if not proc or proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
            else:
                proc.terminate()
                proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _get_or_create_runtime(self, project_id: str) -> ManagedRuntime:
        if project_id not in self._runtimes:
            self._runtimes[project_id] = ManagedRuntime(project_id=project_id, mode=self.get_mode())
        return self._runtimes[project_id]

    async def _run_allowlisted(
        self,
        project_id: str,
        cmd: List[str],
        cwd: Path,
        timeout_seconds: int,
        env_extra: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        root = workspace_manager.get_project_root(project_id, create=False)
        self._validate_command_and_cwd(cmd, root, cwd)
        rt = self._get_or_create_runtime(project_id)
        rt.append_log(f"$ {' '.join(cmd)} (cwd={cwd.name})")

        def _preexec_limits() -> None:
            if os.name != "nt":
                try:
                    import resource  # noqa: PLC0415

                    mem_bytes = 768 * 1024 * 1024
                    resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
                except Exception:
                    pass

        popen_kwargs: Dict[str, Any] = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["preexec_fn"] = _preexec_limits

        def _exec() -> Dict[str, Any]:
            proc = subprocess.Popen(
                cmd,
                cwd=str(cwd),
                env=build_sanitized_env(env_extra),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                **popen_kwargs,
            )
            try:
                stdout, stderr = proc.communicate(timeout=timeout_seconds)
                return {"ok": proc.returncode == 0, "returncode": proc.returncode, "stdout": stdout or "", "stderr": stderr or "", "timed_out": False}
            except subprocess.TimeoutExpired as exc:
                self._terminate_process_tree(proc)
                msg = f"Command timed out after {timeout_seconds}s: {' '.join(cmd)}"
                return {"ok": False, "returncode": -1, "stdout": str(exc.stdout or ""), "stderr": msg, "timed_out": True}

        try:
            res = await asyncio.to_thread(_exec)
            for line in (res["stdout"] + "\n" + res["stderr"]).splitlines():
                if line.strip():
                    rt.append_log(line[:500])
            return res
        except FileNotFoundError as exc:
            msg = f"Executable not found: {cmd[0]} ({exc})"
            rt.append_log(msg)
            return {"ok": False, "returncode": -1, "stdout": "", "stderr": msg, "timed_out": False}

    async def run_functional_runtime_checks(
        self,
        project_id: str,
        spec: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Executes Level 4 (Functional API/CRUD/Auth checks) & Level 5 (Runtime health checks)
        inside the isolated project workspace without leaking host secrets.
        """
        root = workspace_manager.get_project_root(project_id, create=False)
        backend_dir = root / "backend"
        rt = self._get_or_create_runtime(project_id)
        if not backend_dir.exists():
            return {
                "ok": True,
                "mode": rt.mode,
                "isolation": self.get_isolation_metadata(rt.mode),
                "checks": {"static_only": True},
                "errors": [],
            }

        errors: List[Dict[str, str]] = []
        checks: Dict[str, Any] = {}
        node_bin = shutil.which("node.exe") or shutil.which("node")

        if (backend_dir / "main.py").exists():
            probe_script = """
import json, sys
from fastapi.testclient import TestClient
import main
client = TestClient(main.app)
h = client.get("/health")
assert h.status_code == 200, f"/health returned {h.status_code}: {h.text}"
oa = client.get("/openapi.json")
assert oa.status_code == 200, f"/openapi.json returned {oa.status_code}"
print(json.dumps({"health_status": h.json().get("status"), "paths": len(oa.json().get("paths", {}))}))
"""
            res = await self._run_allowlisted(
                project_id,
                [sys.executable, "-c", probe_script],
                cwd=backend_dir,
                timeout_seconds=20,
            )
            checks["fastapi_runtime_health"] = res["ok"]
            if not res["ok"]:
                errors.append({"file": "backend/main.py", "error": (res["stderr"] or res["stdout"] or "FastAPI runtime check failed")[:1200]})
        elif (backend_dir / "server.js").exists() and node_bin and (backend_dir / "node_modules").exists():
            test_file = backend_dir / "tests" / "health.test.js"
            if test_file.exists():
                t_res = await self._run_allowlisted(project_id, [node_bin, "--test", "tests/health.test.js"], cwd=backend_dir, timeout_seconds=25)
                checks["express_functional_tests"] = t_res["ok"]
                if not t_res["ok"]:
                    errors.append({"file": "backend/server.js", "error": (t_res["stderr"] or t_res["stdout"])[:1200]})

        return {
            "ok": len(errors) == 0,
            "mode": rt.mode,
            "isolation": self.get_isolation_metadata(rt.mode),
            "checks": checks,
            "errors": errors,
        }

    @staticmethod
    def _extract_error_file_path(error_text: str, default_file: str = "src/App.jsx") -> str:
        norm = (error_text or "").replace("\\", "/")
        match = _ERROR_FILE_HINT_RE.search(norm)
        if match:
            return match.group(1)
        if "tests/health.test.js" in norm:
            return "backend/tests/health.test.js"
        return default_file

    async def run_frontend_syntax_and_runtime_check(self, project_id: str) -> Dict[str, Any]:
        """
        Compiles all frontend JS/JSX/TS/TSX modules via @babel/standalone and executes
        ReactDOMServer.renderToString across src/App.jsx and every src/pages/*.jsx
        to catch BOTH syntax errors and runtime crashes (e.g. TypeError on store.schemas)
        before completing generation.
        """
        root = workspace_manager.get_project_root(project_id, create=False)
        node_bin = shutil.which("node.exe") or shutil.which("node")
        if not node_bin or not (root / "src").exists():
            return {"ok": True, "checks": {"frontend_babel_runtime": "skipped"}, "errors": []}

        local_nm = root / "node_modules"
        repo_nm = Path(__file__).resolve().parents[3] / "frontend" / "node_modules"
        tool_nm = None
        for cand in (local_nm, repo_nm):
            if (cand / "@babel" / "standalone").exists() and (cand / "react").exists() and (cand / "react-dom").exists():
                tool_nm = cand
                break
        if tool_nm is None:
            return {"ok": True, "checks": {"frontend_babel_runtime": "skipped_no_node_tools"}, "errors": []}

        res = await self._run_allowlisted(
            project_id,
            [node_bin, "-e", _FRONTEND_RUNTIME_PROBE_JS],
            cwd=root,
            timeout_seconds=25,
            env_extra={"FORMA_TOOL_NODE_MODULES": str(tool_nm)},
        )
        raw_out = (res.get("stdout") or "").strip().splitlines()
        parsed: Optional[Dict[str, Any]] = None
        for ln in reversed(raw_out):
            if ln.strip().startswith("{"):
                try:
                    parsed = json.loads(ln.strip())
                    break
                except Exception:
                    pass
        if parsed is None:
            if res["ok"]:
                return {"ok": True, "checks": {"frontend_babel_runtime": True}, "errors": []}
            err_txt = (res.get("stderr") or res.get("stdout") or "Frontend syntax/runtime check failed")[:1500]
            return {
                "ok": False,
                "checks": {"frontend_babel_runtime": False},
                "errors": [{"file": self._extract_error_file_path(err_txt), "error": err_txt}],
            }
        if parsed.get("skipped"):
            return {"ok": True, "checks": {"frontend_babel_runtime": f"skipped:{parsed.get('reason', '')[:80]}"}, "errors": []}
        errs = parsed.get("errors") or []
        return {
            "ok": len(errs) == 0,
            "checks": {
                "frontend_babel_syntax": bool(parsed.get("babel_ok", len(errs) == 0)),
                "frontend_react_runtime": bool(parsed.get("runtime_ok", len(errs) == 0)),
            },
            "errors": errs,
        }

    async def run_build_validation(self, project_id: str, install_deps: bool = True) -> Dict[str, Any]:
        """
        Executes real Level 3 build/syntax/runtime smoke checks inside the isolated project workspace:
        - Frontend JS/JSX: @babel/standalone syntax compilation + React page render smoke test
        - Backend FastAPI: `py_compile` on backend `.py` files
        - Backend Node/Express: `node --check` on JS files + `npm install` + `npm test`
        - React + Vite: `npm install` (when install_deps=True) + `npm run build`
        """
        root = workspace_manager.get_project_root(project_id, create=False)
        if not root.exists():
            return {"ok": False, "stage": "build", "errors": [{"file": ".", "error": "Workspace directory missing"}], "logs": []}

        rt = self._get_or_create_runtime(project_id)
        npm_bin = shutil.which("npm.cmd") or shutil.which("npm")
        node_bin = shutil.which("node.exe") or shutil.which("node")

        errors: List[Dict[str, str]] = []
        checks: Dict[str, Any] = {}

        # 1. Fast zero-network Babel JSX syntax + React runtime render smoke check across ALL pages
        fe_smoke = await self.run_frontend_syntax_and_runtime_check(project_id)
        checks.update(fe_smoke.get("checks") or {})
        if not fe_smoke.get("ok"):
            errors.extend(fe_smoke.get("errors") or [])

        # 2. Fast Backend Syntax Check (Node --check / Python py_compile) before slower npm installs
        backend_dir = root / "backend"
        if (backend_dir / "package.json").exists() and node_bin:
            for js_file in sorted(backend_dir.rglob("*.js")):
                if "node_modules" in js_file.parts:
                    continue
                rel_js = js_file.relative_to(root).as_posix()
                validate_relative_path(rel_js)
                chk = await self._run_allowlisted(project_id, [node_bin, "--check", str(js_file)], cwd=backend_dir, timeout_seconds=20)
                if not chk["ok"]:
                    errors.append({"file": rel_js, "error": (chk["stderr"] or chk["stdout"])[:1200]})
            checks["node_syntax"] = not any(e["file"].startswith("backend/") for e in errors)
        elif backend_dir.exists():
            py_files = [p for p in backend_dir.rglob("*.py") if ".venv" not in p.parts and "__pycache__" not in p.parts]
            for pf in py_files:
                rel_py = pf.relative_to(root).as_posix()
                chk = await self._run_allowlisted(project_id, [sys.executable, "-m", "py_compile", str(pf)], cwd=backend_dir, timeout_seconds=15)
                if not chk["ok"]:
                    errors.append({"file": rel_py, "error": (chk["stderr"] or chk["stdout"])[:1200]})
            checks["python_syntax"] = not any(e["file"].endswith(".py") for e in errors)

        # Return early on syntax/runtime crashes so DebuggingAgent repairs before slower npm install
        if errors:
            return {
                "ok": False,
                "mode": rt.mode,
                "checks": checks,
                "errors": errors,
                "logs": list(rt.logs),
            }

        # 3. Frontend Vite Build Check
        has_pkg = (root / "package.json").exists()
        if has_pkg and npm_bin:
            if install_deps and not (root / "node_modules").exists():
                inst = await self._run_allowlisted(
                    project_id,
                    [npm_bin, "install", "--prefer-offline", "--no-audit", "--no-fund", "--progress=false", "--loglevel=error"],
                    cwd=root,
                    timeout_seconds=settings.SANDBOX_INSTALL_TIMEOUT_SECONDS,
                )
                checks["frontend_install"] = inst["ok"]
                if not inst["ok"]:
                    errors.append({"file": "package.json", "error": (inst["stderr"] or inst["stdout"] or "npm install failed")[:1200]})
                    return {"ok": False, "mode": rt.mode, "checks": checks, "errors": errors, "logs": list(rt.logs)}

            if (root / "node_modules").exists():
                bld = await self._run_allowlisted(
                    project_id,
                    [npm_bin, "run", "build"],
                    cwd=root,
                    timeout_seconds=settings.SANDBOX_BUILD_TIMEOUT_SECONDS,
                )
                checks["frontend_build"] = bld["ok"]
                if not bld["ok"]:
                    combined_err = (bld["stderr"] + "\n" + bld["stdout"]).strip()
                    errors.append({
                        "file": self._extract_error_file_path(combined_err, "src/App.jsx"),
                        "error": combined_err[:1800],
                    })

        # 4. Backend Node/Express Dependency Install & Health Test
        if (backend_dir / "package.json").exists() and node_bin:
            if install_deps and npm_bin and not (backend_dir / "node_modules").exists():
                b_inst = await self._run_allowlisted(
                    project_id,
                    [npm_bin, "install", "--prefer-offline", "--no-audit", "--no-fund", "--progress=false", "--loglevel=error"],
                    cwd=backend_dir,
                    timeout_seconds=settings.SANDBOX_INSTALL_TIMEOUT_SECONDS,
                )
                checks["backend_install"] = b_inst["ok"]
                if not b_inst["ok"]:
                    errors.append({"file": "backend/package.json", "error": (b_inst["stderr"] or b_inst["stdout"])[:1200]})

            if (backend_dir / "node_modules").exists() and (backend_dir / "tests" / "health.test.js").exists():
                b_test = await self._run_allowlisted(
                    project_id,
                    [node_bin, "--test", "tests/health.test.js"],
                    cwd=backend_dir,
                    timeout_seconds=30,
                )
                checks["backend_test"] = b_test["ok"]
                if not b_test["ok"]:
                    combined_b = (b_test["stderr"] + "\n" + b_test["stdout"]).strip()
                    errors.append({
                        "file": self._extract_error_file_path(combined_b, "backend/server.js"),
                        "error": combined_b[:1200],
                    })

        return {
            "ok": len(errors) == 0,
            "mode": rt.mode,
            "checks": checks,
            "errors": errors,
            "logs": list(rt.logs),
        }

    async def start_project(self, project_id: str) -> Dict[str, Any]:
        """Starts isolated frontend (and backend if present) development server processes."""
        await self.stop_project(project_id)
        root = workspace_manager.get_project_root(project_id, create=False)
        if not root.exists():
            return {"status": "error", "error": "Workspace not initialized yet."}

        rt = self._get_or_create_runtime(project_id)
        rt.status = "starting"
        rt.last_error = None

        npm_bin = shutil.which("npm.cmd") or shutil.which("npm")
        node_bin = shutil.which("node.exe") or shutil.which("node")

        # Reserve frontend port first so backend CORS allows the live preview origin
        f_port: Optional[int] = None
        if ((root / "package.json").exists() and npm_bin) or (root / "index.html").exists():
            f_port = find_free_port()

        # 1. Start backend server if backend/server.js or backend/main.py exists
        backend_dir = root / "backend"
        if (backend_dir / "server.js").exists() and node_bin:
            if (backend_dir / "package.json").exists() and not (backend_dir / "node_modules").exists() and npm_bin:
                await self._run_allowlisted(
                    project_id, [npm_bin, "install", "--no-audit", "--no-fund"], cwd=backend_dir, timeout_seconds=settings.SANDBOX_INSTALL_TIMEOUT_SECONDS
                )
            if (backend_dir / "node_modules").exists():
                b_port = find_free_port()
                rt.backend_port = b_port
                allowed_origin = f"http://127.0.0.1:{f_port}" if f_port else "http://127.0.0.1:5173"
                rt.backend_proc = subprocess.Popen(
                    [node_bin, "server.js"],
                    cwd=str(backend_dir),
                    env=build_sanitized_env({"PORT": str(b_port), "FRONTEND_ORIGIN": allowed_origin}),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                rt.append_log(f"Started Node/Express backend on port {b_port}")
        elif (backend_dir / "main.py").exists():
            b_port = find_free_port()
            rt.backend_port = b_port
            rt.backend_proc = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(b_port)],
                cwd=str(backend_dir),
                env=build_sanitized_env({"PORT": str(b_port)}),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            rt.append_log(f"Started FastAPI backend on port {b_port}")

        # 2. Start Vite dev server or static HTTP server for index.html
        if (root / "package.json").exists() and npm_bin:
            if not (root / "node_modules").exists():
                await self._run_allowlisted(
                    project_id, [npm_bin, "install", "--no-audit", "--no-fund"], cwd=root, timeout_seconds=settings.SANDBOX_INSTALL_TIMEOUT_SECONDS
                )
            f_port = f_port or find_free_port()
            rt.frontend_port = f_port
            vite_env = build_sanitized_env(
                {"VITE_API_URL": f"http://127.0.0.1:{rt.backend_port}"} if rt.backend_port else {}
            )
            rt.frontend_proc = subprocess.Popen(
                [npm_bin, "run", "dev", "--", "--port", str(f_port), "--host", "127.0.0.1", "--strictPort", "--no-open"],
                cwd=str(root),
                env=vite_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            rt.append_log(f"Started Vite dev server on port {f_port}")
        elif (root / "index.html").exists():
            f_port = f_port or find_free_port()
            rt.frontend_port = f_port
            rt.frontend_proc = subprocess.Popen(
                [sys.executable, "-m", "http.server", str(f_port), "--bind", "127.0.0.1"],
                cwd=str(root),
                env=build_sanitized_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            rt.append_log(f"Started static HTTP server on port {f_port}")

        # Wait briefly until frontend responds on HTTP
        if rt.frontend_port:
            ready = await self._wait_for_http(f"http://127.0.0.1:{rt.frontend_port}/", timeout_s=15.0)
            if ready:
                rt.status = "running"
            elif rt.frontend_proc and rt.frontend_proc.poll() is not None:
                rt.status = "crashed"
                rt.last_error = "Frontend preview server exited prematurely."
            else:
                rt.status = "starting"

        return self.get_status(project_id)

    @staticmethod
    async def _wait_for_http(url: str, timeout_s: float = 12.0) -> bool:
        deadline = asyncio.get_event_loop().time() + timeout_s
        async with httpx.AsyncClient(timeout=1.5) as client:
            while asyncio.get_event_loop().time() < deadline:
                try:
                    resp = await client.get(url)
                    if resp.status_code < 500:
                        return True
                except Exception:
                    pass
                await asyncio.sleep(0.4)
        return False

    async def stop_project(self, project_id: str) -> Dict[str, Any]:
        rt = self._runtimes.get(project_id)
        if not rt:
            return {"status": "stopped"}

        for proc_attr in ("frontend_proc", "backend_proc"):
            proc: Optional[subprocess.Popen] = getattr(rt, proc_attr)
            self._terminate_process_tree(proc)
            setattr(rt, proc_attr, None)

        rt.frontend_port = None
        rt.backend_port = None
        rt.status = "stopped"
        rt.append_log("Stopped workspace preview/backend processes.")
        return self.get_status(project_id)

    def get_status(self, project_id: str) -> Dict[str, Any]:
        rt = self._runtimes.get(project_id)
        if not rt:
            root = workspace_manager.get_project_root(project_id, create=False)
            return {
                "project_id": project_id,
                "workspace_exists": root.exists(),
                "mode": self.get_mode(),
                "status": "stopped",
                "frontend_port": None,
                "backend_port": None,
                "preview_url": None,
                "last_error": None,
                "logs": [],
            }

        # Drain any non-blocking crash detection
        if rt.frontend_proc and rt.frontend_proc.poll() is not None and rt.status == "running":
            rt.status = "crashed"
            rt.last_error = "Frontend process terminated unexpectedly."

        return {
            "project_id": project_id,
            "workspace_exists": True,
            "mode": rt.mode,
            "status": rt.status,
            "frontend_port": rt.frontend_port,
            "backend_port": rt.backend_port,
            "preview_url": f"http://127.0.0.1:{rt.frontend_port}/" if rt.frontend_port else None,
            "proxy_url": f"/api/workspaces/{project_id}/preview/" if rt.frontend_port else None,
            "last_error": rt.last_error,
            "logs": list(rt.logs)[-120:],
        }


sandbox_runner = SandboxRunner()
