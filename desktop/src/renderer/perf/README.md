# Presupuestos de rendimiento del Desktop

🌐 **Español** · [English](README.en.md)

Desde `desktop/`:

```sh
npm run typecheck
npx vitest run src/renderer/perf
npm run build:renderer
npm run perf
```

## Bundle inicial

`scripts/perf-budget.mjs` parte de `dist/index.html`, sigue scripts, hojas de
estilo, preloads e imports/reexports estáticos transitivos y deduplica archivos.
Suma los bytes gzip de cada archivo con nivel 6, igual que Vite. Excluye chunks
dinámicos, fuentes y sourcemaps. Un build ausente o incompleto produce error;
superar cualquiera de los límites devuelve código de salida 1. Las rutas por
defecto se resuelven respecto al script, independientemente del directorio actual.

Baseline medida el 08-10-2026 sobre `e375001`:

| Recurso | Bytes sin comprimir | Bytes gzip | Presupuesto gzip | Margen sobre baseline |
| --- | ---: | ---: | ---: | ---: |
| JS inicial | 768504 | 236953 | 307200 (300 KiB) | 29,65 % |
| CSS inicial | 110217 | 21148 | 28672 (28 KiB) | 35,58 % |

Los límites son constantes en `DEFAULT_BUDGETS`; no se recalculan a partir del
build bajo prueba. Se usan únicamente `jsdom` y `typescript`, ya presentes en las
dependencias de desarrollo. Los tests del script cubren cargas transitivas,
deduplicación, exclusión de dinámicos, límites exactos, recursos ausentes y CLI,
incluido código de salida 1 por exceso de los presupuestos fijos de JS y CSS.
La medición asume el HTML emitido actualmente por Vite: referencias externas,
sin `<base>` ni JS/CSS inline.

## Streaming y transcripción

`streamingBudget.test.tsx` hidrata el store real mediante `conversation.catalog`
y `conversation.history`, y añade el turno real con `turn.start` y `token`.
Los fixtures contienen 2000 mensajes y 500 eventos de token.

- Cada token se despacha en un `act` separado: como mucho un render del mensaje
  en curso por token (agrupar tokens está permitido) y cero re-renders de
  burbujas históricas. Se instrumenta el cuerpo real de
  `MessageBubble` manteniendo su frontera `memo`; las 2000 referencias históricas
  también deben conservarse.
- El reducer debe procesar 500 tokens en menos de **500 ms**, tomando la mejor
  de cinco pasadas después de un calentamiento. Hidratación, DOM y assertions
  quedan fuera del cronometraje; cada pasada verifica el texto acumulado real.
- Con 2000 mensajes, el virtualizador real debe montar **menos de 80 filas** en
  inicio, medio y final. Debe avanzar su ventana y hacer accesible el último
  mensaje. jsdom simula únicamente la geometría: viewport de 700 × 600 px y
  filas de 120 px; no se mockean rangos ni el virtualizador.

La ejecución local de referencia obtuvo 0 re-renders históricos, 500 renders en
vivo, 17,488 ms en la mejor pasada y 11/17/11 filas montadas. El límite de 500 ms
deja margen para CI lenta; las medidas de jsdom no sustituyen un perfil nativo
de Electron. Los tests de layout del grafo existentes siguen siendo su cobertura.
