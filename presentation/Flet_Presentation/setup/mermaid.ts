import { defineMermaidSetup } from '@slidev/types'

// Mermaid diagrams in the deck's palette (see styles/index.css :root).
// Per-node colors come from classDef lines in each diagram.
export default defineMermaidSetup(() => {
  return {
    theme: 'base',
    themeVariables: {
      fontFamily: '"IBM Plex Sans", Arial, sans-serif',
      fontSize: '22px',
      primaryColor: '#182840',
      primaryTextColor: '#f4f1ea',
      primaryBorderColor: '#0f1b2d',
      lineColor: '#4a5568',
      clusterBkg: '#e9e4d8',
      clusterBorder: '#d9d2c1',
      titleColor: '#1c2433',
      edgeLabelBackground: '#f4f1ea',
    },
    // The diagram renders in a shadow root, so the deck's CSS can't reach it:
    // style its text here.
    themeCSS: `
      .nodeLabel { line-height: 1.35; }
      .cluster-label .nodeLabel {
        font-family: "JetBrains Mono", monospace; font-weight: 700;
        letter-spacing: 2px; text-transform: uppercase; color: #b8560f;
      }
    `,
    flowchart: { curve: 'basis', padding: 24, nodeSpacing: 40, rankSpacing: 56, wrappingWidth: 400 },
  }
})
