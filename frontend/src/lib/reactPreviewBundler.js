import * as Babel from '@babel/standalone';

/**
 * Normalizes relative paths against a base path
 */
function resolveModulePath(basePath, relativePath) {
  if (!relativePath.startsWith('.')) return relativePath;

  const baseParts = basePath.split('/').slice(0, -1);
  const relParts = relativePath.split('/');

  for (const part of relParts) {
    if (part === '.') continue;
    if (part === '..') {
      baseParts.pop();
    } else {
      baseParts.push(part);
    }
  }

  return baseParts.join('/');
}

function isPreviewIgnoredFile(filePath) {
  const norm = String(filePath || '').replace(/\\/g, '/').replace(/^\/+/, '');
  if (
    norm.startsWith('backend/') ||
    norm.startsWith('node_modules/') ||
    norm.startsWith('tests/') ||
    norm.includes('/tests/') ||
    /\.(test|spec)\.[cm]?[jt]sx?$/i.test(norm) ||
    /(^|\/)(vite|tailwind|postcss|vitest|eslint)\.config\.[cm]?[jt]s$/i.test(norm)
  ) {
    return true;
  }
  return false;
}

/**
 * Rewrites ES module `import.meta` AST nodes into `__formaImportMeta` so
 * Vite-style source (e.g. `import.meta.env.VITE_API_URL`) executes cleanly inside
 * the CommonJS virtual module runner without `SyntaxError: Cannot use 'import.meta' outside a module`.
 */
function importMetaToShimPlugin({ types: t }) {
  return {
    visitor: {
      MetaProperty(path) {
        if (path.node.meta?.name === 'import' && path.node.property?.name === 'meta') {
          path.replaceWith(t.identifier('__formaImportMeta'));
        }
      },
    },
  };
}

/**
 * Finds a matching file in the files map, handling optional extensions
 */
function findFile(files, path) {
  if (files[path]) return path;
  const exts = ['.jsx', '.js', '.tsx', '.ts', '.json', '.css'];
  for (const ext of exts) {
    if (files[path + ext]) return path + ext;
    if (files[`${path}/index${ext}`]) return `${path}/index${ext}`;
  }
  return null;
}

/**
 * Bundles a multi-file React project into a single self-contained HTML document
 * ready for safe sandboxed iframe preview.
 *
 * @param {Record<string, string>} files Map of filePath -> fileContent
 * @returns {{ srcDoc: string, error: { message: string, file: string, line?: number } | null }}
 */
