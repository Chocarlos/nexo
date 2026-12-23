// Carga diferida de pantallas y superpuestos pesados (React.lazy) sin poder tumbar el armazon.
// El bundle inicial tiene presupuesto (npm run perf): lo que no hace falta al arrancar viaja en un
// trozo aparte. Dos cosas que React.lazy no resuelve solo: mientras llega el trozo hay que decir
// algo accesible, y si la carga falla (trozo ausente o corrupto) un error sin frontera desmonta
// TODA la app; React.lazy ademas recuerda para siempre la promesa rechazada, de modo que reintentar
// exige crear otro lazy.
import { Component, Suspense, lazy, useState, type ComponentType, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../ui";

type Loader<P> = () => Promise<{ default: ComponentType<P> }>;

/** "screen": ocupa el hueco de la pantalla, con estado de carga y reintento. "overlay": un modal que no ocupa sitio. */
export type LazyVariant = "screen" | "overlay";

interface BoundaryProps { variant: LazyVariant; onRetry: () => void; children: ReactNode }
interface BoundaryState { failed: boolean }

class LoadFailureBoundary extends Component<BoundaryProps, BoundaryState> {
  state: BoundaryState = { failed: false };

  static getDerivedStateFromError(): BoundaryState {
    return { failed: true };
  }

  componentDidCatch(error: unknown): void {
    console.error("[nexo-renderer] No se pudo cargar un trozo diferido", error);
  }

  render(): ReactNode {
    if (!this.state.failed) return this.props.children;
    return <LoadFailure variant={this.props.variant} onRetry={this.props.onRetry} />;
  }
}

function LoadFailure({ variant, onRetry }: { variant: LazyVariant; onRetry: () => void }) {
  const { t } = useTranslation("shell");
  if (variant === "overlay") {
    // Un superpuesto no tiene hueco donde mostrar un boton: solo se anuncia (un trozo empaquetado que falta es una instalacion rota).
    return <p role="alert" className="shell-lazy-note">{t("lazy.overlayError")}</p>;
  }
  return (
    <div role="alert" className="shell-lazy">
      <p>{t("lazy.error")}</p>
      <Button onClick={onRetry}>{t("lazy.retry")}</Button>
    </div>
  );
}

function Loading({ variant }: { variant: LazyVariant }) {
  const { t } = useTranslation("shell");
  if (variant === "overlay") return null;
  return <div role="status" className="shell-lazy">{t("lazy.loading")}</div>;
}

/**
 * Envuelve `load` (un `() => import(...)`) en un componente que se carga al montarse por primera vez.
 * Cada fallo se puede reintentar: el reintento vuelve a pedir el trozo en lugar de reutilizar el rechazo.
 */
export function lazyScreen<P extends object>(load: Loader<P>, variant: LazyVariant = "screen"): ComponentType<P> {
  let Inner = lazy(load) as unknown as ComponentType<P>;
  function LazyScreen(props: P) {
    const [attempt, setAttempt] = useState(0);
    const retry = () => {
      Inner = lazy(load) as unknown as ComponentType<P>;
      setAttempt((value) => value + 1);
    };
    return (
      <LoadFailureBoundary key={attempt} variant={variant} onRetry={retry}>
        <Suspense fallback={<Loading variant={variant} />}>
          <Inner {...props} />
        </Suspense>
      </LoadFailureBoundary>
    );
  }
  return LazyScreen;
}
