import React, { useState, useMemo, useRef } from 'react';
import {
  Folder,
  FolderOpen,
  FileCode,
  FileText,
  FileJson,
  Globe,
  Copy,
  Check,
  Download,
  RotateCcw,
  Code2,
  ChevronRight,
  ChevronDown,
  Sparkles,
  Zap,
} from 'lucide-react';

/**
 * Returns an appropriate Lucide icon and color based on file extension
 */
function getFileIcon(filePath) {
  if (filePath.endsWith('.jsx') || filePath.endsWith('.tsx')) {
    return <Code2 className="w-4 h-4 text-cyan-400" />;
  }
  if (filePath.endsWith('.js') || filePath.endsWith('.ts')) {
    return <FileCode className="w-4 h-4 text-amber-400" />;
  }
  if (filePath.endsWith('.css')) {
    return <FileText className="w-4 h-4 text-pink-400" />;
  }
  if (filePath.endsWith('.json')) {
    return <FileJson className="w-4 h-4 text-emerald-400" />;
  }
  if (filePath.endsWith('.html')) {
    return <Globe className="w-4 h-4 text-orange-400" />;
  }
  return <FileText className="w-4 h-4 text-[#8F9CAE]" />;
}

/**
 * Transforms flat files dictionary into a nested directory tree
 */
function buildFileTree(files) {
  const root = { name: 'root', isDir: true, children: {}, files: [] };

  Object.keys(files).sort().forEach(filePath => {
    const parts = filePath.split('/');
    let current = root;

    for (let i = 0; i < parts.length - 1; i++) {
      const dir = parts[i];
      if (!current.children[dir]) {
        current.children[dir] = { name: dir, path: parts.slice(0, i + 1).join('/'), isDir: true, children: {}, files: [] };
      }
      current = current.children[dir];
    }

    const fileName = parts[parts.length - 1];
    current.files.push({ name: fileName, path: filePath });
  });

  return root;
}

