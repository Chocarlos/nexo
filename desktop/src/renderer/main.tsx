// Punto de entrada del renderer, montado por index.html en /src/renderer/
// main.tsx. Usa el runtime JSX automatico (@vitejs/plugin-react), por eso no se
// importa React por defecto. Si index.html no trae #root, se crea (robustez).
// El CSS global (fuentes, tokens y nexo.css) va ANTES que App: el
// orden de los imports fija el orden de las hojas, y el CSS de cada componente
// (shell.css, ui.css...) debe ir despues para refinar las clases base con la
// misma especificidad. Ver design/cssOrder.test.ts.
import "@fontsource-variable/geist";
import "@fontsource-variable/geist-mono";
import "./design/theme.css";
import "./design/nexo.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";

let container = document.getElementById("root");
if (!container) {
  container = document.createElement("div");
  container.id = "root";
  document.body.appendChild(container);
}

createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
