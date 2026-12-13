// Bundle Monaco locally, so the dashboard never loads code from a CDN and works offline.
import * as monaco from "monaco-editor";
import EditorWorker from "monaco-editor/editor/editor.worker.js?worker";
import { loader } from "@monaco-editor/react";

self.MonacoEnvironment = {
  getWorker: () => new EditorWorker(),
};

loader.config({ monaco });

monaco.editor.defineTheme("studio-dark", {
  base: "vs-dark",
  inherit: true,
  rules: [
    { token: "comment", foreground: "6b7a90", fontStyle: "italic" },
    { token: "type", foreground: "63e6be" },
    { token: "keyword", foreground: "74c0fc" },
  ],
  colors: {
    "editor.background": "#14171f",
    "editor.lineHighlightBackground": "#1c212c",
    "editorLineNumber.foreground": "#4a5263",
    "editorGutter.background": "#14171f",
    "editor.selectionBackground": "#2b4a5f",
  },
});

export { monaco };