export function bundleMultiFileProject(files = {}) {
  // If no files or only index.html provided, fallback to standard HTML
  if (!files || Object.keys(files).length === 0) {
    return {
      srcDoc: '<!DOCTYPE html><html><body style="background:#080B14;color:#F5F5F7;font-family:sans-serif;padding:2rem;">No files available for preview.</body></html>',
      error: null
    };
  }

  // If there are no JS/JSX files (e.g. pure HTML mode)
  const hasReactFiles = Object.keys(files).some(f => f.endsWith('.jsx') || f.endsWith('.tsx') || f === 'src/App.js');
  if (!hasReactFiles && files['index.html']) {
    return { srcDoc: files['index.html'], error: null };
  }

  const transpiledModules = {};
  const syntaxErrors = [];

  // Transpile all frontend JS/JSX/TS/TSX/CSS/JSON files
  for (const [filePath, content] of Object.entries(files)) {
    if (isPreviewIgnoredFile(filePath)) {
      continue;
    }
    if (filePath.endsWith('.jsx') || filePath.endsWith('.js') || filePath.endsWith('.tsx') || filePath.endsWith('.ts')) {
      try {
        const prepared = (filePath.endsWith('.jsx') || filePath.endsWith('.tsx')) && !/import\s+React[\s,{*]/.test(content)
          ? `import React from 'react';\n${content}`
          : content;
        const transformed = Babel.transform(prepared, {
          presets: [
            ['env', { modules: 'commonjs' }],
            ['react', { runtime: 'classic' }]
          ],
          plugins: [importMetaToShimPlugin],
          filename: filePath
        });
        transpiledModules[filePath] = transformed.code;
      } catch (err) {
        syntaxErrors.push({
          file: filePath,
          message: err.message,
          line: err.loc?.line,
          column: err.loc?.column
        });
      }
    } else if (filePath.endsWith('.json')) {
      transpiledModules[filePath] = `module.exports = ${content};`;
    } else if (filePath.endsWith('.css')) {
      transpiledModules[filePath] = 'module.exports = {};';
    }
  }

  if (syntaxErrors.length > 0) {
    const primaryError = syntaxErrors[0];
    const errorHtml = `<!DOCTYPE html>
<html>
<head>
  <style>
    body { background: #0c0808; color: #f87171; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; padding: 24px; margin: 0; }
    .header { font-size: 14px; font-weight: bold; color: #ef4444; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 8px; }
    .file { font-size: 13px; color: #fca5a5; margin-bottom: 16px; word-break: break-all; }
    .msg { background: #1c0f0f; border-left: 3px solid #ef4444; padding: 12px 16px; border-radius: 4px; font-size: 12px; line-height: 1.6; white-space: pre-wrap; }
  </style>
</head>
<body>
  <div class="header">Compilation Error</div>
  <div class="file">${primaryError.file}${primaryError.line ? ` (Line ${primaryError.line}:${primaryError.column || 0})` : ''}</div>
  <div class="msg">${primaryError.message}</div>
</body>
</html>`;
    return { srcDoc: errorHtml, error: primaryError };
  }

  // Find index.html or construct base document
  let customCss = files['src/index.css'] || files['index.css'] || '';
  // Strip @import 'tailwindcss'; as tailwind cdn will provide it
  customCss = customCss.replace(/@import\s+['"]tailwindcss['"];?/g, '');

  const entryFile = findFile(files, 'src/main') || findFile(files, 'src/App') || 'src/App.jsx';

  // Construct iframe runner HTML
  const srcDoc = `<!DOCTYPE html>
<html lang="en" class="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>FORMA Live Preview</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@300;400;500;600;700;800&family=Space+Grotesk:wght@500;600;700&display=swap" rel="stylesheet" />
  
  <!-- React 18 UMD (Development for rich error diagnostics) -->
  <script src="https://unpkg.com/react@18/umd/react.development.js" crossorigin></script>
  <script src="https://unpkg.com/react-dom@18/umd/react-dom.development.js" crossorigin></script>
  
  <!-- Tailwind CSS CDN -->
  <script src="https://cdn.tailwindcss.com"></script>
  <script>
    tailwind.config = {
      darkMode: 'class',
      theme: {
        extend: {
          fontFamily: {
            sans: ['"Plus Jakarta Sans"', 'sans-serif'],
            display: ['"Space Grotesk"', 'sans-serif'],
          }
        }
      }
    };
  </script>

  <style>
    body {
      margin: 0;
      padding: 0;
      background-color: #080B14;
      color: #F5F5F7;
      font-family: 'Plus Jakarta Sans', system-ui, sans-serif;
      overflow-x: hidden;
    }
    ${customCss}
  </style>
</head>
<body>
  <div id="root"></div>

  <!-- Virtual Module System & Runtime Engine -->
  <script>
    (function() {
      // Catch unhandled startup/module errors without clobbering PageErrorBoundary recovery UI
      window.onerror = function(msg, url, line, col, error) {
        setTimeout(function() {
          var root = document.getElementById('root');
          if (!root || root.children.length === 0) {
            showError(msg, url, line);
          } else {
            try {
              window.parent.postMessage({
                type: 'FORMA_PREVIEW_ERROR',
                message: msg || (error && error.message) || 'Runtime issue detected in preview'
              }, '*');
            } catch (e) {}
          }
        }, 0);
        return false;
      };

      window.addEventListener('unhandledrejection', function(event) {
        showError(event.reason ? (event.reason.message || event.reason) : 'Unhandled Promise Rejection');
      });

      function showError(msg, file, line) {
        var root = document.getElementById('root');
        if (!root) return;
        root.innerHTML = '<div style="background:#0c0808;color:#f87171;font-family:ui-monospace,monospace;padding:24px;min-height:100vh;">' +
          '<div style="color:#ef4444;font-size:14px;font-weight:bold;margin-bottom:8px;">RUNTIME EXECUTION ERROR</div>' +
          (file ? '<div style="color:#fca5a5;font-size:12px;margin-bottom:12px;">' + file + (line ? ':' + line : '') + '</div>' : '') +
          '<pre style="background:#1c0f0f;border-left:3px solid #ef4444;padding:12px;border-radius:4px;font-size:12px;white-space:pre-wrap;">' + msg + '</pre>' +
        '</div>';
      }

      var modules = ${JSON.stringify(transpiledModules)};
      var moduleCache = {};

      // External Libraries Bridge
      var externalModules = {
        'react': window.React,
        'react/jsx-runtime': {
          jsx: window.React.createElement,
          jsxs: window.React.createElement,
          Fragment: window.React.Fragment
        },
        'react-dom': window.ReactDOM,
        'react-dom/client': {
          createRoot: window.ReactDOM.createRoot
        },
        'react-router-dom': {
          BrowserRouter: function(p) { return window.React.createElement(window.React.Fragment, null, p.children); },
          HashRouter: function(p) { return window.React.createElement(window.React.Fragment, null, p.children); },
          Routes: function(p) { return window.React.createElement(window.React.Fragment, null, p.children); },
          Route: function(p) { return p.element || null; },
          Link: function(p) { return window.React.createElement('a', { href: p.to || '#', className: p.className, onClick: function(e) { e.preventDefault(); } }, p.children); },
          useNavigate: function() { return function() {}; },
          useLocation: function() { return { pathname: '/' }; }
        },
        'clsx': function() {
          var args = Array.prototype.slice.call(arguments);
          return args.filter(Boolean).join(' ');
        },
        'tailwind-merge': {
          twMerge: function(str) { return str; }
        }
      };

      // Lucide React Icons Proxy Factory with visible vector glyph fallback
      var ICON_SHAPES = {
        Plus: [['path', { d: 'M5 12h14' }], ['path', { d: 'M12 5v14' }]],
        X: [['path', { d: 'M18 6 6 18' }], ['path', { d: 'm6 6 12 12' }]],
        Search: [['circle', { cx: '11', cy: '11', r: '8' }], ['path', { d: 'm21 21-4.3-4.3' }]],
        Check: [['path', { d: 'M20 6 9 17l-5-5' }]],
        CheckCircle2: [['circle', { cx: '12', cy: '12', r: '10' }], ['path', { d: 'm9 12 2 2 4-4' }]],
        Trash2: [['path', { d: 'M3 6h18' }], ['path', { d: 'M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6' }], ['path', { d: 'M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2' }]],
        Pencil: [['path', { d: 'M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z' }]],
        ShoppingCart: [['circle', { cx: '8', cy: '21', r: '1' }], ['circle', { cx: '19', cy: '21', r: '1' }], ['path', { d: 'M2.05 2.05h2l2.66 12.42a2 2 0 0 0 2 1.58h9.78a2 2 0 0 0 1.95-1.57l1.65-7.43H5.12' }]],
        Heart: [['path', { d: 'M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z' }]],
        Menu: [['line', { x1: '4', x2: '20', y1: '12', y2: '12' }], ['line', { x1: '4', x2: '20', y1: '6', y2: '6' }], ['line', { x1: '4', x2: '20', y1: '18', y2: '18' }]],
        ChevronLeft: [['path', { d: 'm15 18-6-6 6-6' }]],
        ChevronRight: [['path', { d: 'm9 18 6-6-6-6' }]],
        ArrowRight: [['path', { d: 'M5 12h14' }], ['path', { d: 'm12 5 7 7-7 7' }]],
        Download: [['path', { d: 'M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4' }], ['polyline', { points: '7 10 12 15 17 10' }], ['line', { x1: '12', x2: '12', y1: '15', y2: '3' }]],
        Layers: [['polygon', { points: '12 2 2 7 12 12 22 7 12 2' }], ['polyline', { points: '2 17 12 22 22 17' }], ['polyline', { points: '2 12 12 17 22 12' }]]
      };
      var LucideIcons = new Proxy({}, {
        get: function(target, prop) {
          if (prop === '__esModule') return true;
          return function LucideIcon(props) {
            props = props || {};
            var size = props.size || 18;
            var color = props.color || 'currentColor';
            var className = props.className || '';
            var strokeWidth = props.strokeWidth || 2;
            var shapes = ICON_SHAPES[prop] || [['circle', { cx: '12', cy: '12', r: '7' }], ['circle', { cx: '12', cy: '12', r: '2' }]];
            var children = props.children || shapes.map(function(s, i) {
              return window.React.createElement(s[0], Object.assign({ key: i }, s[1]));
            });
            return window.React.createElement('svg', {
              xmlns: 'http://www.w3.org/2000/svg',
              width: size,
              height: size,
              viewBox: '0 0 24 24',
              fill: 'none',
              stroke: color,
              strokeWidth: strokeWidth,
              strokeLinecap: 'round',
              strokeLinejoin: 'round',
              className: className,
              'data-lucide': String(prop).toLowerCase()
            }, children);
          };
        }
      });
      externalModules['lucide-react'] = LucideIcons;

      function resolvePath(basePath, relativePath) {
        if (!relativePath.startsWith('.')) return relativePath;
        var baseParts = basePath.split('/').slice(0, -1);
        var relParts = relativePath.split('/');
        for (var i = 0; i < relParts.length; i++) {
          var p = relParts[i];
          if (p === '.') continue;
          if (p === '..') baseParts.pop();
          else baseParts.push(p);
        }
        return baseParts.join('/');
      }

      function findFileInRegistry(path) {
        if (modules[path]) return path;
        var exts = ['.jsx', '.js', '.tsx', '.ts', '.json', '.css'];
        for (var i = 0; i < exts.length; i++) {
          if (modules[path + exts[i]]) return path + exts[i];
          if (modules[path + '/index' + exts[i]]) return path + '/index' + exts[i];
        }
        return null;
      }

      function customRequire(currentPath, request) {
        if (externalModules[request]) {
          return externalModules[request];
        }

        // Relative path resolution
        var resolved = resolvePath(currentPath, request);
        var actualPath = findFileInRegistry(resolved);

        if (!actualPath) {
          console.warn('Module not found in virtual filesystem:', request, 'from', currentPath);
          return {};
        }

        if (moduleCache[actualPath]) {
          return moduleCache[actualPath].exports;
        }

        var module = { exports: {} };
        moduleCache[actualPath] = module;

        var code = modules[actualPath];
        var importMetaShim = {
          env: { MODE: 'preview', DEV: true, PROD: false, SSR: false },
          url: window.location.href
        };

        var scopedRequire = function(req) {
          return customRequire(actualPath, req);
        };

        try {
          var fn = new Function('require', 'module', 'exports', 'React', '__formaImportMeta', code);
          fn(scopedRequire, module, module.exports, window.React, importMetaShim);
        } catch (execErr) {
          showError(execErr.message, actualPath);
          throw execErr;
        }

        return module.exports;
      }

      // Execute and Mount the Application
      try {
        var entry = '${entryFile}';
        var rootElement = document.getElementById('root');

        if (entry === 'src/main.jsx' && modules['src/main.jsx']) {
          customRequire('index.html', './src/main.jsx');
        } else {
          var appModule = customRequire('index.html', './' + entry);
          var Component = appModule.default || appModule;
          if (typeof Component === 'function') {
            var root = window.ReactDOM.createRoot(rootElement);
            root.render(window.React.createElement(Component));
          } else {
            console.warn('Entry point did not export a React component:', entry);
          }
        }
      } catch (err) {
        showError(err.message, 'Entry point');
      }
    })();
  </script>
</body>
</html>`;

  return { srcDoc, error: null };
}
