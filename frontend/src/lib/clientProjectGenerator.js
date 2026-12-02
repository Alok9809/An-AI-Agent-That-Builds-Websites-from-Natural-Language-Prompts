/**
 * Minimal Client-Side Initial Skeleton Builder
 * Used solely as an instant empty/loading shell while the backend multi-stage AI pipeline
 * streams the complete generated architecture, or for isolated unit test verification.
 */
function extractBrandName(prompt = '', fallback = 'FORMA Workspace') {
  const explicit = prompt.match(/(?:called|named|brand)\s+["'*`]*([A-Za-z0-9][A-Za-z0-9\s_-]{1,28}?)["'*`]*(?=\s*(?:,|\.|-|$)|\s+(?:with|for|an|a|that|to|in|on)\b)/i);
  if (explicit) return explicit[1].trim();

  const stop = new Set([
    'build', 'create', 'make', 'design', 'develop', 'generate', 'modern', 'complete',
    'full', 'responsive', 'premium', 'website', 'web', 'app', 'application', 'platform',
    'system', 'portal', 'software', 'dashboard', 'store', 'marketplace', 'with', 'for',
    'and', 'the', 'a', 'an', 'to', 'using', 'management', 'ecommerce', 'e-commerce',
  ]);
  const words = prompt.split(/\s+/).map((w) => w.replace(/[,.:;!?]/g, ''));
  const proper = [];
  for (const w of words.slice(0, 6)) {
    if (!w) continue;
    if (stop.has(w.toLowerCase())) {
      if (proper.length) break;
      continue;
    }
    if (w[0] === w[0].toUpperCase() && /[A-Z]/.test(w[0]) && w.length > 1) {
      proper.push(w);
    } else if (proper.length) {
      break;
    }
  }
  return proper.length ? proper.slice(0, 3).join(' ') : fallback;
}

export function generateClientProject(prompt = '') {
  const p = prompt.toLowerCase();
  let domain = 'application';
  if (p.includes('ecommerce') || p.includes('e-commerce') || p.includes('store') || p.includes('cart')) {
    domain = 'ecommerce';
  } else if (p.includes('saas') || p.includes('dashboard') || p.includes('analytics')) {
    domain = 'saas';
  }

  const brand = extractBrandName(prompt, 'FORMA Workspace');
  const slug = brand.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'forma-app';

  const files = {
    'package.json': JSON.stringify({
      name: slug,
      private: true,
      version: '1.0.0',
      type: 'module',
      scripts: { dev: 'vite', build: 'vite build', preview: 'vite preview' },
      dependencies: {
        react: '^19.0.0',
        'react-dom': '^19.0.0',
        'lucide-react': '^0.469.0',
        clsx: '^2.1.1',
        'tailwind-merge': '^2.6.0',
      },
      devDependencies: {
        '@vitejs/plugin-react': '^4.3.4',
        vite: '^6.0.0',
        tailwindcss: '^4.0.0',
      },
    }, null, 2),
    'vite.config.js': "import { defineConfig } from 'vite';\nimport react from '@vitejs/plugin-react';\nexport default defineConfig({ plugins: [react()] });\n",
    'index.html': `<!DOCTYPE html>
<html lang="en" class="dark">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>${brand}</title>
    <script src="https://cdn.tailwindcss.com"></script>
  </head>
  <body class="bg-[#080B14] text-[#F5F5F7] min-h-screen antialiased">
    <div id="root"></div>
    <script type="module" src="/src/main.jsx"></script>
  </body>
</html>
`,
    'src/index.css': "body { margin: 0; font-family: 'Plus Jakarta Sans', system-ui, sans-serif; background: #080B14; color: #F5F5F7; }\n",
    'src/main.jsx': "import React from 'react';\nimport ReactDOM from 'react-dom/client';\nimport App from './App.jsx';\nimport './index.css';\n\nReactDOM.createRoot(document.getElementById('root')).render(<React.StrictMode><App /></React.StrictMode>);\n",
    'README.md': `# ${brand}\n\nPrompt: ${prompt}\n`,
    'src/App.jsx': `import React from 'react';
import { Layers } from 'lucide-react';

export default function App() {
  return (
    <div className="min-h-screen bg-[#080B14] text-[#F5F5F7] p-8 flex items-center justify-center">
      <div className="max-w-lg w-full p-6 rounded-2xl bg-[#111A30] border border-[#252B3A] space-y-3 text-center">
        <div className="w-10 h-10 rounded-xl bg-[#3867FF] mx-auto flex items-center justify-center text-white">
          <Layers className="w-5 h-5" />
        </div>
        <h1 className="font-bold text-xl text-white">${brand}</h1>
        <p className="text-xs text-[#8F9CAE]">Initializing FORMA AI architecture pipeline...</p>
      </div>
    </div>
  );
}
`,
  };

  if (domain === 'ecommerce') {
    files['src/components/ProductCard.jsx'] = `import React from 'react';
import { ShoppingCart } from 'lucide-react';

export default function ProductCard({ product = {}, onAddToCart }) {
  return (
    <div className="rounded-2xl bg-[#111A30] border border-[#252B3A] p-4 space-y-2">
      <h3 className="font-bold text-sm text-white">{product.name || 'Item'}</h3>
      <button type="button" onClick={() => onAddToCart?.(product)} className="px-3 py-1.5 rounded-xl bg-[#3867FF] text-white text-xs font-semibold flex items-center gap-1">
        <ShoppingCart className="w-3.5 h-3.5" />
        <span>Add</span>
      </button>
    </div>
  );
}
`;
  }

  return { brand, domain, category: 'Pending AI Analysis', modules: ['Initializing'], roles: ['User'], files };
}