export function ProjectCodeEditor({
  files = {},
  activeFile: initialActiveFile,
  onFileChange,
  onFileSelect,
  className = '',
}) {
  const fileKeys = useMemo(() => Object.keys(files), [files]);
  const defaultFile = initialActiveFile || fileKeys.find(f => f === 'src/App.jsx') || fileKeys[0] || 'index.html';

  const [selectedFile, setSelectedFile] = useState(defaultFile);
  const [openFolders, setOpenFolders] = useState({ src: true, backend: true, 'src/components': true, 'src/data': true, 'src/pages': true, 'src/hooks': true });
  const [copied, setCopied] = useState(false);
  const [modifiedFiles, setModifiedFiles] = useState({});

  const textareaRef = useRef(null);
  const lineNumbersRef = useRef(null);

  const activeFile = useMemo(() => {
    if (selectedFile && files[selectedFile]) return selectedFile;
    if (initialActiveFile && files[initialActiveFile]) return initialActiveFile;
    return defaultFile;
  }, [selectedFile, initialActiveFile, files, defaultFile]);

  const tree = useMemo(() => buildFileTree(files), [files]);
  const activeContent = files[activeFile] || '';

  const lineCount = useMemo(() => {
    return Math.max(1, activeContent.split('\n').length);
  }, [activeContent]);

  const toggleFolder = (folderPath) => {
    setOpenFolders(prev => ({ ...prev, [folderPath]: !prev[folderPath] }));
  };

  const handleSelectFile = (path) => {
    setSelectedFile(path);
    onFileSelect?.(path);
  };

  const handleTextChange = (e) => {
    const val = e.target.value;
    setModifiedFiles(prev => ({ ...prev, [activeFile]: true }));
    onFileChange?.(activeFile, val);
  };

  // Synchronize scroll between line numbers gutter and textarea
  const handleScroll = (e) => {
    if (lineNumbersRef.current) {
      lineNumbersRef.current.scrollTop = e.target.scrollTop;
    }
  };

  // Support Tab key in textarea
  const handleKeyDown = (e) => {
    if (e.key === 'Tab') {
      e.preventDefault();
      const start = e.target.selectionStart;
      const end = e.target.selectionEnd;
      const value = e.target.value;
      const updated = value.substring(0, start) + '  ' + value.substring(end);
      onFileChange?.(activeFile, updated);
      setModifiedFiles(prev => ({ ...prev, [activeFile]: true }));

      setTimeout(() => {
        if (textareaRef.current) {
          textareaRef.current.selectionStart = textareaRef.current.selectionEnd = start + 2;
        }
      }, 0);
    }
  };

  const handleCopy = () => {
    navigator.clipboard.writeText(activeContent);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const handleDownload = () => {
    const blob = new Blob([activeContent], { type: 'text/plain' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = activeFile.split('/').pop() || 'code.txt';
    a.click();
    URL.revokeObjectURL(url);
  };

  // Recursive renderer for directory tree nodes
  const renderTree = (node, depth = 0) => {
    return (
      <div key={node.path || node.name}>
        {/* Child Folders */}
        {Object.values(node.children).map(child => {
          const isOpen = openFolders[child.path] ?? true;
          return (
            <div key={child.path}>
              <button
                onClick={() => toggleFolder(child.path)}
                className="w-full flex items-center gap-1.5 px-2 py-1 text-xs text-[#8F9CAE] hover:text-white hover:bg-white/5 rounded-md transition-colors text-left"
                style={{ paddingLeft: `${depth * 12 + 8}px` }}
              >
                {isOpen ? <ChevronDown className="w-3.5 h-3.5 text-[#6C7A96]" /> : <ChevronRight className="w-3.5 h-3.5 text-[#6C7A96]" />}
                {isOpen ? <FolderOpen className="w-3.5 h-3.5 text-[#3867FF]" /> : <Folder className="w-3.5 h-3.5 text-[#3867FF]" />}
                <span className="font-mono text-[11px] font-medium">{child.name}</span>
              </button>
              {isOpen && renderTree(child, depth + 1)}
            </div>
          );
        })}

        {/* Files in this folder */}
        {node.files.map(f => {
          const isSelected = activeFile === f.path;
          const isModified = modifiedFiles[f.path];
          return (
            <button
              key={f.path}
              onClick={() => handleSelectFile(f.path)}
              className={`w-full flex items-center justify-between gap-2 px-2 py-1 text-xs rounded-md transition-all text-left ${
                isSelected
                  ? 'bg-[#3867FF]/20 text-[#3867FF] font-semibold border-l-2 border-[#3867FF]'
                  : 'text-[#8F9CAE] hover:text-white hover:bg-white/5'
              }`}
              style={{ paddingLeft: `${depth * 12 + 20}px` }}
            >
              <div className="flex items-center gap-2 truncate">
                {getFileIcon(f.path)}
                <span className="font-mono text-[11px] truncate">{f.name}</span>
              </div>
              {isModified && (
                <span className="w-1.5 h-1.5 rounded-full bg-amber-400 flex-shrink-0" title="Modified" />
              )}
            </button>
          );
        })}
      </div>
    );
  };

  return (
    <div className={`w-full h-full flex flex-col md:flex-row bg-[#080B14] border border-[#252B3A] rounded-2xl overflow-hidden shadow-2xl ${className}`}>
      {/* Left Sidebar: File Explorer Tree */}
      <div className="w-full md:w-64 border-b md:border-b-0 md:border-r border-[#252B3A] bg-[#0C101D] flex flex-col flex-shrink-0">
        <div className="p-3 border-b border-[#252B3A] flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Code2 className="w-4 h-4 text-[#3867FF]" />
            <span className="text-xs font-bold text-white uppercase tracking-wider font-mono">Project Files</span>
          </div>
          <span className="text-[10px] font-mono text-[#8F9CAE] bg-[#111A30] px-2 py-0.5 rounded-full border border-[#252B3A]">
            {fileKeys.length} files
          </span>
        </div>

        <div className="flex-1 overflow-y-auto p-2 space-y-0.5 custom-scrollbar max-h-48 md:max-h-none">
          {renderTree(tree)}
        </div>
      </div>

      {/* Center / Right: Code Viewer & Editor */}
      <div className="flex-1 flex flex-col min-w-0 bg-[#080B14]">
        {/* Editor Toolbar */}
        <div className="h-10 border-b border-[#252B3A] bg-[#0E1528] px-4 flex items-center justify-between gap-4">
          <div className="flex items-center gap-2 truncate">
            {getFileIcon(activeFile)}
            <span className="text-xs font-mono text-[#F5F5F7] font-semibold truncate">{activeFile}</span>
            {modifiedFiles[activeFile] && (
              <span className="text-[9px] font-mono uppercase bg-amber-500/20 text-amber-400 px-1.5 py-0.2 rounded border border-amber-500/30">
                Modified
              </span>
            )}
            <span className="hidden sm:inline-block text-[10px] font-mono text-emerald-400 bg-emerald-500/10 px-2 py-0.5 rounded border border-emerald-500/20">
              Live Preview Synced
            </span>
          </div>

          <div className="flex items-center gap-2 flex-shrink-0">
            <button
              onClick={handleCopy}
              className="px-2.5 py-1 rounded-lg bg-[#111A30] hover:bg-[#18233C] border border-[#252B3A] text-xs text-[#8F9CAE] hover:text-white flex items-center gap-1.5 transition-all cursor-pointer"
              title="Copy active file content"
            >
              {copied ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
              <span className="hidden sm:inline">{copied ? 'Copied' : 'Copy'}</span>
            </button>

            <button
              onClick={handleDownload}
              className="p-1 rounded-lg bg-[#111A30] hover:bg-[#18233C] border border-[#252B3A] text-[#8F9CAE] hover:text-white transition-all cursor-pointer"
              title="Download this file"
            >
              <Download className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>

        {/* Code Canvas with Line Numbers */}
        <div className="flex-1 flex min-h-[400px] overflow-hidden relative font-mono text-xs">
          {/* Line Numbers Gutter */}
          <div
            ref={lineNumbersRef}
            className="w-12 py-3 bg-[#0A0E1C] text-right select-none pr-3 text-[#6C7A96] overflow-hidden border-r border-[#252B3A]/40"
          >
            {Array.from({ length: lineCount }).map((_, i) => (
              <div key={i} className="leading-5 h-5 font-mono text-[11px]">
                {i + 1}
              </div>
            ))}
          </div>

          {/* Editable Textarea */}
          <textarea
            ref={textareaRef}
            value={activeContent}
            onChange={handleTextChange}
            onScroll={handleScroll}
            onKeyDown={handleKeyDown}
            spellCheck={false}
            className="flex-1 p-3 bg-transparent text-[#F5F5F7] outline-none resize-none leading-5 font-mono text-[11px] sm:text-xs overflow-auto selection:bg-[#3867FF]/35 custom-scrollbar"
            style={{ tabSize: 2 }}
          />
        </div>
      </div>
    </div>
  );
}
